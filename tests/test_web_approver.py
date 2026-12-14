# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web 审批器的超时语义：超时 fail-closed，迟到批准不能放行。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from keeper.events import ApprovalRequest
from keeper.web.runtime import WebApprover


class _FakeRuntime:
    def __init__(self, timeout: float) -> None:
        self.config = SimpleNamespace(approval_timeout=timeout)
        self.status = "idle"
        self.statuses: list[str] = []

    def _broadcast_status(self, status: str) -> None:
        self.statuses.append(status)


def _request(call_id: str = "call-1") -> ApprovalRequest:
    return ApprovalRequest(
        call_id=call_id,
        tool="shell",
        summary="shell: git status",
        detail="$ git status",
    )


def test_web_approver_times_out_and_denies() -> None:
    runtime = _FakeRuntime(0.05)
    approver = WebApprover(runtime)

    async def scenario():
        return await approver.confirm(_request())

    decision = asyncio.run(scenario())
    assert decision.approved is False
    assert "timed out" in decision.reason
    assert approver.current is None
    assert runtime.status == "running"
    assert runtime.statuses == ["pending_approval", "running"]
    # 超时后到达的 /approve 是 no-op，不能把已拒绝的调用再放行。
    assert approver.resolve("call-1", True) is False


def test_web_approver_resolves_before_timeout() -> None:
    runtime = _FakeRuntime(5.0)
    approver = WebApprover(runtime)

    async def scenario():
        task = asyncio.create_task(approver.confirm(_request()))
        for _ in range(200):
            if approver.current is not None:
                break
            await asyncio.sleep(0.005)
        assert approver.current is not None
        assert approver.resolve("call-1", True) is True
        return await task

    decision = asyncio.run(scenario())
    assert decision.approved is True
    assert runtime.status == "running"


def test_web_approver_zero_timeout_waits_for_user() -> None:
    # 0 表示不设超时（与 StdioApprover 的 timeout > 0 判断一致）。
    runtime = _FakeRuntime(0.0)
    approver = WebApprover(runtime)

    async def scenario():
        task = asyncio.create_task(approver.confirm(_request()))
        for _ in range(200):
            if approver.current is not None:
                break
            await asyncio.sleep(0.005)
        assert approver.resolve("call-1", False) is True
        return await task

    decision = asyncio.run(scenario())
    assert decision.approved is False
