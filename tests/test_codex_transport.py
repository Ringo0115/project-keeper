# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Batch 3：Codex app-server transport 单测（假 app-server，不启真实 CLI）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from keeper.transports.codex_app_server import (
    CodexAppServerTransport,
    _argv_effort,
    _argv_model,
)


# ---------------------------------------------------------------------------
# 假 app-server：JSON-RPC over a pair of queues
# ---------------------------------------------------------------------------

class _FakeStdin:
    def __init__(self, server: "_FakeAppServer") -> None:
        self._server = server

    def write(self, data: bytes) -> None:
        for line in data.decode("utf-8").splitlines():
            if line.strip():
                self._server.on_client_message(json.loads(line))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


class _FakeStdout:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()

    async def readline(self) -> bytes:
        return await self.queue.get()


class _FakeStderr(_FakeStdout):
    pass


class _FakePopen:
    def __init__(self, server: "_FakeAppServer") -> None:
        self.stdin = _FakeStdin(server)
        self.stdout = _FakeStdout()
        self.stderr = _FakeStderr()
        self.returncode: int | None = None
        self.pid = 424242

    def kill(self) -> None:
        self.returncode = -9


class _FakeAppServer:
    def __init__(self) -> None:
        self.popen = _FakePopen(self)
        self.methods: list[str] = []
        self.requests: list[dict] = []
        self.decisions: list = []
        self.thread_params: dict = {}
        self.turn_params: dict = {}
        self.steer_params: dict = {}

    def feed(self, msg: dict) -> None:
        self.popen.stdout.queue.put_nowait(
            (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.feed(msg)

    def _reply(self, request: dict, result: dict) -> None:
        self.feed({"jsonrpc": "2.0", "id": request["id"], "result": result})

    def on_client_message(self, msg: dict) -> None:
        method = msg.get("method")
        if method:
            self.methods.append(method)
            self.requests.append(msg)
            if method == "initialize":
                self._reply(msg, {"userAgent": "codex/0.153.4"})
            elif method == "config/read":
                self._reply(msg, {"config": {}})
            elif method == "model/list":
                self._reply(msg, {"data": [
                    {"id": "gpt-test", "isDefault": True},
                    {"id": "gpt-alt", "isDefault": False},
                ]})
            elif method == "thread/start":
                self.thread_params = msg.get("params") or {}
                self._reply(msg, {
                    "thread": {"id": "thread-1", "path": "C:/rollout.jsonl",
                               "turns": []},
                    "model": self.thread_params.get("model") or "gpt-test",
                })
            elif method == "thread/resume":
                self.thread_params = msg.get("params") or {}
                self._reply(msg, {
                    "thread": {
                        "id": self.thread_params.get("threadId"),
                        "turns": [{"id": "turn-old"}],
                    },
                    "model": "gpt-test",
                })
            elif method == "thread/fork":
                self._reply(msg, {
                    "thread": {"id": "thread-forked",
                               "turns": [{"id": "turn-old"}]},
                    "model": "gpt-test",
                })
            elif method == "turn/start":
                self.turn_params = msg.get("params") or {}
                self._reply(msg, {
                    "turn": {"id": "turn-1", "status": "inProgress"}})
            elif method == "turn/steer":
                self.steer_params = msg.get("params") or {}
                self._reply(msg, {})
            elif method in ("turn/interrupt", "thread/unsubscribe"):
                self._reply(msg, {})
        elif "id" in msg and "result" in msg:
            self.decisions.append(msg["result"].get("decision"))
        elif "id" in msg and "error" in msg:
            self.decisions.append(("error", msg["error"]))


@pytest.fixture
def fake_server(monkeypatch):
    server = _FakeAppServer()

    async def fake_exec(*args, **kwargs):
        return server.popen

    monkeypatch.setattr(
        "keeper.transports.codex_app_server.asyncio.create_subprocess_exec",
        fake_exec,
    )
    monkeypatch.setattr(
        "keeper.transports.codex_app_server.kill_process_tree",
        lambda pid: None,
    )
    return server


async def _next_event(transport: CodexAppServerTransport, timeout: float = 1.0):
    return await asyncio.wait_for(transport._event_queue.get(), timeout)


async def _next_of(transport: CodexAppServerTransport, event_type: str,
                   timeout: float = 1.0):
    while True:
        event = await _next_event(transport, timeout)
        if event.event_type == event_type:
            return event


async def _start(transport: CodexAppServerTransport, workspace: Path):
    await transport.start(str(workspace / "codex.exe"), [], str(workspace))
    await _next_of(transport, "thread_started")


# ---------------------------------------------------------------------------
# 参数解析 / 启动 / 线程
# ---------------------------------------------------------------------------

def test_argv_parsing_matches_sub_agent_config() -> None:
    assert _argv_model(["codex", "-m", "gpt-x"]) == "gpt-x"
    assert _argv_effort(["-c", "model_reasoning_effort=high"]) == "high"
    assert _argv_model([]) is None
    assert _argv_effort(["unrelated"]) is None


def test_start_initializes_and_opens_thread(fake_server, tmp_path: Path) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        await _start(transport, tmp_path)
        try:
            assert fake_server.methods[:3] == [
                "initialize", "initialized", "config/read"]
            assert "thread/start" in fake_server.methods
            assert fake_server.thread_params["approvalPolicy"] == "on-request"
            assert transport.session_id == "thread-1"
            assert transport.resume_outcome == ("fresh", None)
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_resume_uses_thread_resume_and_keeps_history(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport(resume_thread_id="old-thread")
        await transport.start(str(tmp_path / "codex.exe"), [], str(tmp_path))
        try:
            assert "thread/resume" in fake_server.methods
            assert fake_server.thread_params["threadId"] == "old-thread"
            assert transport.session_id == "old-thread"
            assert transport.thread_history == [{"id": "turn-old"}]
            assert transport.resume_outcome == ("resumed", None)
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_model_and_effort_from_args(fake_server, tmp_path: Path) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        await transport.start(
            str(tmp_path / "codex.exe"),
            ["-m", "gpt-x", "-c", "model_reasoning_effort=high"],
            str(tmp_path),
        )
        try:
            await _next_of(transport, "thread_started")
            # model 是线程配置；turn/start 只带 effort。
            assert fake_server.thread_params["model"] == "gpt-x"
            await transport.send("hello")
            assert "model" not in fake_server.turn_params
            assert fake_server.turn_params["effort"] == "high"
        finally:
            await transport.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 事件映射
# ---------------------------------------------------------------------------

def test_turn_streams_text_and_reports_usage(fake_server, tmp_path: Path) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        await _start(transport, tmp_path)
        try:
            await transport.send("hello")
            assert fake_server.turn_params["input"] == [
                {"type": "text", "text": "hello"}]
            fake_server.notify("turn/started", {"turn": {"id": "turn-1"}})
            fake_server.notify("item/agentMessage/delta",
                               {"itemId": "m1", "delta": "Hel"})
            fake_server.notify("item/agentMessage/delta",
                               {"itemId": "m1", "delta": "lo"})
            fake_server.notify("thread/tokenUsage/updated", {
                "threadId": "thread-1", "turnId": "turn-1",
                "tokenUsage": {
                    "last": {"inputTokens": 10, "outputTokens": 2,
                             "totalTokens": 12},
                    "modelContextWindow": 200_000,
                },
            })
            fake_server.notify("turn/completed", {
                "threadId": "thread-1",
                "turn": {"id": "turn-1", "status": "completed"},
            })

            first = await _next_of(transport, "message")
            second = await _next_of(transport, "message")
            boundary = await _next_of(transport, "turn_complete")

            assert first.raw_text == "Hel"
            assert second.raw_text == "lo"
            assert boundary.data["cause"] == "success"
            assert boundary.data["session_id"] == "thread-1"
            assert boundary.data["usage"]["inputTokens"] == 10
            assert boundary.data["context_window"] == 200_000
            assert boundary.data["tokens_in_use"] == 12
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_command_execution_maps_tool_use_and_result() -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        item = {"id": "cmd-1", "type": "commandExecution",
                "command": "echo hi", "cwd": "/ws", "status": "completed",
                "exitCode": 0, "aggregatedOutput": "hi\n"}
        await transport._on_item("item/started", item)
        await transport._on_item("item/completed", item)

        use = await _next_event(transport)
        result = await _next_event(transport)
        assert use.event_type == "tool_use"
        assert use.data["tool_name"] == "commandExecution"
        assert use.data["tool_input"]["command"] == "echo hi"
        assert result.event_type == "tool_result"
        assert result.data["tool_call_id"] == "cmd-1"
        assert result.data["content"] == "hi\n"
        assert result.data["is_error"] is False

    asyncio.run(scenario())


def test_declined_command_is_an_error_result() -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        item = {"id": "cmd-2", "type": "commandExecution",
                "command": "write outside", "cwd": "/ws",
                "status": "declined", "exitCode": None,
                "aggregatedOutput": ""}
        await transport._on_item("item/completed", item)
        result = await _next_event(transport)
        assert result.event_type == "tool_result"
        assert result.data["is_error"] is True
        assert result.data["status"] == "declined"

    asyncio.run(scenario())


def test_file_change_maps_tool_use_and_result() -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        item = {"id": "fc-1", "type": "fileChange", "status": "completed",
                "changes": [{"path": "a.txt", "diff": "+hi"}]}
        await transport._on_item("item/started", item)
        await transport._on_item("item/completed", item)

        use = await _next_event(transport)
        result = await _next_event(transport)
        assert use.data["tool_name"] == "fileChange"
        assert result.data["content"] == "+hi"
        assert result.data["is_error"] is False

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 审批
# ---------------------------------------------------------------------------

_PENDING_APPROVAL = {
    "jsonrpc": "2.0", "id": 77,
    "method": "item/commandExecution/requestApproval",
    "params": {"command": "echo hi", "cwd": "/ws", "reason": "test",
               "threadId": "thread-1", "turnId": "turn-1",
               "itemId": "cmd-1", "startedAtMs": 1},
}


def test_interactive_approval_accept(fake_server, tmp_path: Path) -> None:
    async def scenario() -> None:
        decisions: list[tuple] = []
        transport = CodexAppServerTransport(
            approval_timeout=None,
            permission_sink=lambda rid, ok, reason: decisions.append(
                (rid, ok, reason)),
        )
        await _start(transport, tmp_path)
        try:
            fake_server.feed(_PENDING_APPROVAL)
            request = await _next_of(transport, "permission_request")
            request_id = request.data["request_id"]
            assert request.data["tool_name"] == "commandExecution"
            assert request.data["tool_input"]["command"] == "echo hi"

            assert await transport.respond_to_permission(request_id, True) is True
            assert fake_server.decisions == ["accept"]
            assert decisions == [(request_id, True, "approved")]
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_interactive_approval_decline(fake_server, tmp_path: Path) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport(approval_timeout=None)
        await _start(transport, tmp_path)
        try:
            fake_server.feed(_PENDING_APPROVAL)
            request = await _next_of(transport, "permission_request")
            assert await transport.respond_to_permission(
                request.data["request_id"], False) is True
            assert fake_server.decisions == ["decline"]
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_approval_timeout_declines(fake_server, tmp_path: Path) -> None:
    async def scenario() -> None:
        decisions: list[tuple] = []
        transport = CodexAppServerTransport(
            approval_timeout=0.01,
            permission_sink=lambda rid, ok, reason: decisions.append(
                (rid, ok, reason)),
        )
        await _start(transport, tmp_path)
        try:
            fake_server.feed(_PENDING_APPROVAL)
            request = await _next_of(transport, "permission_request")
            await asyncio.sleep(0.05)
            assert fake_server.decisions == ["decline"]
            assert decisions == [(request.data["request_id"], False, "timeout")]
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_auto_mode_accepts_without_permission_event(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport(approval_mode="auto")
        await _start(transport, tmp_path)
        try:
            fake_server.feed(_PENDING_APPROVAL)
            await asyncio.sleep(0.05)
            assert fake_server.decisions == ["accept"]
            assert transport._event_queue.empty()
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_unknown_server_request_is_answered_with_error(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        await _start(transport, tmp_path)
        try:
            fake_server.feed({"jsonrpc": "2.0", "id": 88,
                              "method": "item/tool/requestUserInput",
                              "params": {}})
            event = await _next_of(transport, "error")
            assert "unsupported" in event.data["error"]
            assert fake_server.decisions
            assert fake_server.decisions[0][0] == "error"
        finally:
            await transport.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 插话 / 中断 / 失败
# ---------------------------------------------------------------------------

def test_steer_declines_pending_approval_and_sends_turn_steer(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport(approval_timeout=None)
        await _start(transport, tmp_path)
        try:
            await transport.send("original")
            fake_server.notify("turn/started", {"turn": {"id": "turn-1"}})
            fake_server.feed(_PENDING_APPROVAL)
            await _next_of(transport, "permission_request")

            assert await transport.steer("change of plan") is True

            assert fake_server.decisions == ["decline"]
            assert fake_server.steer_params["expectedTurnId"] == "turn-1"
            assert fake_server.steer_params["input"] == [
                {"type": "text", "text": "change of plan"}]
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_interrupt_sends_turn_interrupt_and_closes_turn(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport(approval_timeout=None)
        await _start(transport, tmp_path)
        await transport.send("long turn")
        fake_server.notify("turn/started", {"turn": {"id": "turn-1"}})
        await asyncio.sleep(0)

        await transport.interrupt()

        assert "turn/interrupt" in fake_server.methods
        interrupt_req = next(
            req for req in fake_server.requests
            if req.get("method") == "turn/interrupt")
        assert interrupt_req["params"] == {
            "threadId": "thread-1", "turnId": "turn-1"}
        boundary = await _next_of(transport, "turn_complete")
        assert boundary.data["cause"] == "interrupted"
        assert transport.is_alive() is False

    asyncio.run(scenario())


def test_restart_after_interrupt_resumes_the_same_thread(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport(approval_timeout=None)
        await _start(transport, tmp_path)
        await transport.send("long turn")
        fake_server.notify("turn/started", {"turn": {"id": "turn-1"}})
        await asyncio.sleep(0)
        await transport.interrupt()
        await _next_of(transport, "turn_complete")
        old_thread = transport.session_id
        assert old_thread == "thread-1"

        fake_server.methods.clear()
        await transport.start(str(tmp_path / "codex.exe"), [], str(tmp_path))
        try:
            assert "thread/resume" in fake_server.methods
            assert fake_server.thread_params["threadId"] == old_thread
        finally:
            await transport.stop()

    asyncio.run(scenario())


def test_failed_turn_emits_error_then_turn_complete(
    fake_server, tmp_path: Path,
) -> None:
    async def scenario() -> None:
        transport = CodexAppServerTransport()
        await _start(transport, tmp_path)
        try:
            await transport.send("hello")
            fake_server.notify("turn/completed", {
                "threadId": "thread-1",
                "turn": {
                    "id": "turn-1", "status": "failed",
                    "error": {"message": "boom",
                              "codexErrorInfo": "usageLimitExceeded"},
                },
            })
            error = await _next_of(transport, "error")
            boundary = await _next_of(transport, "turn_complete")
            assert error.data["reason"] == "usage_limit"
            assert boundary.data["cause"] == "error"
        finally:
            await transport.stop()

    asyncio.run(scenario())
