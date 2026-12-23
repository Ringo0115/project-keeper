# keeper — persistent project memory for AI agents
# Copyright (C) 2025 Mario Zechner (pi-agent, MIT)
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: MIT AND GPL-3.0-or-later
# Design reference: Orbital (GPL-3.0-or-later).

"""Agent 主循环：组装上下文 → 调模型 → 执行工具 → 回灌 → 停机判断。"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from pathlib import Path
from typing import Any, AsyncGenerator, Iterator, Protocol

from keeper.approval import ApprovalDecision, Approver, Decision, review
from keeper.attachments import build_user_content
from keeper.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
    extra_writable_roots,
    worktree_isolation_strict,
)
from keeper.cache_warming import get_cache_warming_request_options
from keeper.compaction import (
    estimate_request_tokens,
    estimate_tokens,
    find_cut_point,
    merge_split_summary,
    summarize,
)
from keeper.config import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_KEEP_TOKENS,
    DEFAULT_RESERVE_TOKENS,
)
from keeper.events import (
    ApprovalRequest,
    ApprovalResult,
    AssistantText,
    AssistantTextDelta,
    CompactionDone,
    CompactionFailed,
    CompactionStart,
    ErrorEvent,
    Event,
    FinalAnswer,
    StepStart,
    Stop,
    ToolCallEvent,
    ToolResultEvent,
    UserMessage,
)
from keeper.prompts import (
    TaskContext,
    context_sections,
    render_context_message,
    system_prompt_plan,
)
from keeper.session import SUMMARY_PREFIX, Session
from keeper.session_stats import normalize_usage
from keeper.tools.base import ToolResult, error
from keeper.tools.fs import granted_outside_write
from keeper.tools.registry import Registry
from keeper.message_queue import PendingMessageQueue

_EMPTY_RESPONSE_NUDGE_LIMIT = 2

# 压缩在模型窗口的这个比例触发。用户要求 90%（不再用窗口减 reserve）。
COMPACT_AT_WINDOW_RATIO = 0.9

# 照 upstream agent_os/agent/loop.py:64-85：工具使用独立进程级线程池，
# 避免卡住的 shell 调用占满 asyncio 默认 executor。
TOOL_POOL_SIZE = 16
_tool_pool: ThreadPoolExecutor | None = None
_tool_pool_lock = threading.Lock()


def _tool_executor() -> ThreadPoolExecutor:
    """首次派发工具时创建进程级专用线程池。"""
    global _tool_pool
    with _tool_pool_lock:
        if _tool_pool is None:
            _tool_pool = ThreadPoolExecutor(
                max_workers=TOOL_POOL_SIZE,
                thread_name_prefix="keeper-tool",
            )
        return _tool_pool


async def _run_sync_tool(func: Any, /, *args: Any) -> Any:
    """在专用工具池执行同步函数，并保留当前 contextvars。"""
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    return await loop.run_in_executor(
        _tool_executor(), functools.partial(context.run, func, *args)
    )


def _is_summary_message(message: dict[str, Any]) -> bool:
    """压缩后写入的第一条消息；它不是新内容。"""
    content = message.get("content")
    return (
        message.get("role") == "user"
        and isinstance(content, str)
        and content.startswith(SUMMARY_PREFIX)
    )


def _summary_body(message: dict[str, Any]) -> str:
    content = message.get("content")
    if not isinstance(content, str):
        return ""
    if content.startswith(SUMMARY_PREFIX):
        return content[len(SUMMARY_PREFIX):]
    return content


def _split_previous_summary(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None]:
    """剥离旧摘要消息，返回（其余消息，最后一条旧摘要正文）。"""
    rest: list[dict[str, Any]] = []
    body: str | None = None
    for message in messages:
        if _is_summary_message(message):
            body = _summary_body(message)
        else:
            rest.append(message)
    return rest, body


class ChatLLM(Protocol):
    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        *,
        cache: bool = False,
        session_id: str | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
    ) -> Any: ...


class AgentLoop:
    def __init__(
        self,
        *,
        llm: ChatLLM,
        registry: Registry,
        session: Session,
        root: Path,
        max_steps: int = 30,
        approver: Approver | None = None,
        permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
        task: TaskContext | None = None,
        context_window: int = DEFAULT_CONTEXT_WINDOW,
        reserve_tokens: int = DEFAULT_RESERVE_TOKENS,
        keep_tokens: int = DEFAULT_KEEP_TOKENS,
        system_override: str | None = None,
        steering_queue: PendingMessageQueue | None = None,
        follow_up_queue: PendingMessageQueue | None = None,
        include_project_memory: bool = True,
        working_root: Path | None = None,
    ) -> None:
        self.llm = llm
        # Quick Tasks sessions: keep global preferences, skip project memory.
        self.include_project_memory = include_project_memory
        self.registry = registry
        self.session = session
        self.max_steps = max_steps
        # root 是项目根（记忆 / 上下文）；working_root 是文件与命令的实际
        # 工作目录（会话级 git worktree 时与 root 不同）。
        self.root = Path(root).resolve()
        self.working_root = (
            Path(working_root).resolve()
            if working_root is not None else self.root
        )
        self.approver = approver
        self.permission_mode = permission_mode
        self.context_window = context_window
        # 静态头在会话期间不变；记忆、偏好、任务等动态段走会话上下文和
        # 尾部增量补丁，避免每次 run 重建 system 把缓存前缀整段打掉。
        self._system_override = system_override
        self._task = task
        self._prompt_plan = None
        self._context_sections: dict[str, str] = {}
        self._initial_context = ""
        # (session.messages 下标, 消息)；只存在内存，不写 JSONL、不出现在
        # 前端历史里；进程重启后由当前文件重建初始上下文。
        self._context_updates: list[tuple[int, dict[str, Any]]] = []
        if system_override is not None:
            self.system = system_override
        else:
            self._prompt_plan = system_prompt_plan(
                self.root,
                task,
                context_window=context_window,
                include_project_memory=include_project_memory,
                registry=registry,
                working_root=self.working_root,
            )
            self.system = self._prompt_plan.static
            self._context_sections = dict(self._prompt_plan.sections)
            self._initial_context = render_context_message(self._context_sections)
        self.reserve_tokens = reserve_tokens
        self.keep_tokens = keep_tokens
        # 注入队列便于输入端与 loop 共享同一实例；默认独立创建，读写限于本事件循环。
        self.steering_queue = steering_queue or PendingMessageQueue()
        self.follow_up_queue = follow_up_queue or PendingMessageQueue()
        # 最近一次有效响应的整次调用 token 数（含输出），以及它对应的
        # assistant 消息下标；其后追加的消息用估算补齐。
        self._usage_tokens: int | None = None
        self._usage_index: int | None = None
        # 上一次真实请求与 usage；缓存续温直接重放这一份，不能改写会话历史。
        self.last_request: tuple[list[dict[str, Any]], list[dict[str, Any]] | None] | None = None
        self.last_usage: dict[str, Any] | None = None
        # Built image blocks, keyed by the history row object. Rebuilding them
        # every step would re-read and re-encode the same files.
        self._media_cache: dict[int, Any] = {}
        self._ensure_stats()
        self._record_prompt_snapshot()

    def set_session(self, session: Session) -> None:
        """切换会话：清掉旧会话的下标、用量和尾部补丁，重建初始上下文。"""
        self.session = session
        self._usage_tokens = None
        self._usage_index = None
        self.last_request = None
        self.last_usage = None
        self._media_cache.clear()
        self._context_updates.clear()
        if self._prompt_plan is not None:
            sections = context_sections(
                self.root,
                self._task,
                context_window=self.context_window,
                include_project_memory=self.include_project_memory,
            )
            self._context_sections = dict(sections)
            self._initial_context = render_context_message(sections)
        self._ensure_stats()
        self._record_prompt_snapshot()

    def set_registry(self, registry: Registry) -> None:
        """替换工具注册表；system 里的工具清单和规则跟着重建。

        权限模式或 MCP 连接器变化时由 Web runtime 调用。只重建静态头，
        不重置启动时的上下文快照。
        """
        self.registry = registry
        if self._system_override is None:
            self._prompt_plan = system_prompt_plan(
                self.root,
                self._task,
                context_window=self.context_window,
                include_project_memory=self.include_project_memory,
                registry=registry,
                working_root=self.working_root,
            )
            self.system = self._prompt_plan.static
            self._record_prompt_snapshot()

    def _request_message(self, message: dict[str, Any]) -> dict[str, Any]:
        """The row as the model sees it: image rows become content blocks.

        The stored row keeps its plain text (history rendering and the
        optimistic WS echo use it) plus an ``attachments`` list; only the
        outbound copy carries base64. The key is not a protocol field, so it
        must never reach the provider.
        """
        attachments = message.get("attachments")
        if not attachments:
            return message
        outbound = {
            key: value
            for key, value in message.items()
            if key != "attachments"
        }
        cached = self._media_cache.get(id(message))
        if cached is None:
            cached = build_user_content(
                message.get("content") or "", attachments, self.root)
            if isinstance(cached, list):
                self._media_cache[id(message)] = cached
        if isinstance(cached, list):
            outbound["content"] = cached
        return outbound

    def _messages(self) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system}
        ]
        if self._initial_context:
            messages.append({"role": "user", "content": self._initial_context})
        updates = self._context_updates
        position = 0
        for index, message in enumerate(self.session.messages):
            while position < len(updates) and updates[position][0] <= index:
                messages.append(updates[position][1])
                position += 1
            messages.append(self._request_message(message))
        while position < len(updates):
            messages.append(updates[position][1])
            position += 1
        return messages

    def _sync_context(self) -> None:
        """把运行期间变化的动态段作为尾部补丁插入，不动开头。"""
        if self._prompt_plan is None:
            return
        sections = context_sections(
            self.root,
            self._task,
            context_window=self.context_window,
            include_project_memory=self.include_project_memory,
        )
        changed = {
            key: value
            for key, value in sections.items()
            if self._context_sections.get(key) != value
        }
        for key, old_value in self._context_sections.items():
            if key not in sections and old_value:
                changed[key] = f"(本节已移除：{key})"
        if not changed:
            self._context_sections = dict(sections)
            return
        before = estimate_tokens(self._context_update_messages())
        message = {
            "role": "user",
            "content": render_context_message(changed, update=True),
        }
        self.session.note_context(message["content"], update=True)
        self._context_updates.append((len(self.session.messages), message))
        self._context_sections = dict(sections)
        self._record_surface_delta(
            estimate_tokens(self._context_update_messages()) - before
        )

    def _refresh_context_after_compaction(self) -> None:
        """压缩会重写消息下标；清掉旧补丁，在摘要后补一份当前完整上下文。"""
        if self._prompt_plan is None:
            return
        before = estimate_tokens(self._context_update_messages())
        self._context_updates.clear()
        sections = context_sections(
            self.root,
            self._task,
            context_window=self.context_window,
            include_project_memory=self.include_project_memory,
        )
        self._context_sections = dict(sections)
        if not sections:
            self._record_surface_delta(-before)
            return
        message = {
            "role": "user",
            "content": render_context_message(sections, update=True),
        }
        self.session.note_context(message["content"], update=True)
        self._context_updates.append((len(self.session.messages), message))
        self._record_surface_delta(
            estimate_tokens(self._context_update_messages()) - before
        )

    def _should_compact(self) -> bool:
        # 口径移植自 pi-agent 的 estimateContextTokens：最近一次有效 usage
        # 加上其后的消息估算；没有 usage 时退到全量估算（含工具 schema）。
        return self._context_tokens() > int(self.context_window * COMPACT_AT_WINDOW_RATIO)

    def _context_tokens(self) -> int:
        if self._usage_tokens is not None and self._usage_index is not None:
            if 0 <= self._usage_index < len(self.session.messages):
                trailing = self.session.messages[self._usage_index + 1 :]
                return self._usage_tokens + estimate_tokens(trailing)
        return estimate_request_tokens(
            self._messages(), self.registry.schemas()
        )

    @staticmethod
    def _usage_int(usage: dict[str, Any], key: str) -> int | None:
        try:
            value = int(usage.get(key))
        except (TypeError, ValueError):
            return None
        return value if value >= 0 else None

    def _record_usage(self, response: Any) -> None:
        """记录最近一次有效 usage；优先 total_tokens，否则 prompt + completion。"""
        usage = getattr(response, "usage", None)
        if not isinstance(usage, dict):
            return

        tokens = self._usage_int(usage, "total_tokens")
        if not tokens:
            prompt = self._usage_int(usage, "prompt_tokens")
            if prompt is not None:
                completion = self._usage_int(usage, "completion_tokens") or 0
                total = prompt + completion
                tokens = total if total > 0 else None
        if not tokens:
            return

        self._usage_tokens = tokens
        self._usage_index = len(self.session.messages) - 1

    # ---------- 状态栏埋点 ----------

    def _record_prompt_snapshot(self) -> None:
        """Persist the system prompt and initial context for the trajectory.

        Neither is a session message: the prompt lives in memory and the
        context is an in-request prefix. Recording them here (deduplicated by
        ``Session``) lets 轨迹 show 系统 / 上下文 rows without changing what
        the model receives.
        """
        self.session.note_system_prompt(self.system, self.registry.names())
        if self._initial_context:
            self.session.note_context(self._initial_context, update=False)

    def _context_update_messages(self) -> list[dict[str, Any]]:
        return [message for _, message in self._context_updates]

    def _ensure_stats(self) -> None:
        """为当前会话建立 surface 基线，并记录模型窗口。"""
        system_messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system}
        ]
        if self._initial_context:
            system_messages.append({"role": "user", "content": self._initial_context})
        system_tokens = estimate_tokens(system_messages)
        tools_tokens = estimate_request_tokens([], self.registry.schemas())
        message_tokens = estimate_tokens(self.session.messages) + estimate_tokens(
            self._context_update_messages()
        )
        self.session.ensure_stats_baseline(
            system_tokens=system_tokens,
            tools_tokens=tools_tokens,
            message_tokens=message_tokens,
        )
        if self.session.stats_state.get("contextWindow") != self.context_window:
            self.session.record_stat({
                "type": "context_window",
                "tokens": self.context_window,
            })

    def _begin_turn(self) -> int:
        """开一轮；轮号在会话内单调递增，resume 后继续。"""
        turn = int(self.session.stats_state.get("turnSeq") or 0) + 1
        self.session.record_stat({"type": "turn_start", "turn": turn})
        if self.session.stats_state.get("contextWindow") != self.context_window:
            self.session.record_stat({
                "type": "context_window",
                "tokens": self.context_window,
            })
        return turn

    def _record_turn_end(self, turn: int) -> None:
        self.session.record_stat({"type": "turn_end", "turn": turn})
        self.session.write_stats_checkpoint()

    def _record_step_end(
        self,
        turn: int,
        step: int,
        status: str,
        started: float,
        message_at: float | None,
        first_token_at: float | None,
    ) -> None:
        """在 step 的 finally 里同步写；失败/取消/截断也计一步。"""
        event: dict[str, Any] = {
            "type": "step_end",
            "turn": turn,
            "step": step,
            "status": status,
        }
        if message_at is not None:
            event["llmMs"] = max(0, int((message_at - started) * 1000))
        if first_token_at is not None:
            # TTFT 从 step 开始算；decode 只算首字到消息组装完成。
            event["ttftMs"] = max(0, int((first_token_at - started) * 1000))
            if message_at is not None:
                event["decodeMs"] = max(
                    0, int((message_at - first_token_at) * 1000)
                )
        self.session.record_stat(event)

    def _record_stats_usage(self, turn: int, step: int, response: Any) -> None:
        """在 assistant 消息入账前记 usage，让 surface 样本锚在请求那一刻。

        provider/model 跟着 usage 一起落盘，供项目用量页按模型归因和估价；
        旧记录没有这两个字段，聚合侧回落到会话 meta 的 model。
        """
        buckets = normalize_usage(getattr(response, "usage", None))
        if buckets is None:
            return
        cost_meta = getattr(self.llm, "cost_meta", None)
        if not isinstance(cost_meta, dict):
            cost_meta = {}
        self.session.record_stat({
            "type": "usage",
            "turn": turn,
            "step": step,
            **buckets,
            **{
                key: str(cost_meta.get(key) or "")
                for key in ("provider_id", "provider", "model")
                if cost_meta.get(key)
            },
            "sampledSurfaceTokens": int(
                self.session.stats_state.get("surfaceTokens", 0)
            ),
        })

    def _record_compaction_usage(self, result: Any, kind: str) -> None:
        """记录一次压缩 LLM 调用的 usage，供成本探针按 provider/model 归因。"""
        usage = getattr(result, "usage", None)
        if not isinstance(usage, dict) or not usage:
            return
        self.session.record_stat({
            "type": "compaction_usage",
            "kind": kind,
            "provider": getattr(result, "provider", ""),
            "model": getattr(result, "model", ""),
            "degraded": bool(getattr(result, "degraded", False)),
            "source": getattr(result, "source", ""),
            **usage,
        })

    def _record_surface_delta(self, delta: int) -> None:
        if delta == 0 or not self.session.stats_state.get("baseline"):
            return
        self.session.record_stat({
            "type": "surface_context_delta",
            "deltaTokens": int(delta),
        })

    async def warm_cache(self) -> bool:
        """重放上一次请求并只取 1 个 token，刷新供应商的前缀缓存。

        结果不写会话、不发事件；调用方负责只在空闲且未过期时触发。
        """
        if self.last_request is None:
            return False
        options = get_cache_warming_request_options()
        messages, tools = self.last_request
        response = await self.llm.chat(
            messages,
            tools=tools,
            cache=True,
            session_id=self.session.session_id,
            max_tokens=options["max_tokens"],
            max_retries=options["max_retries"],
        )
        usage = getattr(response, "usage", None)
        if isinstance(usage, dict) and usage:
            # pi records this as UsageEntry kind="cache_warm"; keeper has no
            # usage ledger, so the session note is the closest equivalent.
            self.session.note(
                "cache_warm " + json.dumps(usage, ensure_ascii=False)
            )
        return True

    async def compact_now(self) -> AsyncGenerator[Event, None]:
        """手动触发一次压缩（/compact）；与自动压缩共用同一套流程。"""
        async for event in self._compact():
            yield event
        self._refresh_context_after_compaction()

    async def _compact(self) -> AsyncGenerator[Event, None]:
        """压缩一次；摘要不可用时降级为确定性摘要，不让任务中断。"""
        threshold = max(1, int(self.context_window * COMPACT_AT_WINDOW_RATIO))
        messages = self.session.messages
        point = find_cut_point(
            messages,
            self.keep_tokens,
            estimate_tokens,
            max_tail_tokens=threshold,
        )
        cut_index = point.cut_index

        if cut_index <= 0:
            return

        prefix = messages[:cut_index]
        if prefix and all(_is_summary_message(message) for message in prefix):
            # 前缀只剩旧摘要：没有新内容可总结，避免每个 step 重复摘要。
            return

        tokens_before = self._context_tokens()
        messages_before = len(messages)
        yield CompactionStart(
            tokens_before=tokens_before,
            cut_index=cut_index,
            reason="threshold",
        )

        try:
            if point.is_split_turn:
                history = messages[: point.turn_start_index]
                turn_prefix = messages[point.turn_start_index : cut_index]
                if history and all(
                    _is_summary_message(message) for message in history
                ):
                    # 历史部分只有旧摘要：直接沿用，不用再付一次摘要调用。
                    history_text = _summary_body(history[-1]) or "（没有更早的历史记录）"
                    history_degraded = False
                else:
                    fresh_history, previous_summary = _split_previous_summary(
                        history
                    )
                    history_result = await summarize(
                        self.llm,
                        fresh_history,
                        max_input_tokens=max(1, threshold),
                        previous_summary=previous_summary,
                    )
                    self._record_compaction_usage(history_result, "history")
                    history_text = history_result.text
                    history_degraded = history_result.degraded
                turn_result = await summarize(
                    self.llm,
                    turn_prefix,
                    max_input_tokens=max(1, threshold),
                    kind="turn_prefix",
                )
                self._record_compaction_usage(turn_result, "turn_prefix")
                summary = merge_split_summary(history_text, turn_result.text)
                degraded = history_degraded or turn_result.degraded
            else:
                fresh, previous_summary = _split_previous_summary(prefix)
                if not fresh:
                    # 前缀只有旧摘要：直接沿用，不用再付一次摘要调用。
                    summary = previous_summary or "（没有更早的历史记录）"
                    degraded = False
                else:
                    result = await summarize(
                        self.llm,
                        fresh,
                        max_input_tokens=max(1, threshold),
                        previous_summary=previous_summary,
                    )
                    self._record_compaction_usage(result, "history")
                    summary = result.text
                    degraded = result.degraded

            projected = [
                {"role": "system", "content": self.system},
                {"role": "user", "content": SUMMARY_PREFIX + summary},
                *messages[cut_index:],
            ]
            tokens_after = estimate_request_tokens(
                projected, self.registry.schemas()
            )
            self.session.compact(
                summary,
                cut_index,
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                degraded=degraded,
            )
        except Exception as exc:
            self.session.note(f"compaction failed: {type(exc).__name__}: {exc}")
            yield CompactionFailed(
                tokens_before=tokens_before,
                tokens_after=self._context_tokens(),
                cut_index=cut_index,
                reason="summary_error",
                error=str(exc),
            )
            return

        # 压缩后旧 usage 只反映压缩前的上下文，作废；下次走纯估算。
        self._usage_tokens = None
        self._usage_index = None
        if degraded:
            self.session.note("compaction degraded: deterministic digest used")
        yield CompactionDone(
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            cut_index=cut_index,
            messages_before=messages_before,
            messages_after=len(self.session.messages),
            degraded=degraded,
        )

    def _append_steering_messages(self, messages: list[Any]) -> None:
        for message in messages:
            if isinstance(message, str):
                message = {"role": "user", "content": message}
            self.session.append(message)

    def _fail_truncated_tool_call(self, call: dict[str, Any]) -> Iterator[Event]:
        """截断响应中的工具参数一律不安全，按 pi 原文回灌错误结果。"""
        call_id = call.get("id") or ""
        function = call.get("function") or {}
        name = function.get("name") or ""
        raw_args = function.get("arguments") or "{}"
        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            if not isinstance(parsed, dict):
                raise ValueError("arguments must be a JSON object")
            args = parsed
            valid_json = True
        except (json.JSONDecodeError, ValueError, TypeError):
            args = {}
            valid_json = False

        yield ToolCallEvent(
            call_id=call_id,
            name=name,
            args=args,
            valid_json=valid_json,
        )
        result = error(
            f'Tool call "{name}" was not executed: the response hit the output token limit, '
            "so its arguments may be truncated. Re-issue the tool call with complete arguments."
        )
        self.session.append(
            {"role": "tool", "tool_call_id": call_id, "content": result.content}
        )
        yield ToolResultEvent(
            call_id=call_id,
            name=name,
            ok=False,
            output=result.content,
            duration_ms=0,
        )

    async def run(
        self,
        user_text: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AsyncGenerator[Event, None]:
        # 静态头不再重建；上一轮结束后的记忆/偏好变化在这里变成尾部补丁。
        self._sync_context()
        row: dict[str, Any] = {"role": "user", "content": user_text}
        if attachments:
            # The persisted row stays text-first; the image blocks are built
            # per request in _messages() (see keeper/attachments.py).
            row["attachments"] = attachments
        self.session.append(row)
        yield UserMessage(text=user_text)

        # pi agent-loop.ts:184-185：进入内层循环前先取一次 steering。
        pending_steering = self.steering_queue.drain()
        self._append_steering_messages(pending_steering)
        last_steering_poll_was_empty = not pending_steering

        steps = 0
        final_text = ""
        final_streamed = False
        empty_response_nudges = 0
        # 每个外层 round 是一轮；steering 留在同一轮，follow-up 开新一轮。
        while True:
            turn = self._begin_turn()
            turn_step = 0
            try:
                has_more_tool_calls = True

                # pi agent-loop.ts:193：无工具调用但 steering 有货时仍续跑内层循环。
                while has_more_tool_calls and steps < self.max_steps:
                    steps += 1
                    turn_step += 1
                    step_started = time.perf_counter()
                    message_at: float | None = None
                    first_token_at: float | None = None
                    step_status = "ok"
                    try:
                        # 放在 try 内：消费者在 StepStart 处 close 时，finally
                        # 仍能把这个取消的步记上。
                        yield StepStart(step=steps)
                        self.session.record_stat({
                            "type": "step_start",
                            "turn": turn,
                            "step": turn_step,
                        })

                        if self._should_compact():
                            compacted = False
                            async for event in self._compact():
                                yield event
                                if isinstance(event, CompactionDone):
                                    compacted = True
                            if compacted:
                                self._refresh_context_after_compaction()
                            # pi agent-loop.ts:211-216：压缩后仅在前一次取件为空时补取，
                            # 防止 one-at-a-time 模式在同一轮投递两条 steering。
                            if last_steering_poll_was_empty:
                                pending_steering = self.steering_queue.drain()
                                self._append_steering_messages(pending_steering)
                                last_steering_poll_was_empty = not pending_steering

                        self._sync_context()
                        request_messages = self._messages()
                        request_tools = self.registry.schemas()
                        self.last_request = (request_messages, request_tools)
                        overflow_recovery_attempted = False
                        streamed_text = False
                        while True:
                            try:
                                if getattr(self.llm, "supports_streaming", False):
                                    # 增量边到边 yield，完整响应从 result 取回。
                                    # aclosing：消费者提前关闭时，取消后台请求。
                                    stream_result: dict[str, Any] = {}
                                    async with aclosing(self._stream_chat(
                                        request_messages,
                                        request_tools,
                                        stream_result,
                                    )) as streamed:
                                        async for event in streamed:
                                            yield event
                                    response = stream_result["response"]
                                    streamed_text = stream_result["streamed"]
                                else:
                                    response = await self.llm.chat(
                                        request_messages,
                                        tools=request_tools,
                                        cache=True,
                                        session_id=self.session.session_id,
                                    )
                                    streamed_text = False
                                self.last_usage = getattr(response, "usage", None)
                                break
                            except Exception as exc:
                                # LLMClient 已加载 keeper.llm；从已加载模块取异常类型，避免
                                # loop 的导入额外触发 provider SDK 初始化。
                                llm_module = sys.modules.get("keeper.llm")
                                overflow_type = getattr(
                                    llm_module, "ContextOverflowError", None
                                )
                                if not isinstance(overflow_type, type) or not isinstance(
                                    exc, overflow_type
                                ):
                                    yield ErrorEvent(message=f"LLM call failed: {exc}")
                                    yield Stop(reason="llm_error")
                                    return
                                # pi coding-agent agent-session.ts:3171-3214：overflow 时压缩并重试，
                                # 失败响应不无限循环；pi 的恢复上限是一次 compact-and-retry。
                                if overflow_recovery_attempted:
                                    yield ErrorEvent(message=f"LLM call failed: {exc}")
                                    yield Stop(reason="llm_error")
                                    return
                                overflow_recovery_attempted = True
                                # 重试会重新上报 usage；旧样本作废，避免重复计入。
                                self.session.record_stat({
                                    "type": "retry_started",
                                    "turn": turn,
                                    "step": turn_step,
                                })
                                compacted = False
                                async for event in self._compact():
                                    yield event
                                    if isinstance(event, CompactionDone):
                                        compacted = True
                                if not compacted:
                                    yield ErrorEvent(message=f"LLM call failed: {exc}")
                                    yield Stop(reason="llm_error")
                                    return
                                self._refresh_context_after_compaction()
                                request_messages = self._messages()

                        message_at = time.perf_counter()
                        first_token_at = getattr(response, "first_token_at", None)
                        message = response.message
                        # usage 必须在 assistant 消息入账前采样，让 surface 样本
                        # 锚定在请求那一刻（参考实现的 stamp-before-join）。
                        self._record_stats_usage(turn, turn_step, response)
                        self.session.append(message)
                        self._record_usage(response)
                        text = message.get("content") or ""
                        tool_calls = message.get("tool_calls") or []

                        if (
                            getattr(response, "finish_reason", None) == "length"
                            and tool_calls
                        ):
                            # pi agent-loop.ts:274-280：length 截断时整批工具调用都不能执行。
                            step_status = "truncated"
                            for call in tool_calls:
                                for event in self._fail_truncated_tool_call(call):
                                    yield event
                            pending_steering = self.steering_queue.drain()
                            self._append_steering_messages(pending_steering)
                            last_steering_poll_was_empty = not pending_steering
                            continue

                        if not tool_calls:
                            if not text.strip():
                                # upstream agent_os/agent/loop.py:1659-1693：保留空 assistant 响应，
                                # 注入续写提示并先重试；判空先于 S2.3 的停机/队列轮询。
                                if empty_response_nudges < _EMPTY_RESPONSE_NUDGE_LIMIT:
                                    empty_response_nudges += 1
                                    self.session.append(
                                        {
                                            "role": "system",
                                            "content": (
                                                "Your previous reply contained no visible text "
                                                "and no tool call — the response appears to have "
                                                f"been cut off (finish_reason={getattr(response, 'finish_reason', None)}). "
                                                "Continue from where you stopped: produce the user-facing "
                                                "message or the next tool call."
                                            ),
                                        }
                                    )
                                    has_more_tool_calls = True
                                    continue
                                failure = (
                                    f"The model returned {empty_response_nudges + 1} consecutive "
                                    "empty responses (no text, no tool calls). Giving up on this "
                                    "turn — retry, or switch the project's model."
                                )
                                self.session.append({"role": "system", "content": failure})
                                self.session.note(failure)
                                yield ErrorEvent(message=failure)
                                yield Stop(reason="empty_response")
                                return

                            final_text = text
                            final_streamed = streamed_text
                            # pi agent-loop.ts:305：即便本轮没有工具调用，也先 poll
                            # steering；有货就注入并继续内层，不提前发 FinalAnswer。
                            pending_steering = self.steering_queue.drain()
                            self._append_steering_messages(pending_steering)
                            last_steering_poll_was_empty = not pending_steering
                            has_more_tool_calls = bool(pending_steering)
                            continue

                        if text.strip():
                            yield AssistantText(text=text, streamed=streamed_text)

                        for call in tool_calls:
                            async for event in self._run_tool_call(call):
                                yield event

                        # pi agent-loop.ts:305 的工具回合取件：在下次模型调用前注入。
                        pending_steering = self.steering_queue.drain()
                        self._append_steering_messages(pending_steering)
                        last_steering_poll_was_empty = not pending_steering
                    except asyncio.CancelledError:
                        step_status = "cancelled"
                        raise
                    except GeneratorExit:
                        step_status = "cancelled"
                        raise
                    except Exception:
                        step_status = "failed"
                        raise
                    finally:
                        # 同步写，不能 yield：生成器被 cancel/close 时也要落一条。
                        self._record_step_end(
                            turn,
                            turn_step,
                            step_status,
                            step_started,
                            message_at,
                            first_token_at,
                        )

                # 全局步数预算用尽且内层仍需继续时，维持 keeper 原有 max_steps 停机。
                if steps >= self.max_steps and has_more_tool_calls:
                    self.session.note(f"stopped: max_steps ({self.max_steps})")
                    yield Stop(reason="max_steps")
                    return

                # pi agent-loop.ts:311-327：内层自然结束后才取 follow-up；有货则作为新
                # 用户输入开始外层下一轮，两队列都空时才最终返回。
                if steps >= self.max_steps and self.follow_up_queue.has_items():
                    self.session.note(f"stopped: max_steps ({self.max_steps})")
                    yield Stop(reason="max_steps")
                    return
                pending_follow_up = self.follow_up_queue.drain()
                if pending_follow_up:
                    for queued_message in pending_follow_up:
                        if isinstance(queued_message, str):
                            queued_message = {"role": "user", "content": queued_message}
                        self.session.append(queued_message)
                        yield UserMessage(text=queued_message.get("content") or "")
                    continue

                yield FinalAnswer(text=final_text, streamed=final_streamed)
                return
            finally:
                self._record_turn_end(turn)

    async def _stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        result: dict[str, Any],
    ) -> AsyncGenerator[Event, None]:
        """流式调用模型：文本增量即时 yield，完整响应收进 ``result``。

        ``result`` 回填 ``response``（``LLMResponse``）与 ``streamed``（是否
        真的产生过可见文本增量）。增量只服务 Web 的逐字渲染；CLI/任务仍消费
        整步结束后 ``AssistantText`` / ``FinalAnswer`` 的完整文本。
        """
        deltas: asyncio.Queue[str] = asyncio.Queue()

        def on_text_delta(text: str) -> None:
            if text:
                deltas.put_nowait(text)

        task = asyncio.create_task(
            self.llm.chat(
                messages,
                tools=tools,
                cache=True,
                session_id=self.session.session_id,
                stream=True,
                on_text_delta=on_text_delta,
            )
        )
        streamed = False
        try:
            while True:
                if task.done():
                    # 回调是同步入队的，任务结束时队列里不会再有后续写入。
                    while not deltas.empty():
                        streamed = True
                        yield AssistantTextDelta(text=deltas.get_nowait())
                    break
                getter = asyncio.create_task(deltas.get())
                done, _ = await asyncio.wait(
                    {task, getter}, return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    streamed = True
                    yield AssistantTextDelta(text=getter.result())
                else:
                    getter.cancel()
                    try:
                        await getter
                    except asyncio.CancelledError:
                        pass
            result["response"] = await task
            result["streamed"] = streamed
        finally:
            # 消费者提前关闭（取消/断连）时，别让请求继续空转。
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001 - 清理路径吞掉取消/错误
                    pass

    async def _run_tool_call(
        self, call: dict[str, Any]
    ) -> AsyncGenerator[Event, None]:
        call_id = call.get("id") or ""
        function = call.get("function") or {}
        name = function.get("name") or ""
        raw_args = function.get("arguments") or "{}"
        # 模型生成的 id 只在非空字符串时参与配对；空值不产生幽灵计时。
        call_key = call_id if isinstance(call_id, str) and call_id else ""
        if call_key:
            self.session.record_stat({
                "type": "tool_call",
                "callId": call_key,
                "at": time.perf_counter(),
            })

        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            if not isinstance(parsed, dict):
                raise ValueError("arguments must be a JSON object")
            args = parsed
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            yield ToolCallEvent(
                call_id=call_id,
                name=name,
                args={},
                valid_json=False,
            )
            result = ToolResult(ok=False, content=f"ERROR: invalid tool arguments: {exc}")
            duration_ms = 0
        else:
            yield ToolCallEvent(
                call_id=call_id,
                name=name,
                args=args,
                valid_json=True,
            )
            outcome: list[tuple[ToolResult, int]] = []
            async for event in self._gate_and_execute(
                call_id, name, args, outcome
            ):
                yield event
            result, duration_ms = outcome[0]

        if call_key:
            self.session.record_stat({
                "type": "tool_result",
                "callId": call_key,
                "at": time.perf_counter(),
            })
        self.session.append(
            {"role": "tool", "tool_call_id": call_id, "content": result.content}
        )
        yield ToolResultEvent(
            call_id=call_id,
            name=name,
            ok=result.ok,
            output=result.content,
            duration_ms=duration_ms,
        )

    async def _gate_and_execute(
        self,
        call_id: str,
        name: str,
        args: dict[str, Any],
        outcome: list[tuple[ToolResult, int]],
    ) -> AsyncGenerator[Event, None]:
        """审批门 + 执行，通过 outcome 回传结果；耗时不含审批等待。"""
        tool = self.registry.get(name)
        if tool is not None:
            verdict = review(
                tool_name=name,
                danger=tool.danger,
                args=args,
                root=self.working_root,
                mode=self.permission_mode,
                extra_roots=extra_writable_roots(self.permission_mode),
                isolated=(
                    self.working_root.resolve() != self.root.resolve()
                    and worktree_isolation_strict()
                ),
            )

            if verdict.decision is Decision.DENY:
                reason = verdict.reason or "not permitted by policy"
                yield ApprovalResult(
                    call_id=call_id,
                    tool=name,
                    approved=False,
                    reason=reason,
                )
                outcome.append((
                    error(f"denied: {reason}. The operation was not executed."),
                    0,
                ))
                return

            if verdict.decision is Decision.ASK:
                request = ApprovalRequest(
                    call_id=call_id,
                    tool=name,
                    summary=verdict.summary,
                    detail=verdict.detail,
                    tool_args=args,
                )
                yield request
                approved, reason = await self._confirm(request)
                yield ApprovalResult(
                    call_id=call_id,
                    tool=name,
                    approved=approved,
                    reason=reason,
                )
                if not approved:
                    outcome.append((
                        error(
                            f"denied: {reason}. The operation was not executed; "
                            "adjust your approach."
                        ),
                        0,
                    ))
                    return

                if verdict.allow_outside_on_approve:
                    # 只对本次执行放行根外写；工具执行完立即恢复。
                    with granted_outside_write():
                        started = time.perf_counter()
                        result = await _run_sync_tool(
                            self.registry.dispatch, name, args
                        )
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    outcome.append((result, duration_ms))
                    return

        started = time.perf_counter()
        result = await _run_sync_tool(self.registry.dispatch, name, args)
        duration_ms = int((time.perf_counter() - started) * 1000)
        outcome.append((result, duration_ms))

    async def _confirm(self, request: ApprovalRequest) -> tuple[bool, str]:
        if self.approver is None:
            return False, "no approver configured (fail-closed)"
        try:
            result = self.approver.confirm(request)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # 审批器出问题也必须拒绝
            return False, f"approval failed: {type(exc).__name__}: {exc}"
        interruption: str | None = None
        reason = ""
        if isinstance(result, ApprovalDecision):
            approved = result.approved
            interruption = result.interruption
            reason = result.reason
        else:
            # 兼容仍返回 bool 的注入型 approver；StdioApprover 返回分类结果。
            approved = bool(result)
        if interruption:
            # upstream agent_manager.py:3784-3882 Case 1b：审批期间的插话
            # 驳回当前审批，先把可见 system 提示行和插话按序排进 steering，
            # 等当前工具结果的 denial 写回会话后，在下一个取件点作为用户
            # 消息送达并继续回合。system 行入队而不是当场 append，避免插进
            # assistant(tool_calls) 与 tool 结果之间破坏会话结构。
            self.steering_queue.enqueue(
                {
                    "role": "system",
                    "content": (
                        f"[Pending approval for {request.tool or 'tool'} was "
                        "dismissed because you sent a new message. The agent "
                        "will continue without it.]"
                    ),
                }
            )
            self.steering_queue.enqueue(interruption)
            print(
                f"[approval] denied: user sent a new message while approval "
                f"for {request.tool or 'tool'} was pending",
                file=sys.stderr,
            )
            return False, "User sent a new message while approval was pending"
        if not approved and reason:
            return False, reason
        return approved, "approved by user" if approved else "denied by user"
