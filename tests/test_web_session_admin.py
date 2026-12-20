# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Session management: delete / fork / move / Quick Tasks scope."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from keeper.cli import _build_registry
from keeper.projects import Project, load_registry, register_project, save_registry
from keeper.session import SESSIONS_DIR, Session
from keeper.web.app import create_app


def _client() -> TestClient:
    return TestClient(create_app())


def _project(tmp_path: Path, project_id: str) -> Path:
    root = tmp_path / project_id
    root.mkdir(parents=True, exist_ok=True)
    register_project(root, project_id=project_id, name=project_id)
    return root


def _session_with_messages(root: Path) -> tuple[str, Path]:
    session = Session.create(root, "test-model", name="Parent")
    session_id = session.session_id
    session.close()
    path = root / SESSIONS_DIR / f"{session_id}.jsonl"
    meta = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    rows = [meta]
    for ts, role, content in (
        (1000.0, "user", "first"),
        (1001.0, "assistant", "answer one"),
        (1002.0, "user", "second"),
        (1003.0, "assistant", "answer two"),
    ):
        rows.append({"type": "message", "ts": ts,
                     "message": {"role": role, "content": content}})
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return session_id, path


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def test_delete_removes_the_jsonl_only(tmp_path):
    root = _project(tmp_path, "p1")
    session_id, path = _session_with_messages(root)
    (root / "keep.txt").write_text("workspace file", encoding="utf-8")

    response = _client().delete(f"/api/v2/agents/p1/sessions/{session_id}")
    assert response.status_code == 200
    assert response.json() == {"status": "deleted", "session_id": session_id}
    assert not path.exists()
    assert (root / "keep.txt").read_text(encoding="utf-8") == "workspace file"
    assert _client().delete(
        f"/api/v2/agents/p1/sessions/{session_id}").status_code == 404


def test_fork_copies_history_before_the_edited_user_row(tmp_path):
    root = _project(tmp_path, "p1")
    session_id, parent_path = _session_with_messages(root)
    parent_before = parent_path.read_text(encoding="utf-8")

    response = _client().post(
        f"/api/v2/agents/p1/sessions/{session_id}/fork",
        json={"at": _iso(1002.0), "name": "Parent · edited 10:00"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Parent · edited 10:00"
    assert body["session_uuid"] == body["session_id"]
    assert body["target"] is None

    fork_path = root / SESSIONS_DIR / f"{body['session_id']}.jsonl"
    assert fork_path.is_file()
    assert parent_path.read_text(encoding="utf-8") == parent_before
    fork = Session.load(fork_path, root)
    try:
        assert [message["content"] for message in fork.messages] == [
            "first", "answer one"]
        assert fork.name == "Parent · edited 10:00"
        assert fork.scope is None
    finally:
        fork.close()


def test_fork_broadcasts_session_created(tmp_path, monkeypatch):
    root = _project(tmp_path, "p1")
    session_id, _ = _session_with_messages(root)
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "keeper.web.ws.WebSocketManager.broadcast",
        lambda self, project_id, payload: events.append((project_id, payload)),
    )

    response = _client().post(
        f"/api/v2/agents/p1/sessions/{session_id}/fork",
        json={"at": _iso(1002.0), "name": "Parent · 分支 10:00"},
    )
    assert response.status_code == 200
    forked = response.json()["session_id"]
    # The session list refreshes off this event, so the fork shows without a
    # reload even though no runtime turn ever announces it.
    assert ("p1", {
        "type": "session.created",
        "project_id": "p1",
        "session_id": forked,
    }) in events


def test_fork_through_keeps_the_selected_assistant_message(tmp_path):
    root = _project(tmp_path, "p1")
    session_id, _ = _session_with_messages(root)

    response = _client().post(
        f"/api/v2/agents/p1/sessions/{session_id}/fork",
        json={"at": _iso(1001.0), "name": "branch",
              "mode": "through", "role": "assistant"},
    )
    assert response.status_code == 200
    body = response.json()
    fork_path = root / SESSIONS_DIR / f"{body['session_id']}.jsonl"
    fork = Session.load(fork_path, root)
    try:
        assert [message["content"] for message in fork.messages] == [
            "first", "answer one"]
    finally:
        fork.close()


def test_fork_through_keeps_the_selected_user_message(tmp_path):
    root = _project(tmp_path, "p1")
    session_id, _ = _session_with_messages(root)

    response = _client().post(
        f"/api/v2/agents/p1/sessions/{session_id}/fork",
        json={"at": _iso(1002.0), "name": "branch",
              "mode": "through", "role": "user"},
    )
    assert response.status_code == 200
    body = response.json()
    fork = Session.load(
        root / SESSIONS_DIR / f"{body['session_id']}.jsonl", root
    )
    try:
        assert [message["content"] for message in fork.messages] == [
            "first", "answer one", "second"]
    finally:
        fork.close()


def test_fork_rejects_an_unknown_timestamp(tmp_path):
    root = _project(tmp_path, "p1")
    session_id, _ = _session_with_messages(root)
    response = _client().post(
        f"/api/v2/agents/p1/sessions/{session_id}/fork",
        json={"at": "1999-01-01T00:00:00", "name": "nope"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "message_not_found"


def test_move_keeps_the_id_and_moves_the_file(tmp_path):
    source = _project(tmp_path, "p1")
    destination = _project(tmp_path, "p2")
    session_id, path = _session_with_messages(source)
    session = Session.load(path, source)
    session.set_native_session("native-1", frozenset({"uuid-1"}))
    session.close()

    response = _client().post(
        f"/api/v2/agents/p1/sessions/{session_id}/move",
        json={"to_project_id": "p2"},
    )
    assert response.status_code == 200
    assert response.json() == {"project_id": "p2", "session_id": session_id}
    assert not path.exists()
    moved_path = destination / SESSIONS_DIR / f"{session_id}.jsonl"
    assert moved_path.is_file()
    moved = Session.load(moved_path, destination)
    try:
        assert moved.native_session_id is None
        assert moved.seen_native_uuids == frozenset()
    finally:
        moved.close()

    same = _client().post(
        f"/api/v2/agents/p2/sessions/{session_id}/move",
        json={"to_project_id": "p2"},
    )
    assert same.status_code == 400
    assert same.json()["detail"] == "same_project"


def test_scope_defaults_to_all_for_scratch_and_roundtrips(tmp_path):
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    registry = load_registry()
    registry.projects["quick-tasks"] = Project(
        id="quick-tasks", name="Quick Tasks", root=scratch_root,
        is_scratch=True)
    save_registry(registry)
    _project(tmp_path, "p1")
    session = Session.create(scratch_root, "test-model")
    session_id = session.session_id
    session.close()
    client = _client()

    assert client.get(
        f"/api/v2/agents/quick-tasks/sessions/{session_id}/scope"
    ).json() == {"mode": "all", "selected_project_ids": []}

    response = client.put(
        f"/api/v2/agents/quick-tasks/sessions/{session_id}/scope",
        json={"mode": "selected", "selected_project_ids": ["p1"]},
    )
    assert response.status_code == 200
    assert response.json() == {
        "mode": "selected", "selected_project_ids": ["p1"]}
    assert client.get(
        f"/api/v2/agents/quick-tasks/sessions/{session_id}/scope"
    ).json() == {"mode": "selected", "selected_project_ids": ["p1"]}

    loaded = Session.load(
        scratch_root / SESSIONS_DIR / f"{session_id}.jsonl", scratch_root)
    try:
        assert loaded.scope == {
            "mode": "selected", "selected_project_ids": ["p1"]}
    finally:
        loaded.close()


def test_scope_is_rejected_outside_scratch_and_for_unknown_projects(tmp_path):
    root = _project(tmp_path, "p1")
    session = Session.create(root, "test-model")
    session_id = session.session_id
    session.close()
    client = _client()

    assert client.put(
        f"/api/v2/agents/p1/sessions/{session_id}/scope",
        json={"mode": "all", "selected_project_ids": []},
    ).status_code == 409

    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    registry = load_registry()
    registry.projects["quick-tasks"] = Project(
        id="quick-tasks", name="Quick Tasks", root=scratch_root,
        is_scratch=True)
    save_registry(registry)
    session = Session.create(scratch_root, "test-model")
    scratch_session_id = session.session_id
    session.close()

    unknown = client.put(
        f"/api/v2/agents/quick-tasks/sessions/{scratch_session_id}/scope",
        json={"mode": "selected", "selected_project_ids": ["missing"]},
    )
    assert unknown.status_code == 422


def test_scope_roots_widen_reads_but_not_writes(tmp_path):
    scratch = _project(tmp_path, "scratch-ws")
    other = _project(tmp_path, "other")
    (other / "shared.txt").write_text("visible", encoding="utf-8")

    registry = _build_registry(scratch, read_roots=(other,))
    read = registry.dispatch(
        "read_file", {"path": str(other / "shared.txt")})
    assert read.ok
    assert "visible" in read.content

    write = registry.get("write_file")
    assert write is not None
    assert other.resolve() not in write.extra_roots
