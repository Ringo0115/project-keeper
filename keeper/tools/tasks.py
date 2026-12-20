# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""complete_task / block_task：任务簿记工具。

两个工具在构造时绑定本次 task_id，模型不能传任意 id；它们只在任务运行期间
注册进 Registry。execute 永不抛异常，失败返回 ``ERROR:`` 文本。

完成前验收共用 ``keeper.services.complete_task_verified``（MCP 的
``complete_task`` 也走同一函数，无法绕过阶段 1 的验收钩子）。

这两个工具不走审批：它们只做任务状态转换（终态），不写文件内容；
审批策略在 approval.review() 里显式 ALLOW。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from keeper.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from keeper.services import (
    ServiceError,
    block_task_in_store,
    complete_task_verified,
)
from keeper.tasks import TaskStore
from keeper.tools.base import Tool, ToolResult, error

if TYPE_CHECKING:  # pragma: no cover
    from keeper.projects import Project


class CompleteTaskTool(Tool):
    name: ClassVar[str] = "complete_task"
    description: ClassVar[str] = (
        "把当前任务标记为 done。只有确认任务真正完成时才调用；"
        "纯文本回答“做完了”不算完成。不需要参数。"
    )
    snippet: ClassVar[str] = "把当前任务标记为 done"
    guidelines: ClassVar[tuple[str, ...]] = (
        "只有确认任务真正完成时才调用 complete_task；纯文本说“做完了”不算完成。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {},
    }
    danger: ClassVar[str] = "task"

    def __init__(
        self,
        store: TaskStore,
        task_id: str,
        *,
        transcript: str | None = None,
        project: "Project | None" = None,
        working_root: Path | None = None,
        permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
    ) -> None:
        self.store = store
        self.task_id = task_id
        self.transcript = transcript
        self.project = project
        self.working_root = (
            Path(working_root).resolve()
            if working_root is not None
            else store.root
        )
        self.permission_mode = permission_mode

    def execute(self, args: dict[str, Any]) -> ToolResult:
        result = complete_task_verified(
            self.project,
            self.store,
            self.task_id,
            working_root=self.working_root,
            permission_mode=self.permission_mode,
            transcript=self.transcript,
        )
        if not result.ok:
            return error(result.message)
        return ToolResult(ok=True, content=result.message)


class BlockTaskTool(Tool):
    name: ClassVar[str] = "block_task"
    description: ClassVar[str] = (
        "把当前任务标记为 blocked，并把具体原因写入任务记录。"
        "无法完成任务时必须调用；reason 不能为空，需要写清卡在哪里、需要人处理什么。"
    )
    snippet: ClassVar[str] = "把当前任务标记为 blocked，并写入原因"
    guidelines: ClassVar[tuple[str, ...]] = (
        "无法完成任务时必须调用 block_task，reason 要写清卡在哪里、需要人处理什么。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "为什么无法完成；必须具体，不能为空",
            }
        },
        "required": ["reason"],
    }
    danger: ClassVar[str] = "task"

    def __init__(self, store: TaskStore, task_id: str, *, transcript: str | None = None) -> None:
        self.store = store
        self.task_id = task_id
        self.transcript = transcript

    def execute(self, args: dict[str, Any]) -> ToolResult:
        reason = args.get("reason")
        try:
            cleaned = block_task_in_store(
                self.store, self.task_id, reason, transcript=self.transcript
            )
        except ServiceError as exc:
            return error(str(exc))
        except Exception as exc:  # Tool.execute never raises
            return error(f"cannot block task: {type(exc).__name__}: {exc}")
        return ToolResult(
            ok=True,
            content=f"task {self.task_id} marked blocked: {cleaned}",
        )
