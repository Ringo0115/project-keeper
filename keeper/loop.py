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
from pathlib import Path
from typing import Any, AsyncGenerator, Iterator, Protocol

from keeper.approval import ApprovalDecision, Approver, Decision, review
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
from keeper.prompts import TaskContext, system_prompt
from keeper.session import SUMMARY_PREFIX, Session
from keeper.tools.base import ToolResult, error
from keeper.tools.registry import Registry
from keeper.message_queue import PendingMessageQueue

_EMPTY_RESPONSE_NUDGE_LIMIT = 2

# 照 Orbital agent_os/agent/loop.py:64-85：工具使用独立进程级线程池，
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
                thread_name_prefix="orbital-tool",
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
        task: TaskContext | None = None,
        context_window: int = DEFAULT_CONTEXT_WINDOW,
        reserve_tokens: int = DEFAULT_RESERVE_TOKENS,
        keep_tokens: int = DEFAULT_KEEP_TOKENS,
        system_override: str | None = None,
        steering_queue: PendingMessageQueue | None = None,
        follow_up_queue: PendingMessageQueue | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.session = session
        self.system = (
            system_override
            if system_override is not None
            else system_prompt(root, task, context_window=context_window)
        )
        self.max_steps = max_steps
        self.root = Path(root).resolve()
        self.approver = approver
        self.context_window = context_window
        self.reserve_tokens = reserve_tokens
        self.keep_tokens = keep_tokens
        # 注入队列便于输入端与 loop 共享同一实例；默认独立创建，读写限于本事件循环。
        self.steering_queue = steering_queue or PendingMessageQueue()
        self.follow_up_queue = follow_up_queue or PendingMessageQueue()
        # 最近一次有效响应的整次调用 token 数（含输出），以及它对应的
        # assistant 消息下标；其后追加的消息用估算补齐。
        self._usage_tokens: int | None = None
        self._usage_index: int | None = None

    def _messages(self) -> list[dict[str, Any]]:
        return [{"role": "system", "content": self.system}, *self.session.messages]

    def _should_compact(self) -> bool:
        # 口径移植自 pi-agent 的 estimateContextTokens：最近一次有效 usage
        # 加上其后的消息估算；没有 usage 时退到全量估算（含工具 schema）。
        return self._context_tokens() > self.context_window - self.reserve_tokens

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

    async def _compact(self) -> AsyncGenerator[Event, None]:
        """压缩一次；摘要不可用时降级为确定性摘要，不让任务中断。"""
        threshold = self.context_window - self.reserve_tokens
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
                    history_text = history_result.text
                    history_degraded = history_result.degraded
                turn_result = await summarize(
                    self.llm,
                    turn_prefix,
                    max_input_tokens=max(1, threshold),
                    kind="turn_prefix",
                )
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

    async def run(self, user_text: str) -> AsyncGenerator[Event, None]:
        self.session.append({"role": "user", "content": user_text})
        yield UserMessage(text=user_text)

        # pi agent-loop.ts:184-185：进入内层循环前先取一次 steering。
        pending_steering = self.steering_queue.drain()
        self._append_steering_messages(pending_steering)
        last_steering_poll_was_empty = not pending_steering

        steps = 0
        final_text = ""
        empty_response_nudges = 0
        while True:
            has_more_tool_calls = True

            # pi agent-loop.ts:193：无工具调用但 steering 有货时仍续跑内层循环。
            while has_more_tool_calls and steps < self.max_steps:
                steps += 1
                yield StepStart(step=steps)

                if self._should_compact():
                    async for event in self._compact():
                        yield event
                    # pi agent-loop.ts:211-216：压缩后仅在前一次取件为空时补取，
                    # 防止 one-at-a-time 模式在同一轮投递两条 steering。
                    if last_steering_poll_was_empty:
                        pending_steering = self.steering_queue.drain()
                        self._append_steering_messages(pending_steering)
                        last_steering_poll_was_empty = not pending_steering

                request_messages = self._messages()
                overflow_recovery_attempted = False
                while True:
                    try:
                        response = await self.llm.chat(
                            request_messages,
                            tools=self.registry.schemas(),
                            cache=True,
                            session_id=self.session.session_id,
                        )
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
                        compacted = False
                        async for event in self._compact():
                            yield event
                            if isinstance(event, CompactionDone):
                                compacted = True
                        if not compacted:
                            yield ErrorEvent(message=f"LLM call failed: {exc}")
                            yield Stop(reason="llm_error")
                            return
                        request_messages = self._messages()

                message = response.message
                self.session.append(message)
                self._record_usage(response)
                text = message.get("content") or ""
                tool_calls = message.get("tool_calls") or []

                if (
                    getattr(response, "finish_reason", None) == "length"
                    and tool_calls
                ):
                    # pi agent-loop.ts:274-280：length 截断时整批工具调用都不能执行。
                    for call in tool_calls:
                        for event in self._fail_truncated_tool_call(call):
                            yield event
                    pending_steering = self.steering_queue.drain()
                    self._append_steering_messages(pending_steering)
                    last_steering_poll_was_empty = not pending_steering
                    continue

                if not tool_calls:
                    if not text.strip():
                        # Orbital agent_os/agent/loop.py:1659-1693：保留空 assistant 响应，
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
                    # pi agent-loop.ts:305：即便本轮没有工具调用，也先 poll
                    # steering；有货就注入并继续内层，不提前发 FinalAnswer。
                    pending_steering = self.steering_queue.drain()
                    self._append_steering_messages(pending_steering)
                    last_steering_poll_was_empty = not pending_steering
                    has_more_tool_calls = bool(pending_steering)
                    continue

                if text.strip():
                    yield AssistantText(text=text)

                for call in tool_calls:
                    async for event in self._run_tool_call(call):
                        yield event

                # pi agent-loop.ts:305 的工具回合取件：在下次模型调用前注入。
                pending_steering = self.steering_queue.drain()
                self._append_steering_messages(pending_steering)
                last_steering_poll_was_empty = not pending_steering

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

            yield FinalAnswer(text=final_text)
            return

    async def _run_tool_call(
        self, call: dict[str, Any]
    ) -> AsyncGenerator[Event, None]:
        call_id = call.get("id") or ""
        function = call.get("function") or {}
        name = function.get("name") or ""
        raw_args = function.get("arguments") or "{}"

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
                root=self.root,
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
        if isinstance(result, ApprovalDecision):
            approved = result.approved
            interruption = result.interruption
        else:
            # 兼容仍返回 bool 的注入型 approver；StdioApprover 返回分类结果。
            approved = bool(result)
        if interruption:
            # Orbital agent_manager.py:3784-3882 Case 1b：审批期间的插话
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
        return approved, "approved by user" if approved else "denied by user"
