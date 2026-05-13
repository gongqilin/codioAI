from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from typing import Any

import httpx

from httpx_client import get_shared_client
from intent import parse_user_radio_intent
from netease import NeteaseServiceError, get_song_url, is_song_allowed_for_library, search_tracks_raw
from settings import get_settings


logger = logging.getLogger(__name__)
PLAYABLE_PROBE_WORKERS = 8

BAD_TITLE_WORDS = {
    "悲伤", "伤心", "难过", "相似", "类似", "推荐", "歌曲",
    "sad", "similar", "music", "song", "more sad", "更伤心", "换一首",
}
BAD_TITLE_SUBSTRINGS = {"歌单", "电台", "推荐"}
VARIANT_WORDS = {
    "cover", "翻唱", "伴奏", "纯伴奏", "karaoke", "ktv", "dj", "remix", "live",
    "片段", "剪辑", "播客", "节目", "电台", "说唱版", "女生版", "男生版", "合唱版",
}
TITLE_FALLBACKS = {
    "more_sad": ["夜晚伤感", "慢慢下沉", "微冷心事", "深夜回声", "心事未满"],
    "quieter": ["灯火未眠", "安静入夜", "月色很轻", "低声晚安"],
    "more_energetic": ["城市加速", "节奏微亮", "风里前行"],
    "similar": ["旧色延音", "余温未散", "顺着风走"],
    "default": ["暗处微光", "缓慢靠近", "今晚稍轻"],
}
FALLBACK_RECOMMENDATION_POOL = {
    "more_sad": [
        ("阿桑", "一直很安静"),
        ("陈奕迅", "好久不见"),
        ("林宥嘉", "说谎"),
        ("孙燕姿", "我怀念的"),
        ("薛之谦", "刚刚好"),
        ("陈粒", "小半"),
        ("郭顶", "凄美地"),
        ("Radiohead", "No Surprises"),
        ("Lana Del Rey", "Video Games"),
        ("Adele", "Someone Like You"),
        ("宇多田光", "First Love"),
        ("买辣椒也用券", "起风了"),
        ("莫文蔚", "阴天"),
        ("张惠妹", "剪爱"),
        ("The Cranberries", "Dreams"),
        ("Coldplay", "The Scientist"),
        ("李健", "贝加尔湖畔"),
    ],
    "quieter": [
        ("陈绮贞", "旅行的意义"),
        ("落日飞车", "My Jinji"),
        ("椅子乐团", "Rollin' On"),
        ("Norah Jones", "Don't Know Why"),
        ("王菲", "矜持"),
        ("陈奕迅", "富士山下"),
        ("苏打绿", "小情歌"),
        ("The Paper Kites", "Bloom"),
        ("Damien Rice", "9 Crimes"),
        ("张悬", "宝贝"),
    ],
    "more_energetic": [
        ("告五人", "爱人错过"),
        ("万能青年旅店", "杀死那个石家庄人"),
        ("GALA", "追梦赤子心"),
        ("Bruno Mars", "Treasure"),
        ("Daft Punk", "Get Lucky"),
        ("Top Barry", "YWD"),
        ("周杰伦", "双截棍"),
        ("李荣浩", "模特"),
    ],
    "default": [
        ("落日飞车", "My Jinji"),
        ("郭顶", "水星记"),
        ("陈粒", "奇妙能力歌"),
        ("苏打绿", "无与伦比的美丽"),
        ("宇多田光", "First Love"),
        ("Radiohead", "No Surprises"),
        ("王菲", "暧昧"),
        ("郑润泽", "小胡同"),
        ("Top Barry", "YWD"),
        ("陈奕迅", "好久不见"),
        ("林宥嘉", "说谎"),
        ("告五人", "披星戴月的想你"),
        ("椅子乐团", "Rollin' On"),
    ],
}


def _extract_json(text: str) -> dict | None:
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def _chinese_len(text: str) -> int:
    return len(re.findall(r"[一-鿿]", text))


def _clean_title(raw_title: str) -> str:
    title = re.sub(r"[《》“”\"'：:，,。.!！?？\s·\-_/\\|]", "", str(raw_title or ""))
    for word in BAD_TITLE_SUBSTRINGS:
        title = title.replace(word, "")
    return title.strip()


def normalize_episode_title(raw_title: str, user_request: str, profile: dict) -> str:
    intent = parse_user_radio_intent(user_request)
    mood_delta = intent.get("mood_delta") or "default"
    title = _clean_title(raw_title)
    chinese_count = _chinese_len(title)
    bad = not title or chinese_count == 0 or chinese_count > 6 or any(word in title for word in BAD_TITLE_SUBSTRINGS)
    if not bad:
        return title
    return random.choice(TITLE_FALLBACKS.get(mood_delta, TITLE_FALLBACKS["default"]))


def is_bad_title(title: Any) -> bool:
    normalized = str(title or "").strip().lower()
    return normalized in {item.lower() for item in BAD_TITLE_WORDS}


def _track_identity(track: dict[str, Any]) -> str:
    return f"{normalize_music_text(str(track.get('title') or ''))}::{normalize_music_text(str(track.get('artist') or ''))}"


def _blacklist_source_ids(profile: dict) -> set[str]:
    return {str(item) for item in (profile.get("blacklist_source_ids") or []) if item}


def _blacklist_identities(profile: dict) -> set[str]:
    return {
        identity
        for identity in (_track_identity(track) for track in (profile.get("blacklist_tracks") or []))
        if identity != "::"
    }


def _is_blacklisted_recommendation(track: dict[str, Any], profile: dict) -> bool:
    source_id = str(track.get("source_id") or "")
    if source_id and source_id in _blacklist_source_ids(profile):
        return True
    identity = _track_identity(track)
    return bool(identity != "::" and identity in _blacklist_identities(profile))


async def _llm_completion(messages: list[dict]) -> str:
    settings = get_settings()
    if not settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY is not configured")
    client = await get_shared_client()
    body = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": 0.6,
        "top_p": 0.92,
        "response_format": {"type": "json_object"},
    }
    try:
        response = await client.post(
            f"{settings.llm_base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"},
            json=body,
        )
        if response.status_code >= 400:
            body.pop("response_format", None)
            response = await client.post(
                f"{settings.llm_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"},
                json=body,
            )
        response.raise_for_status()
        return str(response.json()["choices"][0]["message"]["content"])
    except httpx.TimeoutException as exc:
        logger.warning("LLM timeout, using fallback")
        raise RuntimeError("LLM timeout, using fallback") from exc


def _fallback_recommendations(user_request: str, profile: dict, episode_size: int, reason: str) -> dict:
    logger.warning("Using fallback recommendations: %s", reason)
    intent = parse_user_radio_intent(user_request)
    mood_delta = intent.get("mood_delta") or "default"
    pool = FALLBACK_RECOMMENDATION_POOL.get(mood_delta, FALLBACK_RECOMMENDATION_POOL["default"])[:]
    for track in (profile.get("catalog_reference") or {}).get("tracks", [])[:20]:
        if track.get("title") and track.get("artist"):
            pool.insert(0, (str(track["artist"]), str(track["title"])))
    local_sample = profile.get("library_tracks_sample") or []
    mood_terms = {str(item) for item in intent.get("mood_targets") or []}
    for track in local_sample[:8]:
        blob = " ".join(str(track.get(key) or "") for key in ("title", "artist", "tags", "mood"))
        if (
            track.get("title")
            and track.get("artist")
            and not is_bad_title(track.get("title"))
            and (not mood_terms or any(term and term in blob for term in mood_terms))
        ):
            pool.append((track["artist"], track["title"]))
    random.shuffle(pool)
    seen_artists: set[str] = set()
    tracks: list[dict] = []
    for artist, title in pool:
        artist_key = artist.lower()
        if artist_key in seen_artists or is_bad_title(title):
            continue
        if _is_blacklisted_recommendation({"title": title, "artist": artist}, profile):
            continue
        seen_artists.add(artist_key)
        tracks.append({
            "title": title,
            "artist": artist,
            "language": "中文" if re.search(r"[一-鿿]", artist + title) else "英文",
            "mood": intent.get("mood_targets") or ["夜晚", "低饱和"],
            "tags": profile.get("top_tags", [])[:2] or ["pop"],
            "energy": 0.35 if mood_delta in {"more_sad", "quieter"} else 0.55,
            "role": "theme_match",
            "reason": "根据本期情绪方向和你的曲库口味，选择一首真实存在且听感相近的歌。",
        })
        if len(tracks) >= max(10, episode_size + 3):
            break
    return {
        "episode_title": None,
        "theme": None,
        "mood_curve": "从熟悉入口开始，中段逐渐下沉，最后留白收束。",
        "recommended_tracks": tracks,
        "generation_mode": "fallback",
        "source": "fallback",
        "fallback_reason": reason,
    }


def _normalize_recommendations(raw: dict, user_request: str, profile: dict, episode_size: int) -> dict:
    tracks: list[dict] = []
    for item in raw.get("recommended_tracks") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        artist = str(item.get("artist") or "").strip()
        if not title or not artist or is_bad_title(title):
            continue
        if _is_blacklisted_recommendation(item, profile):
            continue
        entry = {
            "title": title,
            "artist": artist,
            "language": item.get("language"),
            "mood": item.get("mood") or [],
            "tags": item.get("tags") or [],
            "energy": item.get("energy"),
            "similar_to_reference": item.get("similar_to_reference") or [],
            "role": item.get("role") or "theme_match",
            "reason": item.get("reason") or "这首歌符合本期电台的听感路线。",
        }
        src = item.get("source_id")
        if src:
            entry["source_id"] = str(src)
        tracks.append(entry)
    return {
        "episode_title": None,  # by design: title generated later by generate_episode_title_from_tracks
        "theme": None,
        "mood_curve": str(raw.get("mood_curve") or "从熟悉入口开始，中段展开，最后收束。")[:80],
        "recommended_tracks": tracks[: (5 if episode_size <= 3 else 14)],
        "generation_mode": raw.get("generation_mode") or "llm",
        "source": "llm",
        "fallback_reason": None,
    }


def _fallback_title_from_tracks(user_request: str, final_tracks: list[dict]) -> dict:
    blob = " ".join(
        str(value or "")
        for track in final_tracks
        for value in (track.get("title"), track.get("artist"), track.get("mood"), track.get("tags"), track.get("reason"))
    )
    text = f"{user_request} {blob}".lower()
    if any(word in text for word in ("悲伤", "伤心", "低落", "难过", "sad", "melancholy")):
        titles = ["微冷心事", "慢慢下沉", "心事未满", "夜色回声", "旧梦很轻"]
        theme = "偏安静、低饱和、慢速下沉的情绪路线"
    elif any(word in text for word in ("夜", "城市", "通勤", "街", "灯")):
        titles = ["城市余温", "灯火未眠", "夜路微光", "慢速街灯"]
        theme = "带有城市夜晚感和温柔节奏的播放路线"
    elif any(word in text for word in ("安静", "睡前", "温柔", "quiet", "chill")):
        titles = ["低声晚安", "月色很轻", "安静入夜"]
        theme = "安静、克制、适合慢慢收束的听感"
    else:
        titles = ["暗处微光", "缓慢靠近", "雨后低语", "余温未散"]
        theme = "从熟悉气质出发，加入新鲜但不突兀的发现"
    return {
        "episode_title": random.choice(titles),
        "theme": theme,
        "mood_curve": "从容易进入的声音开始，中段展开情绪，最后留白收束。",
        "source": "fallback",
    }


async def generate_episode_title_from_tracks(user_request: str, profile: dict, final_tracks: list[dict]) -> dict:
    fallback = _fallback_title_from_tracks(user_request, final_tracks)
    settings = get_settings()
    if not settings.llm_api_key or not final_tracks:
        return fallback
    prompt = {
        "user_request": user_request,
        "taste_summary": profile.get("taste_summary"),
        "final_tracks": [
            {
                "title": track.get("title"),
                "artist": track.get("artist"),
                "mood": track.get("mood"),
                "tags": track.get("tags"),
                "energy": track.get("energy"),
                "reason": track.get("reason"),
                "role": track.get("role"),
            }
            for track in final_tracks
        ],
        "task": "根据最终选中的歌曲列表生成本期私人电台主题。",
        "rules": [
            "episode_title 必须是 6 个中文字符以内。",
            "不要出现电台、歌单、推荐、歌曲这些泛词。",
            "不要标点，不要书名号。",
            "必须根据最终歌曲整体气质生成，不要每次一样。",
            "有文艺感，但要准确贴合歌曲和用户请求。",
            "严格输出 JSON。",
        ],
        "output_schema": {
            "episode_title": "微冷心事",
            "theme": "偏安静、低饱和、慢速下沉的夜晚情绪",
            "mood_curve": "从柔和人声开始，中段更低落，最后留白收束",
        },
    }
    try:
        raw_output = await _llm_completion(
            [
                {"role": "system", "content": "你是专业私人音乐电台策展人。只输出严格 JSON，不要 Markdown。"},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
            ]
        )
        parsed = _extract_json(raw_output)
        if not parsed:
            return fallback
        title = normalize_episode_title(str(parsed.get("episode_title") or ""), user_request, profile)
        if not title or title == "今晚稍轻":
            title = _fallback_title_from_tracks(user_request, final_tracks)["episode_title"]
        return {
            "episode_title": title,
            "theme": str(parsed.get("theme") or fallback["theme"])[:100],
            "mood_curve": str(parsed.get("mood_curve") or fallback["mood_curve"])[:100],
            "source": "llm",
        }
    except Exception as exc:
        logger.warning("LLM episode title generation failed, using track-based fallback: %s", exc)
        return fallback


def _is_disallowed_audio_variant(track: dict) -> bool:
    title = str(track.get("title") or "")
    artist = str(track.get("artist") or "")
    return _has_variant_word(title) or _has_variant_word(artist)


def _loose_match_score(recommendation: dict, top: dict) -> tuple[float, str, bool]:
    """Only accept through strict matching. Loose matches are always rejected."""
    strict_ok, strict_reason = is_same_track(recommendation, top)
    if strict_ok:
        return 1.0, "exact_match", True
    # Loose matching is intentionally disabled — it caused artist mismatches
    # (e.g. LLM says "说谎+林俊杰" but search returns "说谎" by 林宥嘉,
    #  and title-substring matching wrongly accepted it).
    return 0.0, f"strict_{strict_reason}", False


# Effective resolver override. Keep this as the final definition in this module.
async def resolve_llm_recommendations_to_netease(recommendations: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    resolved: list[dict] = []
    failed: list[dict] = []
    attempts: list[dict] = []
    seen: set[str] = set()
    top_candidates: list[dict[str, Any]] = []

    for item in recommendations:
        title = str(item.get("title") or "").strip()
        artist = str(item.get("artist") or "").strip()
        if not title or not artist or is_bad_title(title):
            failed.append({**item, "reason": "bad_title_or_missing_artist_title", "failure_reason": "bad_title_or_missing_artist_title"})
            continue

        # netease_seed 歌曲已有 source_id，跳过搜索直接验证可播放
        pre_resolved_source_id = str(item.get("source_id") or "").strip()
        if pre_resolved_source_id:
            top = {"source_id": pre_resolved_source_id, "title": title, "artist": artist}
            results = [top]
            query = ""
        else:
            query = f"{title} {artist}"
            try:
                results = await search_tracks_raw(query, limit=1)
            except NeteaseServiceError:
                failed.append({**item, "reason": "netease_search_error", "failure_reason": "netease_search_error"})
                continue
            if not results:
                attempts.append({
                    "recommended_title": title,
                    "recommended_artist": artist,
                    "query": query,
                    "match_score": 0.0,
                    "match_reason": "no_search_results",
                    "strict_match_ok": False,
                    "accepted_by_top_result_policy": False,
                    "playable": False,
                    "final_action": "skipped",
                    "skip_reason": "no_search_results",
                    "searched_only_top_result": True,
                })
                failed.append({**item, "reason": "no_search_results", "failure_reason": "no_search_results"})
                continue
        top = results[0]
        source_id = str(top.get("source_id") or "")
        match_score, match_reason, strict_match_ok = _loose_match_score(item, top)
        disallowed_variant = _is_disallowed_audio_variant(top)
        skip_reason = None
        if not source_id:
            skip_reason = "missing_top_result_id"
        elif source_id in seen:
            skip_reason = "duplicate_source_id"
        elif disallowed_variant:
            skip_reason = "cover_or_variant"
        elif not strict_match_ok:
            skip_reason = match_reason
        top_candidates.append({
            "item": item,
            "title": title,
            "artist": artist,
            "query": query,
            "top": top,
            "source_id": source_id,
            "match_score": match_score,
            "match_reason": match_reason,
            "strict_match_ok": strict_match_ok,
            "disallowed_variant": disallowed_variant,
            "pre_skip_reason": skip_reason,
        })

    async def probe(candidate: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
        if candidate["pre_skip_reason"]:
            return candidate, None, candidate["pre_skip_reason"]
        try:
            url_check = await get_song_url(candidate["source_id"], expected_duration_ms=candidate["top"].get("duration_ms"))
        except NeteaseServiceError:
            return candidate, {}, "playable_probe_error"
        if not url_check.get("playable"):
            reason = (
                "trial_url_or_no_full_permission"
                if url_check.get("is_trial") or url_check.get("possible_trial")
                else "top_result_no_url_or_no_permission"
            )
            return candidate, url_check, reason
        return candidate, url_check, None

    probe_results = await asyncio.gather(*[probe(candidate) for candidate in top_candidates], return_exceptions=True)

    order = {id(candidate): index for index, candidate in enumerate(top_candidates)}
    probed: list[tuple[dict[str, Any], dict[str, Any] | None, str | None]] = []
    for result in probe_results:
        if isinstance(result, BaseException):
            continue
        probed.append(result)
    probed.sort(key=lambda item: order.get(id(item[0]), 10_000))
    for candidate, url_check, skip_reason in probed:
        item = candidate["item"]
        title = candidate["title"]
        artist = candidate["artist"]
        query = candidate["query"]
        top = candidate["top"]
        source_id = candidate["source_id"]
        match_score = candidate["match_score"]
        match_reason = candidate["match_reason"]
        strict_match_ok = candidate["strict_match_ok"]
        disallowed_variant = candidate["disallowed_variant"]
        playable = bool(url_check and url_check.get("playable"))
        selected = bool(source_id and source_id not in seen and strict_match_ok and not disallowed_variant and playable)
        if source_id in seen and not selected:
            skip_reason = "duplicate_source_id"
        else:
            skip_reason = None if selected else skip_reason
        attempts.append({
            "recommended_title": title,
            "recommended_artist": artist,
            "query": query,
            "top_result_title": top.get("title"),
            "top_result_artist": top.get("artist"),
            "top_result_id": source_id,
            "candidate_title": top.get("title"),
            "candidate_artist": top.get("artist"),
            "match_score": round(match_score, 2),
            "match_reason": match_reason,
            "strict_match_ok": strict_match_ok,
            "accepted_by_top_result_policy": selected,
            "top_match_ok": strict_match_ok,
            "top_match_reason": match_reason,
            "top_playable": playable,
            "has_url": bool((url_check or {}).get("url")),
            "is_trial": bool((url_check or {}).get("is_trial")),
            "possible_trial": bool((url_check or {}).get("possible_trial")),
            "url_reason": (url_check or {}).get("reason"),
            "url_meta": (url_check or {}).get("meta"),
            "time": ((url_check or {}).get("meta") or {}).get("time"),
            "expected_duration_ms": top.get("duration_ms"),
            "match_ok": strict_match_ok,
            "playable": playable,
            "selected": selected,
            "final_action": "selected" if selected else "skipped",
            "skip_reason": None if selected else skip_reason,
            "searched_only_top_result": True,
        })
        if not selected:
            failed.append({
                **item,
                "reason": skip_reason,
                "failure_reason": skip_reason,
                "top_result_id": source_id,
                "top_result_title": top.get("title"),
                "top_result_artist": top.get("artist"),
                "url_meta": (url_check or {}).get("meta"),
            })
            continue
        seen.add(source_id)
        resolved.append({
            "source": "netease",
            "source_id": source_id,
            "title": top.get("title") or title,
            "artist": top.get("artist") or artist,
            "album": top.get("album"),
            "cover_url": top.get("cover_url"),
            "duration_ms": top.get("duration_ms"),
            "role": item.get("role") or "theme_match",
            "reason": item.get("reason") or "来自本期 AI 策展推荐。",
            "mood": item.get("mood") or [],
            "tags": item.get("tags") or [],
            "energy": item.get("energy"),
            "similar_to_reference": item.get("similar_to_reference") or [],
            "id": None,
            "playable": True,
            "is_trial": False,
            "possible_trial": False,
            "match_ok": strict_match_ok,
            "match_reason": match_reason,
            "match_score": round(match_score, 2),
            "recommended_title": title,
            "recommended_artist": artist,
            "recommendation_source": "llm",
            "top_result_selected": True,
            "searched_only_top_result": True,
            "accepted_by_top_result_policy": True,
            "url_meta": (url_check or {}).get("meta"),
            "url_reason": (url_check or {}).get("reason"),
        })
    return resolved, failed, attempts


async def generate_llm_track_recommendations(
    user_request: str,
    profile: dict,
    current_episode: dict | None = None,
    recent_tracks: list[dict] | None = None,
    episode_size: int = 7,
) -> dict:
    intent = parse_user_radio_intent(user_request, current_episode)
    requested_count = "3-5" if episode_size <= 3 else "10-14"
    selected_count = "1" if episode_size <= 3 else "6-7"
    prompt = {
        "user_request": user_request,
        "intent": intent,
        "library_summary": {
            "favorite_artists": profile.get("favorite_artists", []),
            "top_tags": profile.get("top_tags", []),
            "top_moods": profile.get("top_moods", []),
            "languages": profile.get("languages", []),
            "avg_energy": profile.get("avg_energy"),
            "taste_summary": profile.get("taste_summary"),
            "do_not_recommend_source_ids": profile.get("familiar_source_ids", []),
            "blacklist_source_ids": profile.get("blacklist_source_ids", []),
            "blacklist_tracks": profile.get("blacklist_tracks", []),
        },
        "reference_tracks": profile.get("reference_tracks", []),
        "target_tags": profile.get("target_tags", []),
        "catalog_reference": profile.get("catalog_reference", {}),
        "recent_tracks": recent_tracks or [],
        "current_episode": current_episode or {},
        "task": "根据用户输入和本地曲库口味，推荐真实存在的具体歌曲名和歌手名，不要输出搜索关键词。",
        "requirements": [
            "catalog_reference.tracks is a backend genre/facet catalog of real songs. Prefer these candidates when they fit the user request.",
            "If you use a catalog_reference track, copy title and artist exactly; do not rewrite names or versions.",
            "If catalog_reference candidates do not fit, use other real songs, but never invent titles or artists.",
            "library_summary 是用户喜欢的歌曲样本，不是让你直接推荐这些歌。",
            "reference_tracks 是用户曲库中和本次需求最相关的参考歌曲，只用于理解情绪、风格、语言和能量。",
            "请利用 target_tags 和 reference_tracks 推荐相似气质的新歌，不要直接推荐 reference_tracks 里的歌曲。",
            "请根据这些样本推断用户偏好的风格、情绪、语言、能量、歌手类型。",
            "请推荐与这些歌曲气质相近、但不在用户曲库中的新歌曲。",
            "绝对不要推荐 blacklist_tracks 或 blacklist_source_ids 中的歌曲；这些是用户明确不喜欢、以后不想听到的歌。",
            "reference_tracks 中已有歌曲不要重复推荐。",
            "最终推荐应以发现新歌为主，不是播放用户已有曲库。",
            "每首推荐必须说明它和用户偏好的相似点。",
            f"输出 {requested_count} 首候选歌，后端会解析并筛选到 {selected_count} 首。",
            "每首必须包含真实歌曲 title 和真实 artist，不要编造。",
            "这是一个常见错误：把热门歌名和另一个知名歌手组合在一起（例如「说谎+林俊杰」，但「说谎」是林宥嘉的歌）。请务必确认歌名和歌手确实对应。",
            "如果你不确定某首歌的具体歌手是谁，宁可不推荐也不要瞎猜。不确定就换一首你确定歌名和歌手的歌。",
            "不要把悲伤、sad、相似、类似、更伤心、换一首、推荐、歌曲等意图词当作歌名。",
            "推荐依据是整体听感、歌手风格和用户偏好，不是标题关键词。",
            "同一歌手最多 2 首，尽量兼顾熟悉感和新鲜感。",
            "可以推荐会员歌曲、热门歌、小众歌、独立音乐，只要它们符合用户情绪和偏好。",
            "不要为了规避权限类型而牺牲推荐质量。",
            "后端会带 NETEASE_COOKIE 校验实际是否能拿到播放 URL。",
            "不要推荐翻唱、伴奏、DJ 版、Live 版、播客音频、剪辑版，必须推荐原曲版本。",
            "当用户表达悲伤、伤心、低落、难过时，优先推荐低到中低能量、安静、慢速、留白较多、情绪内收的歌曲。",
            "悲伤不等于躁动，不要推荐派对感、强节奏、高能量、热血、很炸的歌。",
            "每首推荐必须给出 mood、tags、energy、role、reason，方便后端校验。",
            "每首推荐必须给出 similar_to_reference，说明它与哪些参考歌曲在情绪、节奏或人声气质上相近。",
            "catalog_reference 中的歌曲已包含 source_id，如果使用其中的歌曲请原样复制 source_id 字段，可跳过网易云搜索验证。",
        ],
        "output_schema": {
            "mood_curve": "从低能量入口开始，中段逐渐下沉，后段留白收束",
            "recommended_tracks": [
                {
                    "title": "具体歌曲名",
                    "artist": "具体歌手名",
                    "language": "中文/英文/日文/韩文/其他",
                    "mood": ["悲伤", "安静"],
                    "tags": ["indie", "ballad"],
                    "energy": 0.32,
                    "role": "opening_anchor/theme_match/deeper_emotion/discovery/closing",
                    "reason": "为什么这首歌适合本期电台",
                    "source_id": "如果来自 catalog_reference 则复制此字段，否则不填",
                }
            ],
        },
    }
    messages = [
        {"role": "system", "content": "你是专业私人音乐电台策展人。只输出严格 JSON，不要 Markdown。"},
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]
    settings = get_settings()
    if not settings.llm_api_key:
        return _fallback_recommendations(user_request, profile, episode_size, "missing LLM_API_KEY/DASHSCOPE_API_KEY")
    try:
        raw_output = await _llm_completion(messages)
        parsed = _extract_json(raw_output)
        if not parsed:
            logger.warning("LLM recommendation JSON parse failed, raw output first 500 chars: %s", raw_output[:500])
            return _fallback_recommendations(user_request, profile, episode_size, "invalid JSON from LLM")
        normalized = _normalize_recommendations(parsed, user_request, profile, episode_size)
        if not normalized["recommended_tracks"]:
            return _fallback_recommendations(user_request, profile, episode_size, "LLM returned empty recommended_tracks")
        normalized["source"] = "llm"
        normalized["fallback_reason"] = None
        return normalized
    except Exception as exc:
        reason = str(exc) or exc.__class__.__name__
        if "timeout" not in reason.lower():
            logger.warning("LLM recommendation failed, using fallback: %s", exc)
        return _fallback_recommendations(user_request, profile, episode_size, reason)


async def generate_llm_supplemental_recommendations(
    user_request: str,
    profile: dict,
    failed_recommendations: list[dict],
    existing_tracks: list[dict],
    count: int = 10,
) -> dict:
    settings = get_settings()
    if not settings.llm_api_key:
        return {"source": "fallback", "fallback_reason": "missing LLM key for supplemental recommendations", "recommended_tracks": []}
    prompt = {
        "user_request": user_request,
        "profile": profile,
        "failed_recommendations": failed_recommendations,
        "existing_tracks": [{"title": t.get("title"), "artist": t.get("artist")} for t in existing_tracks],
        "blacklist_tracks": profile.get("blacklist_tracks", []),
        "blacklist_source_ids": profile.get("blacklist_source_ids", []),
        "catalog_reference": profile.get("catalog_reference", {}),
        "task": f"继续补充 {count} 首新的真实歌曲候选，保持同一主题和情绪。",
        "rules": [
            "catalog_reference.tracks is a backend genre/facet catalog of real songs. Prefer these candidates when they fit the current theme.",
            "If you use a catalog_reference track, copy title and artist exactly.",
            "不要重复 existing_tracks。",
            "不要重复 failed_recommendations 中的歌曲。",
            "绝对不要推荐 blacklist_tracks 或 blacklist_source_ids 中的歌曲。",
            "failed_recommendations 里的 top_result_no_url_or_no_permission 表示带 Cookie 请求后没有拿到播放 URL，这些歌曲已经跳过，绝不能重复推荐。",
            "failed_recommendations 里的 trial_url_or_no_full_permission 表示只拿到试听片段或没有完整播放权限，这些歌曲已经跳过，绝不能重复推荐。",
            "不要推荐用户本地曲库里已经存在的歌曲，本地曲库只作为口味参考。",
            "请补充新的、不在用户曲库中的替代歌曲，风格和情绪贴近但曲目不同。",
            "可以推荐会员歌曲或热门歌曲，只要符合主题和用户偏好；不要推荐翻唱、伴奏、DJ 版、remix、播客音频、剪辑版。",
            "如果之前失败原因是 artist/title mismatch，换更明确的原曲歌名和歌手。",
            "如果之前失败原因是 no_url_or_no_permission，换一首同情绪且不重复的歌曲。",
            "不要把悲伤、sad、相似、类似、更伤心、换一首当作歌名。",
            "保持同一情绪方向，每首给出 title、artist、mood、tags、energy、role、reason。",
            "只输出 JSON，字段为 recommended_tracks。",
        ],
    }
    messages = [
        {"role": "system", "content": "你是专业私人音乐电台策展人。只输出严格 JSON，不要 Markdown。"},
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]
    try:
        raw_output = await _llm_completion(messages)
        parsed = _extract_json(raw_output)
        if not parsed:
            logger.warning("LLM supplemental JSON parse failed, raw output first 500 chars: %s", raw_output[:500])
            return {"source": "fallback", "fallback_reason": "invalid supplemental JSON", "recommended_tracks": []}
        normalized = _normalize_recommendations({"recommended_tracks": parsed.get("recommended_tracks") or []}, user_request, profile, 7)
        normalized["source"] = "llm"
        normalized["fallback_reason"] = None
        return normalized
    except Exception as exc:
        logger.warning("LLM supplemental recommendations failed: %s", exc)
        return {"source": "fallback", "fallback_reason": str(exc), "recommended_tracks": []}


# Normalize / matching helpers (no network I/O — keep sync)

def normalize_music_text(text: str) -> str:
    value = str(text or "").lower()
    value = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", value)
    value = re.sub(r"（[^）]*）|【[^】]*】", "", value)
    # 保留空格和分隔符，避免 "林俊杰,林宥嘉" → "林俊杰林宥嘉" 导致子串误匹配
    return "".join(char for char in value if char.isalnum() or "一" <= char <= "鿿" or char in " ,&,/、")


def _has_variant_word(text: str) -> bool:
    lowered = str(text or "").lower()
    normalized = normalize_music_text(text)
    return any(word.lower() in lowered or normalize_music_text(word) in normalized for word in VARIANT_WORDS)


def _strip_allowed_live_marker(text: str) -> str:
    value = normalize_music_text(text)
    for marker in ("liveversion", "live版", "live", "现场版", "现场"):
        normalized_marker = normalize_music_text(marker)
        if normalized_marker and value.endswith(normalized_marker):
            value = value[: -len(normalized_marker)]
    return value


def is_same_track(recommended: dict, netease_song: dict) -> tuple[bool, str]:
    rec_title = str(recommended.get("title") or "")
    rec_artist = str(recommended.get("artist") or "")
    actual_title = str(netease_song.get("title") or "")
    actual_artist = str(netease_song.get("artist") or "")

    rec_title_norm = _strip_allowed_live_marker(rec_title)
    actual_title_norm = _strip_allowed_live_marker(actual_title)
    rec_artist_norm = normalize_music_text(rec_artist)
    rec_artist_parts = [
        normalize_music_text(part)
        for part in re.split(r"[,，/、&]", rec_artist)
        if normalize_music_text(part)
    ]
    actual_artist_norm = normalize_music_text(actual_artist)

    if not rec_artist_parts or not any(part and part in actual_artist_norm for part in rec_artist_parts):
        return False, "artist_mismatch"
    if rec_artist_norm and rec_artist_norm in actual_title_norm and rec_artist_norm not in actual_artist_norm:
        return False, "suspicious_title"
    if _has_variant_word(actual_title) or _has_variant_word(actual_artist):
        return False, "cover_or_variant"
    # 精确标题匹配
    if rec_title_norm and rec_title_norm == actual_title_norm:
        return True, "exact_match"
    # 模糊标题匹配：网易云歌名常带后缀（"一直很安静 王贰浪版"→"一直很安静王贰浪版"）
    # 要求：推荐标题 ≥3 字且在真实标题中，且歌手严格匹配
    if rec_title_norm and len(rec_title_norm) >= 3 and rec_title_norm in actual_title_norm:
        return True, "title_contained"
    return False, "title_mismatch"
