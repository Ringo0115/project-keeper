# keeper — 项目级持久化 Agent（桌面 / Web / CLI）
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Claude Code 会话 transport（claude-agent-sdk / stream-json）。

结构与事件映射参照 Orbital ``agent_os/agent/transports/sdk_transport.py``
（GPL-3.0-or-later，Copyright (C) 2026 Orbital Contributors）。keeper 保留
自己的落点：

- 一个 transport 一条长寿命 reader（``receive_messages()``），从 ``start()``
  读到 ``stop()``；回合边界由 ``ResultMessage`` 决定，事件统一进
  ``TransportEvent`` 队列。
- 原生会话 id 通过 ``session_id`` / ``thread_started`` / ``turn_complete``
  暴露；``resume(session_id)`` 在下次 ``start()`` 时续跑该原生线程。
- 续跑去重：``seen_native_uuids`` 记录已经进过 keeper 会话的原生行；加载
  旧会话时把集合传进来，重复的 uuid 不再产出事件（D-046）。
- 用量与上下文窗口取 SDK 的 ``result.usage`` / ``result.model_usage``，
  放进 ``last_usage`` / ``reported_context`` 和 ``turn_complete`` 事件。
- 进程树清理复用 ``keeper/process_kill.py``；Windows 的 ``.cmd`` 垫片
  解析复用 ``keeper/claude_sdk.native_claude_cli``。

审批（Batch 2）：

- ``approval_mode="interactive"``（默认）时，SDK 的 ``can_use_tool`` 被桥成
  ``permission_request`` 事件并挂起一个 future；``respond_to_permission``
  放行/拒绝，超时按 fail-closed 拒绝。``permission_sink`` 在每次请求被
  解决时回调（approved / denied / timeout / interrupted / cancelled），
  供路由层广播 ``approval.resolved``。
- ``approval_mode="auto"`` 保持 keeper 现有的「派发即审批、worker 内部
  hands-off」：按 ``autonomy`` / ``permission_policy`` 静态放行，不产出
  ``permission_request``。
- ``steer(message)`` 对应 keeper 的审批期插话语义：先驳回待审批的工具调用，
  再把用户新消息写进正在跑的回合。``interrupt()`` 停止当前回合、杀掉进程
  树，但保留已经产出的事件。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import shutil
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

from keeper.claude_sdk import Autonomy, native_claude_cli, should_auto_approve
from keeper.process_kill import kill_process_tree
from keeper.transports.base import AgentTransport, TransportEvent


class _MissingSDKType:
    """Placeholder so module import never fails without the SDK.

    A class (not ``()``) so a combined ``isinstance(msg, (A, B))`` remains
    valid when the SDK is absent; every ``isinstance`` against it is False.
    """


try:  # pragma: no cover - the SDK is a required dependency; guard for imports
    from claude_agent_sdk import (
        ClaudeAgentOptions,
        ClaudeSDKClient,
        PermissionResultAllow,
        PermissionResultDeny,
        RateLimitEvent,
    )
    from claude_agent_sdk.types import (
        AssistantMessage,
        ResultMessage,
        SystemMessage,
        TextBlock,
        ThinkingBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )
    HAS_SDK = True
except ImportError:  # pragma: no cover
    ClaudeAgentOptions = _MissingSDKType  # type: ignore[assignment]
    ClaudeSDKClient = _MissingSDKType  # type: ignore[assignment]
    PermissionResultAllow = _MissingSDKType  # type: ignore[assignment]
    PermissionResultDeny = _MissingSDKType  # type: ignore[assignment]
    RateLimitEvent = _MissingSDKType  # type: ignore[assignment]
    AssistantMessage = _MissingSDKType  # type: ignore[assignment]
    ResultMessage = _MissingSDKType  # type: ignore[assignment]
    SystemMessage = _MissingSDKType  # type: ignore[assignment]
    TextBlock = _MissingSDKType  # type: ignore[assignment]
    ThinkingBlock = _MissingSDKType  # type: ignore[assignment]
    ToolResultBlock = _MissingSDKType  # type: ignore[assignment]
    ToolUseBlock = _MissingSDKType  # type: ignore[assignment]
    UserMessage = _MissingSDKType  # type: ignore[assignment]
    HAS_SDK = False

try:  # pragma: no cover - present on supported SDK versions
    from claude_agent_sdk._errors import MessageParseError as _MessageParseError
except ImportError:  # pragma: no cover
    _MessageParseError = _MissingSDKType  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# claude-agent-sdk 拒绝把 .cmd/.bat 当 CLI 启动（cmd.exe 会重解析 argv）。
BATCH_REFUSAL_PREFIX = "Refusing to execute batch script"

# SDK 默认单行 1 MiB；一次大文件 Read 的 base64 工具结果就能撑爆并杀掉
# reader。16 MiB 是余量，不是许可证（与 upstream / keeper dispatch 一致）。
MAX_BUFFER_SIZE = 16 * 1024 * 1024

# /compact 等内建命令只在 user frame 的 <local-command-*> 里回答。
_LOCAL_COMMAND_OUTPUT_RE = re.compile(
    r"<local-command-(stdout|stderr)>([\s\S]*)</local-command-\1>")

# 审批默认 3 分钟；超时按 fail-closed 拒绝。``None`` 表示一直等。
DEFAULT_APPROVAL_TIMEOUT = 180.0

APPROVAL_MODES = frozenset({"auto", "interactive"})


def _tool_result_text(content: Any) -> str:
    """A ToolResultBlock's content as text: string as-is, text parts joined."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) for part in content
            if isinstance(part, dict) and part.get("type") == "text")
    return ""


class ClaudeSDKTransport(AgentTransport):
    """Claude Code over ``claude-agent-sdk``.

    ``start()`` spawns the CLI through the SDK and starts one persistent
    reader; ``send()`` writes a prompt and returns immediately; events are
    consumed with ``read_stream()`` until ``turn_complete``. ``stop()``
    cancels the reader, disconnects the SDK and kills the CLI process tree.
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        effort: str | None = None,
        system_prompt: str | None = None,
        resume_session_id: str | None = None,
        autonomy: str | Autonomy = Autonomy.HANDS_OFF,
        permission_policy: Callable[[str, dict], Any] | None = None,
        thread_sink: Callable[[str], None] | None = None,
        seen_native_uuids: Iterable[str] | None = None,
        turn_timeout: float | None = None,
        approval_mode: str = "interactive",
        approval_timeout: float | None = DEFAULT_APPROVAL_TIMEOUT,
        permission_sink: Callable[[str, bool, str], None] | None = None,
        rate_limit_sink: Callable[[Any], None] | None = None,
    ) -> None:
        if not HAS_SDK:
            raise ImportError("claude-agent-sdk is not installed")
        if approval_mode not in APPROVAL_MODES:
            raise ValueError(
                f"approval_mode={approval_mode!r} 不合法；"
                f"允许: {', '.join(sorted(APPROVAL_MODES))}")
        self._model = model
        self._effort = effort
        self._system_prompt = system_prompt
        self._resume_session_id = resume_session_id
        self._autonomy = (
            autonomy if isinstance(autonomy, Autonomy) else Autonomy(autonomy)
        )
        # Only ``auto`` uses this static policy; ``interactive`` always emits
        # permission_request and waits for respond_to_permission().
        self._permission_policy = permission_policy
        self._approval_mode = approval_mode
        self._approval_timeout = approval_timeout
        self._permission_sink = permission_sink
        self._rate_limit_sink = rate_limit_sink
        self._thread_sink = thread_sink
        self._seen_native_uuids: set[str] = {
            uuid for uuid in (seen_native_uuids or ())
            if isinstance(uuid, str) and uuid
        }
        self._turn_timeout = turn_timeout
        self._turn_timer: asyncio.TimerHandle | None = None

        self._client: Any = None
        self._session_id: str | None = resume_session_id
        self._alive = False
        self._reader_exited = False
        self._reader_task: asyncio.Task | None = None
        self._workspace = ""
        self._proc_pid: int | None = None
        self._raw_proc: Any = None
        self._event_queue: asyncio.Queue[TransportEvent] = asyncio.Queue()
        self._pending_dispatch = False
        self._last_model = model
        self._last_request_tokens: int | None = None
        self._turn_limited = False
        self._closing = False
        # 请求 id -> Future[bool]；解决时同时写 reason/message，供
        # _handle_permission 返回有意义的 PermissionResultDeny。
        self._pending_approvals: dict[str, asyncio.Future] = {}
        self._approval_reasons: dict[str, str] = {}
        self._approval_messages: dict[str, str] = {}

        self.reported_context: tuple[int, int] | None = None
        self.last_usage: dict | None = None
        # 最近一次 RateLimitEvent 的 RateLimitInfo（展示用，不持久化）。
        self.last_rate_limit: Any = None

    # ---------- 生命周期 ----------

    async def start(
        self,
        command: str,
        args: list[str],
        workspace: str,
        env: dict | None = None,
    ) -> None:
        """启动 claude CLI 并开始读取事件流。

        ``args`` 只为接口形状保留：SDK transport 的 model / effort /
        resume 都走 ``ClaudeAgentOptions``，不拼 argv。``command`` 可以是
        裸名、绝对路径或 npm 的 ``.cmd`` 垫片；这里会先解析成真实可执行
        文件，再交给 ``native_claude_cli`` 换成原生 ``.exe``。
        """
        if self._client is not None:
            raise RuntimeError("transport 已经启动；先 stop() 再 start()")
        if not command:
            raise ValueError("command 不能为空")
        # 复用 transport 时清掉上一轮残留的事件，避免新会话读到旧回合。
        while not self._event_queue.empty():
            self._event_queue.get_nowait()
        self._closing = False
        self._pending_dispatch = False
        self._turn_limited = False
        self.last_usage = None
        self._pending_approvals.clear()
        self._approval_reasons.clear()
        self._approval_messages.clear()
        self._workspace = workspace
        sdk_env = dict(env) if env else {}
        # SDK 会把 options.env 合并到 os.environ 上：显式清空 CLAUDECODE，
        # 避免在 Claude Code 会话里再启动一个 Claude Code 被判定为嵌套。
        sdk_env.pop("CLAUDECODE", None)
        sdk_env["CLAUDECODE"] = ""

        options_kwargs = self._options_kwargs(command, workspace, sdk_env)
        self._client = ClaudeSDKClient(options=ClaudeAgentOptions(**options_kwargs))
        try:
            await self._client.connect()
        except Exception as exc:
            self._client = None
            if BATCH_REFUSAL_PREFIX in str(exc):
                raise RuntimeError(
                    f"Claude Code at {options_kwargs['cli_path']} 没有原生 "
                    f"claude.exe（npm 布局过旧或安装不完整）；请先更新 Claude Code"
                ) from exc
            raise RuntimeError(f"Claude Code 启动失败：{exc}") from exc

        self._alive = True
        self._reader_exited = False
        self._capture_process()
        self._ensure_reader()

    def _options_kwargs(
        self, command: str, workspace: str, env: dict[str, str]
    ) -> dict[str, Any]:
        """Build the ``ClaudeAgentOptions`` kwargs (pure, testable)."""
        cli = command
        if os.sep not in command and not (os.altsep and os.altsep in command):
            cli = shutil.which(command) or command
        kwargs: dict[str, Any] = {
            "cwd": workspace,
            "permission_mode": "default",
            "can_use_tool": self._handle_permission,
            "cli_path": native_claude_cli(cli) or None,
            "env": env,
            "max_buffer_size": MAX_BUFFER_SIZE,
        }
        fields = getattr(ClaudeAgentOptions, "__dataclass_fields__", {})
        if self._system_prompt is not None:
            kwargs["system_prompt"] = {
                "type": "preset",
                "preset": "claude_code",
                "append": self._system_prompt,
            }
        resume = self._resume_session_id or self._session_id
        if resume and "resume" in fields:
            kwargs["resume"] = resume
        if self._model is not None:
            kwargs["model"] = self._model
        if self._effort is not None and "effort" in fields:
            kwargs["effort"] = self._effort
        return kwargs

    def _capture_process(self) -> None:
        """Reach into the SDK subprocess handle (read-only) for own-the-kill.

        The path is private to claude-agent-sdk, so a failure only logs debug;
        ``stop()`` still disconnects, and the process guard/kill is best-effort.
        """
        try:
            raw = self._client._transport._process  # type: ignore[union-attr]
        except Exception:
            logger.debug("ClaudeSDKTransport: subprocess handle unavailable",
                         exc_info=True)
            return
        self._raw_proc = raw
        pid = getattr(raw, "pid", None)
        if isinstance(pid, int):
            self._proc_pid = pid

    def _ensure_reader(self) -> None:
        task = self._reader_task
        if task is not None and not task.done():
            return
        self._reader_task = asyncio.create_task(
            self._reader_loop(), name=f"claude-sdk-reader-{id(self)}")

    async def _reader_loop(self) -> None:
        """Read the SDK stream for the life of the client.

        A ``ResultMessage`` closes the pending dispatch; with none pending it
        ends a turn the CLI started on its own. Reader errors become an
        ``error`` event followed by ``turn_complete(cause="error")``; a stream
        that ends with a dispatch pending is an external process exit.
        ``MessageParseError`` is raised in the parse step while the SDK's own
        reader carries on, so it does not kill this loop.
        """
        stream_error: Exception | None = None
        try:
            while True:
                try:
                    async for msg in self._client.receive_messages():
                        await self._handle_message(msg)
                    break  # 流结束：进程退出或 disconnect
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - surfaced as an event
                    logger.warning("ClaudeSDKTransport: reader error: %s", exc)
                    self._event_queue.put_nowait(TransportEvent(
                        event_type="error",
                        data={"error": str(exc), "reason": "reader_error"},
                        raw_text=f"Error: {exc}",
                    ))
                    if isinstance(exc, _MessageParseError):
                        continue
                    stream_error = exc
                    break
            self._reader_exited = True
            if self._pending_dispatch:
                if stream_error is None:
                    # 正常结束但回合未收束 = 外部进程退出。
                    self._event_queue.put_nowait(TransportEvent(
                        event_type="error",
                        data={"error": "Claude Code 进程已退出",
                              "reason": "process_exit"},
                        raw_text="Error: Claude Code process exited",
                    ))
                self._close_dispatch("error")
        except asyncio.CancelledError:
            if self._pending_dispatch:
                self._close_dispatch("stopped")
            raise

    async def _handle_message(self, msg: Any) -> None:
        if self._closing:
            return
        if isinstance(msg, RateLimitEvent):
            # 订阅额度读数只用于展示；不产出聊天事件，也不参与去重。
            info = getattr(msg, "rate_limit_info", None)
            self.last_rate_limit = info
            sink = self._rate_limit_sink
            if sink is not None:
                try:
                    sink(info)
                except Exception:  # noqa: BLE001 — 展示数据，never raise
                    logger.warning(
                        "ClaudeSDKTransport: rate-limit sink raised",
                        exc_info=True)
            return
        msg_uuid = getattr(msg, "uuid", None)
        is_result = isinstance(msg, ResultMessage)
        if (not is_result and isinstance(msg_uuid, str)
                and msg_uuid in self._seen_native_uuids):
            # 续跑去重：这一行已经进过 keeper 会话，不再产出事件。回合
            # 边界（ResultMessage）不参与去重，否则新回合可能没有收束。
            logger.debug("ClaudeSDKTransport: skipping native row %s", msg_uuid)
            return
        for event in self._message_to_events(msg):
            await self._event_queue.put(event)
        if is_result:
            self._cancel_turn_timer()
            self._on_result(bool(getattr(msg, "is_error", False)))
        if not is_result and isinstance(msg_uuid, str) and msg_uuid:
            self._seen_native_uuids.add(msg_uuid)

    async def send(self, message: str) -> str | None:
        """Write one prompt; events flow through ``read_stream()``.

        Returns ``None`` (streaming transport). A send while a turn is still
        pending closes the prior boundary as ``stopped``, so each dispatch has
        exactly one ``turn_complete``.
        """
        if self._client is None:
            raise RuntimeError("transport 尚未启动；先 start()")
        if self._pending_dispatch:
            logger.warning("ClaudeSDKTransport: send while a turn is pending; "
                           "closing the prior boundary as stopped")
            self._close_dispatch("stopped")
        self._turn_limited = False
        # 用量按回合上报：上一轮的数字不能挂到这一轮。
        self.last_usage = None
        self._pending_dispatch = True
        try:
            await self._client.query(message)
        except Exception:
            self._pending_dispatch = False
            raise
        self._arm_turn_timer()
        return None

    async def resume(self, session_id: str) -> None:
        """续跑一个已持久化的原生会话；下次 ``start()`` 使用该 id。"""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id 必须是非空字符串")
        if self._alive:
            raise RuntimeError("transport 正在运行；先 stop() 再 resume()")
        self._resume_session_id = session_id.strip()
        self._session_id = self._resume_session_id

    def set_seen_native_uuids(self, uuids: Iterable[str]) -> None:
        """加载旧会话时注入已消费的原生行 uuid，续跑时跳过它们。"""
        self._seen_native_uuids = {
            uuid for uuid in uuids if isinstance(uuid, str) and uuid
        }

    @property
    def seen_native_uuids(self) -> frozenset[str]:
        """已经产出过事件的原始 uuid；调用方可持久化它用于续跑去重。"""
        return frozenset(self._seen_native_uuids)

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def process_id(self) -> int | None:
        return self._proc_pid

    def is_alive(self) -> bool:
        return self._alive and not self._reader_exited

    async def steer(self, message: str) -> bool:
        """Write a message into the running turn.

        If an approval is pending, it is denied first — keeper's Case 1b:
        the user's new message wins, the tool does not run, and the text is
        delivered to the model in the same turn. Returns False when no turn is
        running (the caller sends it as a new turn instead).
        """
        if self._client is None or not self._pending_dispatch:
            return False
        if self._pending_approvals:
            self._resolve_all_pending(
                False, "interrupted",
                "用户在审批期间发来新消息，当前工具调用未执行")
        try:
            await self._client.query(message)
        except Exception as exc:  # noqa: BLE001 - caller falls back to send()
            logger.warning("ClaudeSDKTransport: steer write failed: %s", exc)
            return False
        return True

    async def interrupt(self) -> None:
        """Stop the current turn and kill the CLI tree, keeping emitted events.

        The native session id is kept, so the next ``start()`` can resume it.
        """
        self._resolve_all_pending(
            False, "interrupted", "回合已被用户取消，工具调用未执行")
        await self._shutdown("interrupted")

    async def stop(self) -> None:
        """Cancel the reader, disconnect, and kill the CLI process tree."""
        self._resolve_all_pending(
            False, "cancelled", "transport 已停止，工具调用未执行")
        await self._shutdown("stopped")

    async def _shutdown(self, cause: str) -> None:
        self._closing = True
        self._cancel_turn_timer()
        # 先收束回合边界，再取消 reader：reader 的取消路径看到 pending=False，
        # 不会写第二条 turn_complete；已产出的事件留在队列里供调用方读完。
        if self._pending_dispatch:
            self._close_dispatch(cause)
        reader = self._reader_task
        if reader is not None and not reader.done():
            reader.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(reader, return_exceptions=True), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning("ClaudeSDKTransport: reader did not cancel in 5s")
        self._reader_task = None
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception as exc:  # noqa: BLE001 - teardown is best-effort
                logger.debug("ClaudeSDKTransport: disconnect failed: %r", exc)
        if self._proc_pid is not None:
            try:
                kill_process_tree(self._proc_pid)
            except Exception:
                logger.exception("ClaudeSDKTransport: kill_process_tree raised")
        await self._close_subprocess_fds()
        self._client = None
        self._proc_pid = None
        self._raw_proc = None
        self._alive = False

    async def _close_subprocess_fds(self) -> None:
        raw = self._raw_proc
        if raw is None:
            return
        for name in ("stdin", "stdout", "stderr"):
            stream = getattr(raw, name, None)
            if stream is None:
                continue
            try:
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    await aclose()
                    continue
                close = getattr(stream, "close", None)
                if close is not None:
                    close()
            except Exception:
                logger.debug("ClaudeSDKTransport: closing %s failed", name,
                             exc_info=True)

    async def read_stream(self) -> AsyncIterator[TransportEvent]:
        """Drain queued events; return after the reader is gone and drained."""
        while True:
            try:
                event = await asyncio.wait_for(
                    self._event_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                if not self.is_alive() and self._event_queue.empty():
                    return
                continue
            yield event

    # ---------- 回合边界 / 用量 ----------

    def _on_result(self, is_error: bool) -> None:
        cause = "error" if is_error else "success"
        if self._pending_dispatch:
            self._close_dispatch(cause)
        else:
            self._emit_turn_complete(cause=cause, origin="self")

    def _close_dispatch(self, cause: str) -> None:
        self._pending_dispatch = False
        self._cancel_turn_timer()
        # 回合结束（正常/错误/取消）时不允许审批卡悬空：未决请求一律拒绝。
        self._resolve_all_pending(
            False, "cancelled", "回合已结束，工具调用未执行")
        self._emit_turn_complete(cause=cause, origin="dispatch")

    def _emit_turn_complete(self, *, cause: str, origin: str) -> None:
        context = self.reported_context
        self._event_queue.put_nowait(TransportEvent(
            event_type="turn_complete",
            data={
                "cause": cause,
                "origin": origin,
                "session_id": self._session_id,
                "model": self._last_model,
                "usage": dict(self.last_usage) if self.last_usage else None,
                "context_window": context[0] if context else None,
                "tokens_in_use": context[1] if context else None,
            },
        ))

    def _arm_turn_timer(self) -> None:
        self._cancel_turn_timer()
        if not self._turn_timeout or self._turn_timeout <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._turn_timer = loop.call_later(
            self._turn_timeout, self._on_turn_timeout)

    def _cancel_turn_timer(self) -> None:
        timer = self._turn_timer
        self._turn_timer = None
        if timer is not None:
            timer.cancel()

    def _on_turn_timeout(self) -> None:
        self._turn_timer = None
        if not self._pending_dispatch:
            return
        timeout = self._turn_timeout or 0.0
        self._event_queue.put_nowait(TransportEvent(
            event_type="error",
            data={"error": f"回合超时（{timeout:g}s）", "reason": "timeout"},
            raw_text=f"Error: turn timed out after {timeout:g}s",
        ))
        # 只收束回合边界，不在这里杀进程；调用方可用 interrupt() 收拾。
        # 超时后若 CLI 仍有结果，会按 self turn 上报。
        self._resolve_all_pending(
            False, "timeout", "回合超时，工具调用未执行")
        self._close_dispatch("timeout")

    def _capture_result(self, msg: Any) -> None:
        usage = getattr(msg, "usage", None)
        if isinstance(usage, dict):
            captured = {
                "input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0),
                "cache_read_input_tokens": int(
                    usage.get("cache_read_input_tokens", 0) or 0),
                "cache_creation_input_tokens": int(
                    usage.get("cache_creation_input_tokens", 0) or 0),
            }
            cost = getattr(msg, "total_cost_usd", None)
            if isinstance(cost, (int, float)):
                captured["total_cost_usd"] = float(cost)
            self.last_usage = captured
        model_usage = getattr(msg, "model_usage", None)
        if isinstance(model_usage, dict):
            windows = [
                item.get("contextWindow") for item in model_usage.values()
                if isinstance(item, dict)
            ]
            windows = [w for w in windows if isinstance(w, int) and w > 0]
            used = self._last_request_tokens
            if ((used is None or used <= 0) and isinstance(usage, dict)):
                # 有些 provider 不在 AssistantMessage 上带 usage；退回 result
                # 的累计用量（单请求回合等于窗口占用，多请求回合是上界）。
                used = sum(int(usage.get(key, 0) or 0) for key in (
                    "input_tokens", "cache_read_input_tokens",
                    "cache_creation_input_tokens", "output_tokens"))
            if windows and isinstance(used, int):
                self.reported_context = (min(windows), max(0, used))

    def _note_session_id(self, session_id: str) -> None:
        if not session_id or session_id == self._session_id:
            return
        self._session_id = session_id
        self._resume_session_id = session_id
        sink = self._thread_sink
        if sink is not None:
            try:
                sink(session_id)
            except Exception:
                logger.exception("ClaudeSDKTransport: thread sink raised")

    # ---------- 审批 ----------

    async def _handle_permission(
        self, tool_name: str, tool_input: dict, _context: Any
    ) -> Any:
        """``can_use_tool``: static policy in ``auto`` mode, event bridge in
        ``interactive`` mode (emit ``permission_request`` and wait)."""
        if self._closing:
            return PermissionResultDeny(message="回合已结束")

        if self._approval_mode != "interactive":
            policy = self._permission_policy
            if policy is None:
                allowed = should_auto_approve(tool_name, self._autonomy)
            else:
                allowed = policy(tool_name, tool_input)
                if inspect.isawaitable(allowed):
                    allowed = await allowed
            if allowed:
                return PermissionResultAllow()
            return PermissionResultDeny(message="工具审批未通过")

        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending_approvals[request_id] = future
        await self._event_queue.put(TransportEvent(
            event_type="permission_request",
            data={
                "request_id": request_id,
                "tool_name": tool_name,
                "tool_input": tool_input,
            },
            raw_text=f"Permission requested: {tool_name}",
        ))

        timeout = self._approval_timeout
        try:
            if isinstance(timeout, (int, float)) and timeout > 0:
                approved = await asyncio.wait_for(future, timeout=timeout)
            else:
                approved = await future
        except asyncio.TimeoutError:
            self._pending_approvals.pop(request_id, None)
            self._approval_reasons.pop(request_id, None)
            self._approval_messages.pop(request_id, None)
            self._notify_permission(request_id, False, "timeout")
            return PermissionResultDeny(message=f"工具审批超时（{timeout:g}s），已拒绝")
        except asyncio.CancelledError:
            if self._pending_approvals.pop(request_id, None) is not None:
                self._notify_permission(request_id, False, "cancelled")
            self._approval_reasons.pop(request_id, None)
            self._approval_messages.pop(request_id, None)
            raise

        self._approval_reasons.pop(request_id, None)
        message = self._approval_messages.pop(
            request_id, "用户拒绝或审批已取消")
        if approved:
            return PermissionResultAllow()
        return PermissionResultDeny(message=message)

    async def respond_to_permission(
        self, permission_id: str, approved: bool
    ) -> bool:
        """Resolve the pending request emitted with ``permission_id``."""
        future = self._pending_approvals.pop(permission_id, None)
        if future is None or future.done():
            return False
        approved = bool(approved)
        reason = "approved" if approved else "denied"
        self._approval_reasons[permission_id] = reason
        self._approval_messages[permission_id] = (
            "用户批准了该工具调用" if approved else "用户拒绝了该工具调用")
        future.set_result(approved)
        self._notify_permission(permission_id, approved, reason)
        return True

    def _resolve_all_pending(
        self, approved: bool, reason: str, message: str
    ) -> None:
        """Resolve every pending approval (interrupt / stop / turn end)."""
        for request_id in list(self._pending_approvals):
            future = self._pending_approvals.pop(request_id, None)
            if future is None:
                continue
            self._approval_reasons[request_id] = reason
            self._approval_messages[request_id] = message
            if not future.done():
                future.set_result(approved)
            self._notify_permission(request_id, approved, reason)

    def _notify_permission(
        self, request_id: str, approved: bool, reason: str
    ) -> None:
        sink = self._permission_sink
        if sink is None:
            return
        try:
            sink(request_id, approved, reason)
        except Exception:
            logger.exception("ClaudeSDKTransport: permission sink raised")

    # ---------- SDK 消息 -> TransportEvent ----------

    def _message_to_events(self, msg: Any) -> list[TransportEvent]:
        events: list[TransportEvent] = []

        # Claude Code 自己的子 agent（Agent 工具）的消息带 parent_tool_use_id：
        # 不是本 transport 的回复，不产出事件（与 upstream 一致）。
        if (isinstance(msg, (AssistantMessage, UserMessage))
                and getattr(msg, "parent_tool_use_id", None)):
            return events

        if isinstance(msg, AssistantMessage):
            model = getattr(msg, "model", None)
            if model and model != "<synthetic>":
                self._last_model = model
            usage = getattr(msg, "usage", None)
            if isinstance(usage, dict):
                self._last_request_tokens = sum(
                    int(usage.get(key, 0) or 0) for key in (
                        "input_tokens", "cache_read_input_tokens",
                        "cache_creation_input_tokens", "output_tokens"))
            api_error = getattr(msg, "error", None)
            if api_error:
                # API 错误的文本会随 ResultMessage 再来一次，这里只记录信号，
                # 不产出重复的 message。
                if api_error == "rate_limit":
                    self._turn_limited = True
                return events
            for block in getattr(msg, "content", ()) or ():
                if isinstance(block, TextBlock):
                    events.append(TransportEvent(
                        event_type="message",
                        data={"text": block.text},
                        raw_text=block.text,
                    ))
                elif isinstance(block, ToolUseBlock):
                    events.append(TransportEvent(
                        event_type="tool_use",
                        data={
                            "tool_name": block.name,
                            "tool_id": block.id,
                            "tool_input": block.input,
                        },
                        raw_text=f"[Using tool: {block.name}]",
                    ))
                elif isinstance(block, ThinkingBlock):
                    text = block.thinking or ""
                    if text.strip():
                        events.append(TransportEvent(
                            event_type="thinking",
                            data={"text": text},
                            raw_text=text,
                        ))

        elif isinstance(msg, UserMessage):
            content = getattr(msg, "content", None)
            if isinstance(content, str):
                # /compact 等内建命令只在 <local-command-*> 里回答。
                match = _LOCAL_COMMAND_OUTPUT_RE.fullmatch(content.strip())
                text = match.group(2).strip() if match else ""
                if text:
                    events.append(TransportEvent(
                        event_type="message", data={"text": text},
                        raw_text=text))
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, ToolResultBlock):
                        events.append(TransportEvent(
                            event_type="tool_result",
                            data={
                                "tool_call_id": block.tool_use_id,
                                "content": _tool_result_text(block.content),
                                "is_error": bool(block.is_error),
                            },
                        ))

        elif isinstance(msg, ResultMessage):
            session_id = getattr(msg, "session_id", None)
            if isinstance(session_id, str) and session_id:
                self._note_session_id(session_id)
            self._capture_result(msg)
            error_text = getattr(msg, "result", None) or ""
            if getattr(msg, "is_error", False) and error_text:
                data: dict[str, Any] = {
                    "error": error_text,
                    "subtype": getattr(msg, "subtype", None),
                }
                status = getattr(msg, "api_error_status", None)
                if self._turn_limited or status == 429:
                    data["reason"] = "usage_limit"
                    data["api_error_status"] = status
                events.append(TransportEvent(
                    event_type="error", data=data,
                    raw_text=f"Error: {error_text}"))
            self._turn_limited = False
            # claude.ai 连接器常在 init 里还是 pending，回合结束后问一次。
            self._maybe_ask_mcp_status()

        elif isinstance(msg, SystemMessage):
            data = getattr(msg, "data", None) or {}
            session_id = data.get("session_id") if isinstance(data, dict) else None
            # 只有真正的 init 帧建立 resume 身份；TaskStarted/Progress 等
            # SystemMessage 子类也带 session_id，不能伪装成线程创建。
            if getattr(msg, "subtype", None) == "init":
                if (isinstance(session_id, str) and session_id
                        and session_id != self._session_id):
                    self._note_session_id(session_id)
                    events.append(TransportEvent(
                        event_type="thread_started",
                        data={"session_id": session_id, "model": self._last_model},
                    ))
                if isinstance(data, dict):
                    # Claude Code 自己的 MCP 服务器（claude.ai 连接器、插件
                    # 服务器）：只记录名字与状态，供设置页只读展示。
                    self._report_mcp_servers(data.get("mcp_servers"))

        return events

    # Agent-held connectors: Claude's own MCP servers, as it reports them.
    # Every turn's init lists them; claude.ai servers are often still
    # ``pending`` there, so one get_mcp_status after such a turn settles it.
    _mcp_pending = False
    _mcp_status_task: asyncio.Task | None = None
    #: The whole budget of that one follow-up request.
    MCP_STATUS_BUDGET_S = 10.0

    def _report_mcp_servers(self, mcp_servers) -> None:
        from keeper.agent_connectors import claude_servers

        servers = claude_servers(mcp_servers)
        if servers is None:
            return
        self._mcp_pending = any(s["status"] == "pending" for s in servers)
        self._publish_mcp_servers(servers)

    def _maybe_ask_mcp_status(self) -> None:
        """Once per process, after a turn whose init said ``pending``, in the
        background: never delays the turn's end or the next dispatch."""
        if (not self._mcp_pending or self._mcp_status_task is not None
                or self._mcp_servers_sink is None or self._client is None):
            return
        try:
            self._mcp_status_task = asyncio.get_running_loop().create_task(
                self._ask_mcp_status(), name=f"sdk-mcp-status-{id(self)}")
        except RuntimeError:
            pass

    async def _ask_mcp_status(self) -> None:
        from keeper.agent_connectors import claude_servers

        try:
            result = await asyncio.wait_for(
                self._client.get_mcp_status(), self.MCP_STATUS_BUDGET_S)
        except Exception:  # noqa: BLE001 — display data only
            logger.debug(
                "ClaudeSDKTransport: get_mcp_status failed", exc_info=True)
            return
        servers = claude_servers(
            result.get("mcpServers") if isinstance(result, dict) else None)
        if servers is not None:
            self._publish_mcp_servers(servers)


__all__ = ["ClaudeSDKTransport", "HAS_SDK"]
