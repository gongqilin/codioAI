from __future__ import annotations

import re
from typing import Any


STOP_INTENT_WORDS = {
    "相似", "类似", "更伤心", "更悲伤", "换一首", "推荐", "歌曲",
    "来点", "我想听", "一点", "一些", "不要", "不想", "继续", "下一首",
    "听歌", "音乐", "电台", "给我", "帮我", "想听", "换", "来一首",
    "歌手",
}
BAD_EXACT_TITLES = {
    "相似", "类似", "悲伤", "伤心", "歌曲", "推荐", "更伤心", "更悲伤",
    "不要太吵", "换一首", "下一首", "来点", "一点", "一些",
}
SCENE_HINTS = {
    "夜晚": "夜晚",
    "晚上": "夜晚",
    "深夜": "夜晚",
    "工作": "工作",
    "写代码": "工作",
    "通勤": "通勤",
    "睡前": "睡前",
    "雨天": "雨天",
    "散步": "散步",
}
MOOD_RULES = [
    (("更伤心", "更悲伤", "更难过", "更emo", "伤心一点", "悲伤一点"), "more_sad", ["悲伤", "伤感", "低落"]),
    (("悲伤", "伤感", "伤心", "难过", "emo", "低落"), "more_sad", ["悲伤", "伤感", "低落"]),
    (("不要太吵", "不要这么吵", "这么吵", "太吵", "安静", "轻一点", "小声", "不吵", "收回来"), "quieter", ["安静", "留白", "低饱和"]),
    (("动感", "更嗨", "有劲", "节奏", "提神"), "more_energetic", ["动感", "节奏", "能量"]),
    (("类似", "相似", "同风格", "像这首"), "similar", ["相似", "同风格"]),
    (("换个方向", "不一样", "不同"), "different", ["变化", "转向"]),
]
CONCEPTS_BY_DELTA = {
    "more_sad": ["伤感 慢歌", "低饱和 抒情", "孤独感", "夜晚 伤感", "sad indie", "melancholy pop", "华语 伤感 慢歌"],
    "quieter": ["安静 慢歌", "留白 人声", "低饱和 indie", "睡前 温柔", "quiet pop", "chill acoustic"],
    "more_energetic": ["节奏感 流行", "动感 说唱", "轻快 indie", "groove pop", "电子 流行"],
    "similar": ["同风格", "相近质感", "相似歌手", "同类听感"],
    "different": ["风格转向", "新鲜感", "不同质感"],
}


def _contains_any(text: str, values: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(value.lower() in lowered for value in values)


def _scene(text: str) -> str:
    for key, value in SCENE_HINTS.items():
        if key in text:
            return value
    return "未指定"


def _intent_type(text: str, mood_delta: str | None) -> str:
    if _contains_any(text, ("你觉得", "怎么样", "聊聊", "评价", "为什么", "介绍一下")):
        return "casual_chat"
    if _contains_any(text, ("来点相似", "类似", "相似", "同风格")):
        return "ask_for_more_like_current"
    if _contains_any(text, ("换一首", "下一首", "切一首", "别放", "不要这首")):
        return "skip_and_replace"
    if mood_delta:
        return "adjust_mood"
    return "new_episode"


def _concepts(mood_delta: str | None, mood_targets: list[str], scene: str) -> list[str]:
    concepts: list[str] = []
    if mood_delta:
        concepts.extend(CONCEPTS_BY_DELTA.get(mood_delta, []))
    for mood in mood_targets:
        if mood not in {"相似", "同风格"}:
            concepts.append(mood)
    if scene != "未指定":
        for mood in mood_targets[:2] or ["氛围"]:
            if mood not in {"相似", "同风格"}:
                concepts.append(f"{scene} {mood}")
    return [item for item in dict.fromkeys(concepts) if item]


def parse_user_radio_intent(user_text: str, current_episode: dict | None = None) -> dict:
    """
    Parse radio intent without treating the original sentence as a search query.
    """
    text = (user_text or "").strip()
    mood_delta: str | None = None
    mood_targets: list[str] = []
    for hints, delta, targets in MOOD_RULES:
        if _contains_any(text, hints):
            mood_delta = delta
            mood_targets.extend(targets)
    mood_targets = [item for item in dict.fromkeys(mood_targets)]
    scene = _scene(text)
    intent_type = _intent_type(text, mood_delta)
    should_generate_new_episode = intent_type == "new_episode"
    should_replace_next_track = intent_type in {"adjust_mood", "skip_and_replace", "ask_for_more_like_current"}
    return {
        "intent_type": intent_type,
        "mood_targets": mood_targets,
        "mood_delta": mood_delta or ("similar" if intent_type == "ask_for_more_like_current" else None),
        "scene": scene,
        "avoid_terms": sorted(STOP_INTENT_WORDS),
        "search_concepts": _concepts(mood_delta or ("similar" if intent_type == "ask_for_more_like_current" else None), mood_targets, scene),
        "conversation_reply_needed": intent_type != "new_episode",
        "should_generate_new_episode": should_generate_new_episode,
        "should_replace_next_track": should_replace_next_track,
        "raw_text": text,
        "current_episode": current_episode or {},
    }


def is_bad_exact_title(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return text in {item.lower() for item in BAD_EXACT_TITLES}


def clean_search_phrase(value: str) -> str:
    text = str(value or "").strip()
    for word in STOP_INTENT_WORDS:
        text = text.replace(word, " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text
