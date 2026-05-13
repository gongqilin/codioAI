"""
Radio Host Agent — AI-powered radio host with tool-use capabilities.

Uses an orchestrator LLM with batch planning to reduce round-trips.
New episodes and chat interactions both go through the agent loop.
"""

from __future__ import annotations

from agent.loop import agent_loop as _agent_loop
from agent.state import AgentState


class AgentRadioHost:
    """Main entry point for the agent-driven radio host."""

    async def generate(self, user_request: str, playlist_id: str | None = None) -> dict:
        """Generate a full radio episode via the agent orchestrator."""
        state = AgentState(
            user_request=user_request,
            playlist_id=playlist_id,
            mode="new_episode",
        )
        state = await _agent_loop(state)
        return state.final_response or {"error": "Agent failed to generate"}

    async def chat(
        self,
        episode_id: int,
        message: str,
        playlist_id: str | None = None,
        exclude_source_ids: list[str] | None = None,
        current_song: dict | None = None,
        next_song: dict | None = None,
    ) -> dict:
        """Handle an interaction within an existing episode."""
        state = AgentState(
            user_request=message,
            playlist_id=playlist_id,
            current_episode_id=episode_id,
            current_song=current_song,
            next_song=next_song,
            exclude_source_ids=exclude_source_ids or [],
            mode="interaction",
        )
        state = await _agent_loop(state)
        return state.final_response or {"error": "Agent failed to chat"}
