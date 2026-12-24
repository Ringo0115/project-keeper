# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web Manager → Worker 子会话派发工具（单 Worker；阶段一/二）。

与 CLI 的 ``dispatch_task``（一次性阻塞派发、派发即审批）不同：
- 走现有 Web ``WorkerSessionRuntime`` + 交互式审批 + 事件广播；
- 新建独立 Keeper 子会话（``parent_session_id`` 指向当前管理者会话），
  复用 ``Session``、原生线程存储与 session JSONL；
- 工具立即返回子会话 id，不等待 Worker 执行完毕；
- 只创建新子会话：不提供 Manager 继续控制已有子会话、fanout、自动验收/重试；
  同一子会话的用户接管/交还由 ``keeper.web.child_control`` 与 HTTP 路由管理。
"""

from __future__ import annotations

import json
from typing import Any, Callable, ClassVar

from keeper.tools.base import Tool, ToolResult, error

# 现有 Web 运行时（WorkerSessionRuntime._default_transport）支持的 worker slug。
WEB_WORKER_SLUGS: tuple[str, ...] = ("claude-code", "codex")


class WebDispatchTaskTool(Tool):
    name: ClassVar[str] = "dispatch_task"
    description: ClassVar[str] = (
        "把一个任务派发给现有 Web 运行时支持的 Worker（claude-code / codex）。"
        "Worker 在独立的 Keeper 子会话中后台执行，本工具立即返回子会话 session_id，"
        "不等待执行完成；Manager 可以继续处理下一条用户消息。"
        "Worker 的写操作等仍通过现有交互式审批询问用户，Worker 不能再派 Worker。"
        "只创建新的子会话，不继续控制已有子会话；不支持 fanout 或自动验收。"
        "用户可在子会话中显式接管/交还给 Manager，接管期间 Manager 不能再控制该 Worker。"
        "返回 JSON，含 status、session_id（子会话 id）、parent_session_id 与 worker。"
    )
    snippet: ClassVar[str] = "把单个任务派发给 Worker 子会话，立即返回子会话 id"
    guidelines: ClassVar[tuple[str, ...]] = (
        "派发在独立子会话后台执行，不阻塞当前管理者回合。",
        "同一时间只派发单个任务；需要串行或自行跟进。",
    )
    # 派发本身不执行 shell 或写文件；Worker 按其自身审批策略交互。
    danger: ClassVar[str] = "read"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "worker": {
                "type": "string",
                "description": "要派发的 worker slug（Web 运行时支持 claude-code / codex）",
            },
            "task": {
                "type": "string",
                "description": "交给该 Worker 的完整任务说明（独立子会话只看到这份说明与项目记忆）",
            },
            "label": {
                "type": "string",
                "description": "可选：子会话的简短显示名",
            },
        },
        "required": ["worker", "task"],
    }

    def __init__(
        self,
        dispatch: Callable[[str, str, str | None], dict[str, Any]],
    ) -> None:
        self._dispatch = dispatch

    def execute(self, args: dict[str, Any]) -> ToolResult:
        try:
            worker = args.get("worker")
            task = args.get("task")
            label = args.get("label")
            if not isinstance(worker, str) or not worker.strip():
                return error("worker must be a non-empty string")
            if not isinstance(task, str) or not task.strip():
                return error("task must be a non-empty string")
            if label is not None and not isinstance(label, str):
                return error("label must be a string")
            label_text = label.strip() if isinstance(label, str) else None
            result = self._dispatch(
                worker.strip(),
                task.strip(),
                label_text or None,
            )
            return ToolResult(True, json.dumps(result, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001 — tool contract: never raise
            return error(f"dispatch failed: {type(exc).__name__}: {exc}")


__all__ = ["WEB_WORKER_SLUGS", "WebDispatchTaskTool"]
