# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""阶段一：Web Manager 单 Worker 子会话派发（fake transport，离线）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from keeper.llm import LLMResponse
from keeper.projects import register_project
from keeper.session import Session, read_session_meta
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web import runtime as runtime_module
from keeper.web.app import _stop_sub_agent_runtime, create_app
from keeper.web.runtime import RuntimeRegistry, SessionRuntime
from keeper.web.worker_runtime import WorkerSessionRuntime


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))

    def broadcast_global(self, payload: dict) -> None:
        return None


class _ControllableTransport(AgentTransport):
    """Fake Web worker transport with optional gate and permission request."""

    def __init__(
        self,
        *,
        gate: asyncio.Event | None = None,
        permission_id: str | None = None,
        native_id: str = "native-child",
    ) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self.gate = gate
        self.permission_id = permission_id
        self._session_id = native_id
        self.sent: list[str] = []
        self.permissions: list[tuple[str, bool]] = []
        self.interrupted = False
        self.stopped = False
        self.started = False

    async def start(self, command, args, workspace, env=None) -> None:
        self.started = True

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        if self.permission_id is not None:
            self._queue.put_nowait(TransportEvent(
                event_type="permission_request",
                data={
                    "request_id": self.permission_id,
                    "tool_name": "Bash",
                    "tool_input": {"command": "echo hi"},
                },
                raw_text="Permission requested: Bash",
            ))
            return None
        if self.gate is not None:
            await self.gate.wait()
        self._queue.put_nowait(TransportEvent(
            event_type="message",
            data={"text": f"echo:{message}"},
            raw_text=f"echo:{message}",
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
        return True

    async def respond_to_permission(
        self, permission_id: str, approved: bool
    ) -> bool:
        self.permissions.append((permission_id, approved))
        self._queue.put_nowait(TransportEvent(
            event_type="message",
            data={"text": f"approved:{approved}"},
            raw_text=f"approved:{approved}",
        ))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"}))
        return True


class _SimpleLLM:
    """Manager LLM: one immediate assistant reply; no provider call."""

    async def chat(self, messages, tools=None, **kwargs) -> LLMResponse:
        return LLMResponse(
            message={"role": "assistant", "content": "manager-ok"},
            usage={},
        )


def _registry_with(transports: list[_ControllableTransport]):
    ws = _FakeWS()
    remaining = list(transports)

    def factory():
        if not remaining:
            raise AssertionError("unexpected extra worker transport")
        return remaining.pop(0), ["fake-worker"]

    return RuntimeRegistry(ws, transport_factory=factory), ws


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.005)


def _dispatch(
    manager: SessionRuntime, worker: str, task: str, label: str | None = None,
):
    tool = manager.registry.get("dispatch_task")
    assert tool is not None, "Web Manager registry must expose dispatch_task"
    args = {"worker": worker, "task": task}
    if label is not None:
        args["label"] = label
    return tool.execute(args)


async def _close_children(*children) -> None:
    """Let cancelled/pending worker tasks finish writing before closing."""
    tasks = [
        child.task for child in children
        if child is not None and getattr(child, "task", None) is not None
        and not child.task.done()
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# 1. old session compatibility / parent field persistence
# ---------------------------------------------------------------------------


def test_old_session_without_parent_is_top_level(tmp_path: Path) -> None:
    sessions_dir = tmp_path / ".agent" / "sessions"
    sessions_dir.mkdir(parents=True)
    old_path = sessions_dir / "old-session.jsonl"
    old_path.write_text(json.dumps({
        "type": "meta",
        "version": 1,
        "session_id": "old-session",
        "created_at": "2026-01-01T00:00:00",
        "cwd": str(tmp_path),
        "model": "test-model",
    }) + "\n", encoding="utf-8")

    meta = read_session_meta(old_path)
    assert meta["parent_session_id"] is None
    loaded = Session.load(old_path, tmp_path)
    try:
        assert loaded.parent_session_id is None
    finally:
        loaded.close()


def test_sessions_route_exposes_parent_and_blocks_child_inject(
    tmp_path: Path,
) -> None:
    project = register_project(tmp_path, project_id="demo")
    parent = Session.create(tmp_path, "test-model", agent="manager")
    parent_id = parent.session_id
    parent.close()
    child = Session.create(
        tmp_path, "test-model", agent="claude-code",
        parent_session_id=parent_id, name="Child task",
    )
    child_id = child.session_id
    child.close()

    client = TestClient(create_app())
    with client:
        rows = client.get(
            f"/api/v2/projects/{project.id}/sessions").json()["sessions"]
        by_id = {row["session_id"]: row for row in rows}
        assert by_id[parent_id]["parent_session_id"] is None
        assert by_id[child_id]["parent_session_id"] == parent_id
        assert by_id[child_id]["name"] == "Child task"

        response = client.post(
            f"/api/v2/agents/{project.id}/inject",
            json={"content": "hello child", "session_id": child_id},
        )
        assert response.status_code == 409
        assert "managed by its parent" in response.json()["detail"]


# ---------------------------------------------------------------------------
# 2. dispatch returns first; manager keeps processing
# ---------------------------------------------------------------------------


def test_dispatch_returns_before_worker_finishes_and_manager_continues(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(
        runtime_module, "_make_llm", lambda config: _SimpleLLM())

    async def scenario() -> None:
        gate = asyncio.Event()
        transport = _ControllableTransport(gate=gate)
        registry, ws = _registry_with([transport])
        manager = registry.create_chat_session("p1", tmp_path)
        assert isinstance(manager, SessionRuntime)
        try:
            result = await asyncio.to_thread(
                _dispatch, manager, "claude-code", "build the thing", "Build")
            assert result.ok, result.content
            payload = json.loads(result.content)
            assert payload["status"] == "dispatched"
            assert payload["worker"] == "claude-code"
            parent_id = manager.session.session_id
            child_id = payload["session_id"]
            assert payload["parent_session_id"] == parent_id
            assert child_id != parent_id

            child = registry.get_session("p1", child_id)
            assert isinstance(child, WorkerSessionRuntime)
            assert child.agent == "claude-code"
            await _wait_until(lambda: bool(transport.sent))
            assert child.session.parent_session_id == parent_id
            assert child.session.messages[0] == {
                "role": "user", "content": "build the thing",
                "target": "claude-code",
            }
            meta = read_session_meta(child.session.path)
            assert meta["parent_session_id"] == parent_id
            assert meta["agent"] == "claude-code"
            assert meta["name"] == "Build"
            # Worker still blocked in its turn: dispatch did not wait for it.
            assert child.task is not None and not child.task.done()
            assert child.status == "running"

            # Manager continues handling the next user message right away.
            sent = await manager.send("next manager message")
            assert sent["status"] == "started"
            await asyncio.wait_for(manager.task, timeout=2)
            assert manager.last_terminal_event is not None
            assert child.status == "running"
            assert child.task is not None and not child.task.done()
            assert any(
                m.get("role") == "user"
                and m.get("content") == "next manager message"
                for m in manager.session.messages
            )

            types = [payload["type"] for _, payload in ws.events]
            assert "session.created" in types
            assert "agent.status" in types

            gate.set()
            await asyncio.wait_for(child.task, timeout=2)
            assert child.status == "idle"
            assert child.last_terminal_event == "success"
            contents = [m.get("content", "") for m in child.session.messages]
            assert any(c.startswith("[Sub-agent] claude-code completed.")
                       for c in contents)
            # Worker events are routed by the child session id, not the parent.
            child_events = [
                payload for _, payload in ws.events
                if payload.get("session_id") == child_id
            ]
            assert any(p.get("type") == "sub_agent.completed"
                       for p in child_events)
            assert any(p.get("type") == "chat.sub_agent_message"
                       for p in child_events)
            assert not any(
                payload.get("type") == "sub_agent.dispatched"
                and payload.get("session_id") == parent_id
                for _, payload in ws.events
            )
        finally:
            gate.set()
            child = locals().get("child")
            await _close_children(child)
            registry.close_project("p1")

    asyncio.run(scenario())


def test_dispatch_rejects_unsupported_worker(tmp_path: Path) -> None:
    async def scenario() -> None:
        registry, _ws = _registry_with([])
        manager = registry.create_chat_session("p1", tmp_path)
        try:
            result = await asyncio.to_thread(
                _dispatch, manager, "pi", "unsupported")
            assert not result.ok
            assert "unsupported Web worker" in result.content
            assert len(registry.all_for_project("p1")) == 1
        finally:
            registry.close_project("p1")

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. switching sessions keeps the child worker running
# ---------------------------------------------------------------------------


def test_switching_session_keeps_child_worker_running(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(
        runtime_module, "_make_llm", lambda config: _SimpleLLM())

    async def scenario() -> None:
        gate = asyncio.Event()
        transport = _ControllableTransport(gate=gate)
        registry, _ws = _registry_with([transport])
        manager = registry.create_chat_session("p1", tmp_path)
        other = registry.create_session("p1", tmp_path, agent="manager")
        other_id = other.session.session_id
        try:
            result = await asyncio.to_thread(
                _dispatch, manager, "claude-code", "long task")
            assert result.ok, result.content
            child_id = json.loads(result.content)["session_id"]
            child = registry.get_session("p1", child_id)
            await _wait_until(lambda: bool(transport.sent))

            # Switching the manager's viewed session must not tear down a
            # Manager-dispatched child (the pin-worker cleanup path stays).
            manager.switch_session(other_id)
            assert manager.session.session_id == other_id
            assert child.task is not None and not child.task.done()
            assert child.status == "running"
            assert transport.stopped is False
            assert registry.get_session("p1", child_id) is child

            # Creating a new manager session is also not a child stop.
            manager.new_session()
            assert child.task is not None and not child.task.done()
            assert transport.stopped is False

            gate.set()
            await asyncio.wait_for(child.task, timeout=2)
            assert child.status == "idle"
            assert child.last_terminal_event == "success"
            # The child remains in the registry and can be reopened/read.
            reloaded = registry.get_or_create_session("p1", tmp_path, child_id)
            assert reloaded is child
            assert any(
                m.get("role") == "assistant"
                and isinstance(m.get("content"), str)
                and m["content"].startswith("echo:")
                for m in reloaded.session.messages
            )
        finally:
            gate.set()
            child = locals().get("child")
            await _close_children(child)
            registry.close_project("p1")

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 4. approval and stop are scoped to the target child session
# ---------------------------------------------------------------------------


def test_approval_and_stop_only_affect_the_target_child(tmp_path: Path) -> None:
    async def scenario() -> None:
        gate_a = asyncio.Event()
        gate_b = asyncio.Event()
        gate_c = asyncio.Event()
        perm_transport = _ControllableTransport(permission_id="perm-a")
        transport_b = _ControllableTransport(gate=gate_b)
        transport_c = _ControllableTransport(gate=gate_c)
        registry, ws = _registry_with([perm_transport, transport_b, transport_c])
        manager = registry.create_chat_session("p1", tmp_path)
        try:
            a_res = await asyncio.to_thread(
                _dispatch, manager, "claude-code", "task a")
            b_res = await asyncio.to_thread(
                _dispatch, manager, "claude-code", "task b")
            c_res = await asyncio.to_thread(
                _dispatch, manager, "claude-code", "task c")
            for res in (a_res, b_res, c_res):
                assert res.ok, res.content
            child_a = registry.get_session(
                "p1", json.loads(a_res.content)["session_id"])
            child_b = registry.get_session(
                "p1", json.loads(b_res.content)["session_id"])
            child_c = registry.get_session(
                "p1", json.loads(c_res.content)["session_id"])

            await _wait_until(lambda: child_a.status == "pending_approval")
            await _wait_until(lambda: bool(transport_b.sent))
            await _wait_until(lambda: bool(transport_c.sent))
            assert child_a.approver.current is not None
            assert child_a.approver.current["tool_call_id"] == "perm-a"

            approval_events = [
                payload for _, payload in ws.events
                if payload.get("type") == "approval.request"
            ]
            assert [e["session_id"] for e in approval_events] == [
                child_a.session.session_id]

            # Approve only child A's permission id.
            assert registry.resolve_permission("p1", "perm-a", True) is True
            await _wait_until(
                lambda: perm_transport.permissions == [("perm-a", True)])
            assert transport_b.permissions == []
            assert transport_c.permissions == []
            await asyncio.wait_for(child_a.task, timeout=2)
            assert child_a.status == "idle"
            assert child_b.status == "running"
            assert child_c.status == "running"
            assert transport_b.stopped is False
            assert transport_c.stopped is False

            # Stop only child B by session id (same worker slug for C).
            stopped = _stop_sub_agent_runtime(
                registry, "p1", "claude-code", child_b.session.session_id)
            assert stopped["status"] == "stopped"
            await asyncio.sleep(0.02)
            assert transport_b.interrupted is True
            assert transport_c.interrupted is False
            assert transport_c.stopped is False
            assert child_c.status == "running"
            assert child_c.task is not None and not child_c.task.done()
            await asyncio.gather(child_b.task, return_exceptions=True)

            gate_c.set()
            await asyncio.wait_for(child_c.task, timeout=2)
            assert child_c.status == "idle"
            assert child_c.last_terminal_event == "success"
            stopped_events = [
                payload for _, payload in ws.events
                if payload.get("type") == "sub_agent.stopped"
            ]
            assert [e["session_id"] for e in stopped_events] == [
                child_b.session.session_id]
        finally:
            gate_a.set()
            gate_b.set()
            gate_c.set()
            await _close_children(
                locals().get("child_a"),
                locals().get("child_b"),
                locals().get("child_c"),
            )
            registry.close_project("p1")

    asyncio.run(scenario())
