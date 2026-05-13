from __future__ import annotations

import logging
import random
import re
import sqlite3
from pathlib import Path
from typing import Any

from settings import get_settings


logger = logging.getLogger(__name__)
DEFAULT_DATASET_DB = Path("E:/ai-radio-datasets/output/music_dataset.sqlite")
MAX_REFERENCE_TRACKS = 8
MAX_PROMPT_CANDIDATES = 28
ENGLISH_REQUEST_PATTERN = re.compile(r"(英文|英语|欧美|英美|外文|english|western)", re.IGNORECASE)
CATALOG_VARIANT_WORDS = (
    "cover",
    "karaoke",
    "remix",
    "demo",
    "edit",
    "version",
    "live",
    "acoustic",
    "tribute",
    "commentary",
    "interview",
    "type beat",
    "免费可商用",
    "女声版",
    "男声版",
    "新编版",
    "重唱版",
    "重制版",
    "新版",
    "民国版",
    "伴奏",
    "翻唱",
    "铃声",
    "片段",
    "剪辑",
)


MOOD_TERM_MAP = {
    "more_sad": {
        "genres": ["pop", "folk", "rock", "r&b"],
        "subgenres": ["indie pop", "dream pop", "singer-songwriter", "indie folk", "soul"],
        "facets": ["sad", "calm", "dreamy", "acoustic", "male vocal", "female vocal"],
    },
    "quieter": {
        "genres": ["folk", "jazz", "classical", "electronic", "pop"],
        "subgenres": ["singer-songwriter", "indie folk", "acoustic folk", "ambient", "chillout", "piano"],
        "facets": ["calm", "dreamy", "acoustic", "instrumental", "female vocal", "male vocal"],
    },
    "more_energetic": {
        "genres": ["pop", "rock", "electronic", "hip hop", "r&b"],
        "subgenres": ["indie rock", "synthpop", "house", "funk", "punk rock"],
        "facets": ["energetic", "2000s", "2010s"],
    },
    "similar": {
        "genres": [],
        "subgenres": [],
        "facets": [],
    },
}

# 数据库存的是中文标签，需要把英文 mood/style 术语翻译成中文
ENGLISH_TO_CHINESE = {
    "sad": "悲伤", "calm": "安静", "dreamy": "浪漫", "acoustic": "安静",
    "energetic": "燃", "instrumental": "轻音乐", "female vocal": "华语",
    "male vocal": "华语", "pop": "流行", "folk": "民谣", "rock": "摇滚",
    "electronic": "电子", "jazz": "爵士", "soul": "蓝调", "blues": "蓝调",
    "hip hop": "嘻哈", "r&b": "R&B", "indie": "独立", "punk": "摇滚",
    "funk": "电子", "house": "电子", "synthpop": "电子", "indie pop": "独立",
    "indie rock": "摇滚", "indie folk": "民谣", "singer-songwriter": "民谣",
    "dream pop": "浪漫", "chillout": "放松", "ambient": "安静",
    "piano": "轻音乐", "acoustic folk": "民谣",
    "chinese": "华语", "mandarin": "华语", "cantonese": "华语",
    "english": "欧美", "western": "欧美", "japanese": "日语", "korean": "韩语",
    "2000s": "经典", "2010s": "流行",
}

REQUEST_TERM_ALIASES = {
    "sad": ["sad", "calm", "dreamy"],
    "melancholy": ["sad", "calm"],
    "quiet": ["calm", "acoustic", "instrumental"],
    "calm": ["calm", "acoustic"],
    "chill": ["calm", "chillout"],
    "night": ["calm", "dreamy"],
    "rap": ["hip hop"],
    "hiphop": ["hip hop"],
    "hip-hop": ["hip hop"],
    "r&b": ["r&b", "soul", "neo soul"],
    "rnb": ["r&b", "soul", "neo soul"],
    "blue": ["jazz", "blues", "soul"],
    "blues": ["jazz", "soul"],
    "indie": ["indie pop", "indie rock", "indie folk"],
    "electronic": ["electronic", "ambient", "chillout", "house"],
    "jpop": ["j-pop", "japanese"],
    "kpop": ["k-pop", "korean"],
    "english": ["english", "pop"],
}


def normalize_music_text(text: Any) -> str:
    value = str(text or "").lower()
    value = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", value)
    value = re.sub(r"\uff08[^\uff09]*\uff09|\u3010[^\u3011]*\u3011", "", value)
    return "".join(char for char in value if char.isalnum() or "\u4e00" <= char <= "\u9fff")


def _dataset_path() -> Path:
    settings = get_settings()
    return settings.music_dataset_db_path or DEFAULT_DATASET_DB


def _enabled_dataset_path() -> Path | None:
    settings = get_settings()
    path = _dataset_path()
    if not settings.music_dataset_enabled or not path.exists():
        return None
    return path


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _unique_terms(values: list[Any]) -> list[str]:
    terms: list[str] = []
    for value in values:
        text = str(value or "").strip().lower()
        if text and text not in terms:
            terms.append(text)
    return terms


def _is_english_request(intent: dict | None, profile: dict) -> bool:
    raw_text = str((intent or {}).get("raw_text") or profile.get("active_request") or "")
    if ENGLISH_REQUEST_PATTERN.search(raw_text):
        return True
    return any(str(term).lower() in {"english", "western"} for term in profile.get("target_tags") or [])


def _is_chinese_request(intent: dict | None, profile: dict) -> bool:
    if _is_english_request(intent, profile):
        return False
    raw_text = str((intent or {}).get("raw_text") or profile.get("active_request") or "")
    if re.search(r"[\u4e00-\u9fff]", raw_text):
        return True
    return any(str(term).lower() in {"chinese", "mandopop", "cantonese"} for term in profile.get("target_tags") or [])


def _identity(track: dict[str, Any]) -> str:
    return f"{normalize_music_text(track.get('title'))}::{normalize_music_text(track.get('artist') or track.get('artist_name'))}"


def _is_catalog_variant(row: sqlite3.Row) -> bool:
    text = f"{row['title']} {row['artist_name']}".lower()
    return any(word in text for word in CATALOG_VARIANT_WORDS)


def _excluded_identities(profile: dict) -> set[str]:
    tracks = [
        *(profile.get("library_tracks_sample") or []),
        *(profile.get("blacklist_tracks") or []),
        *(profile.get("reference_tracks") or []),
    ]
    return {identity for identity in (_identity(track) for track in tracks) if identity != "::"}


def _rows_to_payload(rows: list[sqlite3.Row], connection: sqlite3.Connection, exclude: set[str]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    seen: set[str] = set()
    artist_counts: dict[str, int] = {}
    for row in rows:
        if _is_catalog_variant(row):
            continue
        artist_key = normalize_music_text(row["artist_name"])
        if artist_key and artist_counts.get(artist_key, 0) >= 2:
            continue
        item = {
            "catalog_id": row["id"],
            "title": row["title"],
            "artist": row["artist_name"],
            "duration_ms": row["duration_ms"],
            "source_quality": row["source_quality"],
            "source_id": row["source_id"],
        }
        identity = _identity(item)
        if identity in seen or identity in exclude:
            continue
        genres = connection.execute(
            """
            SELECT genre, subgenre, score
            FROM track_genres
            WHERE track_id = ?
            ORDER BY score DESC
            LIMIT 4
            """,
            (row["id"],),
        ).fetchall()
        facets = connection.execute(
            """
            SELECT facet_type, value, score
            FROM track_facets
            WHERE track_id = ?
            ORDER BY score DESC
            LIMIT 4
            """,
            (row["id"],),
        ).fetchall()
        item["genres"] = [
            value
            for value in (
                f"{genre['genre']}:{genre['subgenre']}" if genre["subgenre"] else genre["genre"]
                for genre in genres
            )
            if value
        ]
        item["facets"] = [f"{facet['facet_type']}:{facet['value']}" for facet in facets]
        item["catalog_reason"] = "matched by reference genres/facets"
        # 提取情绪/标签/能量用于后续情绪过滤
        item_moods = [f["value"] for f in facets if f["facet_type"] == "mood"]
        item_tags = [f["value"] for f in facets if f["facet_type"] == "style"]
        if item_moods:
            item["mood"] = item_moods
        if item_tags:
            item["tags"] = item_tags
        payload.append(item)
        seen.add(identity)
        if artist_key:
            artist_counts[artist_key] = artist_counts.get(artist_key, 0) + 1
    return payload


def _find_reference_matches(connection: sqlite3.Connection, reference_tracks: list[dict[str, Any]]) -> list[sqlite3.Row]:
    matches: list[sqlite3.Row] = []
    seen_ids: set[int] = set()
    for track in reference_tracks[:MAX_REFERENCE_TRACKS]:
        title_norm = normalize_music_text(track.get("title"))
        artist_norm = normalize_music_text(track.get("artist") or track.get("artist_name"))
        if not title_norm or not artist_norm:
            continue
        row = connection.execute(
            """
            SELECT id, title, artist_name, duration_ms, source_quality
            FROM tracks
            WHERE title_norm = ? AND artist_norm = ?
            LIMIT 1
            """,
            (title_norm, artist_norm),
        ).fetchone()
        if row and int(row["id"]) not in seen_ids:
            matches.append(row)
            seen_ids.add(int(row["id"]))
    return matches


def _terms_from_reference_matches(connection: sqlite3.Connection, matches: list[sqlite3.Row]) -> list[str]:
    if not matches:
        return []
    ids = [int(row["id"]) for row in matches]
    placeholders = ",".join("?" for _ in ids)
    terms: list[str] = []
    for row in connection.execute(
        f"""
        SELECT genre AS term, SUM(score) AS total
        FROM track_genres
        WHERE track_id IN ({placeholders})
        GROUP BY genre
        UNION ALL
        SELECT subgenre AS term, SUM(score) AS total
        FROM track_genres
        WHERE track_id IN ({placeholders}) AND subgenre <> ''
        GROUP BY subgenre
        UNION ALL
        SELECT value AS term, SUM(score) AS total
        FROM track_facets
        WHERE track_id IN ({placeholders})
        GROUP BY value
        ORDER BY total DESC
        LIMIT 12
        """,
        (*ids, *ids, *ids),
    ):
        if row["term"]:
            terms.append(str(row["term"]).lower())
    return _unique_terms(terms)


def _terms_from_intent_and_profile(intent: dict | None, profile: dict) -> list[str]:
    mood_delta = (intent or {}).get("mood_delta")
    mapped = MOOD_TERM_MAP.get(str(mood_delta or ""), {})
    terms: list[str] = [
        *(mapped.get("genres") or []),
        *(mapped.get("subgenres") or []),
        *(mapped.get("facets") or []),
    ]
    for raw in [
        *((intent or {}).get("search_concepts") or []),
        *((intent or {}).get("mood_targets") or []),
        *(profile.get("target_tags") or []),
        *(profile.get("top_tags") or [])[:8],
        *(profile.get("top_moods") or [])[:8],
        *(profile.get("style_keywords") or [])[:8],
    ]:
        lowered = str(raw or "").strip().lower()
        if lowered:
            terms.append(lowered)
            terms.extend(REQUEST_TERM_ALIASES.get(lowered, []))
    raw_text = str((intent or {}).get("raw_text") or profile.get("active_request") or "")
    if _is_english_request(intent, profile):
        terms.extend(["\u6b27\u7f8e", "\u6d41\u884c"])
    elif re.search(r"[\u4e00-\u9fff]", raw_text):
        terms.extend(["\u534e\u8bed", "\u6d41\u884c"])
    # \u628a\u82f1\u6587\u672f\u8bed\u7ffb\u8bd1\u6210\u6570\u636e\u5e93\u91cc\u7684\u4e2d\u6587\u6807\u7b7e
    translated = [ENGLISH_TO_CHINESE.get(t.lower(), t) for t in terms]
    return _unique_terms(translated + terms)


def _query_by_terms(
    connection: sqlite3.Connection,
    terms: list[str],
    limit: int,
    prefer_netease_seed: bool = False,
) -> list[sqlite3.Row]:
    terms = _unique_terms(terms)
    if not terms:
        return []
    placeholders = ",".join("?" for _ in terms)
    # locale 过滤暂不启用（数据库只有 7% 的歌有 locale 标签）
    locale_filter = ""
    locale_values = []
    _ = _locale_values_from_terms(terms)  # not used yet
    mood_order = ""
    if prefer_netease_seed and ({"sad", "romantic", "calm"} & set(terms)):
        mood_order = """
            CASE
              WHEN EXISTS (SELECT 1 FROM track_facets sf WHERE sf.track_id = t.id AND sf.facet_type = 'mood' AND sf.value = 'sad') THEN 0
              WHEN EXISTS (SELECT 1 FROM track_facets sf WHERE sf.track_id = t.id AND sf.facet_type = 'mood' AND sf.value = 'romantic') THEN 1
              WHEN EXISTS (SELECT 1 FROM track_facets sf WHERE sf.track_id = t.id AND sf.facet_type = 'mood' AND sf.value = 'calm') THEN 2
              WHEN EXISTS (SELECT 1 FROM track_facets sf WHERE sf.track_id = t.id AND sf.facet_type = 'mood' AND sf.value = 'dreamy') THEN 3
              WHEN EXISTS (SELECT 1 FROM track_facets sf WHERE sf.track_id = t.id AND sf.facet_type = 'mood' AND sf.value = 'energetic') THEN 9
              ELSE 4
            END,
        """
    order_clause = (
        f"CASE WHEN t.source_quality = 'netease_seed' THEN 0 ELSE 1 END, {mood_order} relevance DESC, RANDOM()"
        if prefer_netease_seed
        else "relevance DESC, CASE WHEN t.source_quality = 'netease_seed' THEN 0 ELSE 1 END, RANDOM()"
    )
    return connection.execute(
        f"""
        SELECT
            t.id,
            t.title,
            t.artist_name,
            t.duration_ms,
            t.source_quality,
            t.source_id,
            SUM(
                CASE WHEN lower(tg.genre) IN ({placeholders}) THEN tg.score * 2.0 ELSE 0 END +
                CASE WHEN lower(tg.subgenre) IN ({placeholders}) THEN tg.score * 2.4 ELSE 0 END +
                CASE WHEN lower(tf.value) IN ({placeholders}) THEN tf.score * 1.8 ELSE 0 END +
                CASE WHEN t.source_quality = 'netease_seed' THEN 1.2 ELSE 0 END
            ) AS relevance
        FROM tracks t
        LEFT JOIN track_genres tg ON tg.track_id = t.id
        LEFT JOIN track_facets tf ON tf.track_id = t.id
        WHERE (t.duration_ms IS NULL OR t.duration_ms BETWEEN 90000 AND 540000)
        {locale_filter}
        GROUP BY t.id
        HAVING relevance > 0
        ORDER BY {order_clause}
        LIMIT ?
        """,
        (*terms, *terms, *terms, *locale_values, limit),
    ).fetchall()


def _locale_values_from_terms(terms: list[str]) -> list[str]:
    if "english" in terms or "欧美" in terms:
        return ["欧美"]
    if "华语" in terms or "chinese" in terms or "mandarin" in terms or "cantonese" in terms:
        return ["华语"]
    return []


def _fallback_catalog_rows(connection: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT t.id, t.title, t.artist_name, t.duration_ms, t.source_quality, t.source_id
        FROM tracks t
        WHERE EXISTS (SELECT 1 FROM track_genres WHERE track_id = t.id)
          AND (t.duration_ms IS NULL OR t.duration_ms BETWEEN 90000 AND 540000)
        ORDER BY RANDOM()
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def build_catalog_reference(
    user_request: str,
    profile: dict,
    intent: dict | None,
    limit: int = MAX_PROMPT_CANDIDATES,
) -> dict[str, Any]:
    path = _enabled_dataset_path()
    if path is None:
        return {"enabled": False, "reason": "music dataset disabled or missing", "tracks": []}

    try:
        with _connect(path) as connection:
            reference_matches = _find_reference_matches(connection, profile.get("reference_tracks") or [])
            reference_terms = _terms_from_reference_matches(connection, reference_matches)
            request_terms = _terms_from_intent_and_profile(intent, profile)
            prefer_netease_seed = _is_chinese_request(intent, profile) or _is_english_request(intent, profile)
            terms = _unique_terms([*reference_terms, *request_terms])
            rows = _query_by_terms(connection, terms, limit * 8, prefer_netease_seed=prefer_netease_seed)
            if len(rows) < max(8, limit // 3):
                fallback_rows = _fallback_catalog_rows(connection, limit)
                existing_ids = {int(row["id"]) for row in rows}
                rows.extend(row for row in fallback_rows if int(row["id"]) not in existing_ids)
            random.shuffle(rows)
            tracks = _rows_to_payload(rows, connection, _excluded_identities(profile))[:limit]
            return {
                "enabled": True,
                "db_path": str(path),
                "request": user_request,
                "matched_reference_count": len(reference_matches),
                "query_terms": terms[:18],
                "tracks": tracks,
                "instructions": [
                    "Prefer these catalog tracks when they fit the user request.",
                    "Every listed track exists in the local recommendation reference database and includes strict genre/facet evidence.",
                    "Do not recommend tracks from blacklist_tracks or do_not_recommend_titles_artists.",
                    "The backend will still verify Netease search result and playable URL before playback.",
                ],
            }
    except Exception as exc:
        logger.warning("Music catalog reference unavailable: %s", exc)
        return {"enabled": False, "reason": str(exc), "tracks": []}
