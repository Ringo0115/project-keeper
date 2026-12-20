# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web 接线：聊天附件块、技能块顺序与 worktree 上传路径。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.session import Session
from keeper.web.app import _leading_attachments_end, create_app

BLOCK = (
    "<attached_files>\n"
    "- uploads/a.txt (text/plain, 5 B)\n"
    "</attached_files>\n\n"
)


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _capture_send(monkeypatch) -> list:
    calls: list = []

    async def fake_send(self, content, **kwargs):
        calls.append((content, kwargs))
        return {"status": "queued"}

    monkeypatch.setattr(
        "keeper.web.runtime._make_llm", lambda config: object())
    monkeypatch.setattr(
        "keeper.web.runtime.SessionRuntime.send", fake_send)
    return calls


def _skill(root: Path, name: str = "alpha") -> Path:
    folder = root / "keeper" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: d\n---\n\n# {name}\n",
        encoding="utf-8",
    )
    return path.resolve()


# ----------------------------------------------------------- attachments block


def test_leading_attachments_end_spans_only_the_first_block():
    assert _leading_attachments_end("plain text") == 0
    assert _leading_attachments_end(BLOCK + "hi") == len(BLOCK)
    compact = "<attached_files>\n- x (a/b, 1 B)\n</attached_files>hi"
    assert _leading_attachments_end(compact) == len(compact) - len("hi")
    # No closing tag: not a block, the skill prefix stays first.
    assert _leading_attachments_end("<attached_files>\nbroken") == 0
    # A block later in the message is user text, not the injected prefix.
    assert _leading_attachments_end("see below\n" + BLOCK) == 0


# -------------------------------------------------------------- inject route


def test_skill_block_follows_the_attachments_block(
    tmp_path: Path, client: TestClient, monkeypatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    project = register_project(root, project_id="p1")
    calls = _capture_send(monkeypatch)
    skill_path = _skill(root)
    uploads = root / "uploads"
    uploads.mkdir()
    (uploads / "a.txt").write_text("hello", encoding="utf-8")

    session_id = client.post(
        f"/api/v2/agents/{project.id}/new-session").json()["session_id"]
    response = client.post(
        f"/api/v2/agents/{project.id}/inject",
        json={
            "content": BLOCK + "看图",
            "session_id": session_id,
            "attachments": [{"path": "uploads/a.txt", "mime": "text/plain", "size": 5}],
            "skill": {"key": "alpha", "path": str(skill_path)},
        },
    )

    assert response.status_code == 200, response.text
    content, kwargs = calls[0]
    assert content.startswith(BLOCK)
    assert content[len(BLOCK):].startswith('<use_skill name="alpha"')
    assert content.endswith("\n\n看图")
    assert Path(kwargs["attachments"][0]["path"]) == (uploads / "a.txt").resolve()


def test_skill_block_stays_first_without_attachments(
    tmp_path: Path, client: TestClient, monkeypatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    project = register_project(root, project_id="p1")
    calls = _capture_send(monkeypatch)
    skill_path = _skill(root)

    session_id = client.post(
        f"/api/v2/agents/{project.id}/new-session").json()["session_id"]
    response = client.post(
        f"/api/v2/agents/{project.id}/inject",
        json={
            "content": "hi",
            "session_id": session_id,
            "skill": {"key": "alpha", "path": str(skill_path)},
        },
    )

    assert response.status_code == 200, response.text
    content, _ = calls[0]
    assert content.startswith('<use_skill name="alpha"')
    assert content.endswith("\n\nhi")


def test_attachments_resolve_against_an_existing_worktree(
    tmp_path: Path, client: TestClient, monkeypatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    project = register_project(root, project_id="p1")
    calls = _capture_send(monkeypatch)
    worktree = tmp_path / "wt"
    (worktree / "uploads").mkdir(parents=True)
    uploaded = worktree / "uploads" / "a.txt"
    uploaded.write_text("hello", encoding="utf-8")
    meta = {"path": str(worktree), "branch": "keeper/x", "keeper": True}
    session = Session.create(root, "test", worktree=meta)
    try:
        session_id = session.session_id
    finally:
        session.close()

    response = client.post(
        f"/api/v2/agents/{project.id}/inject",
        json={
            "content": BLOCK + "hi",
            "session_id": session_id,
            "attachments": [{"path": "uploads/a.txt", "mime": "text/plain", "size": 5}],
        },
    )

    assert response.status_code == 200, response.text
    content, kwargs = calls[0]
    # The relative path in the message stays workspace-relative: the agent's
    # file tools are rooted at the worktree, where the upload lives.
    assert content == BLOCK + "hi"
    assert Path(kwargs["attachments"][0]["path"]) == uploaded.resolve()


def test_first_message_of_a_new_worktree_absolutizes_project_uploads(
    tmp_path: Path, client: TestClient, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ("init",),
        ("config", "user.name", "keeper test"),
        ("config", "user.email", "keeper@example.invalid"),
    ):
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
    (repo / "README.md").write_text("readme\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "README.md"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial"],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    project = register_project(repo, project_id="p1")
    calls = _capture_send(monkeypatch)
    uploads = repo / "uploads"
    uploads.mkdir()
    uploaded = uploads / "a.txt"
    uploaded.write_text("hello", encoding="utf-8")

    session_id = client.post(
        f"/api/v2/agents/{project.id}/new-session").json()["session_id"]
    response = client.post(
        f"/api/v2/agents/{project.id}/inject",
        json={
            "content": BLOCK + "hi",
            "session_id": session_id,
            "attachments": [{"path": "uploads/a.txt", "mime": "text/plain", "size": 5}],
            "worktree": {"new": True},
        },
    )

    assert response.status_code == 200, response.text
    content, kwargs = calls[0]
    # The upload landed in the project folder before the worktree existed, so
    # the message points at the absolute project path the read tools allow.
    assert f"- {uploaded.resolve().as_posix()} (" in content
    assert Path(kwargs["attachments"][0]["path"]) == uploaded.resolve()
