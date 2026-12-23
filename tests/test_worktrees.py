# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""会话级 git worktree：仓库查询、创建、删除安全规则与元数据持久化。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from keeper import worktrees
from keeper.session import SESSIONS_DIR, Session, read_session_meta
from keeper.tools.fs import ReadFileTool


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


def test_options_unavailable_outside_git(tmp_path: Path) -> None:
    assert worktrees.worktree_options(tmp_path) == {"available": False}
    assert worktrees.repo_info(tmp_path) is None


def test_create_and_remove_clean_worktree(repo: Path) -> None:
    meta = worktrees.create_worktree(
        repo,
        project_id="p1",
        first_message="fix the parser",
        session_id="20260101-000000-000000-abcdef",
    )

    assert meta["keeper"] is True
    assert meta["branch"].startswith("keeper/")
    assert os.path.isdir(meta["path"])
    assert (Path(meta["path"]) / "README.md").is_file()
    assert worktrees.current_branch(meta) == meta["branch"]

    # A fresh checkout at the base commit is clean and merged.
    assert worktrees.removal_verdict(meta) == "remove"
    assert worktrees.remove_worktree(meta) == "removed"
    assert not os.path.exists(meta["path"])
    branch = _git(repo, "branch", "--list", meta["branch"]).stdout.strip()
    assert branch == ""


def test_created_worktree_is_locked_and_remove_unlocks(repo: Path) -> None:
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="lock me", session_id="sid-lock")
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert "locked keeper:sid-lock" in listing

    assert worktrees.remove_worktree(meta) == "removed"
    assert not os.path.exists(meta["path"])
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert listing.count("worktree ") == 1
    assert _git(repo, "branch", "--list", meta["branch"]).stdout.strip() == ""


def test_discard_unlocks_locked_worktree(repo: Path) -> None:
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="discard locked", session_id="sid-discard")
    worktree = Path(meta["path"])
    (worktree / "scratch.txt").write_text("agent work\n", encoding="utf-8")
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert "locked keeper:sid-discard" in listing

    assert worktrees.discard_worktree(meta) == "discarded"
    assert not worktree.exists()
    assert _git(repo, "branch", "--list", meta["branch"]).stdout.strip() == ""
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert listing.count("worktree ") == 1


def test_dirty_or_unmerged_worktree_is_kept(repo: Path) -> None:
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message=None, session_id="sid")

    worktree = Path(meta["path"])
    (worktree / "scratch.txt").write_text("local work\n", encoding="utf-8")
    assert worktrees.removal_verdict(meta) == "dirty"
    assert worktrees.remove_worktree(meta) == "dirty"
    assert worktree.is_dir()

    (worktree / "scratch.txt").unlink()
    (worktree / "README.md").write_text("changed\n", encoding="utf-8")
    _git(worktree, "add", "README.md")
    _git(worktree, "commit", "-m", "work ahead")
    assert worktrees.removal_verdict(meta) == "unmerged"
    assert worktrees.remove_worktree(meta) == "unmerged"
    assert worktree.is_dir()


def test_discard_worktree_forces_dirty_checkout(repo: Path) -> None:
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="discard me", session_id="sid")
    worktree = Path(meta["path"])
    assert meta["repo"] == str(repo.resolve())
    (worktree / "scratch.txt").write_text("agent work\n", encoding="utf-8")
    (worktree / "README.md").write_text("agent change\n", encoding="utf-8")

    assert worktrees.discard_worktree(meta) == "discarded"
    assert not worktree.exists()
    assert (repo / "README.md").read_text(encoding="utf-8") == "hello\n"
    assert not (repo / "scratch.txt").exists()
    assert _git(repo, "branch", "--list", meta["branch"]).stdout.strip() == ""


def test_discard_worktree_rejects_non_keeper(repo: Path) -> None:
    assert worktrees.discard_worktree(
        {"path": str(repo), "branch": "keeper/x", "keeper": False}
    ) == "not_keeper"


def test_discard_worktree_missing_also_drops_branch(repo: Path) -> None:
    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="gone", session_id="sid")
    import shutil

    shutil.rmtree(meta["path"])
    assert worktrees.discard_worktree(meta) == "missing"
    assert _git(repo, "branch", "--list", meta["branch"]).stdout.strip() == ""


def test_cli_restore_discards_and_clears_session_meta(repo: Path) -> None:
    from keeper import cli

    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="restore me", session_id="sid")
    worktree = Path(meta["path"])
    (worktree / "agent.txt").write_text("agent work\n", encoding="utf-8")
    session = Session.create(repo, "test", worktree=meta)
    session_id = session.session_id
    session.close()

    assert cli._worktree_main(
        ["restore", "--root", str(repo), "--session", session_id]
    ) == 0
    assert not worktree.exists()
    assert (repo / "README.md").read_text(encoding="utf-8") == "hello\n"
    assert not (repo / "agent.txt").exists()
    reloaded = Session.load(
        repo / SESSIONS_DIR / f"{session_id}.jsonl", repo
    )
    try:
        assert reloaded.worktree is None
    finally:
        reloaded.close()


def test_worktreeinclude_copies_ignored_files(repo: Path) -> None:
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / ".worktreeinclude").write_text(".env\n", encoding="utf-8")

    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="copy env", session_id="sid")

    assert (Path(meta["path"]) / ".env").read_text(encoding="utf-8") == "SECRET=1\n"


def test_session_persists_worktree_meta(tmp_path: Path) -> None:
    meta = {
        "path": str(tmp_path / "wt"),
        "branch": "keeper/demo",
        "keeper": True,
        "base": "abc123",
        "base_branch": "main",
    }
    session = Session.create(tmp_path, "test", worktree=meta)
    path = session.path
    session.set_worktree(None)
    session.set_worktree(meta)
    session.close()

    assert read_session_meta(path)["worktree"]["branch"] == "keeper/demo"
    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.worktree == meta
    finally:
        loaded.close()


def test_moving_a_session_drops_its_worktree(tmp_path: Path) -> None:
    from keeper.web.session_admin import move_session_file

    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    session = Session.create(
        source, "test",
        worktree={"path": str(tmp_path / "wt"), "branch": "keeper/x",
                  "keeper": True},
    )
    session_id = session.session_id
    session.close()

    moved = move_session_file(source, destination, session_id)

    loaded = Session.load(
        destination / ".agent" / "sessions" / f"{moved}.jsonl", destination)
    try:
        assert loaded.worktree is None
    finally:
        loaded.close()


def test_registry_roots_files_in_worktree_and_memory_in_project(
    repo: Path, tmp_path: Path
) -> None:
    from keeper.cli import _build_registry

    worktree = tmp_path / "wt"
    worktree.mkdir()
    (repo / "README.md").write_text("project\n", encoding="utf-8")
    (worktree / "README.md").write_text("worktree\n", encoding="utf-8")

    registry = _build_registry(repo, working_root=worktree)

    read = registry.get("read_file")
    assert isinstance(read, ReadFileTool)
    assert read.root == worktree.resolve()
    result = read.execute({"path": "README.md"})
    assert "worktree" in result.content

    # The project folder is an extra READ root (chat uploads land there) but
    # not a write root.
    (repo / "uploads").mkdir()
    (repo / "uploads" / "note.txt").write_text("uploaded\n", encoding="utf-8")
    upload_read = read.execute({"path": str(repo / "uploads" / "note.txt")})
    assert upload_read.ok
    assert "uploaded" in upload_read.content

    # Memory tools stay rooted at the project, not the worktree.
    memory = registry.get("update_memory")
    assert memory.root == repo.resolve()  # type: ignore[attr-defined]


def test_submodule_worktree_clean_removes_and_dirty_kept(repo: Path) -> None:
    subsrc = repo.parent / f"{repo.name}-subsrc"
    subsrc.mkdir()
    _git(subsrc, "init")
    _git(subsrc, "config", "user.name", "keeper test")
    _git(subsrc, "config", "user.email", "keeper@example.invalid")
    (subsrc / "lib.txt").write_text("v1\n", encoding="utf-8")
    _git(subsrc, "add", "lib.txt")
    _git(subsrc, "commit", "-m", "sub init")
    _git(
        repo, "-c", "protocol.file.allow=always",
        "submodule", "add", str(subsrc), "vendor/sub",
    )
    _git(repo, "commit", "-m", "add submodule")

    meta = worktrees.create_worktree(
        repo, project_id="p1", first_message="with sub", session_id="sid-sub")
    worktree = Path(meta["path"])
    _git(
        worktree, "-c", "protocol.file.allow=always",
        "submodule", "update", "--init",
    )
    assert worktrees.removal_verdict(meta) == "remove"

    (worktree / "vendor" / "sub" / "scratch.txt").write_text(
        "uncommitted\n", encoding="utf-8")
    assert worktrees.removal_verdict(meta) == "dirty"

    (worktree / "vendor" / "sub" / "scratch.txt").unlink()
    assert worktrees.removal_verdict(meta) == "remove"
    # git 拒绝普通 remove 含子模块的 worktree；verdict 通过后允许 --force。
    assert worktrees.remove_worktree(meta) == "removed"
    assert not worktree.exists()
