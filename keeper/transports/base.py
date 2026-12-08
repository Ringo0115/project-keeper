# keeper — 项目级持久化 Agent（桌面 / Web / CLI）
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""子 agent 传输接口与共享事件类型。

结构与协议参照 Orbital ``agent_os/agent/transports/base.py``
（GPL-3.0-or-later，Copyright (C) 2026 Orbital Contributors）；keeper 按
D-046 保留自己的落点：一个 ``AgentTransport`` 子类只负责一种外部 agent
的进程/会话生命周期，把它的输出统一成 ``TransportEvent``，路由与 UI 不
关心底下是 Claude Code、Codex 还是别的 CLI。

``AgentTransport`` 只描述「怎么和一个 agent 说话」，不描述「这个 agent
是什么」。所有方法都是异步的，除了 ``is_alive()`` 与 ``session_id`` 这类
只读查询；``read_stream()`` 是异步生成器，调用方用 ``async for`` 消费。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

# 事件类型。与 Orbital 的 wire shape 一致，前端按这些名字分流：
#   message            增量文本
#   tool_use           工具调用（data: tool_name / tool_id / tool_input）
#   tool_result        工具结果（data: tool_call_id / content / is_error）
#   thinking           思考增量
#   permission_request 待审批（data: request_id / tool_name / tool_input）
#   status             运行状态变化
#   error              回合或进程错误（data: error，可选 reason）
#   session_created    原生会话已创建
#   thread_started     原生线程 id 已确定（data: session_id，可选 model）
#   turn_complete      回合结束（data: cause，可选 origin）
EVENT_TYPES: frozenset[str] = frozenset({
    "message",
    "tool_use",
    "tool_result",
    "thinking",
    "permission_request",
    "status",
    "error",
    "session_created",
    "thread_started",
    "turn_complete",
})


@dataclass
class TransportEvent:
    """A structured event from a transport.

    ``event_type`` is one of ``EVENT_TYPES``; ``data`` carries the
    transport-specific payload and must stay JSON-serialisable because the
    web layer forwards it to the SPA. ``raw_text`` is the human-readable
    text of the event when there is one (a message chunk, an error line),
    and is what a request-response fallback would return.
    """

    event_type: str
    data: dict = field(default_factory=dict)
    raw_text: str = ""


class AgentTransport(ABC):
    """How to talk to an agent process. Separate from what the agent is.

    Lifecycle: ``start`` → ``send`` (one or more times) → ``read_stream``
    until ``turn_complete`` / ``stop``. A transport that persists a native
    session id may be restarted with ``resume`` so the next ``send``
    continues that thread instead of starting fresh.
    """

    @abstractmethod
    async def start(
        self,
        command: str,
        args: list[str],
        workspace: str,
        env: dict | None = None,
    ) -> None:
        """Spawn or prepare the agent process."""

    @abstractmethod
    async def send(self, message: str) -> str | None:
        """Send a message.

        Returns the response text for request-response transports (pipe),
        ``None`` for streaming transports that only emit events.
        """

    @abstractmethod
    async def read_stream(self) -> AsyncIterator[TransportEvent]:
        """Yield structured events for the life of the transport."""

    @abstractmethod
    async def stop(self) -> None:
        """Terminate the agent process and release its resources."""

    @abstractmethod
    def is_alive(self) -> bool:
        """Check whether the agent process is still running."""

    @property
    def session_id(self) -> str | None:
        """Current native session id, if the transport tracks sessions."""
        return None

    @property
    def process_id(self) -> int | None:
        """The spawned agent process's pid, when this transport owns one."""
        return None

    # 最近一次由 agent 自己上报的 ``(context_window, tokens_in_use)``，
    # None = 未知。只用于压缩/交接预算，不是模型表。
    reported_context: tuple[int, int] | None = None
    # 最近一次回合的原始用量（Claude SDK 的 ``result.usage`` 等），
    # None = 未上报。路由层可把它放进状态栏或用量记录。
    last_usage: dict | None = None

    async def resume(self, session_id: str) -> None:
        """Continue a persisted native session.

        Transports with a native thread id (Claude Code's session id, Codex's
        thread id) override this so the next ``send`` continues that thread.
        The default says the transport cannot resume; the caller starts a
        fresh session instead.
        """
        raise NotImplementedError(
            f"{type(self).__name__} 不支持从已有原生会话恢复"
        )

    async def respond_to_permission(self, permission_id: str, approved: bool) -> bool:
        """Respond to a permission request.

        Returns True when a pending request was resolved, False when the id is
        unknown or already resolved. No-op (False) for transports that do not
        ask for per-tool approval. A transport that does ask must resolve the
        request it emitted as ``permission_request`` with the same
        ``permission_id``.
        """
        return False

    async def interrupt(self) -> None:
        """Stop the current turn and release the process, keeping emitted events.

        Default: ``stop()``. Transports that can keep their native session
        alive across an interrupt override this.
        """
        await self.stop()

    async def steer(self, message: str) -> bool:
        """Write ``message`` into the turn that is running now.

        Returns False when no turn is running or the transport cannot steer.
        A transport that asks for approval denies any pending request first,
        matching keeper's interruption rule (the user's new message wins).
        """
        return False

    # Agent-held connectors: the MCP servers the agent reports as its own
    # (Claude's init / get_mcp_status, Codex's mcpServerStatus/list), as
    # ``[{name, status}]``, handed to keeper's registry. Never raises.
    _mcp_servers_sink = None

    def set_mcp_servers_sink(self, sink) -> None:
        """``sink(servers)`` receives each report."""
        self._mcp_servers_sink = sink

    def _publish_mcp_servers(self, servers) -> None:
        sink = self._mcp_servers_sink
        if sink is None or servers is None:
            return
        try:
            sink(servers)
        except Exception:  # noqa: BLE001 — display data only
            import logging
            logging.getLogger(__name__).debug(
                "mcp servers sink failed", exc_info=True)


__all__ = ["AgentTransport", "EVENT_TYPES", "TransportEvent"]
