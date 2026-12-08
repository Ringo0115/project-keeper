# keeper — persistent project memory for AI agents
# Copyright (C) 2025 Mario Zechner (pi-agent, MIT)
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: MIT AND GPL-3.0-or-later
# Design reference: Orbital (GPL-3.0-or-later).

"""待注入消息队列（steering / follow-up）。

机械翻译自 pi-agent（MIT，Copyright (c) 2025 Mario Zechner）：
``E:\\study\\agent\\13-pi-agent\\pi\\packages\\agent\\src\\agent.ts``
第 149-180 行的 ``class PendingMessageQueue``。

pi 的队列支持 ``"all"`` / ``"one-at-a-time"`` 两种排空模式；keeper 的
steering 与 follow-up 固定为一次一条（one-at-a-time），因此这里只保留
该分支，裁剪明细见 ``docs/S2/s21_port_map.md``。

队列的读写都发生在同一个 asyncio 事件循环内，因此不加锁（参照 keeper
``agent_os/agent/session.py`` 的队列实现）。
"""

from __future__ import annotations

from typing import Any


class PendingMessageQueue:
    """按入队顺序保存待注入消息；每次 drain 只出队队头一条。"""

    def __init__(self) -> None:
        self._messages: list[Any] = []

    def enqueue(self, message: Any) -> None:
        self._messages.append(message)

    def has_items(self) -> bool:
        return len(self._messages) > 0

    def peek(self) -> list[Any]:
        if not self._messages:
            return []
        return [self._messages[0]]

    def drain(self) -> list[Any]:
        drained = self.peek()
        self._messages = self._messages[len(drained) :]
        return drained

    def clear(self) -> None:
        self._messages = []