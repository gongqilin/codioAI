"""
Tool definitions and implementations for the radio host agent.

Each tool wraps an existing function from the backend modules, preserving
the carefully tuned prompts and temperatures of the original sub-tasks.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from helpers import (
    discover_artist_tracks_from_netease,
    filter_blacklisted_tracks,
    get_tts_provider_safe,
    select_final_tracks,
    synthesize_host_audio,
    build_segments,
    persist_episode_shell,
    persist_episode_segments,
    list_library_tracks,
    list_blacklisted_tracks,
    blacklist_prompt_items,
    blacklist_source_ids,
    mark_library_membership,
    extract_requested_artist,
    fetch_recent_episode_source_ids,
)
from intent import parse_user_radio_intent
from llm_host import generate_host_script, generate_chat_reply, generate_interaction_reply
from llm_recommender import (
    generate_episode_title_from_tracks,
    generate_llm_supplemental_recommendations,
    generate_llm_track_recommendations,
    resolve_llm_recommendations_to_netease,
)
from mood_filter import filter_tracks_by_mood, infer_requested_mood, score_mood_match
from music_catalog import build_catalog_reference
from profile import build_user_music_profile
from tagging import infer_target_tags, select_reference_tracks_for_request

from agent.state import AgentState

logger = logging.getLogger(__name__)

# ── JSON Schemas for the LLM ──────────────────────────────────────────

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "build_profile",
            "description": "Fetch user library, blacklist, build taste profile, infer tags/emotions, select reference tracks, and build a catalog. Call this FIRST to understand the user's music preferences.",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_request": {"type": "string", "description": "The user's request text"},
                    "playlist_id": {"type": "string", "description": "Optional playlist ID to scope the library", "nullable": True},
                },
                "required": ["user_request"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "parse_intent",
            "description": "Parse user intent: mood direction, scene, whether it's casual chat or a request for new songs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_request": {"type": "string", "description": "The user's request text"},
                },
                "required": ["user_request"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_recommendations",
            "description": "Call the LLM recommender (tuned prompt at temp=0.9) to get song title+artist recommendations matching the user request and profile. Call AFTER build_profile and parse_intent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "episode_size": {"type": "integer", "description": "Number of tracks to target", "default": 7},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "supplement_recommendations",
            "description": "When many recommendations failed to resolve (no playable URL), generate alternative recommendations using the tuned LLM recommender.",
            "parameters": {
                "type": "object",
                "properties": {
                    "count": {"type": "integer", "description": "Number of supplemental candidates", "default": 10},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_to_netease",
            "description": "Search each LLM-recommended track on Netease, verify it exists, probe playability, and return resolved tracks with URLs.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "discover_artist_tracks",
            "description": "When the user names a specific artist, search Netease directly for that artist's tracks and probe playability.",
            "parameters": {
                "type": "object",
                "properties": {
                    "artist": {"type": "string", "description": "Artist name to search for"},
                },
                "required": ["artist"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "filter_by_mood",
            "description": "Apply mood/emotion-based filtering to resolved tracks. Removes tracks that don't match the requested emotional tone.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "filter_blacklisted",
            "description": "Remove any tracks that are in the user's blacklist.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "select_final_tracks",
            "description": "Apply all validation gates: dedup, blacklist, playback URL check, library limits, and fallback filling. Produces the final ordered track list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_size": {"type": "integer", "description": "Desired track count", "default": 7},
                    "allow_library_tracks": {"type": "boolean", "description": "Allow local library tracks as fillers", "default": False},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_title",
            "description": "Generate an episode title and theme based on the selected tracks (tuned prompt at temp=0.9).",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_host_script",
            "description": "Generate the host's opening, bridges between songs, and ending (tuned prompt at temp=0.82). Must be called after tracks and title are ready.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "synthesize_tts",
            "description": "Synthesize TTS audio for a host text segment. Must be called with the exact segment text and index.",
            "parameters": {
                "type": "object",
                "properties": {
                    "episode_id": {"type": "integer", "description": "Episode ID"},
                    "host_text": {"type": "string", "description": "The host text to synthesize"},
                    "segment_index": {"type": "integer", "description": "Segment index for the audio file name"},
                },
                "required": ["episode_id", "host_text", "segment_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "persist_episode",
            "description": "Save the episode shell and all segments to the database.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Episode title"},
                    "theme": {"type": "string", "description": "Episode theme"},
                    "user_request": {"type": "string", "description": "Original user request"},
                },
                "required": ["title", "theme", "user_request"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "chat_reply",
            "description": "Generate a casual chat reply from the host (tuned prompt at temp=0.82). Use this when the user is just chatting, not requesting music changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "The user's message"},
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "interaction_reply",
            "description": "Generate a reply when inserting a new song into the current queue. Explains why the recommended song fits (tuned prompt at temp=0.82).",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "The user's message"},
                },
                "required": ["message"],
            },
        },
    },
]

# ── Tool implementations ──────────────────────────────────────────────


async def _tool_build_profile(state: AgentState, **kwargs: Any) -> dict:
    local_tracks = list_library_tracks(limit=500)
    blacklisted = list_blacklisted_tracks(limit=500)
    profile = build_user_music_profile(local_tracks)
    profile["recent_source_ids"] = fetch_recent_episode_source_ids()
    profile["active_request"] = state.user_request
    profile["library_tracks_sample"] = local_tracks[:24]
    profile["blacklist_tracks"] = blacklist_prompt_items(blacklisted)
    profile["blacklist_source_ids"] = sorted(blacklist_source_ids(blacklisted))
    intent = parse_user_radio_intent(state.user_request)
    target_tags = infer_target_tags(state.user_request, profile)
    reference_tracks = select_reference_tracks_for_request(state.user_request, local_tracks, limit=8)
    profile["target_tags"] = target_tags
    profile["reference_tracks"] = reference_tracks
    catalog = build_catalog_reference(state.user_request, profile, intent)
    profile["catalog_reference"] = catalog
    return {
        "local_tracks": local_tracks,
        "blacklisted_tracks": blacklisted,
        "profile": profile,
        "intent": intent,
        "target_tags": target_tags,
        "reference_tracks": reference_tracks,
        "catalog_reference": catalog,
    }


async def _tool_parse_intent(state: AgentState, **kwargs: Any) -> dict:
    return {"intent": parse_user_radio_intent(state.user_request)}


async def _tool_generate_recommendations(state: AgentState, **kwargs: Any) -> dict:
    episode_size = kwargs.get("episode_size", 7)
    result = await generate_llm_track_recommendations(
        user_request=state.user_request,
        profile=state.profile,
        current_episode=None,
        recent_tracks=[],
        episode_size=episode_size,
    )
    return {"llm_recommendations": result.get("recommended_tracks", [])}


async def _tool_supplement_recommendations(state: AgentState, **kwargs: Any) -> dict:
    count = kwargs.get("count", 10)
    result = await generate_llm_supplemental_recommendations(
        user_request=state.user_request,
        profile=state.profile,
        failed_recommendations=state.failed_recommendations,
        existing_tracks=state.resolved_tracks,
        count=count,
    )
    return {"llm_recommendations": result.get("recommended_tracks", [])}


async def _tool_resolve_to_netease(state: AgentState, **kwargs: Any) -> dict:
    resolved, failed, attempts = await resolve_llm_recommendations_to_netease(
        state.llm_recommendations
    )
    return {
        "resolved_tracks": resolved,
        "failed_recommendations": failed,
        "resolution_attempts": attempts,
    }


async def _tool_discover_artist_tracks(state: AgentState, **kwargs: Any) -> dict:
    artist = kwargs.get("artist", state.requested_artist or "")
    tracks, failures = await discover_artist_tracks_from_netease(artist)
    return {
        "resolved_tracks": tracks,
        "failed_recommendations": failures,
    }


async def _tool_filter_by_mood(state: AgentState, **kwargs: Any) -> dict:
    mood = infer_requested_mood(state.user_request)
    filtered = filter_tracks_by_mood(state.resolved_tracks, mood)
    return {"resolved_tracks": filtered}


async def _tool_filter_blacklisted(state: AgentState, **kwargs: Any) -> dict:
    filtered = filter_blacklisted_tracks(state.resolved_tracks, state.blacklisted_tracks)
    return {"resolved_tracks": filtered}


async def _tool_select_final_tracks(state: AgentState, **kwargs: Any) -> dict:
    target_size = kwargs.get("target_size", 7)
    allow_library = kwargs.get("allow_library_tracks", False)
    selected, validation, rejected, debug = select_final_tracks(
        state.resolved_tracks,
        state.local_tracks,
        target_size=target_size,
        allow_library_tracks=allow_library,
        blacklist_tracks=state.blacklisted_tracks,
    )
    return {
        "selected_tracks": selected,
        "final_validation": validation,
        "rejected_tracks": rejected,
    }


async def _tool_generate_title(state: AgentState, **kwargs: Any) -> dict:
    result = await generate_episode_title_from_tracks(
        state.user_request, state.profile, state.selected_tracks
    )
    return {
        "episode_title": result.get("episode_title"),
        "episode_theme": result.get("theme"),
        "mood_curve": result.get("mood_curve"),
    }


async def _tool_generate_host_script(state: AgentState, **kwargs: Any) -> dict:
    script = await generate_host_script(
        episode_title=state.episode_title or "",
        theme=state.episode_theme or "",
        user_request=state.user_request,
        profile=state.profile,
        tracks=state.selected_tracks,
        intent=state.intent,
    )
    return {"host_script": script}


async def _tool_synthesize_tts(state: AgentState, **kwargs: Any) -> dict:
    episode_id = kwargs.get("episode_id", state.episode_id)
    host_text = kwargs.get("host_text", "")
    segment_index = kwargs.get("segment_index", 0)
    if not episode_id or not host_text:
        return {"segments": state.segments}
    audio_url = await synthesize_host_audio(
        get_tts_provider_safe(), host_text, episode_id, segment_index
    )
    return {"segments": state.segments}  # segments are rebuilt in persist


async def _tool_persist_episode(state: AgentState, **kwargs: Any) -> dict:
    title = kwargs.get("title", state.episode_title or "未命名节目")
    theme = kwargs.get("theme", state.episode_theme or "")
    user_req = kwargs.get("user_request", state.user_request)

    # Build segments from selected tracks + host script
    segments = await build_segments(
        0,  # placeholder, real episode_id set after shell
        state.selected_tracks,
        state.host_script,
        synthesize_first_host_only=True,
    )

    # Persist shell first to get an ID
    from llm_host import HOST_STYLE
    episode_id = persist_episode_shell(title, theme, user_req, HOST_STYLE)

    # Rebuild segments with real episode_id
    segments = await build_segments(
        episode_id,
        state.selected_tracks,
        state.host_script,
        synthesize_first_host_only=True,
    )
    persist_episode_segments(episode_id, segments)

    return {"episode_id": episode_id, "segments": segments}


async def _tool_chat_reply(state: AgentState, **kwargs: Any) -> dict:
    from helpers import host_segment
    message = kwargs.get("message", state.user_request)
    profile = state.profile or build_user_music_profile(list_library_tracks(limit=500))
    text = await generate_chat_reply(
        user_text=message,
        profile=profile,
        current_track=state.current_song,
        next_track=state.next_song,
        current_episode={"episode_id": state.current_episode_id} if state.current_episode_id else None,
        recent_tracks=[],
    )
    segment = host_segment(0, text, None)
    return {"segments": [segment]}


async def _tool_interaction_reply(state: AgentState, **kwargs: Any) -> dict:
    from helpers import host_segment
    message = kwargs.get("message", state.user_request)
    text = await generate_interaction_reply(
        user_text=message,
        intent=state.intent,
        current_track=state.current_song,
        next_track=state.resolved_tracks[0] if state.resolved_tracks else None,
        profile=state.profile,
    )
    segment = host_segment(0, text, None)
    return {"segments": [segment]}


# ── Dispatch map ──────────────────────────────────────────────────────

TOOL_DISPATCH: dict[str, Callable] = {
    "build_profile": _tool_build_profile,
    "parse_intent": _tool_parse_intent,
    "generate_recommendations": _tool_generate_recommendations,
    "supplement_recommendations": _tool_supplement_recommendations,
    "resolve_to_netease": _tool_resolve_to_netease,
    "discover_artist_tracks": _tool_discover_artist_tracks,
    "filter_by_mood": _tool_filter_by_mood,
    "filter_blacklisted": _tool_filter_blacklisted,
    "select_final_tracks": _tool_select_final_tracks,
    "generate_title": _tool_generate_title,
    "generate_host_script": _tool_generate_host_script,
    "synthesize_tts": _tool_synthesize_tts,
    "persist_episode": _tool_persist_episode,
    "chat_reply": _tool_chat_reply,
    "interaction_reply": _tool_interaction_reply,
}
