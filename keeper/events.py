# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""内核产出的事件。loop 只 yield 事件，渲染交给调用方。"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar


@dataclass
class Event:
    type: ClassVar[str] = "event"
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("ts", None)
        return {"type": self.type, "ts": self.ts, **data}


@dataclass
class SessionStart(Event):
    type: ClassVar[str] = "session_start"
    session_id: str = ""
    path: str = ""
    resumed: bool = False
    model: str = ""


@dataclass
class UserMessage(Event):
    type: ClassVar[str] = "user_message"
    text: str = ""


@dataclass
class StepStart(Event):
    type: ClassVar[str] = "step_start"
    step: int = 0


@dataclass
class AssistantText(Event):
    """中间轮次的 assistant 文本（后面还跟着工具调用）。

    ``streamed`` 为真表示这段文本已由随后的 ``AssistantTextDelta`` 逐段
    发过；Web 桥接据此不再重复下发整段。
    """

    type: ClassVar[str] = "assistant_text"
    text: str = ""
    streamed: bool = False


@dataclass
class AssistantTextDelta(Event):
    """流式回复的增量文本；按到达顺序拼接等于该步的整段文本。"""

    type: ClassVar[str] = "assistant_text_delta"
    text: str = ""


@dataclass
class ToolCallEvent(Event):
    type: ClassVar[str] = "tool_call"
    call_id: str = ""
    name: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    valid_json: bool = True


@dataclass
class ToolResultEvent(Event):
    type: ClassVar[str] = "tool_result"
    call_id: str = ""
    name: str = ""
    ok: bool = False
    output: str = ""
    duration_ms: int = 0


@dataclass
class ApprovalRequest(Event):
    """执行写入/命令前，等待用户确认。"""

    type: ClassVar[str] = "approval_request"
    call_id: str = ""
    tool: str = ""
    summary: str = ""
    detail: str = ""
    tool_args: dict[str, Any] = field(default_factory=dict)


@dataclass
class ApprovalResult(Event):
    type: ClassVar[str] = "approval_result"
    call_id: str = ""
    tool: str = ""
    approved: bool = False
    reason: str = ""


@dataclass
class FinalAnswer(Event):
    type: ClassVar[str] = "final_answer"
    text: str = ""
    # 同 AssistantText：文本已以增量形式发过，下游不必再整段重发。
    streamed: bool = False


@dataclass
class Stop(Event):
    type: ClassVar[str] = "stop"
    reason: str = ""


@dataclass
class ErrorEvent(Event):
    type: ClassVar[str] = "error"
    message: str = ""


@dataclass
class CompactionStart(Event):
    """开始压缩：把切点之前的前缀送去摘要。"""

    type: ClassVar[str] = "compaction_start"
    tokens_before: int = 0
    cut_index: int = 0
    reason: str = "threshold"


@dataclass
class CompactionDone(Event):
    type: ClassVar[str] = "compaction_done"
    tokens_before: int = 0
    tokens_after: int = 0
    cut_index: int = 0
    messages_before: int = 0
    messages_after: int = 0
    # 摘要器不可用时用了确定性兜底；质量下降但压缩本身成功。
    degraded: bool = False


@dataclass
class CompactionFailed(Event):
    """压缩本身失败（例如写盘异常）：不中断任务。"""

    type: ClassVar[str] = "compaction_failed"
    tokens_before: int = 0
    tokens_after: int = 0
    cut_index: int = 0
    reason: str = ""
    error: str = ""


@dataclass
class TaskEvent(Event):
    """任务队列状态变化：入队、开始 attempt、完成、阻塞、恢复。"""

    type: ClassVar[str] = "task"
    action: str = ""
    task_id: str = ""
    status: str = ""
    detail: str = ""
