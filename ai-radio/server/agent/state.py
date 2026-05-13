from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class AgentState:
    """Unified state for the radio host agent, shared across all tools."""

    # ── Request parameters (immutable per turn) ──
    user_request: str
    playlist_id: str | None = None
    current_episode_id: int | None = None
    current_song: dict | None = None
    next_song: dict | None = None
    exclude_source_ids: list[str] = field(default_factory=list)
    mode: Literal["new_episode", "interaction"] = "new_episode"
    episode_id: int | None = None

    # ── Context built by tools ──
    local_tracks: list[dict] = field(default_factory=list)
    blacklisted_tracks: list[dict] = field(default_factory=list)
    profile: dict = field(default_factory=dict)
    intent: dict = field(default_factory=dict)
    requested_artist: str | None = None
    requested_mood: dict = field(default_factory=dict)
    target_tags: list[str] = field(default_factory=list)
    reference_tracks: list[dict] = field(default_factory=list)
    catalog_reference: dict = field(default_factory=dict)

    # ── Recommendation accumulators ──
    llm_recommendations: list[dict] = field(default_factory=list)
    resolved_tracks: list[dict] = field(default_factory=list)
    selected_tracks: list[dict] = field(default_factory=list)
    failed_recommendations: list[dict] = field(default_factory=list)
    resolution_attempts: list[dict] = field(default_factory=list)
    final_validation: list[dict] = field(default_factory=list)
    rejected_tracks: list[dict] = field(default_factory=list)

    # ── Episode metadata ──
    episode_title: str | None = None
    episode_theme: str | None = None
    mood_curve: str | None = None
    host_script: dict = field(default_factory=dict)

    # ── Output ──
    segments: list[dict] = field(default_factory=list)
    final_response: dict | None = None

    # ── Loop control ──
    completed: bool = False
    iteration: int = 0
    max_iterations: int = 25


def state_summary(state: AgentState) -> dict:
    """Compact state representation injected to the orchestrator LLM each iteration."""
    return {
        "phase": "running",
        "iteration": state.iteration,
        "mode": state.mode,
        "profile_built": bool(state.profile),
        "intent_type": state.intent.get("intent_type") if state.intent else None,
        "requested_artist": state.requested_artist,
        "recommendations_count": len(state.llm_recommendations),
        "resolved_count": len(state.resolved_tracks),
        "selected_count": len(state.selected_tracks),
        "failed_count": len(state.failed_recommendations),
        "title_ready": state.episode_title is not None,
        "host_script_ready": bool(state.host_script),
        "segments_ready": len(state.segments) > 0,
        "episode_persisted": state.episode_id is not None,
        "completed": state.completed,
    }


STATE_FIELD_MAP: dict[str, list[str]] = {
    "build_profile": [
        "local_tracks", "blacklisted_tracks", "profile", "intent",
        "target_tags", "reference_tracks", "catalog_reference",
    ],
    "parse_intent": ["intent"],
    "generate_recommendations": ["llm_recommendations"],
    "resolve_to_netease": ["resolved_tracks", "failed_recommendations", "resolution_attempts"],
    "supplement_recommendations": ["llm_recommendations"],
    "filter_by_mood": ["resolved_tracks"],
    "filter_blacklisted": ["resolved_tracks"],
    "select_final_tracks": ["selected_tracks", "final_validation", "rejected_tracks"],
    "generate_title": ["episode_title", "episode_theme", "mood_curve"],
    "generate_host_script": ["host_script"],
    "synthesize_tts": ["segments"],
    "persist_episode": ["episode_id", "segments"],
    "discover_artist_tracks": ["resolved_tracks", "failed_recommendations"],
    "chat_reply": ["segments"],
    "interaction_reply": ["segments"],
    "discover_tracks": ["resolved_tracks"],
}


def apply_result(state: AgentState, tool_name: str, result: dict) -> AgentState:
    """Merge tool output dict into AgentState."""
    fields = STATE_FIELD_MAP.get(tool_name, [])
    for field in fields:
        if field in result:
            setattr(state, field, result[field])
    return state
