# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""workspace-write 越界写的完整链路：review → 审批 → 一次性放行执行。"""

import asyncio
import json
from pathlib import Path

import pytest

from keeper import loop as loop_module
from keeper.approval import ApprovalDecision
from keeper.events import ApprovalResult, ToolResultEvent
from keeper.llm import LLMResponse
from keeper.loop import AgentLoop
from keeper.permissions import PermissionMode
from keeper.session import Session
from keeper.tools.fs import WriteFileTool
from keeper.tools.registry import Registry


class AsyncFakeLLM:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)

    async def chat(self, messages, tools=None, **kwargs) -> LLMResponse:
        return LLMResponse(message=self._responses.pop(0), usage={})


class RecordingApprover:
    def __init__(self, approved: bool) -> None:
        self.approved = approved
        self.requests = []

    async def confirm(self, request):
        self.requests.append(request)
        return ApprovalDecision(self.approved)


def _write_call(path: str, content: str = "hi\n") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": json.dumps({"path": path, "content": content}),
                },
            }
        ],
    }


async def _collect(loop: AgentLoop) -> list:
    return [event async for event in loop.run("write outside")]


def _run_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approver: RecordingApprover,
    outside: Path,
) -> tuple[list, Session]:
    # 让 review 认为没有任何额外可写根：越界目标必须真的越界，避免 pytest
    # 临时目录在该平台恰好位于系统临时目录下而被放行。
    monkeypatch.setattr(loop_module, "extra_writable_roots", lambda mode: ())
    llm = AsyncFakeLLM(
        [_write_call(str(outside)), {"role": "assistant", "content": "done"}]
    )
    session = Session.create(tmp_path, "test")
    loop = AgentLoop(
        llm=llm,
        registry=Registry([WriteFileTool(tmp_path)]),
        session=session,
        root=tmp_path,
        max_steps=5,
        approver=approver,
        permission_mode=PermissionMode.WORKSPACE_WRITE,
    )
    return asyncio.run(_collect(loop)), session


def test_outside_write_asks_and_runs_after_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-approved.txt"
    approver = RecordingApprover(True)
    try:
        events, session = _run_case(tmp_path, monkeypatch, approver, outside)
        assert len(approver.requests) == 1
        assert approver.requests[0].tool == "write_file"
        assert any(isinstance(event, ApprovalResult) and event.approved for event in events)
        result = next(event for event in events if isinstance(event, ToolResultEvent))
        assert result.ok
        assert outside.read_text(encoding="utf-8") == "hi\n"
    finally:
        session.close()
        outside.unlink(missing_ok=True)


def test_outside_write_stays_unwritten_when_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-denied.txt"
    approver = RecordingApprover(False)
    try:
        events, session = _run_case(tmp_path, monkeypatch, approver, outside)
        assert len(approver.requests) == 1
        result = next(event for event in events if isinstance(event, ToolResultEvent))
        assert not result.ok
        assert not outside.exists()
    finally:
        session.close()
        outside.unlink(missing_ok=True)
