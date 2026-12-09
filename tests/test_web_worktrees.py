# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web 接线：worktree 选项、首条消息固定工作目录、文件面板按会话路由。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
    (tmp_path / "README.md").write_text("project readme\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "initial")
    return tmp_path


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def test_worktree_options_route(repo: Path, client: TestClient) -> None:
    project = register_project(repo, project_id="demo")

    response = client.get(f"/api/v2/projects/{project.id}/worktrees")

    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is True
    assert payload["can_create"] is True
    assert payload["worktrees"] == []


def test_first_message_fixes_a_new_worktree(
    repo: Path, client: TestClient, monkeypatch
) -> None:
    project = register_project(repo, project_id="demo")
    monkeypatch.setattr(
        "keeper.web.runtime._make_llm", lambda config: object())

    async def fake_send(self, *args, **kwargs):
        return {"status": "queued"}

    monkeypatch.setattr(
        "keeper.web.runtime.SessionRuntime.send", fake_send)

    created = client.post(f"/api/v2/agents/{project.id}/new-session")
    assert created.status_code == 200
    session_id = created.json()["session_id"]

    response = client.post(
        f"/api/v2/agents/{project.id}/inject",
        json={
            "content": "build the parser",
            "session_id": session_id,
            "worktree": {"new": True},
        },
    )

    assert response.status_code == 200, response.text
    meta = read_session_meta(
        repo / SESSIONS_DIR / f"{session_id}.jsonl")
    worktree = meta["worktree"]
    assert worktree["keeper"] is True
    assert worktree["branch"].startswith("keeper/")
    assert Path(worktree["path"]).is_dir()

    listed = client.get(
        f"/api/v2/projects/{project.id}/sessions").json()["sessions"]
    row = next(item for item in listed if item["session_id"] == session_id)
    assert row["worktree"]["branch"] == worktree["branch"]


def test_a_started_session_rejects_a_second_worktree_choice(
    repo: Path, client: TestClient, monkeypatch
) -> None:
    project = register_project(repo, project_id="demo")
    session = Session.create(repo, "test")
    try:
        session.append({"role": "user", "content": "already talking"})
        session_id = session.session_id
    finally:
        session.close()

    response = client.post(
        f"/api/v2/agents/{project.id}/inject",
        json={
            "content": "hello",
            "session_id": session_id,
            "worktree": {"new": True},
        },
    )

    assert response.status_code == 409
    assert "already started" in response.json()["detail"]


def test_files_follow_the_sessions_worktree(
    repo: Path, client: TestClient
) -> None:
    project = register_project(repo, project_id="demo")
    worktree = repo.parent / "linked"
    worktree.mkdir()
    (worktree / "README.md").write_text("worktree readme\n", encoding="utf-8")
    meta = {
        "path": str(worktree),
        "branch": "keeper/linked",
        "keeper": False,
    }
    session = Session.create(repo, "test", worktree=meta)
    try:
        session_id = session.session_id
    finally:
        session.close()

    scoped = client.get(
        f"/api/v2/projects/{project.id}/files/content",
        params={"path": "README.md", "session_id": session_id},
    )
    assert scoped.status_code == 200
    assert "worktree readme" in scoped.json()["content"]

    project_root = client.get(
        f"/api/v2/projects/{project.id}/files/content",
        params={"path": "README.md"},
    )
    assert project_root.status_code == 200
    assert "project readme" in project_root.json()["content"]

    listing = client.get(
        f"/api/v2/projects/{project.id}/files",
        params={"path": "", "session_id": session_id},
    )
    assert listing.status_code == 200
    assert any(
        entry["name"] == "README.md"
        for entry in listing.json()["entries"]
    )
