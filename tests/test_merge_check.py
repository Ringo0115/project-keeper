# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""合并前集成检查：临时 worktree 合入目标分支 + 验收 + 会话 meta 证据。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from keeper import services, worktrees
from keeper.projects import register_project
from keeper.session import SESSIONS_DIR, Session, read_session_meta
from keeper.web.app import create_app


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "keeper test")
    _git(tmp_path, "config", "user.email", "keeper@example.invalid")
    (tmp_path / "README.md").write_text("base\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "initial")
    return tmp_path


def _setup(repo: Path, *, verify_commands=()):
    register_project(
        repo,
        project_id="p1",
        workers=("built-in",),
        default_worker="built-in",
        verify_commands=verify_commands,
    )
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="feature", session_id="sid")
    session = Session.create(repo, "test", worktree=meta)
    session_id = session.session_id
    session.close()
    return meta, session_id


def _commit(worktree: Path, name: str, text: str, message: str) -> None:
    (worktree / name).write_text(text, encoding="utf-8")
    _git(worktree, "add", name)
    _git(worktree, "commit", "-m", message)


def test_merge_check_merges_and_runs_verification(repo: Path) -> None:
    check = [sys.executable, "-c", "import pathlib; assert pathlib.Path('feature.txt').exists()"]
    meta, session_id = _setup(repo, verify_commands=[tuple(check)])
    _commit(Path(meta["path"]), "feature.txt", "new\n", "add feature")

    result = services.check_session_merge(repo, session_id)

    assert result["ok"] is True
    assert result["reason"] == "ok"
    assert result["merge"]["clean"] is True
    assert result["merge"]["conflicts"] == []
    assert result["verification"]["configured"] is True
    assert result["verification"]["passed"] is True
    assert "feature.txt" in result["changed_files"]
    assert result["recorded"] is True
    # 主工作区没有被动过；临时 worktree 已清理。
    assert not (repo / "feature.txt").exists()
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert listing.count("worktree ") == 2  # main + session worktree

    stored = read_session_meta(
        repo / SESSIONS_DIR / f"{session_id}.jsonl"
    )["worktree"]["merge_check"]
    assert stored["ok"] is True
    assert stored["target_branch"] == meta["base_branch"]


def test_merge_check_reports_verification_failure(repo: Path) -> None:
    failing = [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"]
    meta, session_id = _setup(repo, verify_commands=[tuple(failing)])
    _commit(Path(meta["path"]), "feature.txt", "new\n", "add feature")

    result = services.check_session_merge(repo, session_id)

    assert result["ok"] is False
    assert result["reason"] == "verification_failed"
    assert result["merge"]["clean"] is True
    assert result["verification"]["passed"] is False
    assert "boom" in result["verification"]["output"]
    stored = read_session_meta(
        repo / SESSIONS_DIR / f"{session_id}.jsonl"
    )["worktree"]["merge_check"]
    assert stored["reason"] == "verification_failed"


def test_merge_check_reports_conflict_and_cleans_temp(repo: Path) -> None:
    meta, session_id = _setup(repo)
    worktree = Path(meta["path"])
    _commit(worktree, "README.md", "branch change\n", "branch edit")
    # 主分支改动同一行，制造冲突。
    (repo / "README.md").write_text("main change\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "main edit")

    result = services.check_session_merge(repo, session_id)

    assert result["ok"] is False
    assert result["reason"] == "conflict"
    assert "README.md" in result["merge"]["conflicts"]
    assert (repo / "README.md").read_text(encoding="utf-8") == "main change\n"
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert listing.count("worktree ") == 2


def test_merge_check_dirty_worktree_is_rejected(repo: Path) -> None:
    meta, session_id = _setup(repo)
    (Path(meta["path"]) / "scratch.txt").write_text("wip\n", encoding="utf-8")

    result = services.check_session_merge(repo, session_id)

    assert result["ok"] is False
    assert result["reason"] == "dirty"
    stored = read_session_meta(
        repo / SESSIONS_DIR / f"{session_id}.jsonl"
    )["worktree"]["merge_check"]
    assert stored["reason"] == "dirty"


def test_web_merge_check_route(repo: Path) -> None:
    register_project(
        repo,
        project_id="p1",
        workers=("built-in",),
        default_worker="built-in",
    )
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="web", session_id="sid")
    session = Session.create(repo, "test", worktree=meta)
    session_id = session.session_id
    session.close()
    client = TestClient(create_app())

    response = client.post(
        f"/api/v2/agents/p1/sessions/{session_id}/worktree/merge-check"
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["reason"] == "ok"
