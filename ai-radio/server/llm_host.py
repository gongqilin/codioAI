from __future__ import annotations

import json
import logging
import random
import re
from typing import Any

import requests

from settings import get_settings


HOST_STYLE = "专业私人音乐电台主持人"
JSON_OBJECT_PATTERN = re.compile(r"\{.*\}", re.DOTALL)
logger = logging.getLogger(__name__)

DJ_STYLE_RULES = """
主持人是一个真实的私人音乐电台 DJ，不是模板生成器。
他说话应该承上启下，有画面感，有一点文学性，但不过度矫饰。
像人在陪用户听歌，而不是机器人播报。
不要总是介绍“这一期”，不要总是说“接下来”，不要像广告文案或短视频情绪文案。
不要说“根据算法”“我为你”“作为 AI”，不要胡编歌曲背景、发行年份、奖项或创作故事。
可以聊听感、情绪、节奏、人声、留白、夜晚感、城市感。
文字必须适合中文 TTS 口播。
""".strip()


def generate_episode_theme(user_request: str, profile: dict, intent: dict | None = None) -> dict:
    titles = {
        "more_sad": ["夜晚伤感", "慢慢下沉", "微冷心事", "深夜回声"],
        "quieter": ["灯火未眠", "安静入夜", "月色很轻", "低声晚安"],
        "more_energetic": ["城市加速", "节奏微亮", "风里前行"],
        "similar": ["旧色延音", "余温未散", "顺着风走"],
        "default": ["暗处微光", "缓慢靠近", "今晚稍轻"],
    }
    mood_delta = (intent or {}).get("mood_delta") or "default"
    title = random.choice(titles.get(mood_delta, titles["default"]))
    taste = profile.get("taste_summary") or "保持熟悉感和少量新鲜发现"
    return {
        "title": title,
        "theme": f"{user_request.strip()}；参考用户口味：{taste}",
        "mood_curve": "从容易进入的歌开始，中段展开情绪，最后自然收束。",
    }


def _extract_json(text: str) -> dict | None:
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    match = JSON_OBJECT_PATTERN.search(text or "")
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def plan_bridge_positions(track_count: int) -> list[dict]:
    return [{"after_index": index, "before_index": index + 1} for index in range(max(0, track_count - 1))]


def _track_payload(tracks: list[dict]) -> list[dict]:
    return [
        {
            "index": index,
            "title": track.get("title"),
            "artist": track.get("artist"),
            "album": track.get("album"),
            "role": track.get("role"),
            "reason": track.get("reason"),
            "tags": track.get("tags"),
            "mood": track.get("mood"),
            "energy": track.get("energy"),
        }
        for index, track in enumerate(tracks)
    ]


def _normalize_script(value: dict, track_count: int) -> dict | None:
    opening = str(value.get("opening") or "").strip()
    ending = str(value.get("ending") or "").strip()
    if not opening:
        return None

    bridge_map: dict[int, dict] = {}
    for item in value.get("bridges") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("content") or item.get("script") or "").strip()
        if not text:
            continue
        try:
            before_index = int(item.get("before_index"))
        except (TypeError, ValueError):
            try:
                before_index = int(item.get("after_index")) + 1
            except (TypeError, ValueError):
                continue
        if 1 <= before_index <= max(track_count - 1, 1):
            bridge_map[before_index] = {
                "after_index": before_index - 1,
                "before_index": before_index,
                "text": text,
            }

    bridges = [bridge_map[position["before_index"]] for position in plan_bridge_positions(track_count) if position["before_index"] in bridge_map]
    return {"opening": opening, "bridges": bridges, "ending": ending}


def _episode_messages(episode_title: str, theme: str, user_request: str, profile: dict, tracks: list[dict], intent: dict | None) -> list[dict]:
    bridge_positions = [
        {
            **position,
            "previous_track": tracks[position["after_index"]],
            "next_track": tracks[position["before_index"]],
        }
        for position in plan_bridge_positions(len(tracks))
    ]
    prompt = {
        "episode_title": episode_title,
        "theme": theme,
        "user_request": user_request,
        "intent": intent or {},
        "taste_summary": profile.get("taste_summary"),
        "tracks": _track_payload(tracks),
        "bridge_positions": bridge_positions,
        "required_json_schema": {
            "opening": "开场串词，必须自然说出本期主题，40-100 字。",
            "bridges": [
                {
                    "after_index": 0,
                    "before_index": 1,
                    "text": "连接上一首和下一首的串词，40-100 字。",
                }
            ],
            "ending": "结尾串词，40-100 字，可以为空字符串。",
        },
        "rules": [
            "严格只输出 JSON 对象，不要 Markdown。",
            f"opening 必须包含主题名“{episode_title}”。",
            f"tracks 一共有 {len(tracks)} 首，bridges 必须正好 {max(0, len(tracks) - 1)} 段。",
            "bridge 必须承接上一首歌，并自然引出下一首歌。",
            "bridge 不要孤立描述下一首，不要重新介绍节目标题。",
            "不要说“接下来让我们欣赏”。",
            "不要说“根据你的偏好/根据算法”。",
            "不要重复句式，不要像营销文案，不要像短视频文案。",
            "不要胡编歌曲背景、年份、奖项、创作故事。",
            "可以聊听感、节奏、人声、留白、情绪、夜晚感、城市感。",
        ],
    }
    return [
        {
            "role": "system",
            "content": (
                f"{DJ_STYLE_RULES}\n"
                "你是一位真实的私人音乐电台主持人，不是模板生成器。"
                "请根据本期主题、用户情绪、播放队列、上一首与下一首的关系，"
                "生成自然、有文艺气息、承上启下的中文串词。"
            ),
        },
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]


def _interaction_messages(user_text: str, intent: dict, current_track: dict | None, next_track: dict | None, profile: dict) -> list[dict]:
    prompt = {
        "user_text": user_text,
        "intent": intent,
        "current_track": current_track or {},
        "next_track": next_track or {},
        "taste_summary": profile.get("taste_summary"),
        "task": "生成中途互动回复，不是新一期节目开场。",
        "requirements": [
            "先简短回应用户需求。",
            "承接当前歌曲的情绪或听感。",
            "如果用户是在要类似推荐，重点解释为什么推荐 next_track：说明它和 current_track 在情绪、节奏、人声、编曲、氛围或风格上的相似点，也可以点出一个差异。",
            "如果用户是在要类似推荐，不要只写过场串词；要像音乐主持人在解释推荐理由。",
            "如果已经选好下一首，须自然引出下一首。",
            "不要说“这一期叫”，不要说“实时加歌”，不要说“根据算法”。",
            "60-140 字，只输出纯文本。",
        ],
    }
    return [
        {"role": "system", "content": DJ_STYLE_RULES},
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]


def _call_llm(messages: list[dict], json_mode: bool = True) -> str:
    settings = get_settings()
    if not settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY is not configured")
    body: dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": 0.82,
        "top_p": 0.9,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    timeout = float(getattr(settings, "llm_timeout_seconds", 60.0))
    try:
        response = requests.post(
            f"{settings.llm_base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"},
            json=body,
            timeout=timeout,
        )
        if response.status_code >= 400 and json_mode:
            body.pop("response_format", None)
            response = requests.post(
                f"{settings.llm_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"},
                json=body,
                timeout=timeout,
            )
        response.raise_for_status()
    except requests.exceptions.Timeout as exc:
        logger.warning("LLM timeout, using literary fallback host script")
        raise RuntimeError("LLM timeout, using literary fallback host script") from exc
    payload = response.json()
    return str(payload["choices"][0]["message"]["content"]).strip()


OPENING_TEMPLATES = [
    "欢迎回到 codio。我们先把外面的声音放远一点，从几首容易进入的歌开始，让情绪慢慢往更深处走。",
    "先不急着把情绪抬高。今晚这条线会从稳定的节奏和干净的人声开始，再让后面的歌慢慢展开。",
    "这一段不追求热闹，而是耐听。先让声音落地，再让几首歌从熟悉的气味旁边长出来。",
]
BRIDGE_TEMPLATES = [
    "刚才那首把气氛铺住了。这里稍微转一下弯，让下一首换一种纹理进来，但不打断刚刚形成的状态。",
    "上一首的余味还没有散。下一首会顺着相近的质感往前走，换一种呼吸方式，让转场更像自然发生。",
    "前一首把情绪摊开了一点。下面这首会把它收紧，让旋律更贴近，也让人声站到更清晰的位置。",
    "刚才的节奏还在轻轻往前推。这里把速度放慢一点，让下一首多一点留白，也多一点夜里的重量。",
]
ENDING_TEMPLATES = [
    "这段就先停在这里。最后不用把话说满，让刚才那些声音自己慢慢落下去。",
    "电台到这里收束。留下的不是结论，而是一段刚好够安静的余温。",
]


def fallback_host_script(episode_title: str, theme: str, tracks: list[dict], intent: dict | None = None) -> dict:
    bridges = [
        {
            "after_index": position["after_index"],
            "before_index": position["before_index"],
            "text": random.choice(BRIDGE_TEMPLATES),
        }
        for position in plan_bridge_positions(len(tracks))
    ]
    return {
        "opening": f"欢迎来到今晚的私人电台。这一期叫《{episode_title}》。{random.choice(OPENING_TEMPLATES)}",
        "bridges": bridges,
        "ending": random.choice(ENDING_TEMPLATES),
        "source": "fallback",
        "fallback_reason": "local fallback host script",
        "bridge_fill_source": "fallback",
        "opening_contains_title": True,
    }


def _ensure_opening_contains_title(script: dict, episode_title: str) -> None:
    opening = str(script.get("opening") or "").strip()
    if episode_title and episode_title not in opening:
        script["opening"] = f"今晚的主题是《{episode_title}》。{opening}"
    script["opening_contains_title"] = bool(episode_title and episode_title in str(script.get("opening") or ""))


def _merge_missing_bridges(script: dict, fallback: dict, track_count: int) -> str:
    bridge_map: dict[int, dict] = {}
    for item in script.get("bridges") or []:
        try:
            bridge_map[int(item["before_index"])] = item
        except (KeyError, TypeError, ValueError):
            continue
    fallback_map = {int(item["before_index"]): item for item in fallback.get("bridges", []) if item.get("before_index") is not None}
    merged: list[dict] = []
    fill_source = "llm"
    for position in plan_bridge_positions(track_count):
        before_index = position["before_index"]
        if before_index in bridge_map:
            merged.append(bridge_map[before_index])
        elif before_index in fallback_map:
            merged.append(fallback_map[before_index])
            fill_source = "fallback_partial"
    script["bridges"] = merged
    return fill_source


def _request_missing_bridges(
    episode_title: str,
    theme: str,
    user_request: str,
    profile: dict,
    tracks: list[dict],
    intent: dict | None,
    existing_script: dict,
) -> tuple[list[dict], str | None]:
    existing: set[int] = set()
    for item in existing_script.get("bridges", []) or []:
        try:
            existing.add(int(item.get("before_index")))
        except (TypeError, ValueError):
            continue
    missing = [position for position in plan_bridge_positions(len(tracks)) if position["before_index"] not in existing]
    if not missing:
        return [], None
    try:
        raw = _call_llm(
            [
                {
                    "role": "system",
                    "content": f'{DJ_STYLE_RULES}\n补齐缺失 bridge。严格输出 JSON：{{"bridges":[...]}}，字段只能是 after_index, before_index, text。',
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "episode_title": episode_title,
                            "theme": theme,
                            "user_request": user_request,
                            "intent": intent or {},
                            "taste_summary": profile.get("taste_summary"),
                            "tracks": _track_payload(tracks),
                            "missing_bridge_positions": [
                                {
                                    **position,
                                    "previous_track": tracks[position["after_index"]],
                                    "next_track": tracks[position["before_index"]],
                                }
                                for position in missing
                            ],
                            "rules": [
                                "每个缺失位置生成一条 40-100 字 bridge。",
                                "必须承接上一首并引出下一首。",
                                "不要模板化，不要重新介绍本期主题。",
                            ],
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            json_mode=True,
        )
        parsed = _extract_json(raw)
        if not parsed:
            return [], "llm_retry_invalid_json"
        normalized = _normalize_script({"opening": "placeholder", "bridges": parsed.get("bridges") or [], "ending": ""}, len(tracks))
        return (normalized.get("bridges", []) if normalized else []), None
    except Exception as exc:
        return [], str(exc) or exc.__class__.__name__


def generate_host_script(
    episode_title: str,
    theme: str,
    user_request: str,
    profile: dict,
    tracks: list[dict],
    intent: dict | None = None,
) -> dict:
    fallback = fallback_host_script(episode_title, theme, tracks, intent)
    expected_bridge_count = max(0, len(tracks) - 1)
    try:
        content = _call_llm(_episode_messages(episode_title, theme, user_request, profile, tracks, intent), json_mode=True)
        parsed = _extract_json(content)
        if not parsed:
            logger.warning("LLM host script did not contain parseable JSON.")
            fallback["fallback_reason"] = "invalid JSON from host LLM"
            fallback.update({
                "llm_host_raw_preview": content[:300],
                "llm_host_parse_ok": False,
                "expected_bridge_count": expected_bridge_count,
                "actual_bridge_count": len(fallback.get("bridges", [])),
                "fallback_bridge_count": len(fallback.get("bridges", [])),
            })
            return fallback

        normalized = _normalize_script(parsed, len(tracks))
        if not normalized:
            fallback["fallback_reason"] = "missing host script fields"
            fallback.update({
                "llm_host_raw_preview": content[:300],
                "llm_host_parse_ok": True,
                "expected_bridge_count": expected_bridge_count,
                "actual_bridge_count": len(fallback.get("bridges", [])),
                "fallback_bridge_count": len(fallback.get("bridges", [])),
            })
            return fallback

        retry_reason = None
        if len(normalized.get("bridges") or []) < expected_bridge_count:
            retry_bridges, retry_reason = _request_missing_bridges(episode_title, theme, user_request, profile, tracks, intent, normalized)
            bridge_map = {int(item["before_index"]): item for item in normalized.get("bridges", []) if item.get("before_index") is not None}
            for bridge in retry_bridges:
                bridge_map[int(bridge["before_index"])] = bridge
            normalized["bridges"] = [bridge_map[index] for index in sorted(bridge_map) if 1 <= index <= expected_bridge_count]

        fill_source = _merge_missing_bridges(normalized, fallback, len(tracks))
        _ensure_opening_contains_title(normalized, episode_title)
        fallback_texts = {item.get("text") for item in fallback.get("bridges", [])}
        fallback_count = sum(1 for item in normalized.get("bridges", []) if item.get("text") in fallback_texts)
        normalized["source"] = "llm" if fallback_count == 0 else "mixed"
        normalized["fallback_reason"] = None if fallback_count == 0 else "missing bridges filled by fallback"
        normalized["bridge_fill_source"] = "llm_retry" if len(parsed.get("bridges") or []) < expected_bridge_count and fallback_count == 0 else fill_source
        normalized["llm_host_raw_preview"] = content[:300]
        normalized["llm_host_parse_ok"] = True
        normalized["expected_bridge_count"] = expected_bridge_count
        normalized["actual_bridge_count"] = len(normalized.get("bridges", []))
        normalized["fallback_bridge_count"] = fallback_count
        normalized["llm_host_retry_reason"] = retry_reason
        return normalized
    except Exception as exc:
        if "timeout" not in str(exc).lower():
            logger.warning("Falling back to literary host script after LLM host failure: %s", exc)
        fallback["fallback_reason"] = str(exc) or exc.__class__.__name__
        fallback.update({
            "llm_host_raw_preview": "",
            "llm_host_parse_ok": False,
            "expected_bridge_count": expected_bridge_count,
            "actual_bridge_count": len(fallback.get("bridges", [])),
            "fallback_bridge_count": len(fallback.get("bridges", [])),
        })
        return fallback


def fallback_interaction_reply(user_text: str, intent: dict, current_track: dict | None, next_track: dict | None) -> str:
    delta = intent.get("mood_delta")
    if delta == "similar" and current_track and next_track:
        current_name = f"{current_track.get('artist', '刚才这位音乐人')} 的《{current_track.get('title', '刚才这首歌')}》"
        next_name = f"{next_track.get('artist', '下一位音乐人')} 的《{next_track.get('title', '下一首歌')}》"
        return (
            f"我会接上 {next_name}。它和 {current_name} 相似的地方不只是风格标签，"
            "更在于声音的重心都比较克制，情绪推进不急，旋律和人声会留出一点空间；"
            "差别是下一首会把颜色稍微换开，让队列继续往旁边延展。"
        )
    if delta == "more_sad":
        return "好，那我们把灯再调暗一点。刚才的歌还带着一点往前走的力气，下一首会放慢速度，让人声更靠近，也让情绪沉得更深。"
    if delta == "quieter":
        return "好，我们把声音收回来一点。下一首会少一点冲撞，多一点留白，让节奏退到后面，把旋律和人声放到更近的位置。"
    if delta == "more_energetic":
        return "可以，我们让节奏往前走一点。刚才的气氛先留在身后，下一首会多一点律动，但不会把整个空间突然推得太满。"
    if delta == "similar":
        return "可以，我们先不急着换方向。下一首会保留刚才那种相近的质感和情绪重心，但换一个声线或编曲角度，让相似不变成重复。"
    return "我听到了。我们不重新开始，只把现在这条线轻轻调整一下，让下一首更贴近你刚才说的方向。"


def generate_interaction_reply(
    user_text: str,
    intent: dict,
    current_track: dict | None,
    next_track: dict | None,
    profile: dict,
) -> str:
    fallback = fallback_interaction_reply(user_text, intent, current_track, next_track)
    try:
        text = _call_llm(_interaction_messages(user_text, intent, current_track, next_track, profile), json_mode=False)
        text = re.sub(r"^```.*?\n|\n```$", "", text, flags=re.DOTALL).strip()
        if not text or "这一期叫" in text or "实时加歌" in text:
            return fallback
        return text[:220]
    except Exception as exc:
        if "timeout" not in str(exc).lower():
            logger.warning("Falling back to literary interaction reply after LLM failure: %s", exc)
        return fallback


def generate_chat_reply(
    user_text: str,
    profile: dict,
    current_track: dict | None,
    next_track: dict | None,
    current_episode: dict | None,
    recent_tracks: list[dict] | None,
) -> str:
    fallback = fallback_interaction_reply(user_text, {"mood_delta": None}, current_track, next_track)
    prompt = {
        "user_text": user_text,
        "profile": profile,
        "current_track": current_track or {},
        "next_track": next_track or {},
        "current_episode": current_episode or {},
        "recent_tracks": recent_tracks or [],
        "task": "像真实私人电台主持人一样回复用户。用户只是聊天时轻轻回应；用户要求换方向时先回应情绪，再自然过渡。",
        "requirements": [
            "40-120 字。",
            "口语化，但有审美。",
            "不要重新介绍这一期。",
            "不要说作为 AI、根据算法、我为你。",
            "不要油腻，不要过度鸡汤。",
        ],
    }
    try:
        text = _call_llm(
            [
                {"role": "system", "content": DJ_STYLE_RULES},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
            ],
            json_mode=False,
        )
        text = re.sub(r"^```.*?\n|\n```$", "", text, flags=re.DOTALL).strip()
        return text[:220] if text else fallback
    except Exception as exc:
        if "timeout" not in str(exc).lower():
            logger.warning("Falling back to literary chat reply after LLM failure: %s", exc)
        return fallback
