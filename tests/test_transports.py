# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Batch 0 transport 接口单测：只测协议形状，不接真实 CLI。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from keeper.transports.base import EVENT_TYPES, AgentTransport, TransportEvent


class FakeTransport(AgentTransport):
    """最小实现：只验证基类契约，不启动任何进程。"""

    def __init__(self) -> None:
        self.started: tuple | None = None
        self.sent: list[str] = []
        self.stopped = False
        self._alive = False
        self._events: list[TransportEvent] = []

    async def start(
        self,
        command: str,
        args: list[str],
        workspace: str,
        env: dict | None = None,
    ) -> None:
        self.started = (command, args, workspace, env)
        self._alive = True

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        return None

    async def read_stream(self) -> AsyncIterator[TransportEvent]:
        while self._events:
            yield self._events.pop(0)

    async def stop(self) -> None:
        self.stopped = True
        self._alive = False

    def is_alive(self) -> bool:
        return self._alive


def test_event_types_match_the_port_protocol() -> None:
    assert EVENT_TYPES == frozenset({
        "message",
        "tool_use",
        "tool_result",
        "thinking",
        "permission_request",
        "status",
        "error",
        "session_created",
        "thread_started",
        "turn_complete",
    })


def test_transport_event_defaults() -> None:
    event = TransportEvent(event_type="message")
    assert event.event_type == "message"
    assert event.data == {}
    assert event.raw_text == ""


def test_transport_event_data_is_not_shared_between_instances() -> None:
    first = TransportEvent(event_type="message")
    second = TransportEvent(event_type="tool_use")
    first.data["text"] = "hi"
    assert second.data == {}


def test_agent_transport_cannot_be_instantiated_directly() -> None:
    with pytest.raises(TypeError):
        AgentTransport()  # type: ignore[abstract]


def test_abstract_surface_matches_the_port_contract() -> None:
    assert set(AgentTransport.__abstractmethods__) == {
        "start",
        "send",
        "read_stream",
        "stop",
        "is_alive",
    }
    # 非抽象但属于契约的成员：会话 id、恢复、回应审批。
    assert isinstance(AgentTransport.session_id, property)
    assert hasattr(AgentTransport, "resume")
    assert hasattr(AgentTransport, "respond_to_permission")


def test_fake_transport_lifecycle() -> None:
    async def scenario() -> None:
        transport = FakeTransport()
        assert transport.is_alive() is False
        assert transport.session_id is None

        await transport.start("claude", ["-p"], "/tmp/project", {"A": "1"})
        assert transport.is_alive() is True
        assert transport.started == ("claude", ["-p"], "/tmp/project", {"A": "1"})

        assert await transport.send("hello") is None
        assert transport.sent == ["hello"]

        await transport.stop()
        assert transport.is_alive() is False
        assert transport.stopped is True

    asyncio.run(scenario())


def test_read_stream_yields_transport_events() -> None:
    async def scenario() -> None:
        transport = FakeTransport()
        transport._events = [
            TransportEvent(event_type="message", data={"text": "a"}, raw_text="a"),
            TransportEvent(event_type="turn_complete", data={"cause": "success"}),
        ]
        seen = [event async for event in transport.read_stream()]
        assert [event.event_type for event in seen] == ["message", "turn_complete"]
        assert seen[0].raw_text == "a"

    asyncio.run(scenario())


def test_default_resume_is_not_supported() -> None:
    async def scenario() -> None:
        with pytest.raises(NotImplementedError):
            await FakeTransport().resume("native-session-id")

    asyncio.run(scenario())


def test_default_respond_to_permission_is_a_noop() -> None:
    async def scenario() -> None:
        assert await FakeTransport().respond_to_permission("req-1", True) is False

    asyncio.run(scenario())


def test_default_interrupt_falls_back_to_stop() -> None:
    async def scenario() -> None:
        transport = FakeTransport()
        await transport.start("agent", [], "/tmp/project")
        await transport.interrupt()
        assert transport.stopped is True

    asyncio.run(scenario())


def test_default_steer_is_unsupported() -> None:
    async def scenario() -> None:
        assert await FakeTransport().steer("hello") is False

    asyncio.run(scenario())
