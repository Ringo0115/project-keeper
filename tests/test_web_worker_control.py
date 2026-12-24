# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""阶段二：Worker 子会话用户接管 / 交还（fake transport，离线）。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.session import Session, read_session_meta
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web.app import _stop_sub_agent_runtime, create_app
from keeper.web import child_control
from keeper.web.child_control import (
    ChildControlError,
    assert_user_may_send,
)
from keeper.web.runtime import RuntimeRegistry
from keeper.web.worker_runtime import WorkerSessionRuntime


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))

    def broadcast_global(self, payload: dict) -> None:
        return None


class _ControlTransport(AgentTransport):
    """Fake Web worker transport: echo, gate, or one interactive approval."""

    def __init__(
        self,
        *,
        gate: asyncio.Event | None = None,
        permission_id: str | None = None,
        reply: str = "echo:ok",
    ) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self.gate = gate
        self.permission_id = permission_id
        self.reply = reply
        self.sent: list[str] = []
        self.permissions: list[tuple[str, bool]] = []
        self.steered: list[str] = []
        self.interrupted = False
        self.stopped = False
        self.started = False
        self.permission_sink = None
        self._session_id = "native-child"

    async def start(self, command, args, workspace, env=None) -> None:
        self.started = True

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        if self.permission_id is not None:
            self._queue.put_nowait(TransportEvent(
                event_type="tool_use",
                data={
                    "tool_name": "Bash",
                    "tool_id": "tool-1",
                    "tool_input": {"command": "ls"},
                },
                raw_text="tool_use",
            ))
            self._queue.put_nowait(TransportEvent(
                event_type="permission_request",
                data={
                    "request_id": self.permission_id,
                    "tool_name": "Bash",
                    "tool_input": {"command": "ls"},
                    "detail": "$ ls",
                },
                raw_text="permission",
            ))
            return None
        if self.gate is not None:
            await self.gate.wait()
        self._queue.put_nowait(TransportEvent(
            event_type="message",
            data={"text": self.reply},
            raw_text=self.reply,
        ))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"}))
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
        # Only the first turn asks for permission; later Manager turns echo.
        self.permission_id = None
        if self.permission_sink is not None:
            self.permission_sink(permission_id, approved, "resolved")
        self._queue.put_nowait(TransportEvent(
            event_type="tool_result",
            data={
                "tool_call_id": "tool-1",
                "tool_name": "Bash",
                "content": "ok",
                "is_error": False,
            },
            raw_text="tool_result",
        ))
        self._queue.put_nowait(TransportEvent(
            event_type="message",
            data={"text": f"approved:{approved}"},
            raw_text=f"approved:{approved}",
        ))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"}))
        return True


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


def _events(path: Path, event: str) -> list[dict]:
    return [
        row for row in _read_jsonl(path)
        if row.get("type") == "control_event" and row.get("event") == event
    ]


def _worker_events(path: Path) -> list[dict]:
    return [row for row in _read_jsonl(path) if row.get("type") == "worker_event"]


def _pairs(tmp_path: Path, *, child_status: str | None = None):
    parent = Session.create(tmp_path, "test-model", agent="manager")
    parent_id = parent.session_id
    parent_path = parent.path
    parent.close()
    child = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Child task",
    )
    child_id = child.session_id
    child_path = child.path
    if child_status is not None:
        child.set_control_state(lifecycle_status=child_status)
    child.close()
    return parent_id, parent_path, child_id, child_path


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.005)


def _wait_file(predicate, timeout: float = 2.0) -> None:
    deadline = time.time() + timeout
    while not predicate():
        if time.time() >= deadline:
            raise AssertionError("timed out waiting for persisted row")
        time.sleep(0.005)


# ---------------------------------------------------------------------------
# 1. old JSONL compatibility
# ---------------------------------------------------------------------------


def test_old_session_without_control_fields_uses_defaults(tmp_path: Path) -> None:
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

    meta = read_session_meta(old_path)
    assert meta["parent_session_id"] is None
    assert meta["controller"] == "manager"
    assert meta["lifecycle_status"] == "queued"
    assert meta["takeover_started_at"] is None
    assert meta["handed_back_at"] is None
    assert meta["last_controller_change_at"] is None

    loaded = Session.load(old_path, tmp_path)
    try:
        assert loaded.parent_session_id is None
        assert loaded.controller == "manager"
        assert loaded.lifecycle_status == "queued"
    finally:
        loaded.close()


# ---------------------------------------------------------------------------
# 2. HTTP: default read-only -> takeover -> user send -> handback -> record
# ---------------------------------------------------------------------------


def test_http_takeover_send_handback_and_record(
    tmp_path: Path, monkeypatch,
) -> None:
    project = register_project(tmp_path, project_id="demo")
    parent_id, parent_path, child_id, child_path = _pairs(tmp_path)
    transports: list[_ControlTransport] = []

    def fake_default(self):
        transport = _ControlTransport(reply="echo:ok")
        transports.append(transport)
        return transport, ["fake-worker"]

    monkeypatch.setattr(
        WorkerSessionRuntime, "_default_transport", fake_default)

    client = TestClient(create_app())
    base = f"/api/v2/agents/{project.id}"
    with client:
        # Default child is read-only.
        blocked = client.post(
            f"{base}/inject",
            json={"content": "hi", "session_id": child_id},
        )
        assert blocked.status_code == 409
        assert "managed by its parent" in blocked.json()["detail"]

        # Take over.
        taken = client.post(
            f"{base}/sessions/{child_id}/takeover")
        assert taken.status_code == 200, taken.text
        body = taken.json()
        assert body["status"] == "taken_over"
        assert body["already"] is False
        assert body["controller"] == "user"
        assert body["lifecycle_status"] == "user_takeover"
        assert body["takeover_started_at"]
        assert body["handed_back_at"] is None
        meta = read_session_meta(child_path)
        assert meta["controller"] == "user"
        assert meta["lifecycle_status"] == "user_takeover"
        assert len(_events(child_path, "takeover")) == 1

        # User can send into the taken-over child session.
        sent = client.post(
            f"{base}/inject",
            json={"content": "hello from user", "session_id": child_id},
        )
        assert sent.status_code == 200, sent.text
        _wait_file(lambda: any(
            row.get("type") == "message"
            and (row.get("message") or {}).get("role") == "assistant"
            and (row.get("message") or {}).get("content") == "echo:ok"
            for row in _read_jsonl(child_path)
        ))
        assert transports and transports[0].sent
        assert transports[0].sent[-1].endswith("hello from user")
        # Completion while user controls the Worker must not overwrite the
        # takeover lifecycle.
        meta = read_session_meta(child_path)
        assert meta["controller"] == "user"
        assert meta["lifecycle_status"] == "user_takeover"

        # Hand back.
        handed = client.post(
            f"{base}/sessions/{child_id}/handback")
        assert handed.status_code == 200, handed.text
        hbody = handed.json()
        assert hbody["status"] == "handed_back"
        assert hbody["already"] is False
        assert hbody["controller"] == "handoff_pending"
        assert hbody["lifecycle_status"] == "manager_review"
        assert hbody["takeover_started_at"]
        assert hbody["handed_back_at"]
        assert hbody["window"]["from"] == hbody["takeover_started_at"]
        assert hbody["window"]["to"] == hbody["handed_back_at"]
        assert hbody["counts"]["messages"] >= 2
        assert any(
            m.get("role") == "user" and m.get("content") == "hello from user"
            for m in hbody["record"]["messages"]
        )
        meta = read_session_meta(child_path)
        assert meta["controller"] == "handoff_pending"
        assert meta["lifecycle_status"] == "manager_review"
        assert meta["handed_back_at"] == hbody["handed_back_at"]
        assert len(_events(child_path, "handback")) == 1

        # Repeated handback is idempotent (no duplicate event).
        again = client.post(
            f"{base}/sessions/{child_id}/handback")
        assert again.status_code == 200
        assert again.json()["already"] is True
        assert again.json()["status"] == "already_handed_back"
        assert len(_events(child_path, "handback")) == 1

        # Manager-readable record entry.
        record_resp = client.get(
            f"{base}/sessions/{child_id}/handback")
        assert record_resp.status_code == 200
        record = record_resp.json()
        assert record["controller"] == "handoff_pending"
        assert record["lifecycle_status"] == "manager_review"
        assert any(
            m.get("content") == "hello from user"
            for m in record["record"]["messages"]
        )
        assert record["record"]["window"] == hbody["window"]

        # After handback the user cannot keep sending until Manager review.
        after = client.post(
            f"{base}/inject",
            json={"content": "after handback", "session_id": child_id},
        )
        assert after.status_code == 409
        assert "waiting for Manager review" in after.json()["detail"]

        # Parent session metadata is untouched.
        parent_meta = read_session_meta(parent_path)
        assert parent_meta["controller"] == "manager"
        assert parent_meta["lifecycle_status"] == "queued"
        assert parent_meta["takeover_started_at"] is None

    assert project.id == "demo"


# ---------------------------------------------------------------------------
# 3. runtime: approval / stop scoped + Manager blocked + records + claim
# ---------------------------------------------------------------------------


def test_takeover_approval_stop_and_manager_mutual_exclusion(
    tmp_path: Path,
) -> None:
    parent_id, parent_path, child_a_id, child_a_path = _pairs(tmp_path)
    child_b = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Child B",
    )
    child_b_id = child_b.session_id
    child_b.close()
    child_c = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Child C",
    )
    child_c_id = child_c.session_id
    child_c.close()
    child_d = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Child D",
    )
    child_d_id = child_d.session_id
    child_d.close()

    async def scenario() -> None:
        gate_b = asyncio.Event()
        gate_c = asyncio.Event()
        gate_d = asyncio.Event()
        approval_t = _ControlTransport(permission_id="perm-a")
        gate_b_t = _ControlTransport(gate=gate_b)
        gate_c_t = _ControlTransport(gate=gate_c)
        gate_d_t = _ControlTransport(gate=gate_d)
        # Transports are created lazily on each runtime's first send: b, c, d, a.
        remaining = [gate_b_t, gate_c_t, gate_d_t, approval_t]
        ws = _FakeWS()

        def factory():
            return remaining.pop(0), ["fake-worker"]

        registry = RuntimeRegistry(ws, transport_factory=factory)
        a = registry.get_or_create_session("p1", tmp_path, child_a_id)
        b = registry.get_or_create_session("p1", tmp_path, child_b_id)
        c = registry.get_or_create_session("p1", tmp_path, child_c_id)
        d = registry.get_or_create_session("p1", tmp_path, child_d_id)
        assert isinstance(a, WorkerSessionRuntime)
        assert isinstance(b, WorkerSessionRuntime)
        assert isinstance(c, WorkerSessionRuntime)
        assert isinstance(d, WorkerSessionRuntime)
        try:
            # Other workers B / C / D run under Manager; C and D are taken over.
            await b.send("other worker task")
            await c.send("other worker c task")
            await d.send("other worker d task")
            await _wait_until(
                lambda: bool(gate_b_t.sent) and bool(gate_c_t.sent)
                and bool(gate_d_t.sent))

            taken_a = registry.takeover_child_session("p1", tmp_path, child_a_id)
            assert taken_a["controller"] == "user"
            assert a.session.controller == "user"
            assert a.session.lifecycle_status == "user_takeover"
            # Takeover never restarts/stops the running Worker or drops its
            # native session storage.
            assert a.transport is None
            assert a.session.native_sessions == {}

            taken_c = registry.takeover_child_session("p1", tmp_path, child_c_id)
            assert taken_c["controller"] == "user"
            assert c.task is not None and not c.task.done()
            assert gate_c_t.stopped is False

            # User sends into A; Manager cannot send to the same taken Worker.
            assert_user_may_send(a.session)
            assert (await a.send("task under user control"))["status"] == "started"
            await _wait_until(lambda: bool(approval_t.sent))
            with pytest.raises(ChildControlError) as excinfo:
                await registry.manager_send_to_child(
                    "p1", tmp_path, child_a_id, "manager instruction")
            assert excinfo.value.code == "user_takeover"
            assert len(approval_t.sent) == 1
            assert all(
                "manager instruction" not in item for item in approval_t.sent
            )

            await _wait_until(lambda: a.status == "pending_approval")
            assert a.approver.current is not None
            # User can steer while an approval is pending.
            assert (await a.send("steer note"))["status"] == "queued"
            assert approval_t.steered == ["steer note"]
            # Tool/permission events are persisted in the child JSONL.
            events = _worker_events(child_a_path)
            assert any(
                e.get("event") == "tool_use" and e.get("controller") == "user"
                for e in events
            )
            assert any(
                e.get("event") == "permission_request"
                and e.get("controller") == "user"
                for e in events
            )

            # Wire the fake transport's permission sink the same way the
            # default transports do (runtime._on_permission_resolved).
            approval_t.permission_sink = a._on_permission_resolved
            # Approval only answers A; B and C keep running.
            assert registry.resolve_permission("p1", "perm-a", True) is True
            await _wait_until(
                lambda: approval_t.permissions == [("perm-a", True)])
            await asyncio.wait_for(a.task, timeout=2)
            assert a.status == "idle"
            assert gate_b_t.permissions == []
            assert gate_c_t.permissions == []
            assert b.status == "running"
            assert c.status == "running"
            assert any(
                e.get("event") == "approval_resolved"
                and e.get("approved") is True
                and e.get("controller") == "user"
                for e in _worker_events(child_a_path)
            )
            # Runtime completion during takeover did not mark succeeded.
            meta_a = read_session_meta(child_a_path)
            assert meta_a["controller"] == "user"
            assert meta_a["lifecycle_status"] == "user_takeover"

            # Stopping C by its session id only stops C (not B, not A).
            stopped = _stop_sub_agent_runtime(
                registry, "p1", "claude-code", child_c_id)
            assert stopped["status"] == "stopped"
            await asyncio.sleep(0.02)
            await asyncio.gather(c.task, return_exceptions=True)
            assert gate_c_t.interrupted is True
            assert gate_b_t.interrupted is False
            assert gate_b_t.stopped is False
            assert b.task is not None and not b.task.done()
            assert b.status == "running"
            assert approval_t.interrupted is False

            # Hand back A: state -> handoff_pending / manager_review.
            handed = registry.handback_child_session("p1", tmp_path, child_a_id)
            assert handed["status"] == "handed_back"
            assert handed["already"] is False
            assert handed["controller"] == "handoff_pending"
            assert handed["lifecycle_status"] == "manager_review"
            assert handed["record"]["counts"]["messages"] >= 2
            assert {
                e.get("event")
                for e in handed["record"]["tool_events"]
            } >= {"tool_use", "tool_result"}
            assert {
                e.get("event")
                for e in handed["record"]["approval_events"]
            } >= {"permission_request", "approval_resolved"}
            assert handed["record"]["window"]["from"] == handed["takeover_started_at"]
            assert handed["record"]["window"]["to"] == handed["handed_back_at"]
            assert any(
                e.get("event") == "takeover"
                for e in handed["record"]["control_events"]
            )
            # Handback does not restart/stop the Worker or mark success.
            assert approval_t.stopped is False
            assert a.status == "idle"
            assert a.session.lifecycle_status == "manager_review"
            assert len(_events(child_a_path, "handback")) == 1

            # Manager still cannot send until it reads/claims the record.
            with pytest.raises(ChildControlError) as excinfo:
                await registry.manager_send_to_child(
                    "p1", tmp_path, child_a_id, "manager too early")
            assert excinfo.value.code == "handback_pending"
            assert len(approval_t.sent) == 1

            claimed = registry.claim_child_handback(
                "p1", tmp_path, child_a_id)
            assert claimed["status"] == "claimed"
            assert claimed["controller"] == "manager"
            assert claimed["lifecycle_status"] == "manager_review"
            assert claimed["record"] == handed["record"]
            assert claimed["already"] is False
            assert registry.claim_child_handback(
                "p1", tmp_path, child_a_id)["already"] is True

            # After reading the record, Manager control resumes on the same
            # Worker session (no restart/new session).
            resumed = await registry.manager_send_to_child(
                "p1", tmp_path, child_a_id, "manager resumes")
            assert resumed["status"] == "started"
            await asyncio.wait_for(a.task, timeout=2)
            assert approval_t.sent[-1].endswith("manager resumes")
            assert a.session.session_id == child_a_id
            meta_a = read_session_meta(child_a_path)
            assert meta_a["controller"] == "manager"
            assert meta_a["lifecycle_status"] == "succeeded"
            assert len(_events(child_a_path, "manager_claim")) == 1

            # Handback while the Worker is still running must neither restart
            # nor stop it; completion after handback stays manager_review.
            taken_d = registry.takeover_child_session("p1", tmp_path, child_d_id)
            assert taken_d["controller"] == "user"
            assert d.task is not None and not d.task.done()
            handed_d = registry.handback_child_session("p1", tmp_path, child_d_id)
            assert handed_d["controller"] == "handoff_pending"
            assert handed_d["lifecycle_status"] == "manager_review"
            assert d.task is not None and not d.task.done()
            assert d.status == "running"
            assert gate_d_t.stopped is False
            assert len(gate_d_t.sent) == 1
            gate_d.set()
            await asyncio.wait_for(d.task, timeout=2)
            assert d.status == "idle"
            assert len(gate_d_t.sent) == 1  # no restart / no new turn
            meta_d = read_session_meta(child_d_path := (
                tmp_path / ".agent" / "sessions" / f"{child_d_id}.jsonl"))
            assert meta_d["controller"] == "handoff_pending"
            assert meta_d["lifecycle_status"] == "manager_review"

            # Broadcast for parent session linkage.
            control_events = [
                payload for _, payload in ws.events
                if payload.get("type") == "child_session.control_changed"
                and payload.get("session_id") == child_a_id
            ]
            assert any(
                e.get("event") == "takeover"
                and e.get("parent_session_id") == parent_id
                and e.get("controller") == "user"
                for e in control_events
            )
            assert any(
                e.get("event") == "handback"
                and e.get("parent_session_id") == parent_id
                and e.get("controller") == "handoff_pending"
                and e.get("lifecycle_status") == "manager_review"
                for e in control_events
            )

            # Parent and unrelated workers unaffected by A's handback.
            parent_meta = read_session_meta(parent_path)
            assert parent_meta["controller"] == "manager"
            assert parent_meta["lifecycle_status"] == "queued"
            assert b.task is not None and not b.task.done()
            assert b.status == "running"
        finally:
            gate_b.set()
            gate_c.set()
            gate_d.set()
            for runtime in (a, b, c, d):
                if runtime.task is not None and not runtime.task.done():
                    runtime.task.cancel()
            for runtime in (a, b, c, d):
                if runtime.task is not None:
                    await asyncio.gather(
                        runtime.task, return_exceptions=True)
            registry.close_project("p1")

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 4. duplicate / invalid transitions
# ---------------------------------------------------------------------------


def test_duplicate_and_invalid_control_transitions(tmp_path: Path) -> None:
    parent_id, parent_path, child_id, child_path = _pairs(tmp_path)
    other_child = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Other child",
    )
    other_id = other_child.session_id
    other_child.close()
    cancelled = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Cancelled child",
    )
    cancelled_id = cancelled.session_id
    cancelled.set_control_state(lifecycle_status="cancelled")
    cancelled.close()

    registry = RuntimeRegistry(_FakeWS())
    try:
        first = registry.takeover_child_session("p1", tmp_path, child_id)
        assert first["status"] == "taken_over"
        assert first["already"] is False
        second = registry.takeover_child_session("p1", tmp_path, child_id)
        assert second["status"] == "already_taken_over"
        assert second["already"] is True
        assert len(_events(child_path, "takeover")) == 1

        # Handback requires user control.
        with pytest.raises(ChildControlError) as excinfo:
            registry.handback_child_session("p1", tmp_path, other_id)
        assert excinfo.value.code == "controller_not_user"

        # Non-Worker-child (manager session) rejected.
        with pytest.raises(ChildControlError) as excinfo:
            registry.takeover_child_session("p1", tmp_path, parent_id)
        assert excinfo.value.code == "not_worker_child"
        assert excinfo.value.status == 422
        with pytest.raises(ChildControlError) as excinfo:
            registry.handback_child_session("p1", tmp_path, parent_id)
        assert excinfo.value.code == "not_worker_child"

        # Cancelled child rejected.
        with pytest.raises(ChildControlError) as excinfo:
            registry.takeover_child_session("p1", tmp_path, cancelled_id)
        assert excinfo.value.code == "session_cancelled"

        # Missing session / no record.
        with pytest.raises(ChildControlError) as excinfo:
            registry.takeover_child_session("p1", tmp_path, "missing-session")
        assert excinfo.value.code == "session_not_found"
        assert registry.read_child_handback("p1", tmp_path, other_id) is None

        # First handback succeeds; repeat is idempotent; re-takeover while
        # handoff_pending is rejected.
        handed = registry.handback_child_session("p1", tmp_path, child_id)
        assert handed["status"] == "handed_back"
        again = registry.handback_child_session("p1", tmp_path, child_id)
        assert again["status"] == "already_handed_back"
        assert again["already"] is True
        assert len(_events(child_path, "handback")) == 1
        with pytest.raises(ChildControlError) as excinfo:
            registry.takeover_child_session("p1", tmp_path, child_id)
        assert excinfo.value.code == "handoff_pending"
    finally:
        registry.close_project("p1")


# ---------------------------------------------------------------------------
# 9. handback window boundaries use JSONL row order, not coarse timestamps
# ---------------------------------------------------------------------------


def test_handback_window_uses_jsonl_order_when_all_timestamps_match(
    tmp_path: Path, monkeypatch,
) -> None:
    session = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id="parent-window", name="Window order",
    )
    try:
        monkeypatch.setattr(time, "time", lambda: 1000.0)
        session.append({"role": "user", "content": "pre-takeover"})
        child_control.takeover_child_session(session)
        session.append({"role": "user", "content": "during-takeover"})
        session.record_worker_event(
            "tool_result", tool_name="Bash", tool_call_id="mid",
            content="mid-tool", is_error=False,
        )
        handed = child_control.handback_child_session(session)
        session.record_worker_event(
            "tool_result", tool_name="Bash", tool_call_id="post",
            content="post-tool", is_error=False,
        )
        session.append({"role": "assistant", "content": "post-handback"})

        record = child_control.read_handback_record(session)
        assert record is not None
        body = record["record"]
        assert [m["content"] for m in body["messages"]] == ["during-takeover"]
        assert [e.get("content") for e in body["tool_events"]] == ["mid-tool"]
        control_events = [e.get("event") for e in body["control_events"]]
        assert "takeover" in control_events
        assert "handback" not in control_events
        # The record handed back at handback time matches a later read: no
        # post-handback row can leak in even at the same timestamp.
        assert handed["counts"] == body["counts"]
        assert body["counts"]["messages"] == 1
        assert body["counts"]["tool_events"] == 1
    finally:
        session.close()


# ---------------------------------------------------------------------------
# 10. session route identifiers stay inside the flat sessions directory
# ---------------------------------------------------------------------------


def test_control_routes_reject_path_traversal_session_ids(tmp_path: Path) -> None:
    registry = RuntimeRegistry(_FakeWS())
    try:
        for operation in (
            lambda: registry.takeover_child_session(
                "p1", tmp_path, r"..\..\outside"),
            lambda: registry.handback_child_session(
                "p1", tmp_path, r"..\..\outside"),
            lambda: registry.read_child_handback(
                "p1", tmp_path, r"..\..\outside"),
            lambda: registry.read_child_review(
                "p1", tmp_path, r"..\..\outside"),
            lambda: registry.claim_child_handback(
                "p1", tmp_path, r"..\..\outside"),
        ):
            with pytest.raises(ChildControlError) as excinfo:
                operation()
            assert excinfo.value.code == "invalid_session_id"
            assert excinfo.value.status == 422

        assert registry.get_or_create_session(
            "p1", tmp_path, r"..\..\outside") is None
    finally:
        registry.close_project("p1")


def test_dispatch_rejects_path_traversal_parent_session_id(tmp_path: Path) -> None:
    registry = RuntimeRegistry(_FakeWS())

    async def scenario() -> None:
        with pytest.raises(ValueError, match="invalid parent session id"):
            await registry._dispatch_worker_async(
                "p1", tmp_path, r"..\..\outside", "claude-code", "task", None)

    try:
        asyncio.run(scenario())
    finally:
        registry.close_project("p1")
