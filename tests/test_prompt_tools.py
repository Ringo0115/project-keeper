# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""system prompt 的工具清单和规则必须从 registry 生成，避免和 tools schema 漂移。"""

from __future__ import annotations

from pathlib import Path

from keeper.loop import AgentLoop
from keeper.prompts import _tool_snippet, system_prompt
from keeper.session import Session
from keeper.tools import (
    EditTool,
    GlobTool,
    ReadFileTool,
    Registry,
    ShellTool,
    Tool,
    WriteFileTool,
)


def _registry(root: Path) -> Registry:
    return Registry(
        [
            ReadFileTool(root),
            WriteFileTool(root),
            GlobTool(root),
            EditTool(root),
            ShellTool(root),
        ]
    )


def test_system_prompt_lists_every_registry_tool(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    prompt = system_prompt(tmp_path, registry=registry)

    tools_section = prompt.split("## 可用工具", 1)[1].split("## 规则", 1)[0]
    for name in registry.names():
        assert f"- {name}:" in tools_section


def test_system_prompt_rules_come_from_tool_guidelines(tmp_path: Path) -> None:
    prompt = system_prompt(tmp_path, registry=_registry(tmp_path))
    assert "- shell:" in prompt
    assert "小改动优先用 edit" in prompt

    only_read = Registry([ReadFileTool(tmp_path)])
    prompt = system_prompt(tmp_path, registry=only_read)
    assert "- shell:" not in prompt
    assert "小改动优先用 edit" not in prompt
    assert "读文件用 read_file" in prompt


def test_snippet_falls_back_to_description_first_sentence() -> None:
    class DescribedTool(Tool):
        name = "described"
        description = "第一句说明。第二句不应该出现。"
        parameters = {"type": "object", "properties": {}}

        def execute(self, args):  # pragma: no cover - 只测 snippet
            raise NotImplementedError

    assert _tool_snippet(DescribedTool()) == "第一句说明"


def test_set_registry_rebuilds_system_prompt(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test")
    try:
        loop = AgentLoop(
            llm=None,
            registry=Registry([ReadFileTool(tmp_path)]),
            session=session,
            root=tmp_path,
        )
        assert "- read_file:" in loop.system
        assert "- shell:" not in loop.system

        loop.set_registry(
            Registry([ReadFileTool(tmp_path), ShellTool(tmp_path)])
        )
        assert "- shell:" in loop.system
        # shell 的管道 / 白名单 / 沙箱约束在工具 schema；规则段不再重复。
        assert "shell 不支持管道" not in loop.system
        assert "不支持管道和重定向" in ShellTool.description
    finally:
        session.close()
