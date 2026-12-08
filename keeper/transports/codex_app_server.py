# keeper — 项目级持久化 Agent（桌面 / Web / CLI）
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Codex 会话 transport：``codex app-server`` 的 JSON-RPC 2.0（stdio）。

结构与协议用法参照 Orbital ``agent_os/agent/transports/codex_transport.py``
（GPL-3.0-or-later，Copyright (C) 2026 Orbital Contributors）。协议形状
按本机 codex-cli 0.153.4 的 ``codex app-server generate-json-schema`` 核对：

- 请求：``initialize`` → ``initialized`` → ``thread/start``（或
  ``thread/resume`` / ``thread/fork``）→ ``turn/start``。
- 事件：``turn/started`` / ``turn/completed``、``item/started`` /
  ``item/completed``、``item/agentMessage/delta``、reasoning 摘要增量、
  ``error``、``thread/tokenUsage/updated``。
- 审批：服务端请求 ``item/commandExecution/requestApproval`` /
  ``item/fileChange/requestApproval``，客户端回
  ``{"decision": "accept" | "decline" | "cancel"}``。
- 中断：``turn/interrupt``（必须带 threadId + turnId），随后杀进程树。

model / effort / 权限参数的来源：
- ``start()`` 的 ``args`` 按 ``keeper/sub_agent_config.py`` 的 Codex 模板
  解析（model ``-m <v>``，effort ``-c model_reasoning_effort=<v>``）；
  构造参数显式给出时优先。
- 新线程没有显式 model 时，先 ``config/read`` 看 Codex 自己的配置是否
  指定了 model（指定则省略，交给 Codex），否则 ``model/list`` 取
  ``isDefault``（结果形状与 ``keeper/model_probes.read_codex_models`` 一致）。
- 权限：``approval_mode="interactive"``（默认）用
  ``approvalPolicy="on-request"`` 并把审批桥成 ``permission_request``；
  ``"auto"`` 用于派发，按 ``autonomy`` 静态放行。Windows 上 auto 也用
  ``on-request``：Codex 在该平台没有沙箱，``never`` 会拒绝每条命令。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import shutil
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from keeper.claude_sdk import Autonomy, should_auto_approve
from keeper.process_kill import kill_process_tree
from keeper.subprocess_flags import hidden_window_kwargs
from keeper.transports.base import AgentTransport, TransportEvent

logger = logging.getLogger(__name__)

# app-server 的事件行可能带完整命令输出；asyncio 默认 64 KiB 不够。
MAX_LINE_BYTES = 16 * 1024 * 1024

# 与 Batch 2 的 Claude transport 保持一致：审批默认 3 分钟，超时 fail-closed。
DEFAULT_APPROVAL_TIMEOUT = 180.0

APPROVAL_MODES = frozenset({"auto", "interactive"})

# 服务端审批请求 -> 审批卡上的工具名。
_APPROVAL_METHODS = {
    "item/commandExecution/requestApproval": "commandExecution",
    "item/fileChange/requestApproval": "fileChange",
}

# Codex 的审批决定。cancel 会立刻中断回合；decline 让回合继续。
_DECISION_BY_APPROVAL = {True: "accept", False: "decline"}

_ACTIVE_WRITER_REFUSAL = "already has an active writer"


class CodexRpcError(RuntimeError):
    """A JSON-RPC error reply. ``str()`` carries method + error object."""

    def __init__(self, method: str, error: Any) -> None:
        super().__init__(f"codex {method} failed: {error}")
        self.method = method
        self.error = error
        self.code = error.get("code") if isinstance(error, dict) else None
        self.message = (
            str(error.get("message") or "") if isinstance(error, dict)
            else str(error)
        )


def _codex_usage_limit(error_info: Any) -> bool:
    """Codex 的「本轮触发额度上限」结构化信号（与 upstream 一致）。"""
    if isinstance(error_info, str):
        return error_info in ("usageLimitExceeded", "rateLimitExceeded")
    if isinstance(error_info, dict):
        exhausted = error_info.get("responseTooManyFailedAttempts")
        return isinstance(exhausted, dict) and exhausted.get("httpStatusCode") == 429
    return False


def _argv_model(args: list[str]) -> str | None:
    """``sub_agent_config`` 的 Codex model 模板是 ``-m {value}``。"""
    for index, arg in enumerate(args or ()):
        if arg == "-m" and index + 1 < len(args):
            return args[index + 1]
    return None


def _argv_effort(args: list[str]) -> str | None:
    """``sub_agent_config`` 的 Codex effort 模板是
    ``-c model_reasoning_effort=<value>``。"""
    prefix = "model_reasoning_effort="
    for index, arg in enumerate(args or ()):
        if (arg == "-c" and index + 1 < len(args)
                and args[index + 1].startswith(prefix)):
            value = args[index + 1][len(prefix):].strip().strip('"\'')
            return value or None
    return None


def _resolve_binary(command: str) -> str:
    """裸名先经 ``shutil.which`` 解析（Windows 上是 ``.cmd`` 垫片）。"""
    if os.sep in command or (os.altsep and os.altsep in command):
        return command
    return shutil.which(command) or command


async def fetch_rate_limits(
    binary: str = "codex",
    *,
    env: dict | None = None,
    timeout: float = 10.0,
) -> dict | None:
    """起一个临时 ``codex app-server`` 问一次订阅额度，然后杀进程树。

    对应前端 pin 菜单的读穿刷新（spec 099）：``initialize`` →
    ``initialized`` → ``account/rateLimits/read``。任何失败（没装、没登录、
    协议漂移、超时）都返回 None，从不抛异常。形状与 Orbital
    ``fetch_codex_rate_limits`` 一致。
    """
    proc = None

    async def exchange() -> dict:
        async def send(obj: dict) -> None:
            proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
            await proc.stdin.drain()

        async def read_response(rpc_id: int) -> dict:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    raise RuntimeError(
                        "codex app-server closed the stream before responding")
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict) and message.get("id") == rpc_id:
                    if "error" in message:
                        raise CodexRpcError(
                            "account/rateLimits/read", message["error"])
                    return message.get("result") or {}

        await send({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"clientInfo": {
                "name": "keeper", "title": "keeper", "version": "0.1.0"}},
        })
        await read_response(1)
        await send({"jsonrpc": "2.0", "method": "initialized"})
        await send({
            "jsonrpc": "2.0", "id": 2,
            "method": "account/rateLimits/read", "params": {}})
        return await read_response(2)

    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    try:
        proc = await asyncio.create_subprocess_exec(
            _resolve_binary(binary), "app-server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=merged_env,
            limit=MAX_LINE_BYTES,
            start_new_session=True,
            **hidden_window_kwargs(),
        )
        return await asyncio.wait_for(exchange(), timeout)
    except Exception as exc:  # noqa: BLE001 — 展示数据，never raise
        logger.info(
            "codex rate-limit probe unavailable (%s: %s)",
            type(exc).__name__, exc)
        return None
    finally:
        if proc is not None:
            try:
                if proc.returncode is None:
                    kill_process_tree(proc.pid)
            except Exception:
                logger.debug("codex rate-limit probe kill failed", exc_info=True)
            for stream in (proc.stdin, proc.stdout):
                close = getattr(stream, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass


class CodexAppServerTransport(AgentTransport):
    """Codex over ``codex app-server`` (JSON-RPC 2.0, newline-delimited)."""

    def __init__(
        self,
        *,
        model: str | None = None,
        effort: str | None = None,
        resume_thread_id: str | None = None,
        approval_mode: str = "interactive",
        approval_timeout: float | None = DEFAULT_APPROVAL_TIMEOUT,
        permission_policy: Callable[[str, dict], Any] | None = None,
        autonomy: str | Autonomy = Autonomy.HANDS_OFF,
        permission_sink: Callable[[str, bool, str], None] | None = None,
        thread_sink: Callable[[str], None] | None = None,
        rate_limit_sink: Callable[[dict], None] | None = None,
        sandbox: str = "workspace-write",
        turn_timeout: float | None = None,
    ) -> None:
        if approval_mode not in APPROVAL_MODES:
            raise ValueError(
                f"approval_mode={approval_mode!r} 不合法；"
                f"允许: {', '.join(sorted(APPROVAL_MODES))}")
        self._model = model
        # True when the model came from the user/config (not a fresh-thread
        # auto-pick): only an explicit model is re-sent when resuming.
        self._explicit_model = model is not None
        self._effort = effort
        self._resume_thread_id = resume_thread_id
        self._approval_mode = approval_mode
        self._approval_timeout = approval_timeout
        self._permission_policy = permission_policy
        self._autonomy = (
            autonomy if isinstance(autonomy, Autonomy) else Autonomy(autonomy)
        )
        self._permission_sink = permission_sink
        self._thread_sink = thread_sink
        self._rate_limit_sink = rate_limit_sink
        self._sandbox = sandbox
        self._turn_timeout = turn_timeout

        self._popen: asyncio.subprocess.Process | None = None
        self._alive = False
        self._closing = False
        self._workspace = ""
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._event_queue: asyncio.Queue[TransportEvent] = asyncio.Queue()

        # JSON-RPC plumbing
        self._next_id = 0
        self._response_futures: dict[int, asyncio.Future] = {}
        self._pending_approvals: dict[str, dict] = {}

        # thread identity / history
        self._thread_id: str | None = resume_thread_id
        self._thread_path: str | None = None
        self._thread_history: list = []
        self._effective_model: str | None = model
        self._resume_outcome: tuple[str, str | None] = (
            ("resumed", None) if resume_thread_id else ("fresh", None))

        # turn bookkeeping
        self._turn_id: str | None = None
        self._turn_open = False
        self._message_parts: dict[str, str] = {}
        self._message_streamed: set[str] = set()
        self._reasoning_streamed: set[str] = set()
        self._turn_error_sent = False
        self._turn_limited = False
        self._turn_timer: asyncio.Task | None = None

        self.reported_context: tuple[int, int] | None = None
        self.last_usage: dict | None = None
        # 最近一次 account/rateLimits/updated 的 RateLimitSnapshot。
        self.last_rate_limits: dict | None = None

    # ---------- 生命周期 ----------

    async def start(
        self,
        command: str,
        args: list[str],
        workspace: str,
        env: dict | None = None,
    ) -> None:
        """Spawn ``codex app-server``, initialize, and open the thread.

        Restarting the same transport after ``interrupt()``/``stop()``
        resumes the thread it opened last (the native id is kept); create a
        new transport for a fresh thread.
        """
        if self._popen is not None:
            raise RuntimeError("transport 已经启动；先 stop() 再 start()")
        if not command:
            raise ValueError("command 不能为空")
        self._closing = False
        self._alive = False
        self._turn_open = False
        self._turn_id = None
        self._message_parts.clear()
        self._message_streamed.clear()
        self._reasoning_streamed.clear()
        while not self._event_queue.empty():
            self._event_queue.get_nowait()

        # args 是 sub_agent_config 渲染出的 Codex 参数；显式构造参数优先。
        if self._model is None:
            self._model = _argv_model(list(args or ()))
            if self._model is not None:
                self._explicit_model = True
        if self._effort is None:
            self._effort = _argv_effort(list(args or ()))
        self._effective_model = self._model
        self._workspace = workspace

        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)
        binary = _resolve_binary(command)
        self._popen = await asyncio.create_subprocess_exec(
            binary, "app-server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workspace,
            env=merged_env,
            limit=MAX_LINE_BYTES,
            # POSIX: own process group, so kill_process_tree's killpg cannot
            # reach keeper itself. Ignored on Windows.
            start_new_session=True,
            **hidden_window_kwargs(),
        )
        self._alive = True
        self._reader_task = asyncio.create_task(
            self._read_loop(), name=f"codex-reader-{id(self)}")
        self._stderr_task = asyncio.create_task(
            self._drain_stderr(), name=f"codex-stderr-{id(self)}")

        try:
            await self._request("initialize", {"clientInfo": {
                "name": "keeper", "title": "keeper", "version": "0.1.0",
            }}, timeout=30.0)
            await self._notify("initialized")
            await self._open_thread(workspace)
        except Exception:
            await self._shutdown()
            raise
        await self._emit_thread_started()
        self._schedule_mcp_status()

    async def _open_thread(self, workspace: str) -> None:
        # 续跑同一个 transport（例如 interrupt 后重启）也走 resume：
        # _thread_id 保留着上一次的原生线程。
        resume_id = self._resume_thread_id or self._thread_id
        if resume_id is None and self._model is None:
            await self._resolve_fresh_model(workspace)

        approval_policy = self._approval_policy()
        params: dict[str, Any] = {
            "cwd": workspace,
            "approvalPolicy": approval_policy,
            "sandbox": self._sandbox,
        }
        # model 是配置：新线程带上（含自动挑选）；续跑只在用户显式覆盖时
        # 重新发送，否则让线程用它自己的 last-used model。
        include_model = self._model if (
            resume_id is None or self._explicit_model) else None
        if include_model:
            params["model"] = include_model
        if resume_id:
            params["threadId"] = resume_id
            method = "thread/resume"
        else:
            method = "thread/start"

        try:
            result = await self._request(method, params, timeout=60.0)
        except CodexRpcError as exc:
            if (method != "thread/resume"
                    or _ACTIVE_WRITER_REFUSAL not in str(exc)):
                raise
            # 另一个 app-server 持有该线程的写锁（通常是 Codex 桌面端）：
            # fork 一份带完整历史的可写副本，后续 resume 用新 id。
            logger.info("CodexTransport: thread is held; forking it")
            result = await self._request("thread/fork", dict(params),
                                         timeout=120.0)
            self._resume_outcome = ("resumed", "forked")
        else:
            self._resume_outcome = (
                ("resumed", None) if method == "thread/resume"
                else ("fresh", None))

        thread = result.get("thread") or {}
        self._thread_id = thread.get("id")
        self._thread_path = thread.get("path")
        self._thread_history = thread.get("turns") or []
        self._effective_model = result.get("model") or self._model
        if not self._thread_id:
            raise RuntimeError(
                f"codex {method} returned no thread id: {result}")

    async def _resolve_fresh_model(self, workspace: str) -> None:
        """新线程且没有显式 model：先看 Codex 配置，再从 model/list 取默认。"""
        try:
            config = await self._request("config/read", {"cwd": workspace},
                                         timeout=10.0)
            configured = ((config.get("config") or {}).get("model") or "").strip()
        except Exception as exc:  # noqa: BLE001 - old CLI / broken config
            logger.info("CodexTransport: config/read failed (%s)", exc)
            configured = ""
        if configured:
            # 用户自己的 Codex 配置指定了 model：省略，让 Codex 用它。
            logger.info("CodexTransport: Codex config names model %s; "
                        "thread/start leaves it to Codex", configured)
            return
        try:
            result = await self._request(
                "model/list", {"includeHidden": False}, timeout=15.0)
            entries = [
                item for item in (result.get("data") or [])
                if isinstance(item, dict) and item.get("id")
            ]
        except Exception as exc:  # noqa: BLE001 - display/startup fallback
            logger.info("CodexTransport: model/list failed (%s); leaving "
                        "the model to Codex", exc)
            return
        for entry in entries:
            if entry.get("isDefault"):
                self._model = entry["id"]
                return
        if entries:
            self._model = entries[0]["id"]

    def _approval_policy(self) -> str:
        if self._approval_mode == "interactive":
            return "on-request"
        if self._autonomy is Autonomy.HANDS_OFF:
            # Windows 上没有 Codex 沙箱；never 会把每条命令都拒掉。
            return "on-request" if sys.platform == "win32" else "never"
        return "on-request"

    async def _emit_thread_started(self) -> None:
        sink = self._thread_sink
        if sink is not None:
            try:
                sink(self._thread_id)
            except Exception:
                logger.exception("CodexTransport: thread sink raised")
        await self._event_queue.put(TransportEvent(
            event_type="thread_started",
            data={
                "session_id": self._thread_id,
                "model": self._effective_model,
                "resume_outcome": self._resume_outcome,
            },
        ))

    # ---------- JSON-RPC ----------

    async def _send_raw(self, msg: dict) -> None:
        popen = self._popen
        if popen is None or popen.stdin is None:
            raise RuntimeError("codex app-server not started")
        popen.stdin.write(
            (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        await popen.stdin.drain()

    async def _notify(self, method: str, params: dict | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send_raw(msg)

    async def _request(
        self, method: str, params: dict | None = None,
        timeout: float = 30.0,
    ) -> dict:
        self._next_id += 1
        rpc_id = self._next_id
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._response_futures[rpc_id] = future
        try:
            await self._send_raw({
                "jsonrpc": "2.0", "id": rpc_id,
                "method": method, "params": params or {},
            })
            msg = await asyncio.wait_for(future, timeout)
        finally:
            self._response_futures.pop(rpc_id, None)
        if "error" in msg:
            raise CodexRpcError(method, msg["error"])
        return msg.get("result") or {}

    async def _request_quiet(
        self, method: str, params: dict | None = None,
        timeout: float = 2.0,
    ) -> None:
        try:
            await self._request(method, params, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - teardown is best-effort
            logger.debug("CodexTransport: %s failed: %s", method, exc)

    async def _read_loop(self) -> None:
        try:
            while self._popen is not None and self._popen.stdout is not None:
                line = await self._popen.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    logger.warning("CodexTransport: unparseable stdout: %.200s",
                                   line)
                    continue
                if not isinstance(msg, dict):
                    continue
                try:
                    await self._route_server_message(msg)
                except Exception:
                    logger.exception(
                        "CodexTransport: routing failed: %.200s", msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("CodexTransport: read loop died")
            if self._popen is not None and self._popen.returncode is None:
                try:
                    self._popen.kill()
                except ProcessLookupError:
                    pass
        finally:
            self._alive = False
            if self._turn_open and not self._closing:
                # 进程异常退出 / EOF：回合没有正常收束，按 error 上报。
                if not self._turn_error_sent:
                    self._event_queue.put_nowait(TransportEvent(
                        event_type="error",
                        data={"error": "Codex app-server 进程已退出",
                              "reason": "process_exit"},
                        raw_text="Error: Codex app-server exited",
                    ))
                await self._emit_turn_complete("error")
                self._turn_open = False
                self._turn_id = None
            for future in self._response_futures.values():
                if not future.done():
                    future.set_exception(
                        RuntimeError("codex app-server stream ended"))

    async def _drain_stderr(self) -> None:
        try:
            while self._popen is not None and self._popen.stderr is not None:
                line = await self._popen.stderr.readline()
                if not line:
                    return
                logger.debug("codex stderr: %s",
                             line.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    async def _route_server_message(self, msg: dict) -> None:
        if "id" in msg and "method" not in msg:
            future = self._response_futures.get(msg["id"])
            if future is not None and not future.done():
                future.set_result(msg)
            else:
                logger.debug("CodexTransport: orphan response id=%s",
                             msg.get("id"))
            return
        if "id" in msg and "method" in msg:
            await self._on_server_request(msg)
            return
        await self._on_notification(msg)

    # ---------- 审批 ----------

    async def _on_server_request(self, msg: dict) -> None:
        method = msg.get("method", "")
        rpc_id = msg.get("id")
        params = msg.get("params") or {}
        tool_name = _APPROVAL_METHODS.get(method)
        if tool_name is None:
            # 未知的服务端请求必须应答，否则 Codex 永久阻塞。
            await self._send_raw({
                "jsonrpc": "2.0", "id": rpc_id,
                "error": {"code": -32601,
                          "message": f"keeper: unsupported surface {method}"},
            })
            self._event_queue.put_nowait(TransportEvent(
                event_type="error",
                data={"error": f"unsupported codex request surface: {method}"},
                raw_text=f"Error: unsupported codex surface {method}",
            ))
            return

        if self._approval_mode != "interactive":
            allowed = await self._static_allow(tool_name, params)
            decision = "accept" if allowed else "decline"
            await self._send_raw({
                "jsonrpc": "2.0", "id": rpc_id,
                "result": {"decision": decision},
            })
            return

        request_id = uuid.uuid4().hex
        timeout_task: asyncio.Task | None = None
        if (isinstance(self._approval_timeout, (int, float))
                and self._approval_timeout > 0):
            timeout_task = asyncio.create_task(
                self._expire_approval(request_id),
                name=f"codex-approval-{request_id}")
        self._pending_approvals[request_id] = {
            "rpc_id": rpc_id,
            "method": method,
            "tool_name": tool_name,
            "timeout_task": timeout_task,
        }
        await self._event_queue.put(TransportEvent(
            event_type="permission_request",
            data={
                "request_id": request_id,
                "tool_name": tool_name,
                "tool_input": params,
            },
            raw_text=("Permission requested: "
                      f"{params.get('reason') or params.get('command') or tool_name}"),
        ))

    async def _static_allow(self, tool_name: str, params: dict) -> bool:
        policy = self._permission_policy
        if policy is None:
            return should_auto_approve(tool_name, self._autonomy)
        allowed = policy(tool_name, params)
        if inspect.isawaitable(allowed):
            allowed = await allowed
        return bool(allowed)

    async def _expire_approval(self, request_id: str) -> None:
        timeout = self._approval_timeout or 0.0
        await asyncio.sleep(timeout)
        pending = self._pending_approvals.pop(request_id, None)
        if pending is None:
            return
        try:
            await self._send_raw({
                "jsonrpc": "2.0", "id": pending["rpc_id"],
                "result": {"decision": "decline"},
            })
        except Exception:
            logger.debug("CodexTransport: timeout reply failed",
                         exc_info=True)
        self._notify_permission(request_id, False, "timeout")

    async def respond_to_permission(
        self, permission_id: str, approved: bool
    ) -> bool:
        pending = self._pending_approvals.pop(permission_id, None)
        if pending is None:
            return False
        self._cancel_pending_timer(pending)
        decision = _DECISION_BY_APPROVAL[bool(approved)]
        try:
            await self._send_raw({
                "jsonrpc": "2.0", "id": pending["rpc_id"],
                "result": {"decision": decision},
            })
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller
            logger.warning("CodexTransport: approval reply failed: %s", exc)
            return False
        self._notify_permission(
            permission_id, bool(approved),
            "approved" if approved else "denied")
        return True

    async def _resolve_all_pending(self, decision: str, reason: str) -> None:
        for request_id in list(self._pending_approvals):
            pending = self._pending_approvals.pop(request_id, None)
            if pending is None:
                continue
            self._cancel_pending_timer(pending)
            try:
                await self._send_raw({
                    "jsonrpc": "2.0", "id": pending["rpc_id"],
                    "result": {"decision": decision},
                })
            except Exception:
                logger.debug("CodexTransport: bulk approval reply failed",
                             exc_info=True)
            self._notify_permission(
                request_id, decision == "accept", reason)

    @staticmethod
    def _cancel_pending_timer(pending: dict) -> None:
        task = pending.get("timeout_task")
        if task is not None and not task.done():
            task.cancel()

    def _notify_permission(
        self, request_id: str, approved: bool, reason: str
    ) -> None:
        sink = self._permission_sink
        if sink is None:
            return
        try:
            sink(request_id, approved, reason)
        except Exception:
            logger.exception("CodexTransport: permission sink raised")

    # ---------- 通知 / 事件映射 ----------

    async def _on_notification(self, msg: dict) -> None:
        if self._closing:
            # 关停期间只可能收到迟到的 turn/item 帧；不再产出事件。
            return
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "turn/started":
            turn = params.get("turn") or {}
            if turn.get("id"):
                self._turn_id = turn["id"]
            return
        if method == "turn/completed":
            await self._on_turn_completed(params)
            return
        if method == "item/agentMessage/delta":
            item_id = str(params.get("itemId") or "")
            delta = params.get("delta") or ""
            if not delta:
                return
            self._message_parts[item_id] = (
                self._message_parts.get(item_id, "") + delta)
            self._message_streamed.add(item_id)
            await self._event_queue.put(TransportEvent(
                event_type="message",
                data={"text": delta, "delta": True},
                raw_text=delta,
            ))
            return
        if method in ("item/started", "item/completed"):
            item = params.get("item") or {}
            if isinstance(item, dict):
                await self._on_item(method, item)
            return
        if method == "item/reasoning/summaryTextDelta":
            delta = params.get("delta") or ""
            if delta:
                self._reasoning_streamed.add(str(params.get("itemId") or ""))
                await self._event_queue.put(TransportEvent(
                    event_type="thinking",
                    data={"text": delta, "delta": True},
                    raw_text=delta,
                ))
            return
        if method == "item/reasoning/summaryPartAdded":
            if ((params.get("summaryIndex") or 0) > 0
                    and str(params.get("itemId") or "")
                    in self._reasoning_streamed):
                await self._event_queue.put(TransportEvent(
                    event_type="thinking",
                    data={"text": "\n\n", "delta": True},
                    raw_text="\n\n",
                ))
            return
        if method == "item/reasoning/textDelta":
            return  # 原始推理文本不进聊天
        if method == "error":
            await self._on_error_notification(params)
            return
        if method == "thread/tokenUsage/updated":
            self._track_token_usage(params)
            return
        if method == "account/rateLimits/updated":
            # 稀疏推送：并入最近一次完整读数（Orbital quota_store 的同形语义）。
            snapshot = params.get("rateLimits") if isinstance(params, dict) else None
            if isinstance(snapshot, dict):
                self.last_rate_limits = snapshot
                sink = self._rate_limit_sink
                if sink is not None:
                    try:
                        sink(snapshot)
                    except Exception:  # noqa: BLE001 — 展示数据，never raise
                        logger.warning(
                            "CodexTransport: rate-limit sink raised",
                            exc_info=True)
            return
        # thread/started、mcpServer/* —— 补充信息，不进聊天。
        logger.debug("CodexTransport: ignoring notification %s", method)

    async def _on_error_notification(self, params: dict) -> None:
        error = params.get("error") if isinstance(params, dict) else None
        error = error if isinstance(error, dict) else {}
        text = (error.get("message") or params.get("message")
                or json.dumps(params, ensure_ascii=False)[:500])
        data: dict[str, Any] = {"error": params}
        if _codex_usage_limit(error.get("codexErrorInfo")):
            self._turn_limited = True
            data["reason"] = "usage_limit"
        self._turn_error_sent = True
        await self._event_queue.put(TransportEvent(
            event_type="error", data=data, raw_text=f"Error: {text}"))

    def _track_token_usage(self, params: dict) -> None:
        try:
            token_usage = params.get("tokenUsage") or {}
            last = token_usage.get("last")
            if not isinstance(last, dict):
                return
            window = token_usage.get("modelContextWindow")
            used = last.get("totalTokens")
            if (isinstance(window, int) and window > 0
                    and isinstance(used, int) and used >= 0):
                self.reported_context = (window, used)
            self.last_usage = {
                key: value for key, value in last.items()
                if isinstance(value, int) and not isinstance(value, bool)
            }
        except Exception:  # noqa: BLE001 - display data only
            logger.warning("CodexTransport: token usage capture failed",
                           exc_info=True)

    async def _on_item(self, phase: str, item: dict) -> None:
        item_type = item.get("type")
        item_id = item.get("id") or ""

        if item_type == "agentMessage":
            if phase == "item/completed":
                text = item.get("text") or self._message_parts.get(item_id, "")
                self._message_parts.pop(item_id, None)
                streamed = item_id in self._message_streamed
                self._message_streamed.discard(item_id)
                if text and not streamed:
                    await self._event_queue.put(TransportEvent(
                        event_type="message",
                        data={"text": text},
                        raw_text=text,
                    ))
            return

        if item_type == "commandExecution":
            if phase == "item/started":
                await self._event_queue.put(TransportEvent(
                    event_type="tool_use",
                    data={
                        "tool_name": "commandExecution",
                        "tool_id": item_id,
                        "tool_input": {
                            "command": item.get("command"),
                            "cwd": item.get("cwd"),
                        },
                        "status": item.get("status"),
                    },
                    raw_text=f"[Running command: {item.get('command') or ''}]",
                ))
            else:
                output = (item.get("aggregatedOutput") or "")[:4000]
                await self._event_queue.put(TransportEvent(
                    event_type="tool_result",
                    data={
                        "tool_call_id": item_id,
                        "content": output,
                        "is_error": item.get("status") in ("failed", "declined"),
                        "exit_code": item.get("exitCode"),
                        "status": item.get("status"),
                    },
                    raw_text=(
                        f"[Command finished (exit {item.get('exitCode')}): "
                        f"{item.get('command') or ''}]"),
                ))
            return

        if item_type == "fileChange":
            changes = item.get("changes") or []
            if phase == "item/started":
                await self._event_queue.put(TransportEvent(
                    event_type="tool_use",
                    data={
                        "tool_name": "fileChange",
                        "tool_id": item_id,
                        "tool_input": {"changes": changes},
                        "status": item.get("status"),
                    },
                    raw_text="[Editing files: " + ", ".join(
                        str(change.get("path") or "")
                        for change in changes if isinstance(change, dict)) + "]",
                ))
            else:
                content = "\n".join(
                    str(change.get("diff") or change.get("path") or "")
                    for change in changes if isinstance(change, dict))
                await self._event_queue.put(TransportEvent(
                    event_type="tool_result",
                    data={
                        "tool_call_id": item_id,
                        "content": content[:4000],
                        "is_error": item.get("status") in ("failed", "declined"),
                        "status": item.get("status"),
                    },
                    raw_text="[File changes finished]",
                ))
            return

        if item_type == "reasoning":
            if phase == "item/completed":
                streamed = item_id in self._reasoning_streamed
                self._reasoning_streamed.discard(item_id)
                summary = [
                    part for part in (item.get("summary") or [])
                    if isinstance(part, str) and part.strip()
                ]
                if summary and not streamed:
                    text = "\n\n".join(summary)
                    await self._event_queue.put(TransportEvent(
                        event_type="thinking", data={"text": text},
                        raw_text=text))
            return

        if item_type in ("userMessage", "plan", "todoList",
                         "contextCompaction", "enteredReviewMode",
                         "exitedReviewMode"):
            return

        # 其余工具型 item（mcpToolCall / webSearch / dynamicToolCall /
        # imageGeneration / collabAgentToolCall 等）给出统一的工具卡。
        if phase == "item/started":
            await self._event_queue.put(TransportEvent(
                event_type="tool_use",
                data={
                    "tool_name": str(item_type or "tool"),
                    "tool_id": item_id,
                    "tool_input": item,
                    "status": item.get("status"),
                },
                raw_text=f"[Using {item_type}]",
            ))
        else:
            await self._event_queue.put(TransportEvent(
                event_type="tool_result",
                data={
                    "tool_call_id": item_id,
                    "content": json.dumps(item, ensure_ascii=False)[:4000],
                    "is_error": item.get("status") in ("failed", "declined"),
                    "status": item.get("status"),
                },
                raw_text=f"[{item_type} finished]",
            ))

    async def _on_turn_completed(self, params: dict) -> None:
        turn = params.get("turn") or {}
        status = turn.get("status")
        error = turn.get("error")
        if (status == "failed" and not self._turn_error_sent
                and isinstance(error, dict) and error.get("message")):
            data: dict[str, Any] = {"error": error}
            if _codex_usage_limit(error.get("codexErrorInfo")):
                self._turn_limited = True
                data["reason"] = "usage_limit"
            self._turn_error_sent = True
            await self._event_queue.put(TransportEvent(
                event_type="error", data=data,
                raw_text=f"Error: {error['message']}"))

        # 模型在回合结束前没发完的文本：补一条完整 message，避免丢失。
        for item_id, text in self._message_parts.items():
            if text and item_id not in self._message_streamed:
                await self._event_queue.put(TransportEvent(
                    event_type="message", data={"text": text},
                    raw_text=text))
        self._message_parts.clear()
        self._message_streamed.clear()
        self._reasoning_streamed.clear()

        if status == "completed":
            cause = "success"
        elif status == "interrupted":
            cause = "stopped" if self._closing else "interrupted"
        else:
            cause = "error"
        self._cancel_turn_timer()
        await self._emit_turn_complete(cause)
        self._turn_open = False
        self._turn_id = None

    async def _emit_turn_complete(self, cause: str) -> None:
        context = self.reported_context
        data: dict[str, Any] = {
            "cause": cause,
            "origin": "dispatch",
            "session_id": self._thread_id,
            "model": self._effective_model,
            "usage": dict(self.last_usage) if self.last_usage else None,
            "context_window": context[0] if context else None,
            "tokens_in_use": context[1] if context else None,
        }
        if self._thread_path:
            data["rollout_path"] = self._thread_path
        self._event_queue.put_nowait(TransportEvent(
            event_type="turn_complete", data=data))

    # ---------- 回合 / 续跑 ----------

    def _begin_turn(self) -> None:
        self._turn_open = True
        self._turn_id = None
        self._message_parts = {}
        self._message_streamed = set()
        self._reasoning_streamed = set()
        self._turn_error_sent = False
        self._turn_limited = False
        self.last_usage = None

    async def send(self, message: str) -> str | None:
        """Start one turn; events flow through ``read_stream()``."""
        if not self._alive or self._thread_id is None:
            raise RuntimeError("codex transport 尚未启动；先 start()")
        if self._turn_open:
            raise RuntimeError("codex 回合正在运行；先 steer() 或 interrupt()")
        self._begin_turn()
        params: dict[str, Any] = {
            "threadId": self._thread_id,
            "input": [{"type": "text", "text": message}],
        }
        if self._effort:
            # 模型是线程配置（thread/start | resume）；turn/start 只带 effort。
            params["effort"] = self._effort
        try:
            result = await self._request("turn/start", params, timeout=30.0)
        except Exception as exc:
            self._event_queue.put_nowait(TransportEvent(
                event_type="error", data={"error": str(exc)},
                raw_text=f"Error: {exc}"))
            await self._emit_turn_complete("error")
            self._turn_open = False
            self._turn_id = None
            raise
        turn = result.get("turn") or {}
        if turn.get("id") and self._turn_open:
            self._turn_id = turn["id"]
        self._arm_turn_timer()
        return None

    async def steer(self, message: str) -> bool:
        """Add a message to the running turn (``turn/steer``).

        If an approval is pending, it is declined first — keeper's Case 1b:
        the user's new message wins and is delivered to the model.
        """
        if (not self._alive or self._thread_id is None
                or not self._turn_open or not self._turn_id):
            return False
        if self._pending_approvals:
            await self._resolve_all_pending("decline", "interrupted")
        try:
            await self._request("turn/steer", {
                "threadId": self._thread_id,
                "expectedTurnId": self._turn_id,
                "input": [{"type": "text", "text": message}],
            }, timeout=10.0)
        except Exception as exc:  # noqa: BLE001 - caller falls back to send
            logger.info("CodexTransport: turn/steer refused: %s", exc)
            return False
        return True

    async def interrupt(self) -> None:
        """Interrupt the running turn and kill the app-server tree.

        The thread id is kept, so the next ``start()`` can resume it.
        """
        await self._resolve_all_pending("cancel", "interrupted")
        if self._turn_id and self._thread_id:
            await self._request_quiet(
                "turn/interrupt",
                {"threadId": self._thread_id, "turnId": self._turn_id},
                timeout=2.0)
        if self._turn_open:
            await self._emit_turn_complete("interrupted")
            self._turn_open = False
            self._turn_id = None
        await self._shutdown()

    async def resume(self, session_id: str) -> None:
        """Resume a persisted Codex thread; the next ``start()`` uses it."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id 必须是非空字符串")
        if self._alive:
            raise RuntimeError("transport 正在运行；先 stop() 再 resume()")
        self._resume_thread_id = session_id.strip()
        self._thread_id = self._resume_thread_id

    @property
    def thread_history(self) -> list:
        """The resumed thread's history (``thread.turns``), as Codex reports it."""
        return list(self._thread_history)

    @property
    def resume_outcome(self) -> tuple[str, str | None]:
        return self._resume_outcome

    @property
    def session_id(self) -> str | None:
        return self._thread_id

    @property
    def process_id(self) -> int | None:
        return self._popen.pid if self._popen is not None else None

    # ---------- 超时 / 生命周期 ----------

    def _arm_turn_timer(self) -> None:
        self._cancel_turn_timer()
        if not self._turn_timeout or self._turn_timeout <= 0:
            return
        self._turn_timer = asyncio.create_task(
            self._on_turn_timeout(), name=f"codex-turn-timeout-{id(self)}")

    def _cancel_turn_timer(self) -> None:
        task = self._turn_timer
        self._turn_timer = None
        if task is not None and not task.done():
            task.cancel()

    async def _on_turn_timeout(self) -> None:
        timeout = self._turn_timeout or 0.0
        await asyncio.sleep(timeout)
        if not self._turn_open:
            return
        self._event_queue.put_nowait(TransportEvent(
            event_type="error",
            data={"error": f"回合超时（{timeout:g}s）", "reason": "timeout"},
            raw_text=f"Error: turn timed out after {timeout:g}s",
        ))
        await self._emit_turn_complete("timeout")
        self._turn_open = False
        self._turn_id = None

    async def stop(self) -> None:
        """Cancel approvals, interrupt the turn, unsubscribe, and kill the tree."""
        await self._resolve_all_pending("cancel", "cancelled")
        if self._turn_id and self._thread_id:
            await self._request_quiet(
                "turn/interrupt",
                {"threadId": self._thread_id, "turnId": self._turn_id},
                timeout=2.0)
        if self._thread_id:
            await self._request_quiet(
                "thread/unsubscribe", {"threadId": self._thread_id},
                timeout=2.0)
        if self._turn_open:
            self._closing = True
            await self._emit_turn_complete("stopped")
            self._turn_open = False
            self._turn_id = None
        await self._shutdown()

    # Agent-held connectors: Codex's own MCP servers, asked once per start.
    _mcp_status_task: asyncio.Task | None = None
    MCP_STATUS_BUDGET_S = 10.0

    def _schedule_mcp_status(self) -> None:
        if self._mcp_servers_sink is None:
            return
        self._mcp_status_task = asyncio.create_task(
            self._publish_mcp_status(), name=f"codex-mcpstatus-{id(self)}")

    async def _publish_mcp_status(self) -> None:
        from keeper.agent_connectors import codex_servers

        try:
            result = await self._request(
                "mcpServerStatus/list",
                {"threadId": self._thread_id, "detail": "toolsAndAuthOnly"},
                timeout=self.MCP_STATUS_BUDGET_S,
            )
        except Exception:  # noqa: BLE001 — display data only
            logger.debug(
                "CodexTransport: mcpServerStatus/list failed", exc_info=True)
            return
        self._publish_mcp_servers(codex_servers(result))

    async def _shutdown(self) -> None:
        self._closing = True
        self._cancel_turn_timer()
        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._reader_task = None
        self._stderr_task = None
        if self._mcp_status_task is not None and not self._mcp_status_task.done():
            self._mcp_status_task.cancel()
            await asyncio.gather(self._mcp_status_task, return_exceptions=True)
        self._mcp_status_task = None
        if self._popen is not None:
            if self._popen.stdin is not None:
                try:
                    self._popen.stdin.close()
                except Exception:
                    pass
            if self._popen.returncode is None:
                kill_process_tree(self._popen.pid)
        self._popen = None
        self._alive = False

    def is_alive(self) -> bool:
        return (self._alive and self._popen is not None
                and self._popen.returncode is None)

    async def read_stream(self) -> AsyncIterator[TransportEvent]:
        while True:
            try:
                event = await asyncio.wait_for(
                    self._event_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                if not self.is_alive() and self._event_queue.empty():
                    return
                continue
            yield event


__all__ = ["CodexAppServerTransport", "CodexRpcError"]
