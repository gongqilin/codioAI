from __future__ import annotations

import re
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from db import get_connection, row_to_dict
from httpx_client import close_shared_client, get_shared_client
from init_db import init_db
from netease import (
    NeteaseServiceError,
    get_playlist_detail,
    get_playlist_tracks,
    get_login_status,
    get_song_detail,
    get_song_lyric_raw,
    get_song_lyrics,
    get_song_url,
    is_song_allowed_for_library,
    search_tracks,
)
from helpers import cleanup_episode_assets, cleanup_old_tts_files
from profile import invalidate_profile_cache
from agent import AgentRadioHost
from radio import (
    append_interaction,
    generate_episode,
    generate_interaction_update,
    list_library_tracks,
    synthesize_host_segment_audio,
)
from schemas import (
    EpisodeResponse,
    FeedbackCreate,
    GenerateRadioRequest,
    HostAudioRequest,
    HostAudioResponse,
    LyricsResponse,
    MessageResponse,
    MusicSearchItem,
    PlaylistImportResponse,
    PlaylistSummary,
    RadioChatRequest,
    RadioChatResponse,
    SongUrlResponse,
    Track,
    TrackBlacklistCreate,
    TrackBlacklistItem,
    TrackCreate,
)
from settings import get_settings


settings = get_settings()
PLAYLIST_ID_PATTERN = re.compile(r"(?:playlist\?id=|playlist/)(\d+)|^(\d+)$")

agent_host = AgentRadioHost()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    settings.ensure_directories()
    cleanup_old_tts_files(max_age_hours=24)
    yield
    await close_shared_client()


app = FastAPI(title="AI Radio MVP API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:3001"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount(settings.tts_public_mount, StaticFiles(directory=settings.tts_dir), name="tts")


def _track_from_row(row) -> dict:
    item = row_to_dict(row) or {}
    if "playable" in item:
        item["playable"] = bool(item["playable"])
    return item


def _extract_playlist_id(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise HTTPException(status_code=400, detail="请输入公开歌单链接或歌单 ID。")
    match = PLAYLIST_ID_PATTERN.search(value)
    if not match:
        raise HTTPException(status_code=400, detail="无法从输入内容中解析出有效的网易云歌单 ID。")
    return next(group for group in match.groups() if group)


def _delete_track_by_id(track_id: int) -> None:
    connection = get_connection()
    try:
        connection.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        connection.commit()
    finally:
        connection.close()


async def _upsert_track(track: dict, playlist_id: str | None = None, probe_playable_now: bool = True) -> tuple[bool, dict | None]:
    connection = get_connection()
    try:
        existing = connection.execute(
            """
            SELECT id, source, source_id, title, artist, album, cover_url, duration_ms, tags, mood,
                   language, energy, familiarity, playable, created_at
            FROM tracks
            WHERE source = ? AND source_id = ?
            """,
            (track["source"], track["source_id"]),
        ).fetchone()

        playlist_tag = f"playlist:{playlist_id}" if playlist_id else None
        playlist_source_tag = "source:playlist" if playlist_id else None

        playable = True
        if probe_playable_now and track["source"] == "netease":
            try:
                playable = await is_song_allowed_for_library(track["source_id"])
            except NeteaseServiceError:
                playable = True

        if not playable:
            if existing:
                existing_dict = _track_from_row(existing)
                _delete_track_by_id(int(existing_dict["id"]))
            return False, None

        if existing:
            existing_dict = _track_from_row(existing)
            tag_set = {item for item in (existing_dict.get("tags") or "").split(",") if item}
            if playlist_tag:
                tag_set.add(playlist_tag)
            if playlist_source_tag:
                tag_set.add(playlist_source_tag)
            merged_tags = ",".join(sorted(tag_set)) or None
            connection.execute(
                """
                UPDATE tracks
                SET title = ?, artist = ?, album = ?, cover_url = ?, duration_ms = ?, tags = ?, playable = 1
                WHERE id = ?
                """,
                (
                    track["title"],
                    track["artist"],
                    track.get("album"),
                    track.get("cover_url"),
                    track.get("duration_ms"),
                    merged_tags,
                    existing_dict["id"],
                ),
            )
            connection.commit()
            row = connection.execute(
                """
                SELECT id, source, source_id, title, artist, album, cover_url, duration_ms, tags, mood,
                       language, energy, familiarity, playable, created_at
                FROM tracks
                WHERE id = ?
                """,
                (existing_dict["id"],),
            ).fetchone()
            return False, _track_from_row(row)

        tags = [tag for tag in (playlist_source_tag, playlist_tag) if tag]
        cursor = connection.execute(
            """
            INSERT INTO tracks (
                source, source_id, title, artist, album, cover_url, duration_ms, tags, mood,
                language, energy, familiarity, playable
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                track["source"],
                track["source_id"],
                track["title"],
                track["artist"],
                track.get("album"),
                track.get("cover_url"),
                track.get("duration_ms"),
                ",".join(tags) or None,
                None,
                None,
                None,
                0.5,
            ),
        )
        connection.commit()
        row = connection.execute(
            """
            SELECT id, source, source_id, title, artist, album, cover_url, duration_ms, tags, mood,
                   language, energy, familiarity, playable, created_at
            FROM tracks
            WHERE id = ?
            """,
            (cursor.lastrowid,),
        ).fetchone()
        return True, _track_from_row(row)
    finally:
        connection.close()


@app.get("/")
def health() -> dict:
    return {
        "status": "ok",
        "service": "ai-radio-api",
        "netease_base_url": settings.netease_base_url,
        "llm_provider": settings.llm_provider,
        "tts_provider": settings.tts_provider,
    }


@app.get("/api/tracks", response_model=list[Track])
def list_tracks():
    return list_library_tracks(limit=500)


@app.post("/api/tracks", response_model=Track)
async def create_track(payload: TrackCreate):
    _, row = await _upsert_track(
        {
            "source": payload.source,
            "source_id": payload.source_id,
            "title": payload.title,
            "artist": payload.artist,
            "album": payload.album,
            "cover_url": payload.cover_url,
            "duration_ms": payload.duration_ms,
        },
        probe_playable_now=True,
    )
    if row is None:
        raise HTTPException(status_code=400, detail="这首歌当前不可入库：带 Cookie 请求后没有拿到播放 URL。")
    connection = get_connection()
    try:
        connection.execute(
            "DELETE FROM track_blacklist WHERE source = ? AND source_id = ?",
            (payload.source, payload.source_id),
        )
        connection.commit()
    finally:
        connection.close()
    invalidate_profile_cache()
    return row


@app.get("/api/tracks/blacklist", response_model=list[TrackBlacklistItem])
def list_track_blacklist():
    connection = get_connection()
    try:
        rows = connection.execute(
            """
            SELECT id, source, source_id, title, artist, album, cover_url, duration_ms, reason, created_at
            FROM track_blacklist
            ORDER BY created_at DESC, id DESC
            LIMIT 500
            """
        ).fetchall()
        return [_track_from_row(row) for row in rows]
    finally:
        connection.close()


@app.post("/api/tracks/blacklist", response_model=TrackBlacklistItem)
def create_track_blacklist(payload: TrackBlacklistCreate):
    connection = get_connection()
    try:
        cursor = connection.execute(
            """
            INSERT INTO track_blacklist (
                source, source_id, title, artist, album, cover_url, duration_ms, reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, source_id) DO UPDATE SET
                title = excluded.title,
                artist = excluded.artist,
                album = excluded.album,
                cover_url = excluded.cover_url,
                duration_ms = excluded.duration_ms,
                reason = COALESCE(excluded.reason, track_blacklist.reason)
            """,
            (
                payload.source,
                payload.source_id,
                payload.title,
                payload.artist,
                payload.album,
                payload.cover_url,
                payload.duration_ms,
                payload.reason,
            ),
        )
        connection.execute(
            "DELETE FROM tracks WHERE source = ? AND source_id = ?",
            (payload.source, payload.source_id),
        )
        connection.commit()
        row_id = cursor.lastrowid
        row = connection.execute(
            """
            SELECT id, source, source_id, title, artist, album, cover_url, duration_ms, reason, created_at
            FROM track_blacklist
            WHERE id = ? OR (source = ? AND source_id = ?)
            ORDER BY id DESC
            LIMIT 1
            """,
            (row_id, payload.source, payload.source_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=500, detail="黑名单写入失败。")
        invalidate_profile_cache()
        return _track_from_row(row)
    finally:
        connection.close()


@app.delete("/api/tracks/{track_id}", response_model=MessageResponse)
def delete_track(track_id: int):
    connection = get_connection()
    try:
        cursor = connection.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        connection.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="未找到这首歌。")
        invalidate_profile_cache()
        return {"message": "已从本地曲库移除。"}
    finally:
        connection.close()


@app.get("/api/music/search", response_model=list[MusicSearchItem])
async def music_search(q: str = Query(min_length=1, max_length=100)):
    try:
        return await search_tracks(q)
    except NeteaseServiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/music/song-detail/{song_id}", response_model=MusicSearchItem)
async def music_song_detail(song_id: str):
    try:
        detail = await get_song_detail(song_id)
    except NeteaseServiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not detail:
        raise HTTPException(status_code=404, detail="未找到歌曲详情。")
    return detail


@app.get("/api/music/image")
async def music_image_proxy(url: str = Query(min_length=1)):
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Invalid image URL.")
    client = await get_shared_client()
    try:
        response = await client.get(url)
        response.raise_for_status()
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail=f"专辑封面加载失败：{exc}") from exc
    return Response(content=response.content, media_type=response.headers.get("content-type", "image/jpeg"))


@app.get("/api/music/song-url/{song_id}", response_model=SongUrlResponse)
async def music_song_url(song_id: str):
    try:
        return await get_song_url(song_id)
    except NeteaseServiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/music/login-status")
async def music_login_status():
    try:
        return await get_login_status()
    except NeteaseServiceError as exc:
        return {
            "has_cookie": bool(settings.netease_cookie),
            "logged_in": False,
            "reason": "cookie_invalid_or_expired",
            "raw_available": False,
            "error": str(exc),
        }


@app.get("/api/music/lyrics/{song_id}", response_model=LyricsResponse)
async def music_song_lyrics(song_id: str):
    try:
        return await get_song_lyrics(song_id)
    except NeteaseServiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/music/lyric/{song_id}")
async def music_song_lyric_raw(song_id: str):
    return await get_song_lyric_raw(song_id)


@app.get("/api/music/playlist/{playlist_id}", response_model=PlaylistSummary)
async def music_playlist_detail(playlist_id: str):
    try:
        detail = await get_playlist_detail(playlist_id)
    except NeteaseServiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    playlist = detail.get("playlist") or {}
    creator = playlist.get("creator") or {}
    return {
        "id": str(playlist.get("id") or playlist_id),
        "name": playlist.get("name", "未命名歌单"),
        "track_count": playlist.get("trackCount", 0),
        "cover_img_url": playlist.get("coverImgUrl"),
        "creator_id": creator.get("userId"),
    }


@app.post("/api/music/playlists/import", response_model=PlaylistImportResponse)
async def music_playlist_import(playlist_input: str = Query(min_length=1)):
    playlist_id = _extract_playlist_id(playlist_input)
    try:
        tracks = await get_playlist_tracks(playlist_id, cookie=None, limit=500)
    except NeteaseServiceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    imported_count = 0
    skipped_count = 0
    for track in tracks:
        created, row = await _upsert_track(track, playlist_id=playlist_id, probe_playable_now=True)
        if row is None:
            skipped_count += 1
        elif created:
            imported_count += 1
        else:
            skipped_count += 1
    invalidate_profile_cache()
    return {"playlist_id": playlist_id, "imported_count": imported_count, "skipped_count": skipped_count}



@app.post("/api/radio/generate")
async def radio_generate(payload: GenerateRadioRequest):
    try:
        playlist_id = _extract_playlist_id(payload.playlist_id) if payload.playlist_id else None
        if payload.mode == "agent":
            return await agent_host.generate(
                user_request=payload.user_request,
                playlist_id=playlist_id,
            )
        if payload.mode == "interaction":
            return await generate_interaction_update(
                user_request=payload.user_request,
                current_episode_id=payload.current_episode_id,
                playlist_id=playlist_id,
                current_track=payload.current_track,
                recent_tracks=payload.recent_tracks,
            )
        return await generate_episode(payload.user_request, playlist_id=playlist_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成电台失败：{exc}") from exc


@app.post("/api/radio/episodes/{episode_id}/chat", response_model=RadioChatResponse)
async def radio_chat(episode_id: int, payload: RadioChatRequest):
    try:
        playlist_id = _extract_playlist_id(payload.playlist_id) if payload.playlist_id else None
        return await append_interaction(
            episode_id=episode_id,
            message=payload.message,
            playlist_id=playlist_id,
            exclude_source_ids=payload.exclude_source_ids,
            current_song=payload.current_song,
            next_song=payload.next_song,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"追加电台互动失败：{exc}") from exc


@app.post("/api/radio/episodes/{episode_id}/host-audio", response_model=HostAudioResponse)
async def radio_host_audio(episode_id: int, payload: HostAudioRequest):
    try:
        return await synthesize_host_segment_audio(episode_id=episode_id, segment_index=payload.segment_index)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成串词音频失败：{exc}") from exc


@app.delete("/api/radio/episodes/{episode_id}/assets", response_model=MessageResponse)
def radio_cleanup_assets(episode_id: int):
    deleted_count = cleanup_episode_assets(episode_id)
    return {"message": f"已清理 {deleted_count} 个主持人音频文件。"}


@app.delete("/api/tts/episode/{episode_id}", response_model=MessageResponse)
def tts_cleanup_episode(episode_id: int):
    deleted_count = cleanup_episode_assets(episode_id)
    return {"message": f"已清理 {deleted_count} 个主持人音频文件。"}


@app.post("/api/feedback", response_model=MessageResponse)
def create_feedback(payload: FeedbackCreate):
    connection = get_connection()
    try:
        connection.execute(
            "INSERT INTO feedback (episode_id, track_id, feedback_type) VALUES (?, ?, ?)",
            (payload.episode_id, payload.track_id, payload.feedback_type),
        )
        connection.commit()
        return {"message": "反馈已保存。"}
    finally:
        connection.close()
