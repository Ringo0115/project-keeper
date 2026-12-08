# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web queue API: Orbital-parity fields and the real agents/available list."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.task_runner import prepare_task_run
from keeper.tasks import TaskStore
from keeper.web import sub_agent_setup
from keeper.web.app import create_app
from keeper.web.ws import WebSocketManager


def _client_and_project(tmp_path: Path):
    project = register_project(tmp_path, project_id="demo")
    return TestClient(create_app()), project


def test_queue_post_stores_priority_and_review(tmp_path: Path) -> None:
    client, project = _client_and_project(tmp_path)
    base = f"/api/v2/projects/{project.id}/queue"

    first = client.post(f"{base}/items", json={"content": "先跑"}).json()["item"]
    assert first["priority"] == 0
    assert first["review_before_advance"] is False

    pinned = client.post(
        f"{base}/items",
        json={
            "content": "置顶",
            "priority": 1,
            "review_before_advance": True,
        },
    ).json()["item"]
    assert pinned["priority"] == 1
    assert pinned["review_before_advance"] is True

    # Orbital's insert-at-head rule: the pinned item is the next queued item.
    snapshot = client.get(base).json()
    assert [item["content"] for item in snapshot["items"]] == ["置顶", "先跑"]


def test_queue_patch_updates_priority_and_review(tmp_path: Path) -> None:
    client, project = _client_and_project(tmp_path)
    base = f"/api/v2/projects/{project.id}/queue"
    item = client.post(f"{base}/items", json={"content": "任务"}).json()["item"]

    response = client.patch(
        f"{base}/items/{item['id']}",
        json={"priority": 1, "review_before_advance": True},
    )
    assert response.status_code == 200
    patched = response.json()["item"]
    assert patched["priority"] == 1
    assert patched["review_before_advance"] is True

    snapshot = client.get(base).json()
    assert snapshot["items"][0]["priority"] == 1
    assert snapshot["items"][0]["review_before_advance"] is True


def test_queue_rejects_non_integer_priority(tmp_path: Path) -> None:
    client, project = _client_and_project(tmp_path)
    base = f"/api/v2/projects/{project.id}/queue"

    assert client.post(
        f"{base}/items", json={"content": "任务", "priority": "high"}
    ).status_code == 400
    assert client.post(
        f"{base}/items", json={"content": "任务", "priority": True}
    ).status_code == 400


def test_agents_available_returns_real_install_flags(
    tmp_path: Path, monkeypatch
) -> None:
    def fake_detect_all(*, refresh: bool = False):
        return {
            "claude-code": sub_agent_setup.Detection(
                installed=True, binary_path="claude", version="1.2.3"
            ),
            "codex": sub_agent_setup.Detection(installed=False),
            "pi": sub_agent_setup.Detection(installed=False),
        }

    monkeypatch.setattr(sub_agent_setup, "detect_all", fake_detect_all)
    monkeypatch.setattr(
        sub_agent_setup, "_login_states",
        lambda detections, refresh=False: {
            slug: {"configured": True, "state": "configured", "detail": None}
            for slug, detection in detections.items() if detection.installed
        },
    )
    client, _ = _client_and_project(tmp_path)

    rows = client.get("/api/v2/agents/available").json()
    by_slug = {row["slug"]: row for row in rows}
    assert "built-in" not in by_slug
    assert by_slug["claude-code"]["installed"] is True
    assert by_slug["claude-code"]["version"] == "1.2.3"
    assert by_slug["codex"]["installed"] is False


def test_queue_post_persists_file_refs_and_prepare_uses_them(
    tmp_path: Path,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "note.txt").write_text("hello", encoding="utf-8")

    client, project = _client_and_project(tmp_path)
    base = f"/api/v2/projects/{project.id}/queue"

    response = client.post(
        f"{base}/items",
        json={"content": "带附件", "file_refs": ["uploads/note.txt"]},
    )
    assert response.status_code == 200
    item = response.json()["item"]
    assert item["file_refs"] == ["uploads/note.txt"]

    snapshot = client.get(base).json()
    assert snapshot["items"][0]["file_refs"] == ["uploads/note.txt"]

    store = TaskStore.load(project.root)
    assert store.get(item["id"]).file_refs == ["uploads/note.txt"]

    prepared = prepare_task_run(store, item["id"], project.root, "test-model")
    try:
        assert prepared.message.startswith(
            "<attached_files>\n"
            "- uploads/note.txt (text/plain, 5 B)\n"
            "</attached_files>\n\n"
            f"[task {item['id']}] 带附件"
        )
    finally:
        prepared.session.close()


def test_queue_post_rejects_invalid_file_refs(tmp_path: Path) -> None:
    client, project = _client_and_project(tmp_path)
    base = f"/api/v2/projects/{project.id}/queue"

    for bad in ("uploads/x.txt", ["uploads/x.txt", ""], [1]):
        assert client.post(
            f"{base}/items", json={"content": "任务", "file_refs": bad}
        ).status_code == 400


def test_queue_delete_allows_done_and_rejects_running(
    tmp_path: Path, monkeypatch
) -> None:
    client, project = _client_and_project(tmp_path)
    base = f"/api/v2/projects/{project.id}/queue"
    events: list[dict] = []
    monkeypatch.setattr(
        WebSocketManager,
        "broadcast",
        lambda self, project_id, event: events.append(event),
    )

    store = TaskStore.load(project.root)
    finished = store.add("已完成")
    store.start_attempt(finished.id, None)
    store.complete(finished.id, summary="ok")

    removed = client.delete(f"{base}/items/{finished.id}")
    assert removed.status_code == 200
    assert TaskStore.load(project.root).get(finished.id) is None
    assert any(
        event["type"] == "queue.item_removed"
        and event["item_id"] == finished.id
        for event in events
    )

    running = TaskStore.load(project.root).add("运行中")
    TaskStore.load(project.root).start_attempt(running.id, None)
    blocked = client.delete(f"{base}/items/{running.id}")
    assert blocked.status_code == 409
    assert "running 任务不能删除" in blocked.json()["detail"]
    assert TaskStore.load(project.root).get(running.id) is not None
