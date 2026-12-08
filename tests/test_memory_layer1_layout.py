# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Layer-1 memory: keeper/ location, format contracts, per-run refresh."""

from __future__ import annotations

import asyncio

from keeper.loop import AgentLoop
from keeper.llm import LLMResponse
from keeper.memory import (
    FORMAT_HEADERS,
    atomic_write,
    memory_path,
    read_memory_text,
    render_memory,
)
from keeper.projects import keeper_home
from keeper.session import Session
from keeper.tools.memory import UpdateMemoryTool
from keeper.tools.registry import Registry


def _add(root, entry: str) -> None:
    result = UpdateMemoryTool(root).execute(
        {"file": "decisions", "action": "add", "entry": entry, "section": "Testing"}
    )
    assert result.ok, result.content


def test_layer1_files_live_under_keeper_and_carry_the_format_header(tmp_path):
    _add(tmp_path, "Use pytest")

    path = tmp_path / "keeper" / "DECISIONS.md"
    assert path.is_file()
    assert not (tmp_path / ".agent" / "memory" / "DECISIONS.md").exists()
    text = path.read_text(encoding="utf-8")
    assert text.startswith(FORMAT_HEADERS["decisions"])

    # The contract is scaffolding: injected content carries the entry but not
    # the header, and the header is not charged to the file's budget.
    rendered = render_memory(tmp_path)
    assert "Use pytest" in rendered
    assert "<!--format" not in rendered


def test_a_stale_format_header_is_upgraded_on_write(tmp_path):
    path = tmp_path / "keeper" / "LESSONS.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "<!--format OLD CONTRACT-->\n# LESSONS\n\n- rule\n", encoding="utf-8"
    )

    atomic_write(path, "<!--format OLD CONTRACT-->\n# LESSONS\n\n- rule\n")

    assert path.read_text(encoding="utf-8").startswith(FORMAT_HEADERS["lessons"])


def test_the_legacy_location_is_still_read_until_migrated(tmp_path):
    legacy = tmp_path / ".agent" / "memory" / "DECISIONS.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# DECISIONS\n\n- Old decision\n", encoding="utf-8")

    legacy_text = legacy.read_text(encoding="utf-8")
    assert read_memory_text(tmp_path, "DECISIONS.md").replace("\r\n", "\n") == legacy_text
    assert "Old decision" in render_memory(tmp_path)

    _add(tmp_path, "New decision")
    new_text = memory_path(tmp_path, "DECISIONS.md").read_text(encoding="utf-8")
    assert "New decision" in new_text
    # Writes go to keeper/; the legacy file is left untouched as a fallback.
    assert legacy.read_text(encoding="utf-8") == legacy_text


class _AsyncLLM:
    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        return LLMResponse(message={"role": "assistant", "content": "done"}, usage={})


def test_a_run_refreshes_memory_and_preferences_written_after_the_loop_was_built(
    tmp_path,
):
    async def scenario() -> None:
        session = Session.create(tmp_path, "test")
        llm = _AsyncLLM()
        loop = AgentLoop(
            llm=llm,
            registry=Registry([UpdateMemoryTool(tmp_path)]),
            session=session,
            root=tmp_path,
            max_steps=1,
        )
        try:
            state = memory_path(tmp_path, "PROJECT_STATE.md")
            state.parent.mkdir(parents=True)
            state.write_text("# PROJECT_STATE\n\n- NEW-FACT\n", encoding="utf-8")
            prefs = keeper_home() / "user_preferences.md"
            prefs.parent.mkdir(parents=True, exist_ok=True)
            prefs.write_text("NEW-PREFERENCE", encoding="utf-8")

            async for _ in loop.run("hi"):
                pass
        finally:
            session.close()

        flat = "\n".join(
            message.get("content", "")
            for message in llm.calls[0]
            if isinstance(message.get("content"), str)
        )
        assert "NEW-FACT" in flat
        assert "NEW-PREFERENCE" in flat

    asyncio.run(scenario())
