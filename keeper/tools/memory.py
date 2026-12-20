# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""update_memory 工具：提议更新目标项目的 keeper/。

工具本身不做审批；loop 的审批门会在执行前调用 memory.plan_update 生成
diff。实际规划、写盘锁与错误归因在 ``keeper.services.apply_memory_update``，
与提议批准等入口共用同一套逻辑。execute 永不抛异常，失败返回 ``ERROR:``
文本。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from keeper.services import apply_memory_update
from keeper.tools.base import Tool, ToolResult, error


class UpdateMemoryTool(Tool):
    name: ClassVar[str] = "update_memory"
    description: ClassVar[str] = (
        "提议更新项目记忆（keeper/）。一次只改一个文件："
        "decisions（决策）、lessons（教训）或 project_state（当前状态）。"
        "action='add' 追加一条 entry（不给 section 时追加到文件末尾，"
        "即落在最后一个分组下）；action='supersede' 用新条目替换旧条目，"
        "旧条目会原样移入对应的 *_ARCHIVE.md，不删除。"
        "supersede 时 section 只用于在重名旧条目中消歧，新条目永远跟随"
        "旧条目的分组；section 内找不到旧条目会报错。"
        "entry 是一行 bullet 正文（不要带 '- '）；detail 每条压成两格缩进的一行，"
        "不保留原缩进层级；主题分组用 section（不带 '## '）。"
        "INDEX.md 自动生成，不能手改。写入前会展示 diff 并请求用户确认。"
    )
    snippet: ClassVar[str] = "提议更新项目记忆（decisions / lessons / project_state）"
    guidelines: ClassVar[tuple[str, ...]] = ()
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "file": {
                "type": "string",
                "enum": ["decisions", "lessons", "project_state"],
                "description": "要更新的记忆文件",
            },
            "action": {
                "type": "string",
                "enum": ["add", "supersede"],
                "description": "add 追加；supersede 替换旧条目并归档",
            },
            "entry": {
                "type": "string",
                "description": "一行 bullet 正文；不要带开头的 '- '",
            },
            "detail": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "可选；每条写成 bullet 下的两格缩进细节；"
                    "原有缩进层级不保留，多行会被压平为逐行细节"
                ),
            },
            "section": {
                "type": "string",
                "description": (
                    "可选；'## ' 分组标题，不要带 '## '。"
                    "add 不给时追加到文件末尾；supersede 时只用于消歧"
                ),
            },
            "supersedes": {
                "type": "string",
                "description": (
                    "action=supersede 时必填：旧 bullet 原文（可带 '- '）；"
                    "必须是当前文件里唯一的一条"
                ),
            },
        },
        "required": ["file", "action", "entry"],
    }
    danger: ClassVar[str] = "write"

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def execute(self, args: dict[str, Any]) -> ToolResult:
        result = apply_memory_update(self.root, args)
        if not result.ok:
            return error(result.message)
        return ToolResult(ok=True, content=result.message)
