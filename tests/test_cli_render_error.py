# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""一次性 CLI 回合：LLM 错误必须以非零退出，不能被当成成功空任务。"""

from __future__ import annotations

import asyncio

from keeper.cli import render_async
from keeper.events import AssistantText, ErrorEvent


async def _events(items):
    for item in items:
        yield item


def test_render_async_reports_llm_error(capsys):
    had_error = asyncio.run(
        render_async(_events([ErrorEvent(message="LLM call failed")]))
    )
    assert had_error is True
    assert "LLM call failed" in capsys.readouterr().err


def test_render_async_reports_success(capsys):
    had_error = asyncio.run(render_async(_events([AssistantText(text="done")])))
    assert had_error is False
    assert "done" in capsys.readouterr().out
