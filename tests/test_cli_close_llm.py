# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""CLI 边界关闭异步 LLM 客户端：已关闭事件循环不应把成功回合变成失败。"""

from __future__ import annotations

import pytest

from keeper.cli import _close_llm


class _ClosedLoopClient:
    async def close(self) -> None:
        raise RuntimeError("Event loop is closed")


class _OtherFailureClient:
    async def close(self) -> None:
        raise RuntimeError("something else")


def test_close_ignores_closed_event_loop():
    _close_llm(_ClosedLoopClient())


def test_close_still_raises_other_errors():
    with pytest.raises(RuntimeError, match="something else"):
        _close_llm(_OtherFailureClient())
