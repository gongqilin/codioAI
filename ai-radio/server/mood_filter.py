from __future__ import annotations

from typing import Any


SAD_POSITIVE = {"悲伤", "伤感", "低落", "孤独", "安静", "夜晚", "低饱和", "慢", "慢速", "留白", "melancholy", "sad", "quiet"}
SAD_NEGATIVE = {"躁动", "热血", "燃", "派对", "蹦迪", "高能量", "edm", "炸", "快乐", "欢快", "hardstyle", "club", "dance"}


def infer_requested_mood(user_request: str) -> dict:
    text = (user_request or "").lower()
    if any(word in text for word in ("悲伤", "伤心", "难过", "低落", "emo", "sad")):
        return {
            "primary_mood": "sad",
            "mood_keywords": sorted(SAD_POSITIVE),
            "negative_keywords": sorted(SAD_NEGATIVE),
            "max_energy": 0.65,
        }
    return {
        "primary_mood": "general",
        "mood_keywords": [],
        "negative_keywords": [],
        "max_energy": 1.0,
    }


def _blob(track: dict) -> str:
    values: list[str] = []
    for key in ("title", "artist", "reason", "role"):
        values.append(str(track.get(key) or ""))
    for key in ("mood", "tags"):
        value = track.get(key)
        if isinstance(value, list):
            values.extend(str(item) for item in value)
        else:
            values.append(str(value or ""))
    return " ".join(values).lower()


def _energy(track: dict) -> float | None:
    value: Any = track.get("energy")
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def score_mood_match(track: dict, requested_mood: dict) -> float:
    if requested_mood.get("primary_mood") != "sad":
        track["mood_match_score"] = 1.0
        track["mood_filter_reason"] = "general mood, no strict filter"
        return 1.0

    blob = _blob(track)
    score = 0.25
    positives = [word for word in requested_mood.get("mood_keywords", []) if str(word).lower() in blob]
    negatives = [word for word in requested_mood.get("negative_keywords", []) if str(word).lower() in blob]
    score += min(0.4, 0.11 * len(positives))
    score -= min(0.45, 0.18 * len(negatives))

    energy = _energy(track)
    if energy is not None:
        if energy <= 0.5:
            score += 0.14
        elif energy > float(requested_mood.get("max_energy", 0.65)):
            if "压抑的爆发" in blob or "爆发型悲伤" in blob:
                score -= 0.06
            else:
                score -= 0.35

    score = max(0.0, min(1.0, score))
    track["mood_match_score"] = round(score, 2)
    if negatives:
        track["mood_filter_reason"] = f"negative mood words: {', '.join(negatives[:3])}"
    elif positives:
        track["mood_filter_reason"] = f"matches sad/quiet keywords: {', '.join(positives[:3])}"
    else:
        track["mood_filter_reason"] = "weak sad mood evidence"
    return score


def filter_tracks_by_mood(tracks: list[dict], requested_mood: dict, threshold: float = 0.45) -> list[dict]:
    filtered: list[dict] = []
    for track in tracks:
        score = score_mood_match(track, requested_mood)
        if requested_mood.get("primary_mood") == "sad" and score < threshold:
            continue
        filtered.append(track)
    return filtered
