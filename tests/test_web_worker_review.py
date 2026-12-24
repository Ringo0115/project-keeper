# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""阶段三：handback 后 Manager 自动复核 / 验收 / 继续 / 一次重试 / 阻塞。

离线 fake transport + deterministic fake Manager reviewer；不调用真实模型、
真实 Claude Code / Codex transport 或浏览器。
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from keeper.llm import LLMResponse
from keeper.projects import register_project
from keeper.session import Session, read_session_meta
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web import child_review
from keeper.web import runtime as runtime_module
from keeper.web.app import create_app
from keeper.web.runtime import RuntimeRegistry, SessionRuntime
from keeper.web.worker_runtime import WorkerSessionRuntime


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))

    def broadcast_global(self, payload: dict) -> None:
        return None


class _SimpleLLM:
    async def chat(self, messages, tools=None, **kwargs) -> LLMResponse:
        return LLMResponse(
            message={"role": "assistant", "content": "manager-ok"},
            usage={},
        )


class _ScriptTransport(AgentTransport):
    """Deterministic fake transport scripted per `send` call."""

    def __init__(
        self,
        script: list[dict] | None = None,
        *,
        native_id: str = "native-child",
    ) -> None:
        self.script = list(script or [])
        self.sent: list[str] = []
        self.permissions: list[tuple[str, bool]] = []
        self.steered: list[str] = []
        self.started = False
        self.stopped = False
        self.interrupted = False
        self.permission_sink = None
        self._session_id = native_id
        self._queue: asyncio.Queue = asyncio.Queue()
        self._pending_permissions: dict[str, dict] = {}

    async def start(self, command, args, workspace, env=None) -> None:
        self.started = True

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        action = self.script.pop(0) if self.script else {
            "message": "done", "cause": "success"}
        gate = action.get("gate")
        if gate is not None:
            await gate.wait()
        for event in action.get("events", []):
            self._queue.put_nowait(TransportEvent(
                event_type=event["event_type"],
                data=dict(event.get("data") or {}),
                raw_text=event.get("raw_text") or "",
            ))
        permission = action.get("permission")
        if permission:
            self._pending_permissions[permission["id"]] = action
            self._queue.put_nowait(TransportEvent(
                event_type="permission_request",
                data={
                    "request_id": permission["id"],
                    "tool_name": permission.get("tool_name", "Bash"),
                    "tool_input": permission.get("tool_input", {"command": "ls"}),
                    "detail": permission.get("detail", "$ ls"),
                },
                raw_text="permission",
            ))
            return None
        if action.get("message") is not None:
            self._queue.put_nowait(TransportEvent(
                event_type="message",
                data={"text": action["message"]},
                raw_text=action["message"],
            ))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete",
            data={"cause": action.get("cause", "success")},
        ))
        return None

    async def read_stream(self):
        while True:
            yield await self._queue.get()

    async def stop(self) -> None:
        self.stopped = True

    def is_alive(self) -> bool:
        return self.started and not self.stopped

    @property
    def session_id(self) -> str | None:
        return self._session_id

    async def interrupt(self) -> None:
        self.interrupted = True

    async def steer(self, message: str) -> bool:
        self.steered.append(message)
        return True

    async def respond_to_permission(
        self, permission_id: str, approved: bool
    ) -> bool:
        self.permissions.append((permission_id, approved))
        action = self._pending_permissions.pop(permission_id, None)
        if self.permission_sink is not None:
            self.permission_sink(permission_id, approved, "resolved")
        if action is not None:
            resolved = action.get("on_resolve") or {}
            for event in resolved.get("events", []):
                self._queue.put_nowait(TransportEvent(
                    event_type=event["event_type"],
                    data=dict(event.get("data") or {}),
                    raw_text=event.get("raw_text") or "",
                ))
            if resolved.get("message") is not None:
                self._queue.put_nowait(TransportEvent(
                    event_type="message",
                    data={"text": resolved["message"]},
                    raw_text=resolved["message"],
                ))
            self._queue.put_nowait(TransportEvent(
                event_type="turn_complete",
                data={"cause": resolved.get("cause", "success")},
            ))
        return True


def _verification_action(message: str = "done") -> dict:
    return {
        "events": [
            {
                "event_type": "tool_use",
                "data": {
                    "tool_name": "Bash",
                    "tool_call_id": "call-1",
                    "tool_input": {"command": "pytest -q"},
                },
            },
            {
                "event_type": "tool_result",
                "data": {
                    "tool_call_id": "call-1",
                    "tool_name": "Bash",
                    "content": "3 passed",
                    "is_error": False,
                },
            },
        ],
        "message": message,
        "cause": "success",
    }


def _error_action(error: str) -> dict:
    return {
        "events": [{"event_type": "error", "data": {"error": error}}],
        "cause": "error",
    }


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _control_events(path: Path, event: str | None = None) -> list[dict]:
    rows = [
        row for row in _read_jsonl(path)
        if row.get("type") == "control_event"
        and (event is None or row.get("event") == event)
    ]
    return rows


def _review_events(path: Path) -> list[dict]:
    return _control_events(path, child_review.REVIEW_EVENT)


async def _wait_until(predicate, timeout: float = 4.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for review condition")
        await asyncio.sleep(0.005)


def _assert_sent(transport: "_ScriptTransport", expected: list[str]) -> None:
    """Handoff blocks may prefix the first payload; compare the sent content."""
    assert len(transport.sent) == len(expected), transport.sent
    for actual, wanted in zip(transport.sent, expected):
        assert actual == wanted or actual.endswith("\n\n" + wanted), actual


def _setup(
    tmp_path: Path,
    monkeypatch,
    transports: list[_ScriptTransport],
    *,
    reviewer=None,
):
    monkeypatch.setattr(
        runtime_module, "_make_llm", lambda config: _SimpleLLM())
    remaining = list(transports)

    def factory():
        if not remaining:
            raise AssertionError("unexpected extra worker transport")
        return remaining.pop(0), ["fake-worker"]

    ws = _FakeWS()
    registry = RuntimeRegistry(ws, transport_factory=factory, reviewer=reviewer)
    manager = registry.create_chat_session("p1", tmp_path)
    assert isinstance(manager, SessionRuntime)
    parent_id = manager.session.session_id
    parent_path = manager.session.path
    return registry, ws, manager, parent_id, parent_path


def _new_child(
    registry: RuntimeRegistry, tmp_path: Path, parent_id: str, name: str = "Child"
):
    session = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name=name,
    )
    child_id = session.session_id
    child_path = session.path
    session.close()
    runtime = registry.get_or_create_session("p1", tmp_path, child_id)
    assert isinstance(runtime, WorkerSessionRuntime)
    return runtime, child_id, child_path


async def _cleanup(registry: RuntimeRegistry, *runtimes) -> None:
    tasks = []
    for runtime in runtimes:
        task = getattr(runtime, "task", None) if runtime is not None else None
        if task is not None and not task.done():
            task.cancel()
            tasks.append(task)
    for runtime in runtimes:
        task = getattr(runtime, "task", None) if runtime is not None else None
        if task is not None:
            tasks.append(task)
    review_tasks = [
        task for task in list(registry._review_tasks.values())
        if not task.done()
    ]
    for task in review_tasks:
        task.cancel()
    if tasks or review_tasks:
        await asyncio.gather(*tasks, *review_tasks, return_exceptions=True)
    registry.close_project("p1")


# ---------------------------------------------------------------------------
# 1. handback auto-triggers review + accept (deterministic evidence)
# ---------------------------------------------------------------------------


def test_handback_auto_review_accepts_with_deterministic_evidence(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([_verification_action("done")])
        registry, ws, manager, parent_id, parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            assert (await child.send("Run pytest and finish"))["status"] == "started"
            await asyncio.wait_for(child.task, timeout=2)
            # Before takeover: normal Manager-controlled child completed.
            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "succeeded"

            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            assert handed["status"] == "handed_back"
            assert handed["controller"] == "handoff_pending"
            assert handed["lifecycle_status"] == "manager_review"

            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            reviews = _review_events(child_path)
            assert len(reviews) == 1
            review = reviews[0]
            assert review["decision"] == "accept"
            assert review["reason"] == "deterministic_verification_passed"
            assert review["retryable"] is False
            assert review["retry_count"] == 0
            assert review["reviewed_at"]
            assert review["handback_at"] == handed["handed_back_at"]
            assert review["manager_session_id"] == parent_id
            assert review["worker"] == "claude-code"
            assert review["evidence"]["deterministic_verification"]
            assert review["evidence"]["self_reported_completion"] is True

            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "succeeded"
            reloaded = Session.load(child_path, tmp_path)
            try:
                assert reloaded.lifecycle_status == "succeeded"
                assert child_review.latest_review_event(reloaded)["decision"] == "accept"
            finally:
                reloaded.close()
            # Accept never sends another instruction to the Worker.
            _assert_sent(transport, ["Run pytest and finish"])
            assert child.session.session_id == child_id
            assert child.session.native_sessions.get("claude-code", {}).get(
                "session_id") == "native-child"

            rows = _read_jsonl(child_path)
            indices = {}
            for index, row in enumerate(rows):
                if row.get("type") == "control_event":
                    indices.setdefault(row.get("event"), index)
            assert indices["handback"] < indices["manager_claim"]
            assert indices["manager_claim"] < indices[child_review.REVIEW_EVENT]

            control_events = [
                payload for _, payload in ws.events
                if payload.get("type") == "child_session.control_changed"
                and payload.get("session_id") == child_id
                and payload.get("event") == "manager_review"
            ]
            assert control_events
            assert control_events[-1]["decision"] == "accept"
            assert control_events[-1]["lifecycle_status"] == "succeeded"
            # Parent Manager session untouched.
            parent_meta = read_session_meta(parent_path)
            assert parent_meta["controller"] == "manager"
            assert parent_meta["lifecycle_status"] == "queued"
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 2. review reads handback record first, claims Manager, gets full context
# ---------------------------------------------------------------------------


def test_review_reads_handback_then_claims_and_builds_context(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        captured: dict = {}

        def reviewer(context, *, manager_runtime=None):
            captured["context"] = context
            captured["manager_session_id"] = (
                manager_runtime.session.session_id if manager_runtime else None)
            captured["claim_events"] = [
                e.get("event") for e in _control_events(captured["path"])
            ]
            metadata = read_session_meta(captured["path"])
            captured["state_at_review"] = (
                metadata["controller"], metadata["lifecycle_status"])
            return child_review.ManagerReviewResult(
                decision="accept",
                reason="test_accept",
                summary="accepted by fake reviewer",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
            )

        transport = _ScriptTransport([_verification_action("done")])
        registry, ws, manager, parent_id, parent_path = _setup(
            tmp_path, monkeypatch, [transport], reviewer=reviewer)
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Run the checks")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            captured["path"] = child_path
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)

            context = captured["context"]
            # Handback record was read before claim; claim happened before the
            # reviewer was invoked (controller already restored to manager).
            assert context["handback"]["window"] == handed["window"]
            assert context["handback"]["record"]["messages"] == handed["record"]["messages"]
            assert context["handback"]["record"]["counts"] == handed["counts"]
            assert context["session"]["lifecycle_status"] == "manager_review"
            assert context["original_task"] == "Run the checks"
            assert context["worker_runtime"]["present"] is True
            assert context["worker_running"] is False
            assert context["worker_ended"] is True
            assert context["evidence"]["deterministic_verification"]
            assert context["evidence"]["self_reported_completion"] is True
            assert captured["state_at_review"] == ("manager", "manager_review")
            assert "handback" in captured["claim_events"]
            assert "manager_claim" in captured["claim_events"]
            assert child_review.REVIEW_EVENT not in captured["claim_events"]
            assert captured["manager_session_id"] == parent_id
            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "succeeded"
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. controller=user is never auto claimed
# ---------------------------------------------------------------------------


def test_controller_user_is_never_auto_claimed(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            result = await registry.review_child_handback(
                "p1", tmp_path, child_id, trigger="handback",
                handback_at="not-a-handback")
            assert result["status"] == "skipped"
            assert result["reason"] == "user_control"
            # Scheduled path also refuses.
            task = registry._schedule_child_review(
                "p1", tmp_path, child_id, trigger="handback",
                handback_at="not-a-handback", parent_session_id=parent_id)
            assert task is not None
            scheduled = await task
            assert scheduled["status"] == "skipped"
            assert scheduled["reason"] == "user_control"

            meta = read_session_meta(child_path)
            assert meta["controller"] == "user"
            assert meta["lifecycle_status"] == "user_takeover"
            assert _control_events(child_path, "manager_claim") == []
            assert _review_events(child_path) == []
            _assert_sent(transport, [])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 4. continue: same child session + same runtime/native session
# ---------------------------------------------------------------------------


def test_continue_reuses_same_child_runtime_and_native_session(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        transport = _ScriptTransport([
            {"message": "partial result", "cause": "success"},
            {"gate": gate, "message": "step2", "cause": "success"},
        ])
        calls: list[dict] = []

        def reviewer(context, *, manager_runtime=None):
            calls.append(context)
            return child_review.ManagerReviewResult(
                decision="continue",
                reason="need_more_work",
                summary="continue on same worker",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
                next_instruction="Continue with step 2",
            )

        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport], reviewer=reviewer)
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Build feature X")
            await asyncio.wait_for(child.task, timeout=2)
            session_files_before = sorted(
                p.name for p in (tmp_path / ".agent" / "sessions").glob("*.jsonl"))
            native_before = dict(child.session.native_sessions)

            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)

            reviews = _review_events(child_path)
            assert len(reviews) == 1
            review = reviews[0]
            assert review["decision"] == "continue"
            assert review["next_instruction"] == "Continue with step 2"
            assert review["retry_count"] == 0
            assert review["retryable"] is False

            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "running"
            # Same runtime object, same session id and native session; Manager
            # sent the continuation to the original Worker session.
            assert registry.get_session("p1", child_id) is child
            assert child.session.session_id == child_id
            assert child.task is not None and not child.task.done()
            _assert_sent(transport, ["Build feature X", "Continue with step 2"])
            assert child.session.native_sessions == native_before
            assert sorted(
                p.name for p in (tmp_path / ".agent" / "sessions").glob("*.jsonl")
            ) == session_files_before
            assert len(calls) == 1

            # Duplicate trigger for the same handback never re-reviews or
            # re-sends.
            duplicate = await registry.review_child_handback(
                "p1", tmp_path, child_id, trigger="handback",
                handback_at=handed["handed_back_at"])
            assert duplicate["status"] == "skipped"
            assert duplicate["reason"] == "already_reviewed"
            assert len(calls) == 1
            _assert_sent(transport, ["Build feature X", "Continue with step 2"])
            assert len(_review_events(child_path)) == 1
            assert len(_control_events(child_path, "manager_claim")) == 1
        finally:
            gate.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 5. retry once on recoverable failure; second failure blocks
# ---------------------------------------------------------------------------


def test_retry_once_on_recoverable_failure_then_second_failure_blocks(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            _error_action("temporary transport failure: connection reset"),
            _error_action("temporary transport failure: connection reset"),
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Run the build")
            await asyncio.wait_for(child.task, timeout=2)
            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "failed"
            native_before = dict(child.session.native_sessions)

            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)

            # First review retries once; Worker fails again; the runtime's
            # completion hook triggers the follow-up review which must block.
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["retry", "blocked"]
            first, second = reviews
            assert first["reason"] == "recoverable_failure"
            assert first["retryable"] is True
            assert first["retry_count"] == 1
            assert first["next_instruction"] == "Run the build"
            assert first["trigger"] == "handback"
            assert second["reason"] == "retry_limit_reached"
            assert second["retryable"] is True
            assert second["retry_count"] == 1
            assert second["trigger"] == "followup"
            assert second["followup_of_ts"] == first["ts"]

            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "blocked"
            # Exactly one initial task + one automatic retry on the same
            # Worker/session/native thread.
            _assert_sent(transport, ["Run the build", "Run the build"])
            assert registry.get_session("p1", child_id) is child
            assert child.session.session_id == child_id
            assert child.session.native_sessions == native_before
            assert len(_control_events(child_path, "manager_claim")) == 1
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 6. non-retryable conditions -> blocked, no auto retry
# ---------------------------------------------------------------------------


def test_user_cancel_blocks_without_auto_retry(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        transport = _ScriptTransport([
            {"gate": gate, "message": "never", "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("user task")
            await _wait_until(lambda: child.status == "running")
            child.cancel()
            await asyncio.gather(child.task, return_exceptions=True)
            markers = [
                row.get("message", {}).get("content", "")
                for row in _read_jsonl(child_path)
                if row.get("type") == "message"
                and isinstance(row.get("message"), dict)
                and row["message"].get("role") == "system"
            ]
            assert any("stopped by user" in m for m in markers)

            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            review = _review_events(child_path)[0]
            assert review["decision"] == "blocked"
            assert review["reason"] == "cancelled_by_user"
            assert review["retryable"] is False
            assert review["retry_count"] == 0
            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "blocked"
            # Only the user's original send; no automatic retry instruction.
            _assert_sent(transport, ["user task"])
        finally:
            gate.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_approval_denial_blocks_without_auto_retry(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        action = {
            "permission": {"id": "perm-deny"},
            "on_resolve": {
                "events": [{
                    "event_type": "tool_result",
                    "data": {
                        "tool_call_id": "tool-1",
                        "tool_name": "Bash",
                        "content": "permission denied by user",
                        "is_error": True,
                    },
                }],
                "message": "cannot run the command",
                "cause": "success",
            },
        }
        transport = _ScriptTransport([action])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("run protected command")
            await _wait_until(lambda: child.status == "pending_approval")
            transport.permission_sink = child._on_permission_resolved
            assert registry.resolve_permission("p1", "perm-deny", False) is True
            await _wait_until(
                lambda: transport.permissions == [("perm-deny", False)])
            await asyncio.wait_for(child.task, timeout=2)
            assert any(
                e.get("event") == "approval_resolved"
                and e.get("approved") is False
                for e in _read_jsonl(child_path)
                if e.get("type") == "worker_event"
            )

            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            review = _review_events(child_path)[0]
            assert review["decision"] == "blocked"
            assert review["reason"] == "approval_denied"
            assert review["retryable"] is False
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            _assert_sent(transport, ["run protected command"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("error_text", "expected_reason"),
    [
        (
            "permission denied: read-only filesystem",
            "permission_denied",
        ),
        (
            "invalid input: unknown option --bogus",
            "non_retryable_input",
        ),
        (
            "error",
            "unknown",
        ),
    ],
)
def test_non_recoverable_error_enters_blocked(
    tmp_path: Path, monkeypatch, error_text: str, expected_reason: str,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([_error_action(error_text)])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("do the task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            review = _review_events(child_path)[0]
            assert review["decision"] == "blocked"
            assert review["reason"] == expected_reason
            assert review["retryable"] is False
            assert review["retry_count"] == 0
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            _assert_sent(transport, ["do the task"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_self_report_without_deterministic_evidence_is_not_accepted(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([{
            "message": "I am done, everything works",
            "cause": "success",
        }])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("implement feature")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            review = _review_events(child_path)[0]
            assert review["decision"] == "blocked"
            assert review["reason"] == "verification_evidence_missing"
            assert review["evidence"]["self_reported_completion"] is True
            assert review["evidence"]["deterministic_verification"] == []
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            _assert_sent(transport, ["implement feature"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 7. duplicate review / handback triggers are idempotent
# ---------------------------------------------------------------------------


def test_duplicate_handback_review_does_not_duplicate_review_or_send(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        calls: list[dict] = []

        def reviewer(context, *, manager_runtime=None):
            calls.append(context)
            return child_review.ManagerReviewResult(
                decision="accept",
                reason="ok",
                summary="accepted",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
            )

        transport = _ScriptTransport([_verification_action("done")])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport], reviewer=reviewer)
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            assert len(calls) == 1
            _assert_sent(transport, ["task"])

            for _ in range(2):
                dup = await registry.review_child_handback(
                    "p1", tmp_path, child_id, trigger="handback",
                    handback_at=handed["handed_back_at"])
                assert dup["status"] == "skipped"
                assert dup["reason"] == "already_reviewed"
            task = registry._schedule_child_review(
                "p1", tmp_path, child_id, trigger="handback",
                handback_at=handed["handed_back_at"],
                parent_session_id=parent_id)
            assert task is not None
            scheduled = await task
            assert scheduled["status"] == "skipped"
            assert scheduled["reason"] == "already_reviewed"

            assert len(calls) == 1
            _assert_sent(transport, ["task"])
            assert len(_review_events(child_path)) == 1
            assert len(_control_events(child_path, "handback")) == 1
            assert len(_control_events(child_path, "manager_claim")) == 1
            assert read_session_meta(child_path)["lifecycle_status"] == "succeeded"
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 8. user re-acquires control during review -> safe stop
# ---------------------------------------------------------------------------


def test_user_takeover_during_review_aborts_manager_action(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def reviewer(context, *, manager_runtime=None):
            entered.set()
            await release.wait()
            return child_review.ManagerReviewResult(
                decision="continue",
                reason="should_not_apply",
                summary="must not send after user takeover",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
                next_instruction="must not reach worker",
            )

        transport = _ScriptTransport([])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport], reviewer=reviewer)
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            assert handed["status"] == "handed_back"
            await asyncio.wait_for(entered.wait(), timeout=2)
            # Claim happened, review is in flight under manager_review.
            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "manager_review"

            # User takes control back mid-review.
            taken = registry.takeover_child_session("p1", tmp_path, child_id)
            assert taken["status"] == "taken_over"
            assert taken["controller"] == "user"
            release.set()
            await asyncio.sleep(0.03)

            meta = read_session_meta(child_path)
            assert meta["controller"] == "user"
            assert meta["lifecycle_status"] == "user_takeover"
            _assert_sent(transport, [])
            assert _review_events(child_path) == []
            assert _control_events(child_path, "manager_claim")
            assert not any(
                row.get("type") == "message"
                and isinstance(row.get("message"), dict)
                and row["message"].get("role") == "user"
                and row["message"].get("content") == "must not reach worker"
                for row in _read_jsonl(child_path)
            )
        finally:
            release.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 9. handback while Worker is running: defer, then review after completion;
#    a Worker finishing while manager_review cannot bypass review into succeeded
# ---------------------------------------------------------------------------


def test_handback_while_worker_running_defers_then_reviews_after_completion(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        transport = _ScriptTransport([
            {"gate": gate, **_verification_action("done after gate")},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Run the checks")
            await _wait_until(lambda: bool(transport.sent))
            handed = registry.handback_child_session(
                "p1", tmp_path, child_id)
            assert handed["status"] == "handed_back"

            # Worker still running: review is deferred, not permanently blocked.
            await _wait_until(
                lambda: any(
                    e.get("event") == "manager_review_deferred"
                    for e in _control_events(child_path)
                )
            )
            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "manager_review"
            assert _review_events(child_path) == []

            gate.set()
            await asyncio.wait_for(child.task, timeout=2)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 1
                and read_session_meta(child_path)["lifecycle_status"] == "succeeded",
                timeout=5.0,
            )
            review = _review_events(child_path)[0]
            assert review["decision"] == "accept"
            assert review["reason"] == "deterministic_verification_passed"
            assert review["evidence"]["deterministic_verification"]
            assert child.session.session_id == child_id
            _assert_sent(transport, ["Run the checks"])
        finally:
            gate.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_review_abort_on_worker_activity_cannot_bypass_review_into_succeeded(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        calls: list[dict] = []

        async def reviewer(context, *, manager_runtime=None):
            calls.append(context)
            if len(calls) == 1:
                entered.set()
                await release.wait()
                return child_review.ManagerReviewResult(
                    decision="accept",
                    reason="first_accept",
                    summary="stale first review",
                    retryable=False,
                    retry_count=0,
                    reviewed_at=child_review._iso(time.time()),
                )
            return child_review.ManagerReviewResult(
                decision="accept",
                reason="second_accept",
                summary="fresh second review",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
            )

        gate = asyncio.Event()
        transport = _ScriptTransport([
            _verification_action("initial done"),
            {"gate": gate, **_verification_action("late work done")},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport], reviewer=reviewer)
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Initial task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await asyncio.wait_for(entered.wait(), timeout=2)

            # A new Worker turn starts while the review is awaiting. The
            # lifecycle must stay manager_review (not be downgraded to running)
            # and the stale review must abort rather than accept/overwrite.
            await child.send("Late work")
            await _wait_until(lambda: child.status == "running")
            release.set()
            await _wait_until(
                lambda: any(
                    e.get("event") == "manager_review_aborted"
                    for e in _control_events(child_path)
                )
            )
            assert _review_events(child_path) == []
            meta = read_session_meta(child_path)
            assert meta["lifecycle_status"] == "manager_review"
            aborted = _control_events(child_path, "manager_review_aborted")
            assert aborted[-1]["reason"] in (
                "worker_running", "worker_activity_during_review")

            gate.set()
            await asyncio.wait_for(child.task, timeout=2)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 1
                and read_session_meta(child_path)["lifecycle_status"] == "succeeded",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["accept"]
            assert reviews[0]["reason"] == "second_accept"
            assert len(calls) >= 2
            _assert_sent(transport, ["Initial task", "Late work"])
        finally:
            gate.set()
            release.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 9b. real build_review_context + default DeterministicManagerReviewer
#     evidence-window and failure regressions
# ---------------------------------------------------------------------------


def test_old_passing_evidence_before_followup_is_not_reused(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            _verification_action("initial done"),
            {
                "events": [
                    {
                        "event_type": "tool_use",
                        "data": {
                            "tool_name": "Bash",
                            "tool_call_id": "call-verify",
                            "tool_input": {"command": "echo verify"},
                        },
                    },
                    {
                        "event_type": "tool_result",
                        "data": {
                            "tool_call_id": "call-verify",
                            "tool_name": "Bash",
                            "content": "verify ok",
                            "is_error": False,
                        },
                    },
                ],
                "message": "follow-up done without tests",
                "cause": "success",
            },
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Implement feature")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Please polish the feature")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)

            review = _review_events(child_path)[0]
            assert review["decision"] == "blocked"
            assert review["reason"] == "verification_evidence_missing"
            evidence = review["evidence"]
            # Neither the pre-follow-up pytest pass nor ``echo verify`` in the
            # current window may count as deterministic acceptance evidence.
            assert evidence["deterministic_verification"] == []
            assert evidence["usable_verification"] == []
            assert evidence["self_reported_completion"] is True
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            _assert_sent(
                transport,
                ["Implement feature", "Please polish the feature"],
            )
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_failed_test_after_passing_is_not_accepted(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        failing_after_pass = {
            "events": [
                {
                    "event_type": "tool_use",
                    "data": {
                        "tool_name": "Bash", "tool_call_id": "call-pass",
                        "tool_input": {"command": "pytest -q"},
                    },
                },
                {
                    "event_type": "tool_result",
                    "data": {
                        "tool_call_id": "call-pass", "tool_name": "Bash",
                        "content": "3 passed", "is_error": False,
                    },
                },
                {
                    "event_type": "tool_use",
                    "data": {
                        "tool_name": "Bash", "tool_call_id": "call-fail",
                        "tool_input": {"command": "pytest -q"},
                    },
                },
                {
                    "event_type": "tool_result",
                    "data": {
                        "tool_call_id": "call-fail", "tool_name": "Bash",
                        "content": "1 failed, 2 passed", "is_error": True,
                    },
                },
                {
                    "event_type": "tool_use",
                    "data": {
                        "tool_name": "Bash", "tool_call_id": "call-ls",
                        "tool_input": {"command": "ls"},
                    },
                },
                {
                    "event_type": "tool_result",
                    "data": {
                        "tool_call_id": "call-ls", "tool_name": "Bash",
                        "content": "README.md", "is_error": False,
                    },
                },
            ],
            "message": "done",
            "cause": "success",
        }
        transport = _ScriptTransport([
            failing_after_pass,
            {"message": "retry done", "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Run checks")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["retry", "blocked"]
            first = reviews[0]
            assert first["reason"] == "recoverable_failure"
            assert first["evidence"]["deterministic_verification"] == []
            assert first["evidence"]["failure"]["kind"] == "recoverable"
            assert all(r["decision"] != "accept" for r in reviews)
            assert reviews[1]["reason"] == "verification_evidence_missing"
            _assert_sent(transport, ["Run checks", "Run checks"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_stale_approval_denial_does_not_block_later_successful_review(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        denied_action = {
            "permission": {"id": "perm-deny"},
            "on_resolve": {
                "events": [{
                    "event_type": "tool_result",
                    "data": {
                        "tool_call_id": "tool-1",
                        "tool_name": "Bash",
                        "content": "permission denied by user",
                        "is_error": True,
                    },
                }],
                "message": "cannot run the command",
                "cause": "success",
            },
        }
        transport = _ScriptTransport([
            denied_action,
            _verification_action("done after fix"),
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Run protected command")
            await _wait_until(lambda: child.status == "pending_approval")
            transport.permission_sink = child._on_permission_resolved
            assert registry.resolve_permission("p1", "perm-deny", False) is True
            await asyncio.wait_for(child.task, timeout=2)

            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Skip that command and run tests")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)

            review = _review_events(child_path)[0]
            assert review["decision"] == "accept"
            assert review["reason"] == "deterministic_verification_passed"
            evidence = review["evidence"]
            assert evidence["approval_denied"] is False
            assert evidence["approval_events"] == []
            assert evidence["deterministic_verification"]
            assert read_session_meta(child_path)["lifecycle_status"] == "succeeded"
            _assert_sent(
                transport,
                ["Run protected command", "Skip that command and run tests"],
            )
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_default_reviewer_continue_runs_same_worker_then_followup_accepts(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            {"message": "initial done", "cause": "success"},
            {"message": None, "cause": "success"},  # follow-up turn: no output
            _verification_action("continued done"),
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Initial task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Add tests")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "succeeded",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["continue", "accept"]
            assert reviews[0]["reason"] == "user_followup_instruction"
            assert reviews[0]["next_instruction"] == "Add tests"
            assert reviews[0]["trigger"] == "handback"
            assert reviews[1]["trigger"] == "followup"
            assert reviews[1]["followup_of_ts"] == reviews[0]["ts"]
            assert reviews[1]["reason"] == "deterministic_verification_passed"
            assert registry.get_session("p1", child_id) is child
            assert child.session.session_id == child_id
            _assert_sent(
                transport,
                ["Initial task", "Add tests", "Add tests"],
            )
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


@pytest.mark.parametrize("cause", ["interrupted", "stopped", "cancelled"])
def test_followup_review_not_lost_when_retry_turn_ends_non_success(
    tmp_path: Path, monkeypatch, cause: str,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            _error_action("temporary transport failure: connection reset"),
            {"message": None, "cause": cause},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Run build")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["retry", "blocked"]
            assert reviews[1]["trigger"] == "followup"
            assert reviews[1]["reason"] == "cancelled_by_user"
            _assert_sent(transport, ["Run build", "Run build"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_continue_cannot_bypass_retry_limit_guard() -> None:
    ctx = _base_context()
    ctx["evidence"]["failure"] = {
        "kind": "recoverable", "retryable": True, "detail": "reset"}
    raw = child_review.ManagerReviewResult(
        decision="continue", reason="disguised_retry",
        next_instruction="Try again", reviewed_at="now")
    guarded = child_review.enforce_review_rules(
        child_review.coerce_review_result(raw, ctx), ctx)
    assert guarded.decision == "blocked"
    assert guarded.reason == "continue_not_allowed_recoverable"

    ctx["review_history"]["auto_retries"] = 1
    raw = child_review.ManagerReviewResult(
        decision="continue", reason="disguised_retry",
        next_instruction="Try again", reviewed_at="now")
    guarded = child_review.enforce_review_rules(
        child_review.coerce_review_result(raw, ctx), ctx)
    assert guarded.decision == "blocked"
    assert guarded.reason == "retry_limit_reached"


def test_async_review_refreshes_control_state_after_takeover_without_runtime(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        from keeper.web import child_control

        entered = asyncio.Event()
        release = asyncio.Event()

        async def reviewer(context, *, manager_runtime=None):
            entered.set()
            await release.wait()
            return child_review.ManagerReviewResult(
                decision="accept",
                reason="stale_accept",
                summary="must be aborted after takeover",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
            )

        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [], reviewer=reviewer)
        session = Session.create(
            tmp_path, "test-model", agent="claude-code",
            parent_session_id=parent_id, name="Disk-only child")
        child_id = session.session_id
        child_path = session.path
        try:
            child_control.takeover_child_session(session)
            handed = child_control.handback_child_session(session)
            session.close()
            assert registry.get_session("p1", child_id) is None

            task = asyncio.create_task(registry.review_child_handback(
                "p1", tmp_path, child_id, trigger="handback",
                handback_at=handed["handed_back_at"]))
            await asyncio.wait_for(entered.wait(), timeout=2)

            # Takeover loads a separate Session object because no Worker
            # runtime is live. The in-flight review must observe the disk
            # control state after its await, not its stale snapshot.
            taken = registry.takeover_child_session("p1", tmp_path, child_id)
            assert taken["controller"] == "user"
            release.set()
            result = await task
            assert result["status"] == "aborted"
            assert result["reason"] == "controller_user"

            meta = read_session_meta(child_path)
            assert meta["controller"] == "user"
            assert meta["lifecycle_status"] == "user_takeover"
            assert _review_events(child_path) == []
            aborted = _control_events(child_path, "manager_review_aborted")
            assert aborted[-1]["reason"] == "controller_user"
        finally:
            release.set()
            try:
                session.close()
            except Exception:
                pass
            await _cleanup(registry)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 9c. continue/retry caps, review-cycle evidence boundary, deferred/terminal
#     consistency (default reviewer + real persisted context)
# ---------------------------------------------------------------------------


def test_retry_used_blocks_default_reviewer_continue_full_path(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            _error_action("temporary transport failure: connection reset"),
            {"message": None, "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Run the task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["retry", "blocked"]
            assert reviews[0]["reason"] == "recoverable_failure"
            assert reviews[1]["reason"] == "retry_limit_reached"
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            _assert_sent(transport, ["Run the task", "Run the task"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_default_reviewer_no_output_continue_is_capped_then_blocked(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            {"message": None, "cause": "success"},
            {"message": None, "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("First task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["continue", "blocked"]
            assert reviews[0]["reason"] == "user_followup_instruction"
            assert reviews[1]["reason"] == "continue_limit_reached"
            assert len(_review_events(child_path)) == 2
            _assert_sent(transport, ["First task", "First task"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_new_handback_cycle_resets_continue_limit(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            {"message": None, "cause": "success"},
            {"message": None, "cause": "success"},
            {"message": None, "cause": "success"},
            {"message": None, "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            # Cycle 1: one automatic continue, then blocked at the cap.
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Cycle one task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            cycle_one = _review_events(child_path)
            assert [r["decision"] for r in cycle_one] == ["continue", "blocked"]
            assert cycle_one[1]["reason"] == "continue_limit_reached"

            # Cycle 2 is a new handback row: the old cycle's continue count
            # must not immediately block a fresh instruction loop.
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Cycle two task")
            await asyncio.wait_for(child.task, timeout=2)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 4
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == [
                "continue", "blocked", "continue", "blocked",
            ]
            assert reviews[2]["reason"] == "user_followup_instruction"
            assert reviews[3]["reason"] == "continue_limit_reached"
            _assert_sent(
                transport,
                ["Cycle one task", "Cycle one task",
                 "Cycle two task", "Cycle two task"],
            )
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_next_handback_cannot_reuse_evidence_consumed_by_previous_review(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            _verification_action("first done"),
            {"message": "docs updated, no tests run", "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("Run tests")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 1,
                timeout=5.0,
            )
            assert _review_events(child_path)[0]["decision"] == "accept"

            # New execution cycle after the first review consumed the pytest
            # pass; this turn performs no verification.
            await registry.manager_send_to_child(
                "p1", tmp_path, child_id, "Update docs only")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 2,
                timeout=5.0,
            )
            reviews = _review_events(child_path)
            assert [r["decision"] for r in reviews] == ["accept", "blocked"]
            second = reviews[1]
            assert second["reason"] == "verification_evidence_missing"
            assert second["evidence"]["deterministic_verification"] == []
            assert second["evidence"]["usable_verification"] == []
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            _assert_sent(transport, ["Run tests", "Update docs only"])
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_repeated_deferred_audit_for_same_review_token_is_idempotent(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        transport = _ScriptTransport([
            {"gate": gate, **_verification_action("done after gate")},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("Run the checks")
            await _wait_until(lambda: bool(transport.sent))
            handed = registry.handback_child_session(
                "p1", tmp_path, child_id)
            await _wait_until(
                lambda: len(_control_events(
                    child_path, "manager_review_deferred")) >= 1)
            await asyncio.sleep(0.02)

            second = await registry.review_child_handback(
                "p1", tmp_path, child_id, trigger="handback",
                handback_at=handed["handed_back_at"])
            assert second["status"] == "deferred"
            assert len(_control_events(
                child_path, "manager_review_deferred")) == 1

            gate.set()
            await asyncio.wait_for(child.task, timeout=2)
            await _wait_until(
                lambda: len(_review_events(child_path)) >= 1
                and read_session_meta(child_path)["lifecycle_status"] == "succeeded",
                timeout=5.0,
            )
            assert _review_events(child_path)[0]["decision"] == "accept"
            assert len(_control_events(
                child_path, "manager_review_deferred")) == 1
        finally:
            gate.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_send_failure_blocked_not_overwritten_by_later_manual_turn(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _ScriptTransport([
            _error_action("temporary transport failure: connection reset"),
            {"message": "manual done", "cause": "success"},
        ])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        original_send = child.send
        try:
            await child.send("Run build")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)

            async def _failing_send(*args, **kwargs):
                raise RuntimeError("simulated manager send failure")

            child.send = _failing_send
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: _control_events(
                    child_path, "manager_review_send_failed")
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            first_reviews = _review_events(child_path)
            assert [r["decision"] for r in first_reviews] == ["retry"]

            child.send = original_send
            sent = await registry.manager_send_to_child(
                "p1", tmp_path, child_id, "Manual follow-up")
            assert sent["status"] == "started"
            await asyncio.wait_for(child.task, timeout=2)
            await asyncio.sleep(0.03)

            meta = read_session_meta(child_path)
            assert meta["controller"] == "manager"
            assert meta["lifecycle_status"] == "blocked"
            assert len(_review_events(child_path)) == 1
            _assert_sent(transport, ["Run build", "Manual follow-up"])
        finally:
            child.send = original_send
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 10. deterministic reviewer policy branches (no real model)
# ---------------------------------------------------------------------------


def _base_context() -> dict:
    return {
        "worker_runtime": {"present": True, "status": "idle", "task_done": True},
        "worker_running": False,
        "original_task": "Do the task",
        "worker_result": "done",
        "evidence": {
            "failure": {"kind": "none", "retryable": False, "detail": ""},
            "usable_verification": [],
            "user_intervened": False,
            "worker_responded_after_followup": False,
            "last_user_instruction": None,
            "self_reported_completion": True,
        },
        "review_history": {"auto_retries": 0},
    }


def test_review_guard_aborts_when_control_changed_during_review(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        from keeper.web import child_control

        entered = asyncio.Event()
        release = asyncio.Event()

        async def reviewer(context, *, manager_runtime=None):
            entered.set()
            await release.wait()
            return child_review.ManagerReviewResult(
                decision="continue",
                reason="should_abort",
                summary="must not send after direct control change",
                retryable=False,
                retry_count=0,
                reviewed_at=child_review._iso(time.time()),
                next_instruction="must not reach worker",
            )

        transport = _ScriptTransport([])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport], reviewer=reviewer)
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            await asyncio.wait_for(entered.wait(), timeout=2)
            # Change control directly (bypassing registry takeover's task
            # cancel) to exercise the review coroutine's own guard.
            child_control.takeover_child_session(
                child.session, project_id="p1", ws=ws)
            release.set()
            await asyncio.sleep(0.03)

            meta = read_session_meta(child_path)
            assert meta["controller"] == "user"
            assert meta["lifecycle_status"] == "user_takeover"
            assert _review_events(child_path) == []
            _assert_sent(transport, [])
            aborted = _control_events(child_path, "manager_review_aborted")
            assert aborted
            assert aborted[-1]["reason"] == "controller_user"
            assert handed["handed_back_at"]
        finally:
            release.set()
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_deterministic_reviewer_policy_branches() -> None:
    reviewer = child_review.DeterministicManagerReviewer()

    # Self-report alone is not accepted.
    result = reviewer(_base_context())
    assert result.decision == "blocked"
    assert result.reason == "verification_evidence_missing"

    # Deterministic tool/test evidence enables accept.
    ctx = _base_context()
    ctx["evidence"]["usable_verification"] = [{"tool_name": "Bash"}]
    result = reviewer(ctx)
    assert result.decision == "accept"
    assert result.reason == "deterministic_verification_passed"

    # Explicit user follow-up instruction with no worker response -> continue.
    ctx = _base_context()
    ctx["evidence"].update({
        "user_intervened": True,
        "worker_responded_after_followup": False,
        "last_user_instruction": "Add unit tests",
    })
    result = reviewer(ctx)
    assert result.decision == "continue"
    assert result.next_instruction == "Add unit tests"

    # Recoverable failure retries once, then blocks at limit.
    ctx = _base_context()
    ctx["evidence"]["failure"] = {
        "kind": "recoverable", "retryable": True, "detail": "connection reset"}
    result = reviewer(ctx)
    assert result.decision == "retry"
    assert result.retry_count == 1
    assert result.next_instruction == "Do the task"
    ctx["review_history"]["auto_retries"] = 1
    result = reviewer(ctx)
    assert result.decision == "blocked"
    assert result.reason == "retry_limit_reached"

    # Non-retryable failures always block.
    for kind in (
        "cancelled_by_user", "approval_denied", "permission_denied",
        "non_retryable_input",
    ):
        ctx = _base_context()
        ctx["evidence"]["failure"] = {
            "kind": kind, "retryable": False, "detail": kind}
        result = reviewer(ctx)
        assert result.decision == "blocked"
        assert result.reason == kind

    # Missing runtime -> blocked.
    ctx = _base_context()
    ctx["worker_runtime"]["present"] = False
    result = reviewer(ctx)
    assert result.decision == "blocked"
    assert result.reason == "worker_runtime_missing"

    # Code-level guards override a fake reviewer that tries to accept without
    # deterministic evidence or retry a non-retryable failure.
    ctx = _base_context()
    raw = child_review.ManagerReviewResult(
        decision="accept", reason="looks_good", reviewed_at="now")
    guarded = child_review.enforce_review_rules(
        child_review.coerce_review_result(raw, ctx), ctx)
    assert guarded.decision == "blocked"
    assert guarded.reason == "verification_evidence_missing"

    ctx = _base_context()
    ctx["evidence"]["failure"] = {
        "kind": "cancelled_by_user", "retryable": False, "detail": "cancelled"}
    raw = child_review.ManagerReviewResult(
        decision="retry", reason="try", next_instruction="Do it",
        reviewed_at="now")
    guarded = child_review.enforce_review_rules(
        child_review.coerce_review_result(raw, ctx), ctx)
    assert guarded.decision == "blocked"
    assert guarded.reason == "non_retryable_cancelled_by_user"

    ctx = _base_context()
    ctx["evidence"]["failure"] = {
        "kind": "recoverable", "retryable": True, "detail": "reset"}
    ctx["review_history"]["auto_retries"] = 1
    raw = child_review.ManagerReviewResult(
        decision="retry", reason="try again", next_instruction="Do it",
        reviewed_at="now")
    guarded = child_review.enforce_review_rules(
        child_review.coerce_review_result(raw, ctx), ctx)
    assert guarded.decision == "blocked"
    assert guarded.reason == "retry_limit_reached"


# ---------------------------------------------------------------------------
# 10b. pending handoff consumed when Manager runtime opens; awaiting approval
# ---------------------------------------------------------------------------


def test_pending_handback_reviewed_when_manager_runtime_opens(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(
            runtime_module, "_make_llm", lambda config: _SimpleLLM())
        transport = _ScriptTransport([_verification_action("done")])
        registry = RuntimeRegistry(
            _FakeWS(),
            transport_factory=lambda: (transport, ["fake-worker"]),
        )
        parent = Session.create(tmp_path, "test-model", agent="manager")
        parent_id = parent.session_id
        parent.close()
        session = Session.create(
            tmp_path, "test-model", agent="claude-code",
            parent_session_id=parent_id, name="Pending child",
        )
        child_id = session.session_id
        child_path = session.path
        session.close()
        child = registry.get_or_create_session("p1", tmp_path, child_id)
        assert isinstance(child, WorkerSessionRuntime)
        try:
            await child.send("Run checks")
            await asyncio.wait_for(child.task, timeout=2)
            registry.takeover_child_session("p1", tmp_path, child_id)
            handed = registry.handback_child_session("p1", tmp_path, child_id)
            assert handed["controller"] == "handoff_pending"
            await asyncio.sleep(0.02)
            # No parent Manager runtime yet: handback stays persisted, no guess.
            assert _review_events(child_path) == []
            assert read_session_meta(child_path)["controller"] == "handoff_pending"

            manager = registry.get_or_create_session("p1", tmp_path, parent_id)
            assert isinstance(manager, SessionRuntime)
            await _wait_until(lambda: len(_review_events(child_path)) >= 1)
            review = _review_events(child_path)[0]
            assert review["decision"] == "accept"
            assert read_session_meta(child_path)["lifecycle_status"] == "succeeded"
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_awaiting_approval_is_not_marked_succeeded(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        action = {
            "events": [{
                "event_type": "permission_request",
                "data": {
                    "request_id": "perm-unresolved",
                    "tool_name": "Bash",
                    "tool_input": {"command": "rm file"},
                    "detail": "$ rm file",
                },
            }],
            "message": "stopped before approval",
            "cause": "success",
        }
        transport = _ScriptTransport([action])
        registry, ws, manager, parent_id, _parent_path = _setup(
            tmp_path, monkeypatch, [transport])
        child, child_id, child_path = _new_child(
            registry, tmp_path, parent_id)
        try:
            await child.send("run command")
            await asyncio.wait_for(child.task, timeout=2)
            meta = read_session_meta(child_path)
            assert meta["lifecycle_status"] == "awaiting_approval"
            assert meta["lifecycle_status"] != "succeeded"
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 11. old JSONL compatibility + HTTP readable review
# ---------------------------------------------------------------------------


def test_old_session_without_phase3_fields_still_loads(tmp_path: Path) -> None:
    sessions_dir = tmp_path / ".agent" / "sessions"
    sessions_dir.mkdir(parents=True)
    old_path = sessions_dir / "legacy-session.jsonl"
    old_path.write_text(json.dumps({
        "type": "meta",
        "version": 1,
        "session_id": "legacy-session",
        "created_at": "2026-01-01T00:00:00",
        "cwd": str(tmp_path),
        "model": "test-model",
    }) + "\n", encoding="utf-8")

    session = Session.load(old_path, tmp_path)
    try:
        assert session.controller == "manager"
        assert session.lifecycle_status == "queued"
        assert child_review.review_events(session) == []
        assert child_review.latest_review_event(session) is None
        assert child_review.auto_retry_count(session) == 0
        assert child_review.should_followup_review_on_turn_end(session) is False
    finally:
        session.close()
    assert child_review.latest_review_from_path(old_path) is None
    assert child_review.latest_review_summary_from_path(old_path) is None


def test_http_session_list_exposes_review_and_review_route(
    tmp_path: Path,
) -> None:
    project = register_project(tmp_path, project_id="demo")
    parent = Session.create(tmp_path, "test-model", agent="manager")
    parent_id = parent.session_id
    parent.close()
    child = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Reviewed child",
    )
    child_id = child.session_id
    child_path = child.path
    child.set_control_state(
        controller="manager", lifecycle_status="blocked",
        handed_back_at="2026-12-24T00:00:00+00:00",
    )
    child.record_control_event(
        "manager_review",
        decision="blocked",
        reason="verification_evidence_missing",
        summary="self-report only",
        retryable=False,
        retry_count=0,
        reviewed_at="2026-12-24T00:00:01+00:00",
        next_instruction=None,
        handback_at="2026-12-24T00:00:00+00:00",
        trigger="handback",
        manager_session_id=parent_id,
        worker="claude-code",
    )
    child.close()

    client = TestClient(create_app())
    with client:
        rows = client.get(
            f"/api/v2/projects/{project.id}/sessions").json()["sessions"]
        by_id = {row["session_id"]: row for row in rows}
        review = by_id[child_id]["review"]
        assert review["decision"] == "blocked"
        assert review["reason"] == "verification_evidence_missing"
        assert review["retry_count"] == 0
        assert by_id[parent_id]["review"] is None

        response = client.get(
            f"/api/v2/agents/{project.id}/sessions/{child_id}/review")
        assert response.status_code == 200
        body = response.json()
        assert body["lifecycle_status"] == "blocked"
        assert body["review"]["decision"] == "blocked"
        assert "evidence" not in body["event"]
        assert child_path.is_file()

        missing = client.get(
            f"/api/v2/agents/{project.id}/sessions/{parent_id}/review")
        assert missing.status_code == 404
