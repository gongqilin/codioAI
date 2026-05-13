from __future__ import annotations

import math
import random
import re
from typing import Any

from intent import STOP_INTENT_WORDS, clean_search_phrase, is_bad_exact_title
from netease import NeteaseServiceError, search_tracks


REQUEST_TOKEN_PATTERN = re.compile(r"[一-鿿]{2,}|[a-zA-Z0-9&.+-]{2,}")
GENERIC_STOPWORDS = {
    "今天", "今晚", "现在", "希望", "需要", "适合", "感觉", "风格", "情绪",
    "比较", "然后", "可以", "一个", "这个", "那个", "不是", "codio",
    "来一期", "专属电台", "私人", "生成", *STOP_INTENT_WORDS,
}
SCENE_WORDS = {
    "夜晚": ("夜晚", "深夜", "低饱和"),
    "工作": ("工作", "专注", "不吵"),
    "通勤": ("通勤", "城市", "轻快"),
    "睡前": ("睡前", "安静", "温柔"),
    "雨天": ("雨天", "湿润", "松弛"),
    "散步": ("散步", "城市", "松弛"),
}
STYLE_EXPANSIONS = {
    "说唱": ["中文说唱", "hiphop", "rap flow"],
    "rap": ["中文说唱", "hiphop"],
    "r&b": ["rnb", "neo soul", "节奏布鲁斯"],
    "rnb": ["r&b", "neo soul"],
    "blue": ["blues", "蓝调", "soul"],
    "blues": ["blue", "蓝调"],
    "电子": ["synth pop", "电子流行", "indietronica"],
    "indie": ["独立", "indie pop", "indie rock"],
    "独立": ["indie", "独立流行"],
    "city pop": ["citypop", "城市感", "日系流行"],
    "jpop": ["日系", "j-pop", "日语流行"],
    "伤感": ["悲伤", "慢歌", "低饱和 抒情", "夜晚 伤感"],
    "悲伤": ["伤感", "慢歌", "sad indie", "melancholy pop"],
    "安静": ["留白", "温柔 慢歌", "quiet pop", "chill"],
}
MOOD_KEYWORDS = {
    "more_sad": {"伤感", "悲伤", "伤心", "sad", "melancholy", "慢歌", "孤独", "安静", "夜晚", "低饱和", "抒情"},
    "quieter": {"安静", "留白", "温柔", "低饱和", "chill", "quiet", "睡前", "慢歌"},
    "more_energetic": {"节奏", "动感", "说唱", "电子", "groove", "rap", "dance", "轻快"},
    "similar": set(),
}
GENERIC_QUERY_ONLY = {"同风格", "相近质感", "相似歌手", "同类听感", "相近", "质感", "歌手"}


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in REQUEST_TOKEN_PATTERN.findall((text or "").lower()):
        token = raw.strip()
        if token and token not in GENERIC_STOPWORDS and token not in tokens:
            tokens.append(token)
    return tokens


def _safe_terms(values: list[Any]) -> list[str]:
    terms: list[str] = []
    for value in values:
        text = clean_search_phrase(str(value or ""))
        if not text or text.lower() in GENERIC_STOPWORDS or text.startswith(("playlist:", "source:")):
            continue
        if text not in terms:
            terms.append(text)
    return terms


def _scene_terms(intent: dict | None, profile: dict) -> list[str]:
    scene = (intent or {}).get("scene")
    if scene and scene != "未指定":
        return list(SCENE_WORDS.get(scene, (scene,)))
    profile_moods = _safe_terms(profile.get("top_moods", [])[:3])
    return profile_moods or ["夜晚", "城市"]


def _style_terms(intent: dict | None, profile: dict) -> list[str]:
    base = [
        *((intent or {}).get("search_concepts") or []),
        *profile.get("top_tags", [])[:5],
        *profile.get("top_moods", [])[:5],
        *profile.get("style_keywords", [])[:6],
    ]
    expanded: list[str] = []
    for term in _safe_terms(base):
        expanded.append(term)
        expanded.extend(STYLE_EXPANSIONS.get(term.lower(), []))
    return _safe_terms(expanded)


def _current_track_terms(current_track: dict | None) -> list[str]:
    if not current_track:
        return []
    terms = [
        current_track.get("artist"),
        current_track.get("tags"),
        current_track.get("mood"),
        current_track.get("language"),
    ]
    return _safe_terms([item for item in terms if item])


def _valid_query(query: str) -> bool:
    text = clean_search_phrase(query)
    if not text:
        return False
    parts = text.split()
    if len(parts) == 1 and parts[0] in GENERIC_STOPWORDS:
        return False
    if is_bad_exact_title(text):
        return False
    if text in GENERIC_QUERY_ONLY:
        return False
    return True


def generate_discovery_queries(
    user_request: str,
    profile: dict,
    intent: dict | None = None,
    current_track: dict | None = None,
) -> list[str]:
    """
    Generate Netease search queries from parsed intent, profile and current track.
    Never pass the raw user sentence as a query.
    """
    artists = _safe_terms(profile.get("favorite_artists", [])[:6])
    styles = _style_terms(intent, profile)
    scenes = _scene_terms(intent, profile)
    languages = _safe_terms(profile.get("languages", [])[:3]) or ["华语"]
    current_terms = _current_track_terms(current_track)

    queries: list[str] = []
    mood_delta = (intent or {}).get("mood_delta")
    if mood_delta == "similar" and current_track:
        artist = str(current_track.get("artist") or "").split(",")[0].strip()
        if artist:
            queries.extend([f"{artist} 相似“, f”同风格 {artist}"])
        for term in current_terms[:4]:
            queries.append(f"{term} {styles[0] if styles else '同风格'}")

    for style in styles[:8]:
        if scenes:
            queries.append(f"{style} {random.choice(scenes)}")
        queries.append(style)
    for language in languages:
        for style in styles[:3] or ["温柔", "独立"]:
            queries.append(f"{language} {style}")
    for artist in artists[:4]:
        if mood_delta != "more_sad":
            queries.append(f"{artist} {random.choice(scenes)}")
        if mood_delta == "similar":
            queries.append(f"{artist} 相似")

    if len(queries) < 10:
        queries.extend([
            "伤感 慢歌",
            "低饱和 抒情",
            "夜晚 伤感",
            "sad indie",
            "melancholy pop",
            "安静 华语 慢歌",
            "chill pop",
            "indie pop 夜晚",
        ])

    cleaned = [clean_search_phrase(query) for query in queries if _valid_query(query)]
    deduped = [query for query in dict.fromkeys(cleaned) if query]
    random.shuffle(deduped)
    return deduped[:12]


async def discover_candidate_tracks(queries: list[str], limit_per_query: int = 10) -> list[dict]:
    seen: set[str] = set()
    candidates: list[dict] = []
    for query in queries:
        if not _valid_query(query):
            continue
        try:
            results = await search_tracks(query, probe_limit=limit_per_query)
            results = results[:limit_per_query]
        except NeteaseServiceError:
            continue
        for item in results:
            source_id = str(item.get("source_id") or "")
            if not source_id or source_id in seen or is_bad_exact_title(item.get("title")):
                continue
            seen.add(source_id)
            candidates.append({
                "source": "netease",
                "source_id": source_id,
                "title": item.get("title") or "Unknown Title",
                "artist": item.get("artist") or "Unknown Artist",
                "album": item.get("album"),
                "cover_url": item.get("cover_url"),
                "duration_ms": item.get("duration_ms"),
                "discovery_query": query,
                "id": item.get("id"),
            })
    return candidates


def _text_blob(candidate: dict) -> str:
    return " ".join(str(candidate.get(key) or "").lower() for key in ("title", "artist", "album", "discovery_query", "tags", "mood"))


def _duration_penalty(duration_ms: Any, intent: dict | None) -> float:
    try:
        minutes = int(duration_ms or 0) / 60000
    except (TypeError, ValueError):
        return 0.0
    if minutes <= 0:
        return 0.0
    if minutes < 1.0:
        return -4.0
    if minutes > 8.5:
        return -2.0
    delta = (intent or {}).get("mood_delta")
    if delta in {"more_sad", "quieter"} and 2.4 <= minutes <= 5.8:
        return 1.0
    if delta == "more_energetic" and 2.0 <= minutes <= 4.8:
        return 1.0
    return 0.4 if 2.2 <= minutes <= 5.5 else 0.0


def score_candidate_track(candidate: dict, profile: dict, user_request: str, intent: dict | None = None) -> float:
    blob = _text_blob(candidate)
    score = 8.0
    familiar_ids = {str(item) for item in profile.get("familiar_source_ids", [])}
    recent_ids = {str(item) for item in profile.get("recent_source_ids", [])}
    source_id = str(candidate.get("source_id") or "")

    artist = str(candidate.get("artist") or "").lower()
    favorite_artists = [str(item).lower() for item in profile.get("favorite_artists", [])]
    if any(name and name in artist for name in favorite_artists):
        score += 1.4

    keywords = [
        *((intent or {}).get("search_concepts") or []),
        *((intent or {}).get("mood_targets") or []),
        *profile.get("top_tags", [])[:8],
        *profile.get("top_moods", [])[:8],
        *profile.get("style_keywords", [])[:8],
    ]
    for keyword in {clean_search_phrase(str(item)).lower() for item in keywords if str(item).strip()}:
        if keyword and keyword in blob:
            score += 1.4 + min(len(keyword), 8) * 0.08

    mood_delta = (intent or {}).get("mood_delta")
    for keyword in MOOD_KEYWORDS.get(mood_delta, set()):
        if keyword.lower() in blob:
            score += 1.8
    if mood_delta in {"more_sad", "quieter"} and any(word in blob for word in ("dj", "remix", "club", "hardstyle")):
        score -= 2.5

    if source_id in familiar_ids:
        score -= 4.0
    if source_id in recent_ids:
        score -= 3.0
    score += _duration_penalty(candidate.get("duration_ms"), intent)
    score += random.uniform(-1.0, 1.8)
    return score


def _weighted_sample(pool: list[dict], count: int) -> list[dict]:
    selected: list[dict] = []
    remaining = pool[:]
    while remaining and len(selected) < count:
        max_score = max(float(item.get("_score", 0.0)) for item in remaining)
        weights = [math.exp((float(item.get("_score", 0.0)) - max_score) / 3.5) for item in remaining]
        choice = random.choices(remaining, weights=weights, k=1)[0]
        selected.append(choice)
        remaining.remove(choice)
    return selected


def _artist_key(track: dict) -> str:
    return str(track.get("artist") or "").split(",")[0].split("、")[0].strip().lower()


def _avoid_consecutive_same_artist(tracks: list[dict]) -> list[dict]:
    arranged: list[dict] = []
    remaining = tracks[:]
    while remaining:
        previous_artist = _artist_key(arranged[-1]) if arranged else ""
        index = next((i for i, item in enumerate(remaining) if _artist_key(item) != previous_artist), 0)
        arranged.append(remaining.pop(index))
    return arranged


def _role_for_index(index: int, total: int, familiar: bool) -> str:
    if index == 0:
        return "opening_anchor" if familiar else "opening"
    if index == total - 1:
        return "closing"
    if index < max(4, total // 3):
        return "theme_match"
    if index < max(7, (total * 2) // 3):
        return "discovery"
    return "mood_shift"


def _reason_for_role(track: dict, role: str, intent: dict | None) -> str:
    delta = (intent or {}).get("mood_delta")
    query = track.get("discovery_query") or ""
    if delta == "more_sad":
        return "它来自伤感、低饱和的搜索方向，适合把情绪放慢、放低。"
    if delta == "quieter":
        return "这首歌更克制，节奏和音量感都适合往安静处收。"
    if delta == "more_energetic":
        return "它能把节奏稍微推起来，让节目获得一点新的动能。"
    if role == "opening_anchor":
        return "作为开场锚点，它让入口更熟悉，也让后面的探索不突兀。"
    if role == "theme_match":
        return f"它和“{query}”这个方向贴合，适合承接本期主要氛围。"
    if role == "discovery":
        return "中段放在这里，是为了带来新鲜感，但不偏离整体气质。"
    if role == "closing":
        return "它更适合放在最后，让情绪自然落下去。"
    return "它和当前的听感路线相近，可以让队列保持连贯。"


def select_episode_tracks(
    candidates: list[dict],
    profile: dict,
    episode_size: int = 12,
    familiar_ratio: float = 0.2,
    intent: dict | None = None,
) -> list[dict]:
    familiar_ids = {str(item) for item in profile.get("familiar_source_ids", [])}
    unique: dict[str, dict] = {}
    seen_title_artist: set[tuple[str, str]] = set()
    for candidate in candidates:
        source_id = str(candidate.get("source_id") or "")
        title_artist = (
            str(candidate.get("title") or "").strip().lower(),
            str(candidate.get("artist") or "").strip().lower(),
        )
        if not source_id or source_id in unique or title_artist in seen_title_artist or is_bad_exact_title(candidate.get("title")):
            continue
        seen_title_artist.add(title_artist)
        scored = {**candidate}
        scored["_score"] = score_candidate_track(scored, profile, str(profile.get("active_request") or ""), intent)
        scored["_familiar"] = source_id in familiar_ids or bool(candidate.get("_familiar"))
        unique[source_id] = scored

    pool = sorted(unique.values(), key=lambda item: float(item.get("_score", 0.0)), reverse=True)
    new_pool = [item for item in pool if not item.get("_familiar")]
    familiar_pool = [item for item in pool if item.get("_familiar")]
    familiar_count = min(len(familiar_pool), max(1, round(episode_size * familiar_ratio))) if familiar_pool else 0
    selected = _weighted_sample(new_pool[:40], max(0, episode_size - familiar_count))
    if familiar_count:
        selected.extend(_weighted_sample(familiar_pool[:20], familiar_count))
    if len(selected) < episode_size:
        selected.extend(_weighted_sample([item for item in pool if item not in selected], episode_size - len(selected)))

    random.shuffle(selected)
    selected = _avoid_consecutive_same_artist(selected[:episode_size])
    for index, track in enumerate(selected):
        role = _role_for_index(index, len(selected), bool(track.get("_familiar")))
        track["role"] = role
        track["reason"] = track.get("reason") or _reason_for_role(track, role, intent)
    return selected
