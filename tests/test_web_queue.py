"""Web queue API: Orbital-parity fields and the real agents/available list."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.web import sub_agent_setup
from keeper.web.app import create_app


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
