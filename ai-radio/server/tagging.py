from __future__ import annotations

import re
from typing import Any


TAG_SPLIT_PATTERN = re.compile(r"[,，;；、\s]+")

TAG_ALIASES = {
    "伤心": "悲伤",
    "难过": "悲伤",
    "低落": "悲伤",
    "sad": "悲伤",
    "melancholy": "伤感",
    "quiet": "安静",
    "calm": "安静",
    "chill": "安静",
    "night": "夜晚",
    "moon": "夜晚",
    "ballad": "抒情",
    "slow": "慢歌",
}

REQUEST_TAG_GROUPS = {
    "悲伤": ["悲伤", "伤感", "低落", "安静", "夜晚", "慢歌", "抒情"],
    "伤感": ["悲伤", "伤感", "低落", "安静", "夜晚", "慢歌", "抒情"],
    "难过": ["悲伤", "伤感", "低落", "安静", "夜晚", "慢歌", "抒情"],
    "安静": ["安静", "低饱和", "慢歌", "抒情", "温柔"],
    "睡前": ["安静", "夜晚", "温柔", "低饱和", "慢歌"],
    "夜": ["夜晚", "安静", "城市", "低饱和"],
    "说唱": ["说唱", "rap", "hiphop"],
    "r&b": ["r&b", "rnb", "律动", "松弛"],
    "蓝调": ["blues", "蓝调", "低饱和"],
    "工作": ["工作", "专注", "不吵", "中低能量"],
}


def normalize_tag(tag: str) -> str:
    value = str(tag or "").strip().lower()
    return TAG_ALIASES.get(value, tag.strip())


def split_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = TAG_SPLIT_PATTERN.split(str(value))
    normalized: list[str] = []
    for item in raw_items:
        tag = normalize_tag(item)
        if tag and tag not in normalized:
            normalized.append(tag)
    return normalized


def infer_basic_tags_for_track(track: dict) -> dict:
    blob = " ".join(str(track.get(key) or "") for key in ("title", "album", "artist", "reason")).lower()
    mood = split_tags(track.get("mood"))
    tags = split_tags(track.get("tags"))
    if any(word in blob for word in ("悲", "伤", "sad", "lonely")) and "悲伤" not in mood:
        mood.append("悲伤")
    if any(word in blob for word in ("夜", "晚", "moon", "night")) and "夜晚" not in mood:
        mood.append("夜晚")
    title_artist = f"{track.get('title') or ''}{track.get('artist') or ''}"
    if track.get("language"):
        language = str(track.get("language"))
    elif re.search(r"[\u4e00-\u9fff]", title_artist):
        language = "中文"
    elif re.search(r"[\u3040-\u30ff]", title_artist):
        language = "日文"
    else:
        language = "英文"
    try:
        energy = float(track.get("energy"))
    except (TypeError, ValueError):
        energy = 0.5
    return {"tags": tags, "mood": mood, "language": language, "energy": max(0.0, min(1.0, energy))}


def infer_target_tags(user_request: str, profile: dict | None = None) -> list[str]:
    text = str(user_request or "").lower()
    tags: list[str] = []
    for key, group in REQUEST_TAG_GROUPS.items():
        if key.lower() in text:
            for tag in group:
                normalized = normalize_tag(tag)
                if normalized not in tags:
                    tags.append(normalized)
    if not tags and profile:
        for tag in (profile.get("top_moods") or [])[:4] + (profile.get("top_tags") or [])[:4]:
            normalized = normalize_tag(str(tag))
            if normalized not in tags:
                tags.append(normalized)
    return tags or ["安静", "中低能量", "流行"]


def _reference_payload(track: dict) -> dict:
    inferred = infer_basic_tags_for_track(track)
    return {
        "title": track.get("title"),
        "artist": track.get("artist"),
        "tags": inferred["tags"],
        "mood": inferred["mood"],
        "language": inferred["language"],
        "energy": inferred["energy"],
    }


def select_reference_tracks_for_request(
    user_request: str,
    library_tracks: list[dict],
    limit: int = 8,
) -> list[dict]:
    target_tags = set(infer_target_tags(user_request))
    scored: list[tuple[float, dict]] = []
    for track in library_tracks:
        payload = _reference_payload(track)
        track_tags = set(payload["tags"] + payload["mood"] + [payload["language"]])
        score = 0.0
        score += 2.0 * len(target_tags & track_tags)
        if {"悲伤", "伤感", "低落", "安静"} & target_tags and payload["energy"] <= 0.45:
            score += 1.0
        if {"工作", "专注", "不吵"} & target_tags and payload["energy"] <= 0.6:
            score += 0.5
        if score <= 0:
            score = 0.1 if payload["tags"] or payload["mood"] else 0.0
        if score > 0:
            scored.append((score, payload))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [payload for _, payload in scored[:limit]]
