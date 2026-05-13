from __future__ import annotations

import re
from collections import Counter
from statistics import mean
from typing import Any


TOKEN_SPLIT_PATTERN = re.compile(r"[,，/、|;；\s]+")
ARTIST_SPLIT_PATTERN = re.compile(r"[,，/、&]+")

# 用户画像缓存：库大小变化时自动失效
_profile_cache: dict | None = None
_profile_cache_library_size: int = 0


def invalidate_profile_cache() -> None:
    global _profile_cache
    _profile_cache = None


def _split_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = TOKEN_SPLIT_PATTERN.split(str(value))
    return [item.strip() for item in raw_items if item and item.strip()]


def _split_artists(value: Any) -> list[str]:
    if value is None:
        return []
    return [item.strip() for item in ARTIST_SPLIT_PATTERN.split(str(value)) if item.strip()]


def _top(counter: Counter[str], limit: int) -> list[str]:
    return [item for item, _ in counter.most_common(limit)]


def _safe_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_user_music_profile(tracks: list[dict]) -> dict:
    """
    Build a compact taste profile from local library tracks.
    Results are cached and only rebuilt when library size changes.
    """
    global _profile_cache, _profile_cache_library_size
    current_size = len(tracks)
    if _profile_cache is not None and _profile_cache_library_size == current_size:
        return dict(_profile_cache)  # 返回副本，避免调用方意外修改缓存
    artist_counter: Counter[str] = Counter()
    tag_counter: Counter[str] = Counter()
    mood_counter: Counter[str] = Counter()
    language_counter: Counter[str] = Counter()
    style_counter: Counter[str] = Counter()
    energies: list[float] = []
    familiar_track_ids: list[int] = []
    familiar_source_ids: list[str] = []

    for track in tracks:
        for artist in _split_artists(track.get("artist")):
            artist_counter[artist] += 1
        for tag in _split_values(track.get("tags")):
            if not tag.startswith(("playlist:", "source:")):
                tag_counter[tag] += 1
                style_counter[tag] += 1
        for mood in _split_values(track.get("mood")):
            mood_counter[mood] += 1
            style_counter[mood] += 1
        for language in _split_values(track.get("language")):
            language_counter[language] += 1
        energy = _safe_float(track.get("energy"))
        if energy is not None:
            energies.append(max(0.0, min(1.0, energy)))
        if track.get("id") is not None:
            try:
                familiar_track_ids.append(int(track["id"]))
            except (TypeError, ValueError):
                pass
        if track.get("source_id"):
            familiar_source_ids.append(str(track["source_id"]))

    favorite_artists = _top(artist_counter, 12)
    top_tags = _top(tag_counter, 12)
    top_moods = _top(mood_counter, 8)
    languages = _top(language_counter, 5) or ["中文"]
    avg_energy = round(mean(energies), 2) if energies else 0.5
    style_keywords = _top(style_counter, 12)

    energy_text = "低到中等能量" if avg_energy < 0.56 else "中高能量"
    style_text = "、".join(style_keywords[:5] or top_tags[:5] or top_moods[:5])
    artist_text = "、".join(favorite_artists[:4])
    language_text = "、".join(languages[:3])
    if style_text and artist_text:
        taste_summary = f"用户偏好{energy_text}，常听{artist_text}，风格集中在{style_text}，语言以{language_text}为主。"
    elif style_text:
        taste_summary = f"用户偏好{energy_text}，风格集中在{style_text}，语言以{language_text}为主。"
    else:
        taste_summary = f"用户本地曲库样本较少，暂以{energy_text}、中文流行和相对容易进入的歌曲为基础探索。"

    # 写入缓存
    _profile_cache = {
        "favorite_artists": favorite_artists,
        "top_tags": top_tags,
        "top_moods": top_moods,
        "languages": languages,
        "avg_energy": avg_energy,
        "style_keywords": style_keywords,
        "familiar_track_ids": familiar_track_ids,
        "familiar_source_ids": familiar_source_ids,
        "library_size": len(tracks),
        "taste_summary": taste_summary,
    }
    _profile_cache_library_size = len(tracks)
    return dict(_profile_cache)
