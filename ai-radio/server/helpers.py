"""
Shared helper functions extracted from radio.py.

Both the legacy pipeline (radio.py) and the agent module import from here
to avoid circular dependencies.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import shutil
import time
from pathlib import Path
from typing import Any

from db import get_connection, row_to_dict
from llm_recommender import is_same_track, normalize_music_text
from netease import NeteaseServiceError, get_song_url, search_tracks_raw
from settings import get_settings
from tts import MockTTSProvider, TTSServiceError, get_tts_provider

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────────

MAX_LIBRARY_TRACKS_PER_EPISODE = 1
PLAYABLE_PROBE_WORKERS = 8
TITLE_VERSION_SUFFIXES = (
    "liveversion", "live版", "live", "现场版", "现场", "acousticversion", "acoustic",
    "unplugged", "remastered", "remaster", "伴奏版", "纯伴奏", "翻唱版", "cover",
)

STYLE_TERMS = {
    "说唱", "rap", "hiphop", "hip-hop", "r&b", "rnb", "blue", "blues", "蓝调", "伤感", "摇滚",
    "民谣", "电子", "爵士", "流行", "古风", "emo", "citypop", "city pop", "lofi", "lo-fi",
    "funk", "soul", "朋克", "金属", "后摇", "蒸汽波", "kpop", "jpop", "ost", "原声", "国风",
    "独立", "indie", "舞曲", "edm", "氛围", "轻快", "动感", "安静", "温柔", "丧",
}
BAD_ARTIST_HINTS = ("不要", "别", "不太", "太", "有点", "一点", "不吵", "更", "适合", "类似", "风格")
ARTIST_REQUEST_PATTERNS = [
    '来一期[""\']?\\s*([一-鿿A-Za-z0-9 .&-]{2,30}?)\\s*的?专属电台',
    '想听[""\']?\\s*([一-鿿A-Za-z0-9 .&-]{2,30}?)\\s*的(?:歌|歌曲)',
    '想听[""\']?\\s*([一-鿿A-Za-z0-9 .&-]{2,30})',
    # "想听曾沛慈的一个人想着一个人" → 提取歌手名
    '想听[""\']?\\s*([一-鿿A-Za-z0-9 .&-]{2,30}?)\\s*的[一-鿿]+',
    '多来几首[""\']?\\s*([一-鿿A-Za-z0-9 .&-]{2,30})',
    '([一-鿿A-Za-z0-9 .&-]{2,30}?)\\s*的(?:歌|歌曲)',
]

# ── Track serialization ────────────────────────────────────────────────


def serialize_track(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "source": row.get("source", "netease"),
        "source_id": str(row.get("source_id", "")),
        "title": row.get("title", "Unknown Title"),
        "artist": row.get("artist", "Unknown Artist"),
        "album": row.get("album"),
        "cover_url": row.get("cover_url"),
        "duration_ms": row.get("duration_ms"),
        "playable": bool(row.get("playable", True)),
        "tags": row.get("tags"),
        "mood": row.get("mood"),
        "language": row.get("language"),
        "energy": row.get("energy"),
        "familiarity": row.get("familiarity"),
    }


def track_identity(track: dict[str, Any]) -> str:
    title = normalize_music_text(str(track.get("title") or ""))
    for suffix in TITLE_VERSION_SUFFIXES:
        normalized_suffix = normalize_music_text(suffix)
        if normalized_suffix and title.endswith(normalized_suffix):
            title = title[: -len(normalized_suffix)]
    return f"{title}::{normalize_music_text(str(track.get('artist') or ''))}"


# ── Database queries ───────────────────────────────────────────────────


def fetch_candidate_tracks(limit: int, playlist_id: str | None = None) -> list[dict[str, Any]]:
    connection = get_connection()
    try:
        base_select = """
            SELECT id, source, source_id, title, artist, album, cover_url, duration_ms,
                   playable, tags, mood, language, energy, familiarity
            FROM tracks
            WHERE playable = 1
        """
        if playlist_id:
            rows = connection.execute(
                f"{base_select} AND tags LIKE ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (f"%playlist:{playlist_id}%", limit),
            ).fetchall()
        else:
            rows = connection.execute(f"{base_select} ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [serialize_track(row_to_dict(row) or {}) for row in rows]
    finally:
        connection.close()


def list_library_tracks(limit: int = 500) -> list[dict[str, Any]]:
    return fetch_candidate_tracks(limit=limit)


def list_blacklisted_tracks(limit: int = 500) -> list[dict[str, Any]]:
    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT id, source, source_id, title, artist, album, cover_url, duration_ms, reason, created_at
            FROM track_blacklist
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [row_to_dict(row) or {} for row in rows]
    finally:
        connection.close()


def fetch_recent_episode_source_ids(episode_limit: int = 3) -> list[str]:
    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT DISTINCT COALESCE(es.source_id, t.source_id) AS source_id
            FROM episode_segments es
            JOIN episodes e ON e.id = es.episode_id
            LEFT JOIN tracks t ON t.id = es.track_id
            WHERE es.type = 'song'
            ORDER BY e.created_at DESC, es.order_index ASC
            LIMIT ?
            """,
            (episode_limit * 15,),
        ).fetchall()
        return [str(row["source_id"]) for row in rows if row["source_id"]]
    finally:
        connection.close()


def fetch_episode_song_identities(episode_id: int) -> set[str]:
    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT COALESCE(es.title, t.title) AS title, COALESCE(es.artist, t.artist) AS artist
            FROM episode_segments es
            LEFT JOIN tracks t ON t.id = es.track_id
            WHERE es.episode_id = ? AND es.type = 'song'
            """,
            (episode_id,),
        ).fetchall()
        return {
            identity
            for identity in (
                track_identity({"title": row["title"], "artist": row["artist"]})
                for row in rows
            )
            if identity != "::"
        }
    finally:
        connection.close()


def persist_episode_shell(title: str, theme: str, user_request: str, host_style: str) -> int:
    connection = get_connection()
    try:
        cursor = connection.execute(
            "INSERT INTO episodes (title, theme, user_request, host_style) VALUES (?, ?, ?, ?)",
            (title, theme, user_request, host_style),
        )
        connection.commit()
        return int(cursor.lastrowid)
    finally:
        connection.close()


def next_order_index(episode_id: int) -> int:
    connection = get_connection()
    try:
        row = connection.execute(
            "SELECT COALESCE(MAX(order_index), -1) + 1 AS next_index FROM episode_segments WHERE episode_id = ?",
            (episode_id,),
        ).fetchone()
        return int(row["next_index"] if row else 0)
    finally:
        connection.close()


def persist_episode_segments(episode_id: int, segments: list[dict[str, Any]]) -> None:
    connection = get_connection()
    try:
        for segment in segments:
            connection.execute(
                """
                INSERT INTO episode_segments (
                    episode_id, order_index, type, track_id, source, source_id, title, artist, album,
                    cover_url, duration_ms, tags, mood, energy, host_text, audio_url, reason
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    episode_id,
                    segment["order_index"],
                    segment["type"],
                    segment.get("track_id"),
                    segment.get("source"),
                    segment.get("source_id"),
                    segment.get("title"),
                    segment.get("artist"),
                    segment.get("album"),
                    segment.get("cover_url"),
                    segment.get("duration_ms"),
                    segment.get("tags"),
                    segment.get("mood"),
                    segment.get("energy"),
                    segment.get("host_text"),
                    segment.get("audio_url"),
                    segment.get("reason"),
                ),
            )
        connection.commit()
    finally:
        connection.close()


# ── Blacklist ──────────────────────────────────────────────────────────


def blacklist_source_ids(blacklist_tracks: list[dict[str, Any]] | None) -> set[str]:
    return {str(track.get("source_id") or "") for track in (blacklist_tracks or []) if track.get("source_id")}


def blacklist_identities(blacklist_tracks: list[dict[str, Any]] | None) -> set[str]:
    return {
        identity
        for identity in (track_identity(track) for track in (blacklist_tracks or []))
        if identity != "::"
    }


def is_blacklisted_track(track: dict[str, Any], blacklist_tracks: list[dict[str, Any]] | None) -> bool:
    source_id = str(track.get("source_id") or "")
    if source_id and source_id in blacklist_source_ids(blacklist_tracks):
        return True
    identity = track_identity(track)
    return bool(identity != "::" and identity in blacklist_identities(blacklist_tracks))


def filter_blacklisted_tracks(
    tracks: list[dict[str, Any]],
    blacklist_tracks: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not blacklist_tracks:
        return tracks
    return [track for track in tracks if not is_blacklisted_track(track, blacklist_tracks)]


def blacklist_prompt_items(blacklist_tracks: list[dict[str, Any]], limit: int = 120) -> list[dict[str, Any]]:
    return [
        {
            "source_id": str(track.get("source_id") or ""),
            "title": track.get("title"),
            "artist": track.get("artist"),
        }
        for track in blacklist_tracks[:limit]
    ]


# ── Library membership ─────────────────────────────────────────────────


def is_in_user_library(track: dict, library_tracks: list[dict]) -> bool:
    source_id = str(track.get("source_id") or "")
    if source_id and source_id in {str(item.get("source_id") or "") for item in library_tracks}:
        return True
    identity = track_identity(track)
    return bool(identity != "::" and identity in {track_identity(item) for item in library_tracks})


def mark_library_membership(tracks: list[dict[str, Any]], library_tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    marked: list[dict[str, Any]] = []
    for track in tracks:
        item = dict(track)
        item["in_user_library"] = is_in_user_library(item, library_tracks)
        marked.append(item)
    return marked


# ── Track validation ───────────────────────────────────────────────────


def is_suspicious_track_text(track: dict[str, Any]) -> tuple[bool, str]:
    title = str(track.get("title") or "")
    artist = str(track.get("artist") or "")
    ok, reason = is_same_track({"title": title, "artist": artist}, {"title": title, "artist": artist})
    if not ok and reason == "cover_or_variant":
        return True, reason
    return False, "ok"


def validate_final_track_for_playback(track: dict) -> tuple[bool, str]:
    """
    Hard gate before creating song segments. No mismatched, unplayable, or variant track can enter playback.
    """
    if not track.get("source_id"):
        return False, "missing_source_id"
    if track.get("playable") is not True:
        return False, "not_playable"
    if track.get("is_trial") is True or track.get("possible_trial") is True:
        return False, "trial_url_or_no_full_permission"

    suspicious, reason = is_suspicious_track_text(track)
    if suspicious:
        return False, reason

    is_library_anchor = bool(track.get("in_user_library")) and str(track.get("role") or "") in {
        "opening_anchor",
        "fallback_familiar",
        "library_familiar_anchor",
    }
    if is_library_anchor and not track.get("recommended_title"):
        return True, "ok"

    if track.get("recommendation_source") == "llm":
        if track.get("top_result_selected") is not True:
            return False, "not_top_result_selected"
        if track.get("searched_only_top_result") is not True:
            return False, "not_searched_only_top_result"
    return True, "ok"


def validation_record(track: dict[str, Any], ok: bool, reason: str) -> dict[str, Any]:
    return {
        "title": track.get("title"),
        "artist": track.get("artist"),
        "source_id": track.get("source_id"),
        "in_user_library": bool(track.get("in_user_library")),
        "match_ok": track.get("match_ok"),
        "match_reason": track.get("match_reason"),
        "match_score": track.get("match_score"),
        "accepted_by_top_result_policy": track.get("accepted_by_top_result_policy"),
        "playable": track.get("playable"),
        "is_trial": track.get("is_trial"),
        "possible_trial": track.get("possible_trial"),
        "top_result_selected": track.get("top_result_selected"),
        "searched_only_top_result": track.get("searched_only_top_result"),
        "final_validation_ok": ok,
        "final_validation_reason": reason,
    }


def select_final_tracks(
    resolved_tracks: list[dict[str, Any]],
    local_tracks: list[dict[str, Any]],
    target_size: int = 7,
    max_library_tracks: int = MAX_LIBRARY_TRACKS_PER_EPISODE,
    allow_library_tracks: bool = False,
    blacklist_tracks: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    final_validation: list[dict[str, Any]] = []
    rejected_tracks: list[dict[str, Any]] = []
    selected: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    used_identities: set[str] = set()
    blacklisted_ids = blacklist_source_ids(blacklist_tracks)
    blacklisted_identities = blacklist_identities(blacklist_tracks)
    library_count = 0

    for track in mark_library_membership(resolved_tracks, local_tracks):
        source_id = str(track.get("source_id") or "")
        if not source_id or source_id in used_ids:
            continue
        identity = track_identity(track)
        if source_id in blacklisted_ids or (identity != "::" and identity in blacklisted_identities):
            record = validation_record(track, False, "blacklisted_track")
            final_validation.append(record)
            rejected_tracks.append(record)
            continue
        if identity != "::" and identity in used_identities:
            record = validation_record(track, False, "duplicated_title_artist_version")
            final_validation.append(record)
            rejected_tracks.append(record)
            continue
        if not allow_library_tracks and track.get("in_user_library") and str(track.get("role") or "") not in {
            "opening_anchor",
            "fallback_familiar",
            "library_familiar_anchor",
        }:
            record = validation_record(track, False, "duplicated_with_library")
            final_validation.append(record)
            rejected_tracks.append(record)
            continue
        if track.get("in_user_library") and library_count >= max_library_tracks:
            record = validation_record(track, False, "duplicated_with_library_over_limit")
            final_validation.append(record)
            rejected_tracks.append(record)
            continue
        ok, reason = validate_final_track_for_playback(track)
        record = validation_record(track, ok, reason)
        final_validation.append(record)
        if not ok:
            rejected_tracks.append(record)
            continue
        selected.append(track)
        used_ids.add(source_id)
        if identity != "::":
            used_identities.add(identity)
        if track.get("in_user_library"):
            library_count += 1
        if len(selected) >= target_size:
            break

    if len(selected) < 6 and library_count < max_library_tracks:
        local_pool = mark_library_membership(local_tracks, local_tracks)
        random.shuffle(local_pool)
        for track in local_pool:
            source_id = str(track.get("source_id") or "")
            if not source_id or source_id in used_ids:
                continue
            identity = track_identity(track)
            if source_id in blacklisted_ids or (identity != "::" and identity in blacklisted_identities):
                continue
            if identity != "::" and identity in used_identities:
                continue
            candidate = {
                **track,
                "role": "fallback_familiar",
                "reason": "新歌候选不足，使用一首本地曲库熟悉锚点维持节目完整性。",
                "playable": True,
                "match_ok": True,
                "match_reason": "library_familiar_anchor",
                "in_user_library": True,
            }
            ok, reason = validate_final_track_for_playback(candidate)
            record = validation_record(candidate, ok, reason)
            final_validation.append(record)
            if not ok:
                rejected_tracks.append(record)
                continue
            selected.append(candidate)
            used_ids.add(source_id)
            if identity != "::":
                used_identities.add(identity)
            library_count += 1
            if len(selected) >= target_size or not allow_library_tracks:
                break

    return selected[:target_size], final_validation, rejected_tracks, [
        validation_record(track, True, "ok") for track in selected[:target_size]
    ]


# ── Song / Host segment builders ───────────────────────────────────────


def song_response(track: dict[str, Any], reason: str | None = None) -> dict[str, Any]:
    return {
        "type": "song",
        "track_id": track.get("id"),
        "source_id": str(track["source_id"]),
        "title": track.get("title") or "Unknown Title",
        "artist": track.get("artist") or "Unknown Artist",
        "album": track.get("album"),
        "cover_url": track.get("cover_url"),
        "duration_ms": track.get("duration_ms"),
        "reason": reason or track.get("reason"),
        "role": track.get("role"),
        "mood": track.get("mood"),
        "tags": track.get("tags"),
        "energy": track.get("energy"),
        "mood_match_score": track.get("mood_match_score"),
        "mood_filter_reason": track.get("mood_filter_reason"),
    }


def host_segment(order_index: int, text: str, audio_url: str | None = None) -> dict[str, Any]:
    return {
        "order_index": order_index,
        "type": "host",
        "track_id": None,
        "host_text": text,
        "audio_url": audio_url,
        "reason": None,
        "response": {"type": "host", "text": text, "audio_url": audio_url},
    }


def song_segment(order_index: int, track: dict[str, Any]) -> dict[str, Any]:
    reason = track.get("reason")
    response = song_response(track, reason)
    return {
        "order_index": order_index,
        "type": "song",
        "track_id": track.get("id"),
        "source": track.get("source", "netease"),
        "source_id": str(track.get("source_id") or ""),
        "title": track.get("title"),
        "artist": track.get("artist"),
        "album": track.get("album"),
        "cover_url": track.get("cover_url"),
        "duration_ms": track.get("duration_ms"),
        "tags": ",".join(str(item) for item in track["tags"]) if isinstance(track.get("tags"), list) else track.get("tags"),
        "mood": ",".join(str(item) for item in track["mood"]) if isinstance(track.get("mood"), list) else track.get("mood"),
        "energy": track.get("energy"),
        "host_text": None,
        "audio_url": None,
        "reason": reason,
        "response": response,
    }


# ── TTS helpers ────────────────────────────────────────────────────────


def get_tts_provider_safe():
    try:
        return get_tts_provider()
    except Exception as exc:
        logger.warning("Falling back to mock TTS provider during initialization: %s", exc)
        return MockTTSProvider()


async def synthesize_host_audio(tts_provider, host_text: str, episode_id: int, segment_index: int) -> str | None:
    if not host_text.strip():
        return None
    try:
        return await tts_provider.synthesize(text=host_text, episode_id=episode_id, segment_index=segment_index)
    except (TTSServiceError, Exception) as exc:
        logger.warning("Skipping TTS for episode %s segment %s: %s", episode_id, segment_index, exc)
        return None


# ── Artist extraction & matching ───────────────────────────────────────


def extract_requested_artist(user_request: str) -> str | None:
    text = user_request.strip()
    for pattern in ARTIST_REQUEST_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        artist = match.group(1).strip(" "'"'"，,。.").removesuffix("的").strip()
        lowered = artist.lower()
        if (
            artist
            and not any(term in lowered for term in STYLE_TERMS)
            and not any(hint in artist for hint in BAD_ARTIST_HINTS)
        ):
            return artist
    return None


def artist_matches(track: dict[str, Any], artist: str | None) -> bool:
    if not artist:
        return True
    artist_lower = artist.lower()
    names = [item.strip().lower() for item in re.split(r"[,/、，&]", str(track.get("artist") or "")) if item.strip()]
    return any(name == artist_lower or artist_lower in name for name in names)


async def discover_artist_tracks_from_netease(artist: str, limit: int = 7) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    failures: list[dict[str, Any]] = []
    try:
        results = await search_tracks_raw(artist, limit=20)
    except NeteaseServiceError as exc:
        return [], [{"artist": artist, "failure_reason": "artist_search_error", "reason": str(exc)}]

    candidates: list[dict[str, Any]] = []
    raw_seen_ids: set[str] = set()
    for item in results:
        source_id = str(item.get("source_id") or "")
        candidate = {
            **item,
            "role": "artist_request",
            "reason": f'这首歌来自"{artist}"的网易云搜索结果，符合你指定歌手的要求。',
            "recommendation_source": "artist_search",
            "playable": True,
            "match_ok": True,
            "match_reason": "artist_search",
            "top_result_selected": True,
            "searched_only_top_result": False,
            "accepted_by_top_result_policy": True,
        }
        if not source_id or source_id in raw_seen_ids:
            continue
        if not artist_matches(candidate, artist):
            failures.append({**candidate, "failure_reason": "requested_artist_mismatch"})
            continue
        raw_seen_ids.add(source_id)
        candidates.append(candidate)

    tracks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_identities: set[str] = set()

    async def probe(candidate: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        url_check = await get_song_url(str(candidate["source_id"]), expected_duration_ms=candidate.get("duration_ms"))
        return candidate, url_check

    order = {str(candidate.get("source_id")): index for index, candidate in enumerate(candidates)}
    probe_results = await asyncio.gather(*[probe(candidate) for candidate in candidates], return_exceptions=True)
    probed: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for result in probe_results:
        if isinstance(result, BaseException):
            continue
        probed.append(result)
    probed.sort(key=lambda item: order.get(str(item[0].get("source_id")), 10_000))
    for candidate, url_check in probed:
        source_id = str(candidate.get("source_id") or "")
        identity = track_identity(candidate)
        if not url_check.get("playable"):
            failures.append({
                **candidate,
                "failure_reason": "trial_url_or_no_full_permission"
                if url_check.get("is_trial") or url_check.get("possible_trial")
                else "top_result_no_url_or_no_permission",
            })
            continue
        if not source_id or source_id in seen_ids:
            continue
        if identity != "::" and identity in seen_identities:
            failures.append({**candidate, "failure_reason": "duplicated_title_artist_version"})
            continue
        candidate["url_reason"] = url_check.get("reason")
        candidate["url_meta"] = url_check.get("meta")
        tracks.append(candidate)
        seen_ids.add(source_id)
        if identity != "::":
            seen_identities.add(identity)
        if len(tracks) >= limit:
            break
    return tracks, failures


# ── Episodic segment building ──────────────────────────────────────────


async def build_segments(
    episode_id: int,
    tracks: list[dict[str, Any]],
    host_script: dict,
    first_order_index: int = 0,
    synthesize_first_host_only: bool = True,
) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    order_index = first_order_index
    tts_provider = get_tts_provider_safe() if not synthesize_first_host_only else None

    opening = str(host_script.get("opening") or "").strip()
    if opening:
        audio_url = await synthesize_host_audio(tts_provider, opening, episode_id, order_index) if tts_provider else None
        segments.append(host_segment(order_index, opening, audio_url))
        order_index += 1

    bridge_map: dict[int, str] = {}
    for bridge in host_script.get("bridges", []) or []:
        try:
            before_index = int(bridge.get("before_index"))
        except (TypeError, ValueError):
            continue
        text = str(bridge.get("text") or "").strip()
        if text:
            bridge_map[before_index] = text

    for index, track in enumerate(tracks):
        if index > 0 and index in bridge_map:
            text = bridge_map[index]
            audio_url = await synthesize_host_audio(tts_provider, text, episode_id, order_index) if tts_provider else None
            segments.append(host_segment(order_index, text, audio_url))
            order_index += 1
        segments.append(song_segment(order_index, track))
        order_index += 1

    ending = str(host_script.get("ending") or "").strip()
    if ending:
        audio_url = await synthesize_host_audio(tts_provider, ending, episode_id, order_index) if tts_provider else None
        segments.append(host_segment(order_index, ending, audio_url))
    return segments


# ── Library fallback helpers ───────────────────────────────────────────


def local_tracks_as_familiar_candidates(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for track in tracks:
        if not track.get("source_id"):
            continue
        candidates.append({
            **track,
            "discovery_query": "familiar_anchor",
            "_familiar": True,
        })
    random.shuffle(candidates)
    return candidates


def fallback_tracks_from_library(
    local_tracks: list[dict[str, Any]],
    selected: list[dict[str, Any]],
    target_size: int,
    requested_artist: str | None = None,
) -> list[dict[str, Any]]:
    if len(selected) >= target_size:
        return selected
    used = {str(track.get("source_id")) for track in selected}
    pool = [
        track for track in local_tracks
        if str(track.get("source_id")) not in used and artist_matches(track, requested_artist)
    ]
    random.shuffle(pool)
    for track in pool:
        selected.append({
            **track,
            "role": "fallback_familiar",
            "reason": "在线发现结果不足，用本地曲库里相对熟悉的歌维持这期电台的连续性。",
        })
        used.add(str(track.get("source_id")))
        if len(selected) >= target_size:
            break
    return selected


def pick_episode_tracks(resolved_tracks: list[dict[str, Any]], local_tracks: list[dict[str, Any]], target_size: int = 7) -> list[dict[str, Any]]:
    selected = resolved_tracks[:target_size]
    if len(selected) >= 6:
        return selected[:target_size]
    used = {str(track.get("source_id")) for track in selected}
    pool = [track for track in local_tracks if str(track.get("source_id")) not in used]
    random.shuffle(pool)
    for track in pool:
        selected.append({
            **track,
            "role": "fallback_familiar",
            "reason": "可播放的新歌不足，用本地曲库中熟悉但贴近主题的歌曲补齐节目长度。",
        })
        used.add(str(track.get("source_id")))
        if len(selected) >= target_size:
            break
    return selected[:target_size]


# ── Cleanup ────────────────────────────────────────────────────────────


def cleanup_episode_assets(episode_id: int) -> int:
    settings = get_settings()
    deleted_count = 0
    episode_dir = (settings.tts_dir / str(episode_id)).resolve()
    tts_root = settings.tts_dir.resolve()
    if episode_dir.exists() and episode_dir.is_dir() and episode_dir.is_relative_to(tts_root):
        deleted_count = sum(1 for item in episode_dir.rglob("*") if item.is_file())
        shutil.rmtree(episode_dir)
    connection = get_connection()
    try:
        rows = connection.execute(
            "SELECT audio_url FROM episode_segments WHERE episode_id = ? AND audio_url IS NOT NULL",
            (episode_id,),
        ).fetchall()
        for row in rows:
            audio_url = str(row["audio_url"] or "")
            if not audio_url.startswith(settings.tts_public_mount.rstrip("/") + "/"):
                continue
            parts = Path(audio_url.lstrip("/")).parts
            target = (settings.tts_dir / Path(*parts[1:])).resolve() if len(parts) > 2 else (settings.tts_dir / Path(audio_url).name).resolve()
            if not target.is_relative_to(tts_root):
                continue
            if target.exists() and target.is_file():
                target.unlink()
                deleted_count += 1
        connection.execute("UPDATE episode_segments SET audio_url = NULL WHERE episode_id = ?", (episode_id,))
        connection.commit()
    finally:
        connection.close()
    return deleted_count


def cleanup_old_tts_files(max_age_hours: int = 24) -> int:
    settings = get_settings()
    root = settings.tts_dir.resolve()
    cutoff = time.time() - max_age_hours * 3600
    deleted = 0
    for item in root.iterdir():
        target = item.resolve()
        if not target.is_relative_to(root):
            continue
        if item.is_dir() and item.name.isdigit() and item.stat().st_mtime < cutoff:
            deleted += sum(1 for child in item.rglob("*") if child.is_file())
            shutil.rmtree(item)
        elif item.is_file() and item.stat().st_mtime < cutoff and item.name.startswith("episode-"):
            item.unlink()
            deleted += 1
    return deleted
