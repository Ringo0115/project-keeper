# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Batch 1：Claude Code SDK transport 单测（假 SDK，不启真实 CLI）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from keeper.transports.claude_sdk_transport import (
    HAS_SDK,
    MAX_BUFFER_SIZE,
    ClaudeSDKTransport,
)

if HAS_SDK:
    from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
    from claude_agent_sdk.types import (
        AssistantMessage,
        ResultMessage,
        SystemMessage,
        TextBlock,
        ThinkingBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )
else:  # pragma: no cover - exercised only where the SDK is absent
    AssistantMessage = ResultMessage = SystemMessage = object
    TextBlock = ThinkingBlock = ToolResultBlock = ToolUseBlock = UserMessage = object
    PermissionResultAllow = PermissionResultDeny = object

pytestmark = pytest.mark.skipif(not HAS_SDK, reason="claude-agent-sdk not installed")


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _assistant(
    *blocks,
    uuid: str | None = None,
    usage: dict | None = None,
    model: str = "claude-x",
    parent: str | None = None,
    error: str | None = None,
) -> AssistantMessage:
    return AssistantMessage(
        content=list(blocks), model=model, parent_tool_use_id=parent,
        error=error, usage=usage, uuid=uuid,
    )


def _result(
    *,
    is_error: bool = False,
    session_id: str = "sdk-session-1",
    usage: dict | None = None,
    model_usage: dict | None = None,
    result: str | None = None,
    api_error_status: int | None = None,
) -> ResultMessage:
    return ResultMessage(
        subtype="error" if is_error else "success",
        duration_ms=10, duration_api_ms=8, is_error=is_error, num_turns=1,
        session_id=session_id, total_cost_usd=0.01, usage=usage or {},
        result=result, structured_output=None, model_usage=model_usage,
        api_error_status=api_error_status,
    )


def _tool_result(call_id: str, content: str, *, is_error: bool = False,
                 uuid: str | None = None) -> UserMessage:
    return UserMessage(
        content=[ToolResultBlock(
            tool_use_id=call_id, content=content, is_error=is_error)],
        uuid=uuid,
    )


# ---------------------------------------------------------------------------
# A fake ClaudeSDKClient over a live channel
# ---------------------------------------------------------------------------

class _ChannelClient:
    _END = object()

    def __init__(self) -> None:
        self._chan: asyncio.Queue = asyncio.Queue()
        self.queries: list[str] = []
        self.disconnected = False

    async def query(self, message: str, *args, **kwargs) -> None:
        self.queries.append(message)

    def feed(self, *messages) -> None:
        for message in messages:
            self._chan.put_nowait(message)

    def end(self) -> None:
        self._chan.put_nowait(self._END)

    def fail(self, exc: Exception) -> None:
        self._chan.put_nowait(exc)

    def receive_messages(self):
        async def stream():
            while True:
                item = await self._chan.get()
                if item is self._END:
                    return
                if isinstance(item, Exception):
                    raise item
                yield item
        return stream()

    async def disconnect(self) -> None:
        self.disconnected = True


def _attach(transport: ClaudeSDKTransport, client: _ChannelClient) -> None:
    transport._client = client
    transport._alive = True
    transport._reader_exited = False
    transport._ensure_reader()


async def _next_event(transport: ClaudeSDKTransport, timeout: float = 1.0):
    return await asyncio.wait_for(transport._event_queue.get(), timeout)


# ---------------------------------------------------------------------------
# 初始化 / 纯映射
# ---------------------------------------------------------------------------

def test_init_defaults() -> None:
    transport = ClaudeSDKTransport()
    assert transport.session_id is None
    assert transport.is_alive() is False
    assert transport.reported_context is None
    assert transport.last_usage is None
    assert transport.seen_native_uuids == frozenset()


def test_assistant_blocks_map_to_message_tool_and_thinking() -> None:
    transport = ClaudeSDKTransport()
    message = _assistant(
        TextBlock(text="hello"),
        ToolUseBlock(id="tu-1", name="Bash", input={"command": "echo hi"}),
        ThinkingBlock(thinking="thinking text", signature="sig"),
    )

    events = transport._message_to_events(message)

    assert [event.event_type for event in events] == [
        "message", "tool_use", "thinking",
    ]
    assert events[0].data == {"text": "hello"}
    assert events[1].data == {
        "tool_name": "Bash", "tool_id": "tu-1",
        "tool_input": {"command": "echo hi"},
    }
    assert events[2].raw_text == "thinking text"


def test_empty_thinking_is_not_emitted() -> None:
    transport = ClaudeSDKTransport()
    events = transport._message_to_events(
        _assistant(ThinkingBlock(thinking="   ", signature="sig")))
    assert events == []


def test_tool_result_block_maps() -> None:
    transport = ClaudeSDKTransport()
    events = transport._message_to_events(_tool_result("tu-1", "ok", is_error=True))
    assert events[0].event_type == "tool_result"
    assert events[0].data == {
        "tool_call_id": "tu-1", "content": "ok", "is_error": True,
    }


def test_sub_agent_messages_are_skipped() -> None:
    transport = ClaudeSDKTransport()
    events = transport._message_to_events(
        _assistant(TextBlock(text="from a sub-agent"), parent="tu-parent"))
    assert events == []


def test_thread_started_once_per_new_session() -> None:
    seen: list[str] = []
    transport = ClaudeSDKTransport(thread_sink=seen.append)
    init = SystemMessage(subtype="init", data={"session_id": "sess-1"})

    first = transport._message_to_events(init)
    second = transport._message_to_events(init)

    assert [event.event_type for event in first] == ["thread_started"]
    assert first[0].data["session_id"] == "sess-1"
    assert second == []
    assert transport.session_id == "sess-1"
    assert seen == ["sess-1"]


def test_result_reports_usage_and_context_window() -> None:
    transport = ClaudeSDKTransport()
    transport._message_to_events(_assistant(
        TextBlock(text="hi"), usage={
            "input_tokens": 10, "output_tokens": 2,
            "cache_read_input_tokens": 3, "cache_creation_input_tokens": 4,
        }))

    events = transport._message_to_events(_result(
        usage={"input_tokens": 10, "output_tokens": 2},
        model_usage={"claude-x": {"contextWindow": 200_000}},
    ))

    assert events == []  # a successful result is only a turn boundary
    assert transport.last_usage is not None
    assert transport.last_usage["total_cost_usd"] == pytest.approx(0.01)
    assert transport.reported_context == (200_000, 19)


def test_result_usage_is_the_fallback_for_context_use() -> None:
    transport = ClaudeSDKTransport()

    transport._message_to_events(_result(
        usage={"input_tokens": 100, "output_tokens": 5},
        model_usage={"claude-x": {"contextWindow": 200_000}},
    ))

    assert transport.reported_context == (200_000, 105)


def test_error_result_maps_usage_limit() -> None:
    transport = ClaudeSDKTransport()
    events = transport._message_to_events(_result(
        is_error=True, result="quota exhausted", api_error_status=429))

    assert events[0].event_type == "error"
    assert events[0].data["reason"] == "usage_limit"
    assert events[0].data["error"] == "quota exhausted"


# ---------------------------------------------------------------------------
# reader / 回合边界
# ---------------------------------------------------------------------------

def test_reader_streams_events_and_closes_dispatch() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        client = _ChannelClient()
        _attach(transport, client)
        try:
            assert await transport.send("hello") is None
            assert client.queries == ["hello"]

            client.feed(
                _assistant(TextBlock(text="working")),
                _result(session_id="sess-9"),
            )
            text_event = await _next_event(transport)
            boundary = await _next_event(transport)

            assert text_event.event_type == "message"
            assert text_event.raw_text == "working"
            assert boundary.event_type == "turn_complete"
            assert boundary.data["cause"] == "success"
            assert boundary.data["origin"] == "dispatch"
            assert boundary.data["session_id"] == "sess-9"
            assert transport.session_id == "sess-9"
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_result_without_dispatch_is_a_self_turn() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        client = _ChannelClient()
        _attach(transport, client)
        try:
            client.feed(_result())
            boundary = await _next_event(transport)
            assert boundary.event_type == "turn_complete"
            assert boundary.data["origin"] == "self"
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_reader_error_emits_error_then_turn_complete() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        client = _ChannelClient()
        _attach(transport, client)
        try:
            await transport.send("hello")
            client.fail(RuntimeError("stream broke"))

            error = await _next_event(transport)
            boundary = await _next_event(transport)

            assert error.event_type == "error"
            assert error.data["reason"] == "reader_error"
            assert "stream broke" in error.data["error"]
            assert boundary.event_type == "turn_complete"
            assert boundary.data["cause"] == "error"
            assert boundary.data["origin"] == "dispatch"
            assert transport.is_alive() is False
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_stream_end_with_pending_dispatch_is_process_exit() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        client = _ChannelClient()
        _attach(transport, client)
        try:
            await transport.send("hello")
            client.end()

            error = await _next_event(transport)
            boundary = await _next_event(transport)

            assert error.event_type == "error"
            assert error.data["reason"] == "process_exit"
            assert boundary.data["cause"] == "error"
        finally:
            await transport.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# resume / 去重
# ---------------------------------------------------------------------------

def test_resume_sets_native_session() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        await transport.resume("sess-old")
        assert transport.session_id == "sess-old"
        assert transport._options_kwargs(
            str(Path("/opt/claude")), "/tmp/ws", {})["resume"] == "sess-old"

    asyncio.run(scenario())


def test_resume_dedupes_seen_native_rows() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport(seen_native_uuids={"old-uuid"})
        client = _ChannelClient()
        _attach(transport, client)
        try:
            client.feed(
                _assistant(TextBlock(text="old"), uuid="old-uuid"),
                _assistant(TextBlock(text="new"), uuid="new-uuid"),
            )
            first = await _next_event(transport)
            assert first.raw_text == "new"
            assert "new-uuid" in transport.seen_native_uuids
            assert "old-uuid" in transport.seen_native_uuids
        finally:
            await transport.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 超时 / 清理 / 启动选项
# ---------------------------------------------------------------------------

def test_turn_timeout_emits_error_and_boundary() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport(turn_timeout=0.01)
        client = _ChannelClient()
        _attach(transport, client)
        try:
            await transport.send("slow")
            error = await _next_event(transport)
            boundary = await _next_event(transport)
            assert error.event_type == "error"
            assert error.data["reason"] == "timeout"
            assert boundary.event_type == "turn_complete"
            assert boundary.data["cause"] == "timeout"
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_stop_disconnects_and_kills_process_tree(monkeypatch) -> None:
    killed: list[int | None] = []
    monkeypatch.setattr(
        "keeper.transports.claude_sdk_transport.kill_process_tree",
        lambda pid: killed.append(pid),
    )

    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        client = _ChannelClient()
        _attach(transport, client)
        transport._proc_pid = 4242
        await transport.stop()
        assert client.disconnected is True
        assert transport.is_alive() is False

    asyncio.run(scenario())
    assert killed == [4242]


def test_options_kwargs_carry_model_effort_resume_and_system_prompt(
    tmp_path: Path,
) -> None:
    transport = ClaudeSDKTransport(
        model="claude-sonnet-5-5",
        effort="high",
        resume_session_id="sess-old",
        system_prompt="be brief",
    )
    cli = str(tmp_path / "claude.exe")
    kwargs = transport._options_kwargs(cli, str(tmp_path), {"A": "1"})

    assert kwargs["cwd"] == str(tmp_path)
    assert kwargs["permission_mode"] == "default"
    assert kwargs["cli_path"] == cli
    assert kwargs["env"] == {"A": "1"}
    assert kwargs["max_buffer_size"] == MAX_BUFFER_SIZE
    assert kwargs["resume"] == "sess-old"
    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["effort"] == "high"
    assert kwargs["system_prompt"] == {
        "type": "preset", "preset": "claude_code", "append": "be brief",
    }
    assert callable(kwargs["can_use_tool"])


def test_start_maps_batch_shim_refusal_to_actionable_error(monkeypatch) -> None:
    class _FailingClient:
        def __init__(self, options):
            self.options = options

        async def connect(self) -> None:
            raise RuntimeError(
                "Refusing to execute batch script /x/claude.CMD")

    monkeypatch.setattr(
        "keeper.transports.claude_sdk_transport.ClaudeSDKClient",
        _FailingClient,
    )

    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        with pytest.raises(RuntimeError) as excinfo:
            await transport.start(
                str(Path("/opt/claude.cmd")), [], "/tmp/ws")
        assert "claude.exe" in str(excinfo.value)
        assert transport.is_alive() is False

    asyncio.run(scenario())


def test_start_generic_failure_maps_to_transport_error(monkeypatch) -> None:
    class _FailingClient:
        def __init__(self, options):
            self.options = options

        async def connect(self) -> None:
            raise RuntimeError("login required")

    monkeypatch.setattr(
        "keeper.transports.claude_sdk_transport.ClaudeSDKClient",
        _FailingClient,
    )

    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        with pytest.raises(RuntimeError) as excinfo:
            await transport.start(str(Path("/opt/claude.exe")), [], "/tmp/ws")
        assert "login required" in str(excinfo.value)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Batch 2：审批 / 插话 / 中断
# ---------------------------------------------------------------------------

def _approval_transport(**kwargs) -> tuple[ClaudeSDKTransport, list[tuple]]:
    decisions: list[tuple] = []
    transport = ClaudeSDKTransport(
        permission_sink=lambda rid, ok, reason: decisions.append((rid, ok, reason)),
        **kwargs,
    )
    return transport, decisions


def test_interactive_approval_emits_request_and_approve() -> None:
    async def scenario() -> None:
        transport, decisions = _approval_transport()
        task = asyncio.create_task(
            transport._handle_permission("Bash", {"command": "echo hi"}, None))

        request = await _next_event(transport)
        assert request.event_type == "permission_request"
        request_id = request.data["request_id"]
        assert request.data["tool_name"] == "Bash"
        assert request.data["tool_input"] == {"command": "echo hi"}

        assert await transport.respond_to_permission(request_id, True) is True
        result = await asyncio.wait_for(task, 1.0)

        assert isinstance(result, PermissionResultAllow)
        assert decisions == [(request_id, True, "approved")]

    asyncio.run(scenario())


def test_interactive_denial_returns_deny_result() -> None:
    async def scenario() -> None:
        transport, decisions = _approval_transport()
        task = asyncio.create_task(
            transport._handle_permission("Write", {"file_path": "x"}, None))
        request = await _next_event(transport)
        request_id = request.data["request_id"]

        assert await transport.respond_to_permission(request_id, False) is True
        result = await asyncio.wait_for(task, 1.0)

        assert isinstance(result, PermissionResultDeny)
        assert decisions == [(request_id, False, "denied")]

    asyncio.run(scenario())


def test_unknown_permission_id_is_ignored() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport()
        assert await transport.respond_to_permission("missing", True) is False

    asyncio.run(scenario())


def test_approval_timeout_denies_fail_closed() -> None:
    async def scenario() -> None:
        transport, decisions = _approval_transport(approval_timeout=0.01)
        task = asyncio.create_task(
            transport._handle_permission("Bash", {}, None))
        request = await _next_event(transport)
        request_id = request.data["request_id"]

        result = await asyncio.wait_for(task, 1.0)

        assert isinstance(result, PermissionResultDeny)
        assert "超时" in result.message
        assert decisions == [(request_id, False, "timeout")]

    asyncio.run(scenario())


def test_steer_denies_pending_approval_and_writes_message() -> None:
    async def scenario() -> None:
        transport, decisions = _approval_transport()
        client = _ChannelClient()
        _attach(transport, client)
        try:
            await transport.send("original")
            task = asyncio.create_task(
                transport._handle_permission("Bash", {}, None))
            request = await _next_event(transport)
            request_id = request.data["request_id"]

            assert await transport.steer("change of plan") is True
            result = await asyncio.wait_for(task, 1.0)

            assert isinstance(result, PermissionResultDeny)
            assert client.queries == ["original", "change of plan"]
            assert decisions == [(request_id, False, "interrupted")]
            # 回合没有结束：插话只是驳回工具调用并写进当前回合。
            assert transport._pending_dispatch is True
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_interrupt_resolves_approval_closes_turn_and_kills(
    monkeypatch,
) -> None:
    killed: list[int | None] = []
    monkeypatch.setattr(
        "keeper.transports.claude_sdk_transport.kill_process_tree",
        lambda pid: killed.append(pid),
    )

    async def scenario() -> None:
        transport, decisions = _approval_transport()
        client = _ChannelClient()
        _attach(transport, client)
        transport._proc_pid = 4242
        await transport.send("needs a write")

        task = asyncio.create_task(
            transport._handle_permission("Write", {"file_path": "x"}, None))
        request = await _next_event(transport)
        request_id = request.data["request_id"]

        await transport.interrupt()

        result = await asyncio.wait_for(task, 1.0)
        boundary = await _next_event(transport)

        assert isinstance(result, PermissionResultDeny)
        assert decisions == [(request_id, False, "interrupted")]
        assert boundary.event_type == "turn_complete"
        assert boundary.data["cause"] == "interrupted"
        assert boundary.data["origin"] == "dispatch"
        assert transport.is_alive() is False
        assert client.disconnected is True
        assert killed == [4242]

    asyncio.run(scenario())


def test_auto_mode_does_not_emit_permission_request() -> None:
    async def scenario() -> None:
        transport = ClaudeSDKTransport(approval_mode="auto")
        result = await transport._handle_permission("Read", {}, None)
        assert isinstance(result, PermissionResultAllow)
        assert transport._event_queue.empty()

    asyncio.run(scenario())


def test_invalid_approval_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        ClaudeSDKTransport(approval_mode="ask-anyone")
