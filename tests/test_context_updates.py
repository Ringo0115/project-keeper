# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Dynamic prompt sections: static head + tail context updates."""

from __future__ import annotations

from pathlib import Path

from keeper.loop import AgentLoop
from keeper.session import Session
from keeper.tools.fs import ReadFileTool
from keeper.tools.registry import Registry


class DummyLLM:
    async def chat(self, messages, tools=None, temperature=None, **kwargs):
        raise AssertionError("this test only inspects the message list")


def _loop(tmp_path: Path) -> tuple[AgentLoop, Session]:
    memory = tmp_path / ".agent" / "memory"
    memory.mkdir(parents=True)
    (memory / "PROJECT_STATE.md").write_text(
        "# PROJECT_STATE\n\n- 状态一\n", encoding="utf-8"
    )
    session = Session.create(tmp_path, "test")
    loop = AgentLoop(
        llm=DummyLLM(),  # type: ignore[arg-type]
        registry=Registry([ReadFileTool(tmp_path)]),
        session=session,
        root=tmp_path,
    )
    return loop, session


def test_memory_is_not_in_the_static_head(tmp_path: Path) -> None:
    loop, session = _loop(tmp_path)
    try:
        assert "状态一" not in loop.system
        messages = loop._messages()
        assert messages[0]["role"] == "system"
        assert messages[1]["role"] == "user"
        assert "状态一" in messages[1]["content"]
        assert messages[1]["content"].startswith("[keeper-context]")
    finally:
        session.close()


def test_changed_section_becomes_a_tail_patch(tmp_path: Path) -> None:
    loop, session = _loop(tmp_path)
    try:
        session.append({"role": "user", "content": "hi"})
        (tmp_path / ".agent" / "memory" / "PROJECT_STATE.md").write_text(
            "# PROJECT_STATE\n\n- 状态二\n", encoding="utf-8"
        )
        loop._sync_context()

        messages = loop._messages()
        # 开头仍是启动快照；变化只出现在最后一条补丁里。
        assert "状态一" in messages[1]["content"]
        assert "状态二" not in messages[1]["content"]
        assert messages[-1]["content"].startswith("[keeper-context-update]")
        assert "状态二" in messages[-1]["content"]

        before = len(loop._context_updates)
        loop._sync_context()
        assert len(loop._context_updates) == before
    finally:
        session.close()
