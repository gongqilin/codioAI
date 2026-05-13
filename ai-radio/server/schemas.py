from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from typing import Any


FeedbackType = Literal[
    "like",
    "skip",
    "too_familiar",
    "too_strange",
    "wrong_mood",
    "more_like_this",
]


class TrackCreate(BaseModel):
    source: str = "netease"
    source_id: str
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    duration_ms: int | None = None
    tags: str | None = None
    mood: str | None = None
    language: str | None = None
    energy: float | None = None
    familiarity: float = 0.5
    playable: bool = True


class Track(BaseModel):
    id: int
    source: str
    source_id: str
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    duration_ms: int | None = None
    tags: str | None = None
    mood: str | None = None
    language: str | None = None
    energy: float | None = None
    familiarity: float = 0.5
    playable: bool = True
    created_at: datetime | str | None = None


class TrackBlacklistCreate(BaseModel):
    source: str = "netease"
    source_id: str
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    duration_ms: int | None = None
    reason: str | None = None


class TrackBlacklistItem(BaseModel):
    id: int
    source: str
    source_id: str
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    duration_ms: int | None = None
    reason: str | None = None
    created_at: datetime | str | None = None


class MusicSearchItem(BaseModel):
    source: str = "netease"
    source_id: str
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    duration_ms: int | None = None


class SongUrlResponse(BaseModel):
    source_id: str
    playable: bool
    url: str | None = None
    reason: str | None = None
    message: str | None = None
    is_trial: bool = False
    possible_trial: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)


class LyricsLine(BaseModel):
    time_ms: int
    text: str


class LyricsResponse(BaseModel):
    source_id: str
    available: bool
    raw: str | None = None
    translated: str | None = None
    lines: list[LyricsLine] = Field(default_factory=list)


class GenerateRadioRequest(BaseModel):
    user_request: str = Field(min_length=1, max_length=200)
    playlist_id: str | None = None
    mode: Literal["new_episode", "interaction", "agent"] | None = None
    current_track: dict | None = None
    recent_tracks: list[dict] = Field(default_factory=list)
    current_episode_id: int | None = None


class RadioChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=200)
    playlist_id: str | None = None
    exclude_source_ids: list[str] = Field(default_factory=list)
    current_song: dict | None = None
    next_song: dict | None = None


class HostAudioRequest(BaseModel):
    segment_index: int = Field(ge=0)


class HostSegmentResponse(BaseModel):
    type: Literal["host"]
    text: str
    audio_url: str | None = None


class SongSegmentResponse(BaseModel):
    type: Literal["song"]
    track_id: int | None = None
    source_id: str
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    duration_ms: int | None = None
    reason: str | None = None
    role: str | None = None
    mood: str | list[str] | None = None
    tags: str | list[str] | None = None
    energy: float | None = None
    mood_match_score: float | None = None
    mood_filter_reason: str | None = None


class EpisodeResponse(BaseModel):
    episode_id: int
    title: str
    theme: str
    host_style: str
    segments: list[HostSegmentResponse | SongSegmentResponse]
    debug: dict | None = None


class RadioChatResponse(BaseModel):
    type: str | None = None
    reply: str | None = None
    segments: list[HostSegmentResponse | SongSegmentResponse]
    debug: dict | None = None


class HostAudioResponse(BaseModel):
    audio_url: str | None = None


class FeedbackCreate(BaseModel):
    episode_id: int | None = None
    track_id: int | None = None
    feedback_type: FeedbackType


class MessageResponse(BaseModel):
    message: str


class PlaylistSummary(BaseModel):
    id: str
    name: str
    track_count: int = 0
    cover_img_url: str | None = None
    creator_id: int | None = None


class PlaylistImportResponse(BaseModel):
    playlist_id: str
    imported_count: int
    skipped_count: int
