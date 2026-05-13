"""
Core agent orchestration loop.

The orchestrator LLM (temperature=0.3) decides which tools to call and in what
sequence. It receives a compact state summary after each tool execution.
Sub-tools preserve their original temperatures (0.9 for recommendation,
0.82 for host script generation).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

import httpx

from agent.state import AgentState, apply_result, state_summary
from agent.tools import TOOL_DEFINITIONS, TOOL_DISPATCH
from httpx_client import get_shared_client
from settings import get_settings

logger = logging.getLogger(__name__)

ORCHESTRATOR_SYSTEM_PROMPT = """You are the orchestrator for an AI radio host system. Your job is to plan and execute the workflow.

## Available Tools
build_profile, parse_intent, generate_recommendations, supplement_recommendations, resolve_to_netease, discover_artist_tracks, filter_by_mood, filter_blacklisted, select_final_tracks, generate_title, generate_host_script, persist_episode, chat_reply, interaction_reply.

## Workflow — NEW EPISODE (mode=new_episode)
Plan ALL non-dependent steps in your FIRST response:
1. build_profile + parse_intent (independent, can be planned together)
2. Then generate_recommendations(episode_size=7) then resolve_to_netease
3. If too few resolved, call supplement_recommendations then resolve_to_netease again
4. Then filter_by_mood + filter_blacklisted
5. Then select_final_tracks(target_size=7)
6. Then generate_title + generate_host_script
7. Then persist_episode
8. Then {"action": "complete"}

## Workflow — INTERACTION (mode=interaction)
- Casual chat → chat_reply → complete
- Otherwise → build_profile, generate_recommendations(episode_size=3), resolve_to_netease, select_final_tracks(target_size=1), interaction_reply, persist, complete

## Response Format
- Output a JSON array of tool calls: [{"name": "tool", "arguments": {}}]
- Multiple independent tools can be in ONE array (they run sequentially)
- When done: {"action": "complete"}

## Rules
- Always build_profile before generate_recommendations
- Always resolve_to_netease after getting recommendations
- Never skip validation (filter_by_mood, filter_blacklisted, select_final_tracks)
- If a tool returns an error, proceed with what you have
"""


def _build_final_response(state: AgentState) -> dict:
    """Construct the frontend-compatible EpisodeResponse from agent state."""
    # If segments haven't been built yet (persist_episode wasn't called),
    # build them inline from selected_tracks + host_script
    segments = state.segments
    if not segments and state.selected_tracks and state.host_script:
        logger.warning("Segments not built yet, building inline in _build_final_response")
        try:
            import asyncio
            # Can't await here, so build segments without TTS
            segments = _build_segments_sync(state.selected_tracks, state.host_script)
        except Exception as exc:
            logger.error("Inline segment building failed: %s", exc)
            segments = []

    segments_out = []
    for seg in segments:
        seg_type = seg.get("type", "")
        if seg_type == "host":
            segments_out.append({
                "type": "host",
                "text": seg.get("host_text") or seg.get("text", ""),
                "audio_url": seg.get("audio_url"),
            })
        elif seg_type == "song":
            segments_out.append({
                "type": "song",
                "track_id": seg.get("track_id"),
                "source_id": str(seg.get("source_id") or ""),
                "title": seg.get("title", "Unknown Title"),
                "artist": seg.get("artist", "Unknown Artist"),
                "album": seg.get("album"),
                "cover_url": seg.get("cover_url"),
                "duration_ms": seg.get("duration_ms"),
                "reason": seg.get("reason"),
            })
        else:
            # Already in response format
            segments_out.append(seg)

    return {
        "episode_id": state.episode_id or 0,
        "title": state.episode_title or "私人电台",
        "theme": state.episode_theme or "",
        "host_style": "专业私人音乐电台主持人",
        "segments": segments_out,
        "debug": {
            "agent_iterations": state.iteration,
            "selected_count": len(state.selected_tracks),
            "recommendation_source": "agent",
        },
    }


def _build_segments_sync(tracks: list[dict], host_script: dict) -> list[dict]:
    """Sync version of build_segments for the fallback path."""
    from helpers import host_segment, song_segment
    segments = []
    order_index = 0
    opening = str(host_script.get("opening") or "").strip()
    if opening:
        segments.append(host_segment(order_index, opening, None))
        order_index += 1
    bridge_map = {}
    for bridge in host_script.get("bridges", []) or []:
        try:
            before_index = int(bridge.get("before_index"))
        except (TypeError, ValueError):
            continue
        text = str(bridge.get("text") or "").strip()
        if text:
            bridge_map[before_index] = text
    for index, track in enumerate(tracks):
        if index > 0 and index in bridge_map:
            segments.append(host_segment(order_index, bridge_map[index], None))
            order_index += 1
        segments.append(song_segment(order_index, track))
        order_index += 1
    ending = str(host_script.get("ending") or "").strip()
    if ending:
        segments.append(host_segment(order_index, ending, None))
    return segments


async def _call_orchestrator_llm(
    messages: list[dict],
    settings,
) -> dict:
    """Single LLM call for the orchestrator (temperature=0.3)."""
    client = await get_shared_client()
    body = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": 0.3,
        "top_p": 0.9,
        "max_tokens": 1000,
    }

    try:
        response = await client.post(
            f"{settings.llm_base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json=body,
        )
        response.raise_for_status()
    except httpx.RequestError as exc:
        raise RuntimeError(f"Orchestrator LLM request failed: {exc}") from exc

    payload = response.json()
    content = payload["choices"][0]["message"]["content"]
    return json.loads(content) if content.strip() else {}


def _parse_llm_response(content: str) -> tuple[list[dict], dict | None]:
    """Parse LLM response into tool calls or complete signal.

    Returns (tool_calls, complete_response).
    """
    text = content.strip()
    if not text:
        return [], None

    # Try to parse as JSON
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # Try to find JSON in code blocks
        import re
        match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(1))
            except json.JSONDecodeError:
                return [], None
        else:
            return [], None

    # Handle single tool call object: {"name": "...", "arguments": {...}}
    if isinstance(parsed, dict) and "name" in parsed and "arguments" in parsed:
        return [parsed], None

    # Handle array of tool calls
    if isinstance(parsed, list):
        return parsed, None

    # Handle complete signal: {"action": "complete", "response": {...}}
    if isinstance(parsed, dict) and parsed.get("action") == "complete":
        return [], parsed.get("response")

    return [], None


async def agent_loop(
    state: AgentState,
    orchestrator_settings=None,
) -> AgentState:
    """
    Main agent loop with batch planning.
    The LLM outputs a PLAN (multiple tool calls at once). All are executed,
    then the LLM is called again for the next batch or completion.
    This reduces LLM round-trips from ~10 to ~3-4.
    """
    settings = orchestrator_settings or get_settings()

    messages = [
        {"role": "system", "content": ORCHESTRATOR_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps({
            "user_request": state.user_request,
            "mode": state.mode,
            "playlist_id": state.playlist_id,
            "current_episode_id": state.current_episode_id,
            "current_song": state.current_song,
            "exclude_source_ids": state.exclude_source_ids,
        }, ensure_ascii=False)},
    ]

    while not state.completed and state.iteration < state.max_iterations:
        state.iteration += 1

        try:
            response_data = await _call_orchestrator_llm(messages, settings)
        except Exception as exc:
            logger.error("Orchestrator LLM call failed at iteration %d: %s", state.iteration, exc)
            state.final_response = _build_final_response(state) if state.episode_id else {
                "error": f"Agent orchestrator error: {exc}",
                "debug": {"iteration": state.iteration},
            }
            state.completed = True
            break

        tool_calls, complete_signal = _parse_llm_response(
            json.dumps(response_data, ensure_ascii=False)
        )

        # Fallback parsing
        if not tool_calls and not complete_signal:
            if isinstance(response_data, dict):
                if response_data.get("action") == "complete":
                    complete_signal = True
                elif "name" in response_data and "arguments" in response_data:
                    tool_calls = [response_data]
                else:
                    # Unknown response — treat as complete with whatever state we have
                    state.final_response = _build_final_response(state)
                    state.completed = True
                    break

        # Complete signal
        if complete_signal:
            state.final_response = _build_final_response(state)
            state.completed = True
            break

        # Execute ALL tool calls in the batch
        for tool_call in tool_calls:
            tool_name = tool_call.get("name", "")
            tool_args = tool_call.get("arguments", {})

            handler = TOOL_DISPATCH.get(tool_name)
            if not handler:
                logger.warning("Unknown tool: %s", tool_name)
                continue

            try:
                result = await handler(state, **tool_args)
                state = apply_result(state, tool_name, result)

                messages.append({
                    "role": "assistant",
                    "content": json.dumps({"tool": tool_name}, ensure_ascii=False),
                })
                messages.append({
                    "role": "user",
                    "content": json.dumps({
                        "tool_result": tool_name,
                        "status": "ok",
                        "summary": _tool_result_summary(tool_name, result),
                    }, ensure_ascii=False),
                })
            except Exception as exc:
                logger.error("Tool %s failed: %s", tool_name, exc)
                messages.append({
                    "role": "assistant",
                    "content": json.dumps({"tool": tool_name}, ensure_ascii=False),
                })
                messages.append({
                    "role": "user",
                    "content": json.dumps({
                        "tool_result": tool_name,
                        "status": "error",
                        "error": str(exc)[:200],
                    }, ensure_ascii=False),
                })

        # Inject state summary for context
        summary = state_summary(state)
        messages.append({
            "role": "user",
            "content": f"State: {json.dumps(summary, ensure_ascii=False)}",
        })

        # Trim conversation to avoid overflow (keep system + last 20)
        if len(messages) > 22:
            messages = [messages[0]] + messages[-20:]

    if not state.completed:
        state.final_response = _build_final_response(state)
        state.completed = True

    return state


def _tool_result_summary(tool_name: str, result: dict) -> str:
    """Brief summary of a tool result for the orchestrator."""
    if tool_name == "build_profile":
        tracks = result.get("local_tracks", [])
        return f"Loaded {len(tracks)} library tracks, profile built"
    if tool_name == "generate_recommendations":
        return f"Got {len(result.get('llm_recommendations', []))} recommended tracks"
    if tool_name == "resolve_to_netease":
        resolved = len(result.get("resolved_tracks", []))
        failed = len(result.get("failed_recommendations", []))
        return f"Resolved {resolved} tracks, {failed} failed"
    if tool_name == "supplement_recommendations":
        return f"Got {len(result.get('llm_recommendations', []))} supplemental recommendations"
    if tool_name == "select_final_tracks":
        return f"Selected {len(result.get('selected_tracks', []))} final tracks"
    if tool_name in ("filter_by_mood", "filter_blacklisted"):
        return f"Filtered to {len(result.get('resolved_tracks', []))} tracks"
    if tool_name == "persist_episode":
        return f"Episode {result.get('episode_id')} persisted"
    if tool_name == "chat_reply":
        return "Chat reply generated"
    return "Done"
