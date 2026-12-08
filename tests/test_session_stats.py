# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Status-bar fold tests: the nine boundary cases from the port brief.

The fold is pure; these tests drive synthetic event sequences and assert the
finished view. Persistence adds a real JSONL round-trip through ``Session``.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from keeper.llm import LLMResponse
from keeper.loop import AgentLoop
from keeper.session import Session
from keeper.session_stats import (
    fold,
    initial_state,
    normalize_usage,
    validate_state,
    view,
)
from keeper.projects import register_project
from keeper.tools.fs import ReadFileTool
from keeper.tools.registry import Registry
from keeper.web.app import create_app
from keeper.web.stats import read_session_stats


def _fold_all(events: list[dict]) -> dict:
    state = initial_state()
    for event in events:
        state = fold(state, state["seq"] + 1, event)
    return state


def _usage(
    turn: int,
    step: int,
    *,
    uncached: int = 100,
    read: int = 900,
    write: int = 0,
    output: int = 50,
    sampled: int | None = None,
) -> dict:
    event = {
        "type": "usage",
        "turn": turn,
        "step": step,
        "uncachedInputTokens": uncached,
        "cacheReadTokens": read,
        "cacheWriteTokens": write,
        "outputTokens": output,
    }
    if sampled is not None:
        event["sampledSurfaceTokens"] = sampled
    return event


def test_failed_and_cancelled_steps_count_and_clear_pending() -> None:
    state = _fold_all([
        {"type": "turn_start", "turn": 1},
        {"type": "step_start", "turn": 1, "step": 1},
        {"type": "tool_call", "callId": "c1", "at": 10.0},
        {"type": "step_end", "turn": 1, "step": 1, "status": "failed"},
        {"type": "step_start", "turn": 1, "step": 2},
        {"type": "step_end", "turn": 1, "step": 2, "status": "cancelled"},
        {"type": "tool_call", "callId": "c2", "at": 20.0},
        {"type": "turn_end", "turn": 1},
    ])
    result = view(state)
    assert result["turns"] == 1
    assert result["steps"] == 2
    # The unfinished call's timing must not survive the turn.
    assert result["toolMs"] == 0
    assert state["pendingCalls"] == {}


def test_same_turn_step_usage_replaces_not_appends() -> None:
    state = _fold_all([
        {"type": "turn_start", "turn": 1},
        {"type": "step_start", "turn": 1, "step": 1},
        _usage(1, 1, read=100, output=10),
        _usage(1, 1, read=900, output=50),
        {"type": "step_end", "turn": 1, "step": 1, "status": "ok", "decodeMs": 100},
        {"type": "turn_end", "turn": 1},
    ])
    result = view(state)
    assert result["usage"]["cacheReadTokens"] == 900
    assert result["usage"]["outputTokens"] == 50
    assert result["decodeTokens"] == 50


def test_retry_replaces_the_slot_but_keeps_both_billed_samples() -> None:
    # Reference behaviour: `retry-started` closes the replacement slot so the
    # retried attempt adds to the durable total; the failed attempt's prompt
    # was still billed. The speed/decode reading uses only the final sample.
    state = _fold_all([
        {"type": "turn_start", "turn": 1},
        {"type": "step_start", "turn": 1, "step": 1},
        _usage(1, 1, read=900, output=90),
        {"type": "retry_started", "turn": 1, "step": 1},
        _usage(1, 1, read=100, output=10),
        {"type": "step_end", "turn": 1, "step": 1, "status": "ok", "decodeMs": 100},
        {"type": "turn_end", "turn": 1},
    ])
    result = view(state)
    assert result["usage"]["cacheReadTokens"] == 1_000
    assert result["usage"]["outputTokens"] == 100
    # The slot was cleared, so step_end sees only the retried sample.
    assert result["decodeTokens"] == 10


def test_replay_twice_is_idempotent() -> None:
    events = [
        {"type": "turn_start", "turn": 1},
        {"type": "step_start", "turn": 1, "step": 1},
        _usage(1, 1),
        {"type": "step_end", "turn": 1, "step": 1, "status": "ok"},
        {"type": "turn_end", "turn": 1},
    ]
    first = _fold_all(events)
    second = _fold_all(events)
    assert view(first) == view(second)
    # Re-reading the last event at its own seq is a no-op.
    assert fold(first, first["seq"], events[-1]) is first
    # A duplicated step_end with a fresh seq cannot add a step.
    duplicate = fold(first, first["seq"] + 1, {
        "type": "step_end", "turn": 1, "step": 1, "status": "ok",
    })
    assert view(duplicate)["steps"] == 1


def test_compaction_drops_projected_tokens_immediately() -> None:
    state = _fold_all([
        {"type": "surface_baseline", "tokens": 1_000,
         "systemTokens": 300, "toolsTokens": 200, "messageTokens": 500},
        {"type": "turn_start", "turn": 1},
        {"type": "step_start", "turn": 1, "step": 1},
        _usage(1, 1, uncached=100, read=900, output=10, sampled=1_000),
        {"type": "step_end", "turn": 1, "step": 1, "status": "ok"},
        {"type": "surface_append", "tokens": 500},
    ])
    before = view(state)["context"]["projectedTokens"]
    assert before == 1_500
    state = fold(state, state["seq"] + 1, {
        "type": "surface_replace", "deltaTokens": -800,
    })
    after = view(state)["context"]["projectedTokens"]
    assert after == 700
    # Compaction must not subtract from the durable billing buckets.
    assert view(state)["usage"]["cacheReadTokens"] == 900


def test_model_switch_pairs_old_pressure_with_new_window() -> None:
    state = _fold_all([
        {"type": "context_window", "tokens": 1_000},
        {"type": "step_start", "turn": 1, "step": 1},
        _usage(1, 1, uncached=200, read=300, output=10, sampled=0),
        {"type": "step_end", "turn": 1, "step": 1, "status": "ok"},
        {"type": "context_window", "tokens": 2_000},
    ])
    result = view(state)
    assert result["context"]["contextWindow"] == 2_000
    assert result["context"]["pressureTokens"] == 500
    assert result["context"]["projectedTokens"] == 500
    assert "NaN" not in json.dumps(result)


def test_empty_session_is_finite_and_hides_context() -> None:
    result = view(initial_state())
    assert result["turns"] == 0
    assert result["steps"] == 0
    assert result["usage"] == {
        "uncachedInputTokens": 0,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 0,
        "outputTokens": 0,
    }
    assert result["context"] == {}
    assert "Infinity" not in json.dumps(result)


def test_tool_call_id_prototype_names_are_not_special() -> None:
    state = _fold_all([
        {"type": "tool_call", "callId": "constructor", "at": 10.0},
        {"type": "tool_result", "callId": "constructor", "at": 10.5},
        # A result with no matching call must not match an inherited name.
        {"type": "tool_result", "callId": "toString", "at": 20.0},
        # Non-string ids are ignored entirely.
        {"type": "tool_call", "callId": 123, "at": 30.0},
        {"type": "tool_result", "callId": 123, "at": 31.0},
    ])
    result = view(state)
    assert result["toolMs"] == 500
    assert state["pendingCalls"] == {}


def test_negative_and_invalid_values_clamp_to_zero() -> None:
    state = _fold_all([
        {"type": "surface_baseline", "tokens": 100,
         "systemTokens": 100, "toolsTokens": 0, "messageTokens": 0},
        {"type": "turn_start", "turn": 1},
        {"type": "step_start", "turn": 1, "step": 1},
        {"type": "usage", "turn": 1, "step": 1,
         "uncachedInputTokens": -5, "cacheReadTokens": -1,
         "cacheWriteTokens": -2, "outputTokens": -3},
        {"type": "step_end", "turn": 1, "step": 1, "status": "ok", "llmMs": -10},
        {"type": "surface_append", "tokens": -50},
        {"type": "context_window", "tokens": 0},
        {"type": "turn_end", "turn": 1},
    ])
    result = view(state)
    assert result["usage"] == {
        "uncachedInputTokens": 0,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 0,
        "outputTokens": 0,
    }
    assert result["llmMs"] == 0
    # A reported usage with zero/negative buckets is a valid zero-pressure
    # sample; only a missing sample or window hides the ring.
    assert result["context"] == {"pressureTokens": 0, "projectedTokens": 0}
    assert state["surfaceTokens"] == 100


def test_normalize_usage_provider_shapes() -> None:
    assert normalize_usage({
        "prompt_tokens": 1_000,
        "completion_tokens": 50,
        "prompt_cache_hit_tokens": 900,
        "prompt_cache_miss_tokens": 100,
    }) == {
        "uncachedInputTokens": 100,
        "cacheReadTokens": 900,
        "cacheWriteTokens": 0,
        "outputTokens": 50,
    }
    assert normalize_usage({
        "prompt_tokens": 1_200,
        "completion_tokens": 10,
        "prompt_tokens_details": {"cached_tokens": 1_000},
    }) == {
        "uncachedInputTokens": 200,
        "cacheReadTokens": 1_000,
        "cacheWriteTokens": 0,
        "outputTokens": 10,
    }
    assert normalize_usage({
        "prompt_tokens": 1_300,
        "completion_tokens": 10,
        "cache_read_tokens": 1_000,
        "cache_write_tokens": 200,
    }) == {
        "uncachedInputTokens": 100,
        "cacheReadTokens": 1_000,
        "cacheWriteTokens": 200,
        "outputTokens": 10,
    }
    assert normalize_usage({}) is None
    assert normalize_usage(None) is None


def test_validate_state_rejects_bad_checkpoints() -> None:
    good = initial_state()
    good["turns"] = 2
    good["seq"] = 7
    assert validate_state(good) is not None
    assert validate_state({**good, "stateVersion": 999}) is None
    assert validate_state({**good, "turns": -1}) is None
    assert validate_state({**good, "seq": "7"}) is None
    assert validate_state([]) is None


def test_session_roundtrip_and_corrupt_checkpoint(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test")
    session.ensure_stats_baseline(system_tokens=100, tools_tokens=50, message_tokens=0)
    session.record_stat({"type": "turn_start", "turn": 1})
    session.record_stat({"type": "step_start", "turn": 1, "step": 1})
    session.record_stat(_usage(1, 1, uncached=10, read=90, output=25, sampled=150))
    session.record_stat({
        "type": "step_end", "turn": 1, "step": 1, "status": "ok",
        "llmMs": 120, "ttftMs": 20, "decodeMs": 100,
    })
    session.record_stat({"type": "turn_end", "turn": 1})
    expected = session.stats_view()
    path = session.path
    session.close()

    # A corrupt checkpoint is ignored; the events still rebuild the state.
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "type": "stat_state",
            "state_version": 999,
            "seq": 99,
            "state": {"stateVersion": 999},
        }) + "\n")

    reloaded = Session.load(path, tmp_path)
    try:
        assert reloaded.stats_view() == expected
    finally:
        reloaded.close()


def test_read_session_stats_without_loading_messages(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test")
    session.ensure_stats_baseline(system_tokens=100, tools_tokens=50, message_tokens=0)
    session.record_stat({"type": "turn_start", "turn": 1})
    session.record_stat({"type": "step_start", "turn": 1, "step": 1})
    session.record_stat(_usage(1, 1))
    session.record_stat({"type": "step_end", "turn": 1, "step": 1, "status": "ok"})
    session.record_stat({"type": "turn_end", "turn": 1})
    expected = session.stats_view()
    path = session.path
    session.close()

    result = read_session_stats(tmp_path, path.stem)
    assert result is not None
    assert result["session_id"] == path.stem
    for key, value in expected.items():
        assert result[key] == value
    assert read_session_stats(tmp_path, "missing") is None


def test_stats_endpoint_reads_a_persisted_session(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    root = tmp_path / "proj"
    root.mkdir()
    register_project(root, project_id="p1", name="p1")
    session = Session.create(root, "test")
    session.ensure_stats_baseline(system_tokens=100, tools_tokens=50, message_tokens=0)
    session.record_stat({"type": "turn_start", "turn": 1})
    session.record_stat({"type": "step_start", "turn": 1, "step": 1})
    session.record_stat(_usage(1, 1))
    session.record_stat({"type": "step_end", "turn": 1, "step": 1, "status": "ok"})
    session.record_stat({"type": "turn_end", "turn": 1})
    expected = session.stats_view()
    session_id = session.session_id
    session.close()

    response = TestClient(create_app()).get(
        f"/api/v2/agents/p1/sessions/{session_id}/stats"
    )
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"] == session_id
    assert data["steps"] == expected["steps"]
    assert data["usage"] == expected["usage"]


def test_legacy_session_baselines_current_messages(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test")
    session.append({"role": "user", "content": "hello"})
    session.append({"role": "assistant", "content": "hi"})
    path = session.path
    session.close()

    reloaded = Session.load(path, tmp_path)
    try:
        # No stat events yet: the loop will baseline system + tools + messages.
        assert reloaded.stats_view()["breakdown"]["messageTokens"] == 0
        reloaded.ensure_stats_baseline(
            system_tokens=100, tools_tokens=50, message_tokens=30
        )
        breakdown = reloaded.stats_view()["breakdown"]
        assert breakdown == {
            "systemTokens": 100,
            "toolsTokens": 50,
            "messageTokens": 30,
        }
    finally:
        reloaded.close()


class _StreamingLLM:
    supports_streaming = True

    async def chat(self, messages, tools=None, temperature=None, **kwargs):
        return LLMResponse(
            message={"role": "assistant", "content": "done"},
            usage={
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "cache_read_tokens": 100,
                "cache_write_tokens": 0,
            },
            finish_reason="stop",
            first_token_at=time.perf_counter(),
        )


def test_agent_loop_records_step_and_usage(tmp_path: Path) -> None:
    async def scenario() -> tuple[Session, list]:
        session = Session.create(tmp_path, "test")
        loop = AgentLoop(
            llm=_StreamingLLM(),
            registry=Registry([ReadFileTool(tmp_path)]),
            session=session,
            root=tmp_path,
            max_steps=3,
        )
        events = [event async for event in loop.run("hi")]
        return session, events

    session, events = asyncio.run(scenario())
    try:
        result = session.stats_view()
        assert [event.type for event in events][-1] == "final_answer"
        assert result["turns"] == 1
        assert result["steps"] == 1
        assert result["usage"] == {
            "uncachedInputTokens": 20,
            "cacheReadTokens": 100,
            "cacheWriteTokens": 0,
            "outputTokens": 30,
        }
        assert result["decodeTokens"] == 30
        assert result["context"]["contextWindow"] is not None
    finally:
        session.close()
