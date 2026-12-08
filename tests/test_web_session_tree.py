# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web ``/tree`` routes: read the tree and validate branch requests."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.session import SESSIONS_DIR, Session
from keeper.web.app import create_app
from keeper.web.runtime import SessionRuntime


def _project(tmp_path: Path, project_id: str = "p1") -> Path:
    root = tmp_path / project_id
    root.mkdir(parents=True, exist_ok=True)
    register_project(root, project_id=project_id, name=project_id)
    return root


def _session(root: Path, session_id: str, *,
             agent: str = "manager") -> Path:
    path = root / SESSIONS_DIR / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "type": "meta",
            "version": 1,
            "session_id": session_id,
            "created_at": "2026-12-07T10:00:00",
            "cwd": str(root),
            "model": "test",
            "agent": agent,
        },
        {"type": "message", "ts": 1000.0,
         "message": {"role": "user", "content": "first"}},
        {"type": "message", "ts": 1001.0,
         "message": {"role": "assistant", "content": "answer"}},
    ]
    path.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def test_get_tree_returns_legacy_linear_nodes(tmp_path):
    root = _project(tmp_path)
    _session(root, "s1")

    with TestClient(create_app()) as client:
        response = client.get("/api/v2/agents/p1/sessions/s1/tree")

    assert response.status_code == 200
    body = response.json()
    assert body["leaf_id"] == "l2"
    assert body["active_path"] == ["l1", "l2"]
    assert len(body["roots"]) == 1
    assert body["roots"][0]["role"] == "user"
    assert body["roots"][0]["text"] == "first"
    assert body["roots"][0]["children"][0]["text"] == "answer"


def test_get_tree_404_for_unknown_session(tmp_path):
    _project(tmp_path)
    with TestClient(create_app()) as client:
        assert client.get(
            "/api/v2/agents/p1/sessions/missing/tree").status_code == 404
        assert client.get(
            "/api/v2/agents/p1/sessions/..%2Fsecret/tree").status_code == 404


def test_branch_validates_the_target(tmp_path):
    root = _project(tmp_path)
    _session(root, "s1")
    base = "/api/v2/agents/p1/sessions/s1/branch"

    with TestClient(create_app()) as client:
        assert client.post(base, json={}).status_code == 400
        assert client.post(
            base, json={"target_id": "  "}).status_code == 400
        assert client.post(
            base, json={"target_id": 3}).status_code == 400
        assert client.post(base, content=b"[]").status_code == 400


def test_branch_with_summary_writes_a_branch_summary_node(
    tmp_path, monkeypatch
):
    root = _project(tmp_path)
    _session(root, "s1")

    async def fake_summary(self, conversation: str) -> str:
        assert "answer" in conversation  # the abandoned assistant row
        return "## 目标\n测试摘要"

    monkeypatch.setattr(
        SessionRuntime, "_summarize_branch", fake_summary)

    with TestClient(create_app()) as client:
        response = client.post(
            "/api/v2/agents/p1/sessions/s1/branch",
            json={"target_id": "l1", "summarize": True},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == "## 目标\n测试摘要"
    assert body["editor_text"] == "first"
    # Branching from the first user message puts the summary at the root.
    assert body["leaf_id"] == body["tree"]["roots"][1]["id"]

    session = Session.load(root / SESSIONS_DIR / "s1.jsonl", root)
    try:
        assert [m["content"] for m in session.messages] == [
            "[分支摘要]\n## 目标\n测试摘要"]
        assert session.tree.get(session.tree.leaf_id).kind == "branch_summary"
    finally:
        session.close()


def test_branch_summary_failure_keeps_the_leaf(tmp_path, monkeypatch):
    root = _project(tmp_path)
    _session(root, "s1")

    async def failing_summary(self, conversation: str) -> str:
        from keeper.web.runtime import BranchSummaryError

        raise BranchSummaryError("branch_summary_failed")

    monkeypatch.setattr(
        SessionRuntime, "_summarize_branch", failing_summary)

    with TestClient(create_app()) as client:
        response = client.post(
            "/api/v2/agents/p1/sessions/s1/branch",
            json={"target_id": "l1", "summarize": True},
        )
        tree = client.get("/api/v2/agents/p1/sessions/s1/tree").json()

    assert response.status_code == 502
    # Leaf did not move: still at the last message.
    assert tree["leaf_id"] == "l2"


def test_branch_refuses_a_worker_owned_session(tmp_path):
    root = _project(tmp_path)
    _session(root, "s1", agent="claude-code")
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/v2/agents/p1/sessions/s1/branch",
            json={"target_id": "l1"},
        )
    assert response.status_code == 409
    assert response.json()["detail"] == "branch_unsupported_for_worker_session"
