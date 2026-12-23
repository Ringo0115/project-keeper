# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""受管 worktree 定时清扫：只回收空闲、干净且已合并的目录。"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from keeper import worktree_cleanup, worktrees
from keeper.projects import register_project
from keeper.session import Session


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
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "initial")
    return tmp_path


@pytest.fixture
def project(repo: Path):
    return register_project(repo, project_id="p1")


def _create(repo: Path, session_id: str = "sid", message: str = "cleanup") -> dict:
    return worktrees.create_worktree(
        repo, project_id="p1", first_message=message, session_id=session_id)


def test_recent_worktree_is_kept(repo: Path, project) -> None:
    meta = _create(repo)
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 3600, retention=30)
    assert report["removed"] == []
    assert any(item["reason"] == "recent" for item in report["kept"])
    assert os.path.isdir(meta["path"])


def test_old_clean_merged_worktree_is_removed(repo: Path, project) -> None:
    meta = _create(repo)
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 31 * 86400, retention=30)
    assert [item["path"] for item in report["removed"]] == [meta["path"]]
    assert not os.path.exists(meta["path"])
    assert _git(repo, "branch", "--list", meta["branch"]).stdout.strip() == ""
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert listing.count("worktree ") == 1


def test_referenced_worktree_is_in_use(repo: Path, project) -> None:
    meta = _create(repo)
    session = Session.create(repo, "test", worktree=meta)
    session.close()
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 31 * 86400, retention=30)
    assert report["removed"] == []
    assert any(item["reason"] == "in_use" for item in report["kept"])
    assert os.path.isdir(meta["path"])


def test_dirty_and_unmerged_worktrees_are_kept(repo: Path, project) -> None:
    dirty = _create(repo, session_id="sid-dirty", message="dirty")
    worktree = Path(dirty["path"])
    (worktree / "scratch.txt").write_text("work\n", encoding="utf-8")
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 31 * 86400, retention=30)
    reasons = {item["path"]: item["reason"] for item in report["kept"]}
    assert reasons[dirty["path"]] == "dirty"
    assert dirty["path"] not in [item["path"] for item in report["removed"]]

    (worktree / "scratch.txt").unlink()
    (worktree / "README.md").write_text("changed\n", encoding="utf-8")
    _git(worktree, "add", "README.md")
    _git(worktree, "commit", "-m", "ahead")
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 31 * 86400, retention=30)
    reasons = {item["path"]: item["reason"] for item in report["kept"]}
    assert reasons[dirty["path"]] == "unmerged"


def test_foreign_lock_and_dry_run(repo: Path, project) -> None:
    meta = _create(repo)
    _git(repo, "worktree", "unlock", meta["path"])
    _git(repo, "worktree", "lock", "--reason", "user-owned", meta["path"])
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 31 * 86400, retention=30)
    assert report["removed"] == []
    assert any(item["reason"] == "locked" for item in report["kept"])

    _git(repo, "worktree", "unlock", meta["path"])
    report = worktree_cleanup.sweep_worktrees(
        now=time.time() + 31 * 86400, retention=30, dry_run=True)
    assert report["removed"] == []
    assert [item["path"] for item in report["would_remove"]] == [meta["path"]]
    assert os.path.isdir(meta["path"])


def test_cleanup_env_defaults(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("KEEPER_WORKTREE_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("KEEPER_WORKTREE_CLEANUP", raising=False)
    assert worktree_cleanup.cleanup_enabled() is True
    assert worktree_cleanup.retention_days() == 30.0
    monkeypatch.setenv("KEEPER_WORKTREE_CLEANUP", "0")
    assert worktree_cleanup.cleanup_enabled() is False


def test_web_lifespan_runs_cleanup_when_enabled(repo: Path, project, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from keeper.web.app import create_app

    calls: list[int] = []

    def fake_sweep(*args, **kwargs):
        calls.append(1)
        return {"scanned": 0, "removed": [], "would_remove": [], "kept": []}

    monkeypatch.setenv("KEEPER_WORKTREE_CLEANUP", "1")
    monkeypatch.setenv("KEEPER_WORKTREE_CLEANUP_INTERVAL_HOURS", "24")
    monkeypatch.setattr(worktree_cleanup, "sweep_worktrees", fake_sweep)
    with TestClient(create_app()) as client:
        for _ in range(100):
            if calls:
                break
            time.sleep(0.02)
        assert client.get("/api/v2/projects").status_code == 200
    assert calls
