# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web 审批请求端到端保留 tool_args 与 detail（P0-4）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from keeper.events import ApprovalRequest
from keeper.llm import LLMResponse
from keeper.loop import AgentLoop
from keeper.session import Session
from keeper.tools.registry import Registry
from keeper.tools.shell import ShellTool
from keeper.transports.base import TransportEvent
from keeper.web.bridge import EventBridge
from keeper.web.queue_runner import ThreadApprover
from keeper.web.runtime import WebApprover
from keeper.web.worker_runtime import WorkerSessionRuntime

_DETAIL = "$ echo hi\ncwd: project root"
_ARGS = {"argv": ["echo", "hi"]}


def _request(call_id: str = "call-1") -> ApprovalRequest:
    return ApprovalRequest(
        call_id=call_id,
        tool="shell",
        summary="shell: echo hi",
        detail=_DETAIL,
        tool_args=dict(_ARGS),
    )


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))


class _FakeRuntime:
    def __init__(self, timeout: float = 5.0) -> None:
        self.config = SimpleNamespace(approval_timeout=timeout)
        self.status = "idle"
        self.statuses: list[str] = []

    def _broadcast_status(self, status: str) -> None:
        self.statuses.append(status)


def test_approval_request_defaults_tool_args_and_serializes_fields() -> None:
    assert ApprovalRequest(summary="x").tool_args == {}
    data = _request().to_dict()
    assert data["tool_args"] == _ARGS
    assert data["detail"] == _DETAIL


def test_bridge_translate_preserves_tool_args_and_detail() -> None:
    payload = EventBridge("p1", "s1").translate(_request())[0]
    assert payload["type"] == "approval.request"
    assert payload["tool_call_id"] == "call-1"
    assert payload["tool_name"] == "shell"
    assert payload["tool_args"] == _ARGS
    assert payload["detail"] == _DETAIL


def test_bridge_translate_transport_preserves_tool_input_and_detail() -> None:
    bridge = EventBridge("p1", "s1")
    event = TransportEvent(
        event_type="permission_request",
        data={
            "request_id": "perm-1",
            "tool_name": "Bash",
            "tool_input": {"command": "echo hi"},
            "detail": "$ echo hi\ncwd: /repo",
        },
    )
    payload = bridge.translate_transport(event, source="claude-code")[0]
    assert payload["type"] == "approval.request"
    assert payload["tool_call_id"] == "perm-1"
    assert payload["tool_args"] == {"command": "echo hi"}
    assert payload["detail"] == "$ echo hi\ncwd: /repo"

    # 老的事件没有 detail：字段仍然存在，值为空串。
    legacy = TransportEvent(
        event_type="permission_request",
        data={
            "request_id": "perm-2",
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
        },
    )
    legacy_payload = bridge.translate_transport(legacy)[0]
    assert legacy_payload["tool_args"] == {"command": "ls"}
    assert legacy_payload["detail"] == ""


def test_web_approver_current_carries_tool_args_and_detail() -> None:
    runtime = _FakeRuntime(5.0)
    approver = WebApprover(runtime)  # type: ignore[arg-type]

    async def scenario() -> bool:
        task = asyncio.create_task(approver.confirm(_request()))
        for _ in range(200):
            if approver.current is not None:
                break
            await asyncio.sleep(0.005)
        assert approver.current is not None
        assert approver.current["tool_args"] == _ARGS
        assert approver.current["detail"] == _DETAIL
        assert approver.resolve("call-1", True) is True
        return (await task).approved

    assert asyncio.run(scenario()) is True


def test_thread_approver_current_and_broadcast_carry_tool_args_and_detail() -> None:
    ws = _FakeWS()
    approver = ThreadApprover(ws, "p1", 5.0)

    async def scenario() -> bool:
        task = asyncio.create_task(approver.confirm(_request()))
        for _ in range(200):
            if approver.current is not None:
                break
            await asyncio.sleep(0.005)
        assert approver.current is not None
        assert approver.current["tool_args"] == _ARGS
        assert approver.current["detail"] == _DETAIL
        request = next(
            payload for _, payload in ws.events
            if payload["type"] == "approval.request"
        )
        assert request["tool_args"] == _ARGS
        assert request["detail"] == _DETAIL
        assert approver.resolve("call-1", True) is True
        return (await task).approved

    assert asyncio.run(scenario()) is True


def test_worker_permission_event_preserves_tool_args_and_detail(
    tmp_path: Path,
) -> None:
    ws = _FakeWS()
    session = Session.create(tmp_path, "test", agent="claude-code")
    worker = WorkerSessionRuntime(
        "p1", tmp_path, session, ws, agent_slug="claude-code"
    )
    try:
        worker._handle_event(TransportEvent(
            event_type="permission_request",
            data={
                "request_id": "perm-1",
                "tool_name": "Bash",
                "tool_input": {"command": "echo hi"},
                "detail": "$ echo hi\ncwd: /repo",
            },
        ))
        assert worker.approver.current is not None
        assert worker.approver.current["tool_args"] == {"command": "echo hi"}
        assert worker.approver.current["detail"] == "$ echo hi\ncwd: /repo"
        approval = next(
            payload for _, payload in ws.events
            if payload["type"] == "approval.request"
        )
        assert approval["tool_args"] == {"command": "echo hi"}
        assert approval["detail"] == "$ echo hi\ncwd: /repo"
    finally:
        session.close()


class _FakeLLM:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float | None = None,
        **kwargs,
    ) -> LLMResponse:
        return LLMResponse(message=self._responses.pop(0), usage={})


class _RecordingApprover:
    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    async def confirm(self, request: ApprovalRequest) -> bool:
        self.requests.append(request)
        return False


def test_loop_passes_shell_args_and_review_detail_to_approval_request(
    tmp_path: Path,
) -> None:
    args = {"argv": ["echo", "hi"]}
    llm = _FakeLLM([
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "shell",
                    "arguments": json.dumps(args),
                },
            }],
        },
        {"role": "assistant", "content": "done"},
    ])
    approver = _RecordingApprover()
    session = Session.create(tmp_path, "test")
    loop = AgentLoop(
        llm=llm,  # type: ignore[arg-type]
        registry=Registry([ShellTool(tmp_path)]),
        session=session,
        root=tmp_path,
        max_steps=3,
        approver=approver,  # type: ignore[arg-type]
    )

    async def run() -> list:
        return [event async for event in loop.run("run it")]

    try:
        events = asyncio.run(run())
    finally:
        session.close()

    assert len(approver.requests) == 1
    request = approver.requests[0]
    assert request.tool_args == args
    assert request.detail.startswith("$ echo hi")
    event = next(e for e in events if isinstance(e, ApprovalRequest))
    assert event.tool_args == args
    assert event.detail == request.detail
