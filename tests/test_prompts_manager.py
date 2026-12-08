# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M6 R2：管理者 system prompt。"""

from __future__ import annotations

from pathlib import Path

from keeper.prompts import manager_system_prompt
from keeper.projects import Project
from keeper.workers import default_workers


def _project(root: Path, routing_rules: str = "") -> Project:
    return Project(
        id="demo",
        name="演示项目",
        root=root,
        workers=("built-in", "claude-code"),
        default_worker="built-in",
        sub_agent_deployment_instructions=routing_rules,
    )


def test_prompt_has_root_roster_and_manager_duties(tmp_path: Path) -> None:
    prompt = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert str(tmp_path.resolve()) in prompt
    assert "演示项目" in prompt
    for worker in default_workers():
        assert worker.slug in prompt
        assert worker.routing_hint in prompt
    assert "自己处理小事" in prompt
    assert "编码和长任务优先派给 worker" in prompt
    assert "不可逆操作仍需用户审批" in prompt
    assert "worker 不可再派 worker" in prompt
    assert "不按固定打分规则选择" in prompt


def test_routing_rules_precede_roster_and_declare_precedence(
    tmp_path: Path,
) -> None:
    prompt = manager_system_prompt(
        tmp_path, _project(tmp_path, routing_rules="先跑 pytest，再改代码"), default_workers()
    )
    assert "先跑 pytest，再改代码" in prompt
    assert "路由规则优先于名册" in prompt
    assert prompt.index("先跑 pytest，再改代码") < prompt.index("worker 名册：")


def test_no_routing_section_when_empty(tmp_path: Path) -> None:
    prompt = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert "路由规则" not in prompt


def test_memory_is_reread_on_every_call(tmp_path: Path) -> None:
    memory_dir = tmp_path / ".agent" / "memory"
    memory_dir.mkdir(parents=True)
    decisions = memory_dir / "DECISIONS.md"
    decisions.write_text("- 第一条决策\n", encoding="utf-8")

    first = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert "第一条决策" in first

    decisions.write_text("- 第二条决策\n", encoding="utf-8")
    second = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert "第二条决策" in second
    assert "第一条决策" not in second

def _write_preferences(tmp_path: Path, monkeypatch, text: str) -> None:
    home = tmp_path / "keeper-home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "user_preferences.md").write_text(text, encoding="utf-8")
    monkeypatch.setenv("KEEPER_HOME", str(home))


def test_global_preferences_injected_before_routing_rules(
    tmp_path: Path, monkeypatch
) -> None:
    _write_preferences(tmp_path, monkeypatch, "回答尽量短。\n")
    prompt = manager_system_prompt(
        tmp_path, _project(tmp_path, routing_rules="先读 docs/"), default_workers()
    )
    assert "## Global User Preferences" in prompt
    assert "回答尽量短。" in prompt
    assert prompt.index("Global User Preferences") < prompt.index("先读 docs/")
    assert prompt.index("Global User Preferences") < prompt.index("worker 名册：")


def test_no_global_preferences_section_when_file_missing(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("KEEPER_HOME", str(tmp_path / "missing-home"))
    prompt = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert "Global User Preferences" not in prompt


def test_no_global_preferences_section_when_file_is_blank(
    tmp_path: Path, monkeypatch
) -> None:
    _write_preferences(tmp_path, monkeypatch, "  \n\t\n")
    prompt = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert "Global User Preferences" not in prompt


def test_global_preferences_are_truncated(tmp_path: Path, monkeypatch) -> None:
    _write_preferences(tmp_path, monkeypatch, "x" * 20_050)
    prompt = manager_system_prompt(tmp_path, _project(tmp_path), default_workers())
    assert "x" * 20_000 in prompt
    assert "... [truncated]" in prompt
    assert "x" * 20_001 not in prompt
