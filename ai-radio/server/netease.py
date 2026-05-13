from __future__ import annotations

import asyncio
import re

import httpx

from httpx_client import get_shared_client
from settings import get_settings

settings = get_settings()
NETEASE_CONNECT_TIMEOUT_SECONDS = 0.5
NETEASE_READ_TIMEOUT_SECONDS = 2.0
NETEASE_PROBE_WORKERS = 8


def mask_sensitive_text(text: str) -> str:
    """
    Hide cookies and common Netease auth tokens from logs, exceptions, and debug text.
    """
    masked = str(text or "")
    masked = re.sub(r"(?i)(cookie=)[^&\s]+", r"\1<hidden>", masked)
    masked = re.sub(r"(?i)(MUSIC_U=)[^;\s&]+", r"\1<hidden>", masked)
    masked = re.sub(r"(?i)(__csrf=)[^;\s&]+", r"\1<hidden>", masked)
    masked = re.sub(r"(?i)(NMTID=)[^;\s&]+", r"\1<hidden>", masked)
    return masked


class NeteaseServiceError(Exception):
    pass


LRC_PATTERN = re.compile(r"\[(\d{2}):(\d{2})(?:\.(\d{1,3}))?\](.*)")


async def _request_json(path: str, params: dict | None = None) -> dict:
    client = await get_shared_client()
    url = f"{settings.netease_base_url}{path}"
    request_params = dict(params or {})
    headers = {}
    request_cookie = request_params.pop("cookie", None) or settings.netease_cookie
    if request_cookie:
        headers["Cookie"] = request_cookie
    timeout = httpx.Timeout(
        connect=NETEASE_CONNECT_TIMEOUT_SECONDS,
        read=NETEASE_READ_TIMEOUT_SECONDS,
        write=3.0,
        pool=3.0,
    )
    try:
        response = await client.get(url, params=request_params, headers=headers, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except httpx.ConnectError as exc:
        raise NeteaseServiceError(
            f"NeteaseCloudMusicApi is not reachable at {settings.netease_base_url}. Start it before using music endpoints."
        ) from exc
    except httpx.TimeoutException as exc:
        raise NeteaseServiceError("NeteaseCloudMusicApi request timed out.") from exc
    except httpx.HTTPStatusError as exc:
        raise NeteaseServiceError(f"NeteaseCloudMusicApi request failed: {mask_sensitive_text(str(exc))}") from exc
    except ValueError as exc:
        raise NeteaseServiceError("NeteaseCloudMusicApi returned invalid JSON.") from exc


def _with_cookie(params: dict | None, cookie: str | None) -> dict | None:
    merged = dict(params or {})
    effective_cookie = cookie or settings.netease_cookie
    if effective_cookie:
        merged["cookie"] = effective_cookie
    return merged


def _parse_lrc(raw: str | None) -> list[dict]:
    if not raw:
        return []
    lines: list[dict] = []
    for row in raw.splitlines():
        match = LRC_PATTERN.match(row.strip())
        if not match:
            continue
        minutes, seconds, millis, text = match.groups()
        millis_value = int((millis or "0").ljust(3, "0")[:3])
        time_ms = (int(minutes) * 60 + int(seconds)) * 1000 + millis_value
        cleaned = text.strip()
        if cleaned:
            lines.append({"time_ms": time_ms, "text": cleaned})
    lines.sort(key=lambda item: item["time_ms"])
    return lines


def _parse_search_payload(payload: dict) -> list[dict]:
    songs = payload.get("result", {}).get("songs", []) or []
    results: list[dict] = []
    for song in songs:
        artists = song.get("artists") or song.get("ar") or []
        album = song.get("album") or song.get("al") or {}
        source_id = str(song.get("id") or "")
        if not source_id:
            continue
        artist_names = ", ".join(artist.get("name", "") for artist in artists if artist.get("name"))
        results.append(
            {
                "source": "netease",
                "source_id": source_id,
                "title": song.get("name", "Unknown Title"),
                "artist": artist_names or "Unknown Artist",
                "album": album.get("name"),
                "cover_url": album.get("picUrl"),
                "duration_ms": song.get("duration") or song.get("dt"),
            }
        )
    return results


def _url_entry_is_free_trial(entry: dict) -> bool:
    if entry.get("freeTrialInfo"):
        return True
    for key in ("freeTrialPrivilege", "freeTimeTrialPrivilege"):
        privilege = entry.get(key)
        if isinstance(privilege, dict) and (privilege.get("resConsumable") or privilege.get("userConsumable")):
            return True
    return False


async def _get_song_url_entry(song_id: str) -> dict:
    payload = await _request_json("/song/url", {"id": song_id, "br": 320000})
    entries = payload.get("data") or []
    return entries[0] if entries else {}


async def probe_song_playable(song_id: str) -> bool:
    result = await get_song_url(song_id)
    return bool(result.get("playable"))


async def _filter_library_allowed_results(results: list[dict], limit: int = 30) -> list[dict]:
    candidates = [item for item in results[:limit] if str(item.get("source_id") or "")]
    if not candidates:
        return []

    async def probe(item: dict) -> tuple[dict, bool]:
        return item, await is_song_allowed_for_library(str(item["source_id"]), expected_duration_ms=item.get("duration_ms"))

    probe_results = await asyncio.gather(*[probe(item) for item in candidates], return_exceptions=True)
    allowed: list[dict] = []
    probe_errors = 0
    for result in probe_results:
        if isinstance(result, BaseException):
            probe_errors += 1
            continue
        item, playable = result
        if playable:
            allowed.append(item)
    if not allowed and probe_errors > 0:
        return results[:limit]
    order = {str(item.get("source_id")): index for index, item in enumerate(results)}
    allowed.sort(key=lambda item: order.get(str(item.get("source_id")), 10_000))
    return allowed


async def search_tracks(query: str, probe_limit: int = 30) -> list[dict]:
    first_error: NeteaseServiceError | None = None
    try:
        payload = await _request_json("/search", {"keywords": query})
        results = await _filter_library_allowed_results(_parse_search_payload(payload), limit=probe_limit)
        if results:
            return results
    except NeteaseServiceError as exc:
        first_error = exc

    try:
        payload = await _request_json("/cloudsearch", {"keywords": query})
        return await _filter_library_allowed_results(_parse_search_payload(payload), limit=probe_limit)
    except NeteaseServiceError as exc:
        raise NeteaseServiceError(f"搜索暂时不可用，可以稍后重试或更换关键词。原始错误：{first_error or exc}") from exc


async def search_tracks_raw(query: str, limit: int = 10) -> list[dict]:
    payload = await _request_json("/search", {"keywords": query})
    results = _parse_search_payload(payload)
    if not results:
        payload = await _request_json("/cloudsearch", {"keywords": query})
        results = _parse_search_payload(payload)
    return results[:limit]


async def get_song_detail(song_id: str) -> dict:
    payload = await _request_json("/song/detail", {"ids": song_id})
    songs = payload.get("songs") or []
    if not songs:
        return {}
    song = songs[0]
    artists = song.get("ar") or song.get("artists") or []
    album = song.get("al") or song.get("album") or {}
    artist_names = ", ".join(artist.get("name", "") for artist in artists if artist.get("name"))
    return {
        "source": "netease",
        "source_id": str(song.get("id", song_id)),
        "title": song.get("name", "Unknown Title"),
        "artist": artist_names or "Unknown Artist",
        "album": album.get("name"),
        "cover_url": album.get("picUrl"),
        "duration_ms": song.get("dt") or song.get("duration"),
    }


async def get_song_lyrics(song_id: str) -> dict:
    if song_id.startswith("mock-"):
        return {"source_id": song_id, "available": False, "raw": None, "translated": None, "lines": []}
    payload = await _request_json("/lyric", {"id": song_id})
    if payload.get("nolyric") or payload.get("uncollected"):
        return {"source_id": song_id, "available": False, "raw": None, "translated": None, "lines": []}
    raw = payload.get("lrc", {}).get("lyric")
    translated = payload.get("tlyric", {}).get("lyric")
    lines = _parse_lrc(raw)
    return {
        "source_id": song_id,
        "available": bool(lines or raw),
        "raw": raw,
        "translated": translated,
        "lines": lines,
    }


async def get_song_lyric_raw(song_id: str) -> dict:
    if song_id.startswith("mock-"):
        return {"available": False, "lyric": "", "translated_lyric": "", "reason": "no_lyric"}
    try:
        payload = await _request_json("/lyric", {"id": song_id})
    except NeteaseServiceError:
        return {"available": False, "lyric": "", "translated_lyric": "", "reason": "api_error"}
    if payload.get("nolyric"):
        return {"available": False, "lyric": "", "translated_lyric": "", "reason": "no_lyric"}
    if payload.get("uncollected"):
        return {"available": False, "lyric": "", "translated_lyric": "", "reason": "uncollected"}
    lyric = payload.get("lrc", {}).get("lyric") or ""
    translated = payload.get("tlyric", {}).get("lyric") or ""
    if not lyric.strip():
        return {"available": False, "lyric": "", "translated_lyric": translated, "reason": "empty"}
    return {"available": True, "lyric": lyric, "translated_lyric": translated, "reason": "ok"}


async def get_playlist_detail(playlist_id: str) -> dict:
    return await _request_json("/playlist/detail", {"id": playlist_id})


async def get_playlist_tracks(playlist_id: str, cookie: str | None = None, limit: int = 200) -> list[dict]:
    payload = await _request_json(
        "/playlist/track/all",
        _with_cookie({"id": playlist_id, "limit": max(1, min(limit, 1000))}, cookie),
    )
    songs = payload.get("songs") or []
    results: list[dict] = []
    for song in songs:
        artists = song.get("ar") or song.get("artists") or []
        album = song.get("al") or song.get("album") or {}
        source_id = str(song.get("id") or "")
        if not source_id:
            continue
        artist_names = ", ".join(artist.get("name", "") for artist in artists if artist.get("name"))
        results.append(
            {
                "source": "netease",
                "source_id": source_id,
                "title": song.get("name", "Unknown Title"),
                "artist": artist_names or "Unknown Artist",
                "album": album.get("name"),
                "cover_url": album.get("picUrl"),
                "duration_ms": song.get("dt") or song.get("duration"),
            }
        )
    return results


async def create_qr_login() -> dict:
    key_payload = await _request_json("/login/qr/key")
    key = key_payload.get("data", {}).get("unikey")
    if not key:
        raise NeteaseServiceError("Failed to create Netease QR login key.")
    qr_payload = await _request_json("/login/qr/create", {"key": key, "qrimg": "true"})
    data = qr_payload.get("data", {})
    return {"key": key, "qr_url": data.get("qrurl"), "qr_image": data.get("qrimg")}


async def logout(cookie: str | None = None) -> dict:
    payload = await _request_json("/logout", _with_cookie({}, cookie))
    return {"code": payload.get("code", 200), "message": payload.get("message") or "Logged out from Netease."}


async def check_qr_login(key: str) -> dict:
    payload = await _request_json("/login/qr/check", {"key": key})
    return {"code": payload.get("code"), "message": payload.get("message"), "cookie_configured": bool(settings.netease_cookie)}


async def get_user_playlists(uid: str, cookie: str | None = None) -> list[dict]:
    payload = await _request_json("/user/playlist", _with_cookie({"uid": uid, "limit": 100}, cookie))
    playlists = payload.get("playlist") or []
    results: list[dict] = []
    for item in playlists:
        creator = item.get("creator") or {}
        results.append(
            {
                "id": str(item.get("id")),
                "name": item.get("name", "未命名歌单"),
                "track_count": item.get("trackCount", 0),
                "cover_img_url": item.get("coverImgUrl"),
                "creator_id": creator.get("userId"),
            }
        )
    return results


def detect_trial_play_url(song_url_data: dict, expected_duration_ms: int | None = None) -> dict:
    """
    Detect whether a Netease song URL points to a short trial clip instead of full playback.
    """
    url = song_url_data.get("url")
    meta = {
        "id": song_url_data.get("id"),
        "br": song_url_data.get("br"),
        "size": song_url_data.get("size"),
        "time": song_url_data.get("time"),
        "fee": song_url_data.get("fee"),
        "payed": song_url_data.get("payed"),
        "flag": song_url_data.get("flag"),
        "level": song_url_data.get("level"),
        "encodeType": song_url_data.get("encodeType"),
        "freeTrialInfo": song_url_data.get("freeTrialInfo"),
        "freeTrialPrivilege": song_url_data.get("freeTrialPrivilege"),
        "code": song_url_data.get("code"),
    }
    if not url:
        return {"playable": False, "is_trial": False, "possible_trial": False, "reason": "no_url", "meta": meta}

    is_trial = _url_entry_is_free_trial(song_url_data)
    possible_trial = False
    time_ms = song_url_data.get("time")
    if isinstance(time_ms, (int, float)):
        if expected_duration_ms and time_ms < expected_duration_ms * 0.7:
            is_trial = True
        elif not expected_duration_ms and time_ms <= 90000:
            possible_trial = True

    if is_trial:
        return {"playable": False, "is_trial": True, "possible_trial": True, "reason": "trial_url", "meta": meta}
    if possible_trial:
        return {
            "playable": False,
            "is_trial": False,
            "possible_trial": True,
            "reason": "possible_trial_short_duration",
            "meta": meta,
        }
    return {"playable": True, "is_trial": False, "possible_trial": False, "reason": "ok_full_url", "meta": meta}


async def get_song_url(song_id: str, expected_duration_ms: int | None = None) -> dict:
    if song_id.startswith("mock-"):
        return {
            "source_id": song_id,
            "playable": False,
            "url": None,
            "is_trial": False,
            "possible_trial": False,
            "reason": "no_url",
            "message": "This is a mock track placeholder and does not have a playable URL.",
            "meta": {},
        }

    entry = await _get_song_url_entry(song_id)
    trial = detect_trial_play_url(entry, expected_duration_ms=expected_duration_ms)
    playable = bool(trial["playable"])
    return {
        "source_id": song_id,
        "playable": playable,
        "url": entry.get("url") if playable else None,
        "is_trial": trial["is_trial"],
        "possible_trial": trial["possible_trial"],
        "reason": trial["reason"],
        "message": None if playable else trial["reason"],
        "meta": trial["meta"],
    }


async def is_song_allowed_for_library(song_id: str, expected_duration_ms: int | None = None) -> bool:
    result = await get_song_url(song_id, expected_duration_ms=expected_duration_ms)
    return bool(result.get("playable"))


async def get_login_status(cookie: str | None = None) -> dict:
    if not (cookie or settings.netease_cookie):
        return {
            "has_cookie": False,
            "cookie_length": 0,
            "logged_in": False,
            "reason": "NETEASE_COOKIE not configured",
            "raw_available": False,
        }
    payload = await _request_json("/login/status", _with_cookie({}, cookie))
    data = payload.get("data") or {}
    account = data.get("account") or {}
    profile = data.get("profile") or {}
    user_id = account.get("id") or profile.get("userId")
    is_anonymous = bool(account.get("anonimousUser") or account.get("anonymousUser"))
    logged_in = bool(user_id) and not is_anonymous
    if not logged_in:
        return {
            "has_cookie": True,
            "cookie_length": len(cookie or settings.netease_cookie or ""),
            "logged_in": False,
            "reason": "cookie_invalid_or_expired",
            "raw_available": bool(data),
        }
    return {
        "has_cookie": True,
        "cookie_length": len(cookie or settings.netease_cookie or ""),
        "logged_in": True,
        "nickname": profile.get("nickname") or account.get("userName"),
        "user_id": user_id,
        "vip_type": profile.get("vipType") or account.get("vipType"),
        "vip_type_version": profile.get("viptypeVersion") or profile.get("vipTypeVersion"),
        "raw_available": True,
    }
