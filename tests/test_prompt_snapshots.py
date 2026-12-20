# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""提示词瘦身后的关键事实快照：目录、worktree、工具边界、记忆契约。

快照只锁定会改变行为的硬信息，不锁定措辞；内置 loop 与外部 worker 的
规则边界分开断言，防止瘦身误删。
"""

from __future__ import annotations

from pathlib import Path

from keeper.context import WorkerBrief, worker_context
from keeper.handoff import build_memory_block
from keeper.memory import FILE_NAMES, INJECTION_ORDER, memory_path
from keeper.prompts import system_prompt_plan
from keeper.projects import Project
from keeper.tools import (
    EditTool,
    GlobTool,
    ListDirTool,
    ReadFileTool,
    Registry,
    SearchTool,
    ShellTool,
    WriteFileTool,
)
from keeper.tools.checkpoint import RequestCheckpointTool
from keeper.tools.memory import UpdateMemoryTool
from keeper.workers import default_workers

def _full_registry(root: Path) -> Registry:
    return Registry(
        [
            ReadFileTool(root),
            ListDirTool(root),
            WriteFileTool(root),
            EditTool(root),
            SearchTool(root),
            GlobTool(root),
            ShellTool(root),
            UpdateMemoryTool(root),
            RequestCheckpointTool(root),
        ]
    )


def test_builtin_prompt_snapshot_keeps_directory_tools_and_memory_contract(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    plan = system_prompt_plan(root, registry=_full_registry(root))
    static = plan.static

    # 目录事实：普通会话没有独立工作目录。
    assert f"项目根目录：{root}" in static
    assert "当前工作目录：" not in static
    assert "路径一律相对当前工作目录；项目记忆不在当前工作目录里时，用会话上下文给出的路径。" in static
    assert "路径一律相对项目根目录" not in static

    # 工具边界：清单来自 registry，错误契约仍在。
    tools_section = static.split("## 可用工具", 1)[1].split("## 规则", 1)[0]
    for name in (
        "read_file", "list_dir", "write_file", "edit", "search", "glob",
        "shell", "update_memory", "request_memory_checkpoint",
    ):
        assert f"- {name}:" in tools_section
    assert '工具失败会返回以 "ERROR:" 开头的文本' in static
    assert "任务完成后直接给出简短回答，不再调用工具。" in static

    # 记忆契约：瘦身只删重复，不丢硬信息。
    assert "记忆维护：" in static
    assert "项目记忆已在会话上下文中提供；不要用 read_file 重复读它。" in static
    assert "用 update_memory 提议写入" in static
    assert "一条 entry 是一行；细节放 detail；主题分组用 section。INDEX.md 自动生成，不能手改。" in static
    assert "只记耐久事实" in static
    assert "回答用简体中文" in static

    # 已由 Deny Rules / 沙箱 / 工具 schema 确定性拦住的重复叮嘱被移除。
    for stale in (
        "先用工具看清现状，再下结论",
        "删除操作和高危命令会被直接拒绝",
        "git config / git -c",
        "Windows 上 read-only / workspace-write",
        "不要用 shell 的 cat / sed",
        "不要声称自己没有界面",
    ):
        assert stale not in static


def test_builtin_prompt_snapshot_keeps_worktree_facts(tmp_path: Path) -> None:
    root = (tmp_path / "repo").resolve()
    work = (tmp_path / "worktree").resolve()
    root.mkdir()
    work.mkdir()
    plan = system_prompt_plan(
        root, registry=_full_registry(root), working_root=work
    )
    static = plan.static

    assert f"项目根目录：{root}" in static
    assert f"当前工作目录：{work}" in static
    assert "本会话在独立的 git worktree 里工作" in static
    assert "项目记忆不在当前工作目录里" in static
    assert "路径以会话上下文给出的记忆清单为准" in static


def test_tool_boundary_snapshot_lives_in_schema_not_repeated_rules(
    tmp_path: Path,
) -> None:
    # shell 的硬边界在工具 schema；规则段不再重复。
    assert "argv 数组" in ShellTool.description
    assert "白名单内" in ShellTool.description
    assert "不使用 shell，不支持管道和重定向" in ShellTool.description
    assert ShellTool.guidelines == ()
    # update_memory / checkpoint 的契约在 system prompt 与 schema 里，不重复。
    assert UpdateMemoryTool.guidelines == ()
    assert RequestCheckpointTool.guidelines == ()
    static = system_prompt_plan(tmp_path, registry=_full_registry(tmp_path)).static
    assert "不要用 read_file 重复读它" in static
    assert "不要用 read_file 重复读它" in static and static.count("不要用 read_file 重复读它") == 1


def test_external_worker_constraints_are_kept_and_separate_from_builtin(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    project = Project(
        id="demo",
        name="演示",
        root=root,
        workers=("built-in", "claude-code", "codex"),
        default_worker="built-in",
    )
    worker = next(
        spec for spec in default_workers() if spec.slug == "claude-code"
    )
    brief = WorkerBrief(
        label="修复测试",
        task="只修 src/ 下的失败测试",
        allowed=("src/",),
        forbidden=("keeper/",),
    )

    context = worker_context(root, project, worker, brief)
    # 外部 worker 不经过 keeper 审批链路，所以记忆读写边界必须留在它自己的输入里。
    assert "项目共享记忆（只读；按需用 read_file 读取，不要内联正文；禁止写这四个文件）：" in context
    for key in INJECTION_ORDER:
        assert str(memory_path(root, FILE_NAMES[key])) in context
    assert "你的私有记忆（可写，只能写这个文件）：" in context
    assert str(root / ".agent" / "sub_agents" / "claude-code" / "MEMORY.md") in context
    assert "- 允许写入：src/" in context
    assert "- 禁止写入：keeper/" in context
    assert "只修 src/ 下的失败测试" in context

    handoff = build_memory_block(root, "claude-code")
    assert "项目共享记忆（只读；需要时自行读取，不要整段复制；禁止写这几个文件）：" in handoff
    assert "你的私有记忆（可写，只能写这个文件）：" in handoff

    builtin = system_prompt_plan(root, registry=_full_registry(root)).static
    assert "你的私有记忆（可写" not in builtin
    assert "项目共享记忆（只读" not in builtin
    assert "禁止写这四个文件" not in builtin
