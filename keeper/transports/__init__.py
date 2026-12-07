"""子 agent 传输层：把不同外部 agent 的进程/会话生命周期统一成事件流。"""

from __future__ import annotations

from keeper.transports.base import (
    EVENT_TYPES,
    AgentTransport,
    TransportEvent,
)

__all__ = ["AgentTransport", "EVENT_TYPES", "TransportEvent"]
