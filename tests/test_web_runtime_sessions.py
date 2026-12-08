# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Batch 4：会话级 runtime、worker transport 与同项目并发隔离。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web.runtime import RuntimeRegistry, SessionRuntime
from keeper.web.worker_runtime import WorkerSessionRuntime


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))


class _FakeTransport(AgentTransport):
    def __init__(self) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self.started = False
        self.stopped = False
        self.sent: list[str] = []
        self.permissions: list[tuple[str, bool]] = []
        self._session_id = "native-1"

    async def start(self, command: str, args: list[str], workspace: str,
                    env: dict | None = None) -> None:
        self.started = True

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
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
        self.stopped = True

    async def respond_to_permission(
        self, permission_id: str, approved: bool
    ) -> bool:
        self.permissions.append((permission_id, approved))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"}))
        return True

    async def steer(self, message: str) -> bool:
        self.sent.append(f"steer:{message}")
        return True


class _ApprovalTransport(_FakeTransport):
    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        self._queue.put_nowait(TransportEvent(
            event_type="permission_request",
            data={
                "request_id": "perm-1",
                "tool_name": "Bash",
                "tool_input": {"command": "rm -rf /"},
            },
            raw_text="Permission requested: Bash",
        ))
        return None


def _registry():
    ws = _FakeWS()
    transports: list[_FakeTransport] = []

    def factory():
        transport = _FakeTransport()
        transports.append(transport)
        return transport, ["fake-transport"]

    return RuntimeRegistry(ws, transport_factory=factory), ws, transports


def test_sessions_are_isolated_and_events_carry_their_session(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        registry, ws, _transports = _registry()
        manager = registry.create_session("p1", tmp_path, agent="manager")
        worker = registry.create_session("p1", tmp_path, agent="claude-code")
        try:
            assert isinstance(manager, SessionRuntime)
            assert isinstance(worker, WorkerSessionRuntime)
            assert manager.session.session_id != worker.session.session_id
            assert registry.get("p1") is manager
            assert registry.get_session("p1", worker.session.session_id) is worker

            assert await worker.send("hello") == {
                "status": "started", "nonce": None}
            await worker.task

            # 首次派发带继承提示；fake transport 回显整段 prompt。
            assert len(worker.transport.sent) == 1
            assert worker.transport.sent[0].endswith("hello")
            assert "## 项目记忆" in worker.transport.sent[0]
            assert worker.last_terminal_event == "success"
            messages = worker.session.messages
            assert messages[0] == {
                "role": "user", "content": "hello", "target": "claude-code"}
            assert messages[1] == {
                "role": "system",
                "source": "daemon",
                "content": "[Sub-agent] claude-code started",
            }
            assert messages[2]["role"] == "assistant"
            assert messages[2]["source"] == "sub_agent"
            assert messages[2]["sub_agent_handle"] == "claude-code"
            assert messages[2]["content"].startswith("echo:")
            assert messages[2]["content"].endswith("hello")
            assert messages[3]["content"].startswith(
                "[Sub-agent] claude-code completed. Summary: echo:")
            assert messages[3]["content"].endswith("hello")
            assert len(messages) == 4
            assert manager.session.messages == []

            session_ids = {payload.get("session_id") for _, payload in ws.events}
            assert worker.session.session_id in session_ids
            assert manager.session.session_id not in session_ids
            sources = {
                payload.get("source") for _, payload in ws.events
                if payload.get("type") == "chat.sub_agent_message"
            }
            assert sources == {"claude-code"}
            assert "sub_agent.dispatched" in {
                payload.get("type") for _, payload in ws.events}
            assert "sub_agent.completed" in {
                payload.get("type") for _, payload in ws.events}
        finally:
            registry.close_session("p1", worker.session.session_id)
            manager.close()

    asyncio.run(scenario())


def test_worker_permission_is_resolved_through_the_registry(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        ws = _FakeWS()
        transports: list[_FakeTransport] = []

        def factory():
            transport = _ApprovalTransport()
            transports.append(transport)
            return transport, ["fake-transport"]

        registry = RuntimeRegistry(ws, transport_factory=factory)
        worker = registry.create_session("p1", tmp_path, agent="claude-code")
        try:
            await worker.send("do it")
            for _ in range(50):
                if worker.approver.current is not None:
                    break
                await asyncio.sleep(0.01)
            assert worker.status == "pending_approval"
            assert worker.approver.current is not None
            assert worker.approver.current["tool_call_id"] == "perm-1"

            assert registry.resolve_permission("p1", "perm-1", True) is True
            await worker.task

            assert transports[0].permissions == [("perm-1", True)]
            assert worker.approver.current is None
            assert worker.status == "idle"
            types = [payload["type"] for _, payload in ws.events]
            assert "approval.request" in types
            approval = next(
                payload for _, payload in ws.events
                if payload["type"] == "approval.request")
            assert approval["session_id"] == worker.session.session_id
            assert approval["tool_call_id"] == "perm-1"
            assert approval["source"] == "claude-code"
        finally:
            registry.close_session("p1", worker.session.session_id)

    asyncio.run(scenario())


def test_legacy_manager_never_binds_a_worker_session(tmp_path: Path) -> None:
    registry, _ws, _transports = _registry()
    worker = registry.create_session("p1", tmp_path, agent="claude-code")
    manager = registry.get_or_create("p1", tmp_path)
    try:
        assert isinstance(manager, SessionRuntime)
        assert manager.session.agent == "manager"
        assert manager.session.session_id != worker.session.session_id
    finally:
        manager.close()
        worker.close()


def test_new_session_rekeys_the_legacy_manager(tmp_path: Path) -> None:
    registry, _ws, _transports = _registry()
    manager = registry.get_or_create("p1", tmp_path)
    old_id = manager.session.session_id
    try:
        new_id = manager.new_session()
        assert new_id != old_id
        assert registry.get_session("p1", old_id) is None
        assert registry.get_session("p1", new_id) is manager
        assert registry.get("p1") is manager
    finally:
        manager.close()


def test_get_or_create_session_reloads_a_closed_worker(tmp_path: Path) -> None:
    registry, _ws, _transports = _registry()
    worker = registry.create_session("p1", tmp_path, agent="claude-code")
    session_id = worker.session.session_id
    registry.close_session("p1", session_id)

    loaded = registry.get_or_create_session("p1", tmp_path, session_id)
    try:
        assert isinstance(loaded, WorkerSessionRuntime)
        assert loaded.session.session_id == session_id
        assert loaded.session.agent == "claude-code"
    finally:
        loaded.close()


def test_worker_aclose_stops_the_transport(tmp_path: Path) -> None:
    async def scenario() -> None:
        ws = _FakeWS()
        transports: list[_FakeTransport] = []

        def factory():
            transport = _FakeTransport()
            transports.append(transport)
            return transport, ["fake-transport"]

        registry = RuntimeRegistry(ws, transport_factory=factory)
        worker = registry.create_session("p1", tmp_path, agent="claude-code")
        await worker.send("hello")
        await worker.task
        await worker.aclose()
        assert transports[0].stopped is True
        registry.close_session("p1", worker.session.session_id)

    asyncio.run(scenario())


def test_close_project_drops_every_session(tmp_path: Path) -> None:
    registry, _ws, _transports = _registry()
    registry.create_session("p1", tmp_path, agent="manager")
    registry.create_session("p1", tmp_path, agent="claude-code")
    assert len(registry.all_for_project("p1")) == 2

    registry.close_project("p1")

    assert registry.all_for_project("p1") == []
    assert registry.get("p1") is None
