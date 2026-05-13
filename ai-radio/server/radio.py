from __future__ import annotations

import logging
import random
from typing import Any

from db import get_connection
from helpers import (
    MAX_LIBRARY_TRACKS_PER_EPISODE,
    artist_matches,
    blacklist_prompt_items,
    blacklist_source_ids,
    build_segments,
    discover_artist_tracks_from_netease,
    extract_requested_artist,
    fallback_tracks_from_library,
    fetch_episode_song_identities,
    fetch_recent_episode_source_ids,
    filter_blacklisted_tracks,
    get_tts_provider_safe,
    host_segment,
    is_blacklisted_track,
    list_blacklisted_tracks,
    list_library_tracks,
    mark_library_membership,
    next_order_index,
    persist_episode_segments,
    persist_episode_shell,
    pick_episode_tracks,
    select_final_tracks,
    synthesize_host_audio,
    track_identity,
)
from intent import parse_user_radio_intent
from llm_host import HOST_STYLE, generate_chat_reply, generate_host_script, generate_interaction_reply
from llm_recommender import (
    generate_episode_title_from_tracks,
    resolve_llm_recommendations_to_netease,
)
from music_catalog import build_catalog_reference
from netease import get_login_status as get_netease_login_status
from mood_filter import filter_tracks_by_mood, infer_requested_mood, score_mood_match
from profile import build_user_music_profile
from settings import get_settings
from tagging import infer_target_tags, select_reference_tracks_for_request


logger = logging.getLogger(__name__)

CHAT_ONLY_HINTS = ("你觉得", "怎么样", "聊聊", "评价", "为什么", "介绍一下", "这首歌", "当前这首")
ACTION_HINTS = ("换", "推荐", "类似", "来一首", "多来", "再来", "更动感", "更伤感", "不要")


async def generate_episode(user_request: str, playlist_id: str | None = None) -> dict[str, Any]:
    local_tracks = list_library_tracks(limit=500)
    blacklisted_tracks = list_blacklisted_tracks(limit=500)
    requested_artist = extract_requested_artist(user_request)
    profile = build_user_music_profile(local_tracks)
    profile["recent_source_ids"] = fetch_recent_episode_source_ids()
    profile["active_request"] = user_request
    profile["library_tracks_sample"] = local_tracks[:24]
    profile["blacklist_tracks"] = blacklist_prompt_items(blacklisted_tracks)
    profile["blacklist_source_ids"] = sorted(blacklist_source_ids(blacklisted_tracks))
    target_tags = infer_target_tags(user_request, profile)
    reference_tracks = select_reference_tracks_for_request(user_request, local_tracks, limit=8)
    profile["target_tags"] = target_tags
    profile["reference_tracks"] = reference_tracks
    intent = parse_user_radio_intent(user_request)
    catalog_reference = build_catalog_reference(user_request, profile, intent)
    profile["catalog_reference"] = catalog_reference

    target_size = 7
    requested_mood = infer_requested_mood(user_request)
    if requested_artist:
        artist_tracks, artist_failures = await discover_artist_tracks_from_netease(requested_artist, limit=target_size)
        recommendations = {
            "recommended_tracks": artist_tracks,
            "source": "artist_search",
            "fallback_reason": None,
            "mood_curve": "围绕指定歌手组织播放顺序，兼顾代表性和听感变化。",
        }
        resolved_round1 = artist_tracks
        failed_round1 = artist_failures
        attempts_round1 = [
            {
                "recommended_title": track.get("title"),
                "recommended_artist": track.get("artist"),
                "query": requested_artist,
                "top_result_id": track.get("source_id"),
                "has_url": True,
                "selected": True,
                "final_action": "selected",
                "searched_only_top_result": False,
            }
            for track in artist_tracks
        ]
    else:
        # 从数据库直接拿候选歌（已有 source_id），不走 LLM 推荐
        catalog_tracks = catalog_reference.get("tracks", [])
        resolved_round1 = []
        failed_round1 = []
        attempts_round1 = []
        for ct in catalog_tracks:
            sid = str(ct.get("source_id") or "")
            if not sid:
                continue
            try:
                url_info = await get_song_url(sid)
            except Exception:
                continue
            if url_info.get("playable"):
                resolved_round1.append({
                    "source": "netease",
                    "source_id": sid,
                    "title": ct.get("title", ""),
                    "artist": ct.get("artist", ""),
                    "album": ct.get("album"),
                    "cover_url": ct.get("cover_url"),
                    "duration_ms": ct.get("duration_ms"),
                    "mood": ct.get("mood"),
                    "tags": ct.get("tags"),
                    "energy": 0.5,
                    "playable": True,
                    "reason": ct.get("catalog_reason", "来自数据库推荐"),
                })
            else:
                failed_round1.append({**ct, "failure_reason": "not_playable"})
            attempts_round1.append({"source_id": sid, "playable": bool(url_info.get("playable"))})
        # 数据库不够时，用 discovery 搜索补齐
        if len(resolved_round1) < target_size * 2:
            from discovery import discover_candidate_tracks, generate_discovery_queries
            queries = generate_discovery_queries(user_request, profile, intent)
            discovered = await discover_candidate_tracks(queries)
            if discovered:
                extra_resolved, extra_failed, extra_attempts = await resolve_llm_recommendations_to_netease(
                    discovered
                )
                existing_ids = {t.get("source_id") for t in resolved_round1}
                resolved_round1.extend(
                    t for t in extra_resolved if t.get("source_id") not in existing_ids
                )
                failed_round1.extend(extra_failed)
                attempts_round1.extend(extra_attempts)
    resolved_tracks = filter_blacklisted_tracks(filter_tracks_by_mood(resolved_round1, requested_mood), blacklisted_tracks)
    resolved_tracks = mark_library_membership(resolved_tracks, local_tracks)
    # 补充轮：数据库候选不够时用 discovery 搜索补齐
    if len(resolved_tracks) < 6:
        from discovery import discover_candidate_tracks, generate_discovery_queries
        queries = generate_discovery_queries(user_request, profile, intent)
        extra = await discover_candidate_tracks(queries)
        if extra:
            more, more_failed, more_attempts = await resolve_llm_recommendations_to_netease(extra)
            existing_ids = {str(t.get("source_id")) for t in resolved_tracks}
            resolved_tracks.extend(t for t in more if str(t.get("source_id")) not in existing_ids)
            failed_round1.extend(more_failed)
            attempts_round1.extend(more_attempts)

    for track in local_tracks:
        score_mood_match(track, requested_mood)
    local_selection_pool = filter_tracks_by_mood(local_tracks, requested_mood)
    if requested_artist:
        local_selection_pool = [track for track in local_selection_pool if artist_matches(track, requested_artist)]
    local_selection_pool = filter_blacklisted_tracks(local_selection_pool, blacklisted_tracks)
    max_library_tracks = target_size if requested_artist else MAX_LIBRARY_TRACKS_PER_EPISODE
    selected_tracks, final_validation, rejected_tracks, final_tracks_debug = select_final_tracks(
        resolved_tracks,
        local_selection_pool,
        target_size=target_size,
        max_library_tracks=max_library_tracks,
        allow_library_tracks=bool(requested_artist),
        blacklist_tracks=blacklisted_tracks,
    )

    title_plan = await generate_episode_title_from_tracks(user_request, profile, selected_tracks)
    episode_title = title_plan["episode_title"]
    episode_theme = title_plan["theme"]
    mood_curve = title_plan.get("mood_curve")

    host_script = await generate_host_script(
        episode_title=episode_title,
        theme=episode_theme,
        user_request=user_request,
        profile=profile,
        tracks=selected_tracks,
        intent=intent,
    )
    episode_id = persist_episode_shell(episode_title, episode_theme, user_request, HOST_STYLE)
    segments = await build_segments(episode_id, selected_tracks, host_script, synthesize_first_host_only=True)
    persist_episode_segments(episode_id, segments)
    try:
        login_status = await get_netease_login_status()
    except Exception as exc:
        login_status = {
            "has_cookie": bool(get_settings().netease_cookie),
            "logged_in": False,
            "reason": str(exc) or exc.__class__.__name__,
        }
    netease_cookie_debug = {
        "has_cookie": bool(login_status.get("has_cookie")),
        "cookie_length": login_status.get("cookie_length"),
        "login_checked": True,
        "logged_in": bool(login_status.get("logged_in")),
        "vip_type": login_status.get("vip_type"),
    }
    song_url_checks = [
        {
            "title": attempt.get("recommended_title"),
            "artist": attempt.get("recommended_artist"),
            "source_id": attempt.get("top_result_id"),
            "has_url": bool(attempt.get("has_url")),
            "is_trial": bool(attempt.get("is_trial")),
            "possible_trial": bool(attempt.get("possible_trial")),
            "reason": attempt.get("url_reason") or attempt.get("skip_reason"),
            "time": attempt.get("time"),
            "expected_duration_ms": attempt.get("expected_duration_ms"),
            "final_action": attempt.get("final_action"),
        }
        for attempt in attempts_round1
    ]
    return {
        "episode_id": episode_id,
        "title": episode_title,
        "theme": episode_theme,
        "host_style": HOST_STYLE,
        "segments": [segment["response"] for segment in segments],
        "debug": {
            "recommendation_source": "database",
            "fallback_reason": None,
            "llm_model": get_settings().llm_model,
            "episode_title_source": title_plan.get("source"),
            "resolution_attempts": attempts_round1,
            "failed_resolutions": failed_round1,
            "netease_cookie": netease_cookie_debug,
            "song_url_checks": song_url_checks,
            "target_tags": target_tags,
            "requested_artist": requested_artist,
            "reference_tracks": reference_tracks,
            "catalog_reference": catalog_reference,
            "llm_used_reference_tracks": bool(reference_tracks),
            "llm_used_catalog_reference": bool(catalog_reference.get("tracks")),
            "resolved_tracks": resolved_tracks,
            "llm_recommended_library_duplicates": library_duplicates,
            "final_validation": final_validation,
            "final_tracks": final_tracks_debug,
            "rejected_tracks": rejected_tracks,
            "library_track_count_in_episode": sum(1 for track in selected_tracks if track.get("in_user_library")),
            "max_library_tracks": max_library_tracks,
            "new_track_count": sum(1 for track in selected_tracks if not track.get("in_user_library")),
            "intent": intent,
            "selected_count": len(selected_tracks),
            "song_count": sum(1 for segment in segments if segment["type"] == "song"),
            "bridge_count": host_script.get("actual_bridge_count", max(0, len(selected_tracks) - 1)),
            "expected_bridge_count": host_script.get("expected_bridge_count", max(0, len(selected_tracks) - 1)),
            "actual_bridge_count": host_script.get("actual_bridge_count", len(host_script.get("bridges") or [])),
            "fallback_bridge_count": host_script.get("fallback_bridge_count", 0),
            "host_script_source": host_script.get("source"),
            "host_script_fallback_reason": host_script.get("fallback_reason"),
            "llm_host_raw_preview": host_script.get("llm_host_raw_preview"),
            "llm_host_parse_ok": host_script.get("llm_host_parse_ok"),
            "bridge_fill_source": host_script.get("bridge_fill_source"),
            "opening_contains_title": host_script.get("opening_contains_title"),
            "profile": profile,
            "mood_curve": mood_curve,
        },
    }


def _is_chat_only(message: str) -> bool:
    lowered = message.lower()
    return any(hint in lowered for hint in CHAT_ONLY_HINTS) and not any(hint in lowered for hint in ACTION_HINTS)


async def _chat_reply(message: str, current_song: dict[str, Any] | None) -> str:
    profile = build_user_music_profile(list_library_tracks(limit=500))
    compact_profile = {
        "taste_summary": profile.get("taste_summary"),
        "favorite_artists": profile.get("favorite_artists", [])[:5],
        "top_tags": profile.get("top_tags", [])[:5],
        "top_moods": profile.get("top_moods", [])[:5],
        "languages": profile.get("languages", [])[:3],
        "avg_energy": profile.get("avg_energy"),
    }
    return await generate_chat_reply(
        user_text=message,
        profile=compact_profile,
        current_track=current_song,
        next_track=None,
        current_episode=None,
        recent_tracks=[],
    )


async def append_interaction(
    episode_id: int,
    message: str,
    playlist_id: str | None = None,
    exclude_source_ids: list[str] | None = None,
    current_song: dict[str, Any] | None = None,
    next_song: dict[str, Any] | None = None,
) -> dict[str, Any]:
    first_order_index = next_order_index(episode_id)
    intent = parse_user_radio_intent(message, {"episode_id": episode_id})
    if intent["intent_type"] == "casual_chat" or _is_chat_only(message):
        host_text = await _chat_reply(message, current_song)
        segments = [host_segment(first_order_index, host_text, None)]
        persist_episode_segments(episode_id, segments)
        return {"segments": [segments[0]["response"]]}

    local_tracks = list_library_tracks(limit=500)
    blacklisted_tracks = list_blacklisted_tracks(limit=500)
    profile = build_user_music_profile(local_tracks)
    profile["recent_source_ids"] = [*{str(item) for item in (exclude_source_ids or [])}]
    profile["active_request"] = message
    profile["library_tracks_sample"] = local_tracks[:24]
    profile["blacklist_tracks"] = blacklist_prompt_items(blacklisted_tracks)
    profile["blacklist_source_ids"] = sorted(blacklist_source_ids(blacklisted_tracks))
    profile["target_tags"] = infer_target_tags(message, profile)
    profile["reference_tracks"] = select_reference_tracks_for_request(message, local_tracks, limit=8)
    if current_song and current_song.get("title") and current_song.get("artist"):
        profile["reference_tracks"] = [
            {
                "title": current_song.get("title"),
                "artist": current_song.get("artist"),
                "tags": current_song.get("tags"),
                "mood": current_song.get("mood"),
                "language": current_song.get("language"),
                "energy": current_song.get("energy"),
            },
            *profile["reference_tracks"],
        ][:8]
    profile["catalog_reference"] = build_catalog_reference(message, profile, intent, limit=14)

    # 如果用户明确点了歌手，直接搜网易云，不走 LLM 推荐
    requested_artist = extract_requested_artist(message)

    if requested_artist:
        # 搜索该歌手，拿一首可播放的
        artist_tracks, _ = await discover_artist_tracks_from_netease(requested_artist, limit=3)
        candidates = [
            track for track in artist_tracks
            if str(track.get("source_id")) not in {str(item) for item in (exclude_source_ids or [])}
            and not is_blacklisted_track(track, blacklisted_tracks)
        ]
        candidates = candidates[:1]
        # 构造简易 attempts 供调试
        attempts = [
            {
                "recommended_title": t.get("title"),
                "recommended_artist": t.get("artist"),
                "query": requested_artist,
                "top_result_id": t.get("source_id"),
                "has_url": True,
                "selected": True,
                "final_action": "selected",
            }
            for t in candidates
        ]
    else:
        # 从数据库拿候选，不走 LLM
        catalog_tracks = profile.get("catalog_reference", {}).get("tracks", [])
        candidates = []
        attempts = []
        for ct in catalog_tracks:
            sid = str(ct.get("source_id") or "")
            if not sid:
                continue
            try:
                url_info = await get_song_url(sid)
            except Exception:
                continue
            if url_info.get("playable"):
                candidates.append({
                    "source": "netease",
                    "source_id": sid,
                    "title": ct.get("title", ""),
                    "artist": ct.get("artist", ""),
                    "album": ct.get("album"),
                    "cover_url": ct.get("cover_url"),
                    "duration_ms": ct.get("duration_ms"),
                    "mood": ct.get("mood"),
                    "tags": ct.get("tags"),
                    "energy": 0.5,
                    "playable": True,
                })
            attempts.append({"source_id": sid, "playable": bool(url_info.get("playable"))})
    excluded = {str(item) for item in (exclude_source_ids or [])}
    candidates = [item for item in candidates if str(item.get("source_id")) not in excluded]
    candidates = filter_blacklisted_tracks(candidates, blacklisted_tracks)
    existing_identities = fetch_episode_song_identities(episode_id)
    candidates = [
        item for item in candidates
        if track_identity(item) == "::" or track_identity(item) not in existing_identities
    ]
    chosen = candidates[:1]

    if not chosen:
        host_text = await _chat_reply(
            message,
            {
                **(current_song or {}),
                "note": "没有找到明确匹配且可播放的新歌，请给用户解释，并推荐更适合补充到曲库的相近歌手或风格关键词。",
            },
        )
        segments = [host_segment(first_order_index, host_text, None)]
        persist_episode_segments(episode_id, segments)
        return {"segments": [segments[0]["response"]]}

    track = chosen[0]
    reply = await generate_interaction_reply(message, intent, current_song, track, profile)
    segments = await build_segments(
        episode_id,
        [track],
        {"opening": reply, "bridges": [], "ending": ""},
        first_order_index=first_order_index,
        synthesize_first_host_only=False,
    )
    if next_song and next_song.get("source_id"):
        bridge_text = await generate_interaction_reply(
            "承接刚刚插入的歌曲，继续回到原播放队列。",
            {"mood_delta": None, "intent_type": "bridge_after_insert"},
            track,
            next_song,
            profile,
        )
        bridge_order_index = first_order_index + len(segments)
        bridge_audio_url = await synthesize_host_audio(
            get_tts_provider_safe(),
            bridge_text,
            episode_id,
            bridge_order_index,
        )
        segments.append(host_segment(bridge_order_index, bridge_text, bridge_audio_url))
    persist_episode_segments(episode_id, segments)
    return {
        "type": "interaction_update",
        "reply": reply,
        "segments": [segment["response"] for segment in segments],
        "debug": {
            "intent": intent,
            "source": "database",
            "resolution_attempts": attempts,
            "candidate_count": len(candidates),
            "catalog_reference": profile.get("catalog_reference"),
            "blacklist_count": len(blacklisted_tracks),
        },
    }


async def generate_interaction_update(
    user_request: str,
    current_episode_id: int | None = None,
    playlist_id: str | None = None,
    current_track: dict[str, Any] | None = None,
    recent_tracks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    episode_id = current_episode_id or persist_episode_shell("codio 实时互动", user_request, user_request, HOST_STYLE)
    exclude_source_ids = [str(track.get("source_id")) for track in (recent_tracks or []) if track.get("source_id")]
    if current_track and current_track.get("source_id"):
        exclude_source_ids.append(str(current_track["source_id"]))
    return await append_interaction(
        episode_id=episode_id,
        message=user_request,
        playlist_id=playlist_id,
        exclude_source_ids=exclude_source_ids,
        current_song=current_track,
    )


async def synthesize_host_segment_audio(episode_id: int, segment_index: int) -> dict[str, Any]:
    connection = get_connection()
    try:
        row = connection.execute(
            """
            SELECT host_text, audio_url
            FROM episode_segments
            WHERE episode_id = ? AND order_index = ? AND type = 'host'
            """,
            (episode_id, segment_index),
        ).fetchone()
        if row is None:
            return {"audio_url": None}
        if row["audio_url"]:
            return {"audio_url": row["audio_url"]}
        host_text = row["host_text"] or ""
    finally:
        connection.close()

    audio_url = await synthesize_host_audio(get_tts_provider_safe(), host_text, episode_id, segment_index)
    if audio_url:
        connection = get_connection()
        try:
            connection.execute(
                "UPDATE episode_segments SET audio_url = ? WHERE episode_id = ? AND order_index = ? AND type = 'host'",
                (audio_url, episode_id, segment_index),
            )
            connection.commit()
        finally:
            connection.close()
    return {"audio_url": audio_url}
