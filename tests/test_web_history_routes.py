# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""HTTP contract of /api/v2/projects/{id}/files/history/*."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from keeper.history import set_active
from keeper.history.service import HistoryService
from keeper.projects import register_project
from keeper.web.app import create_app


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _setup(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    register_project(root, project_id="p1", name="P1")

    app = create_app()
    service = HistoryService(watch=False)
    service.sync_projects()
    service.reconcile_now("p1", "baseline")
    set_active(service)
    client = TestClient(app, client=("127.0.0.1", 50000))
    return root, service, client


def _teardown() -> None:
    set_active(None)


def test_status_list_turn_and_restore(tmp_path: Path) -> None:
    root, service, client = _setup(tmp_path)
    try:
        status = client.get("/api/v2/projects/p1/files/history/status").json()
        assert status["status"] == "watching"
        assert status["has_changes"] is False

        start = time.time()
        sessions = root / ".agent" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "s1.jsonl").write_text(
            json.dumps({
                "type": "message", "ts": start, "id": "m1",
                "parent_id": None,
                "message": {"role": "user", "content": "go"},
            }) + "\n",
            encoding="utf-8",
        )
        proj = service.projects["p1"]
        service._active["p1"] = {("s1", "manager"): start}
        (root / "a.txt").write_text("one\nTWO\n", encoding="utf-8")
        service.note_event("p1", "a.txt")
        service._flush(proj)

        listed = client.get(
            "/api/v2/projects/p1/files/history", params={"path": "a.txt"}
        ).json()
        assert [v["kind"] for v in listed["versions"]] == ["modify", "baseline"]
        current = listed["versions"][0]

        turn = client.get(
            "/api/v2/projects/p1/files/history/turn",
            params={"session_id": "s1", "from_ts": _iso(start)},
        ).json()
        assert turn["files"][0]["path"] == "a.txt"
        assert turn["files"][0]["kind"] == "modify"

        view = client.get(
            "/api/v2/projects/p1/files/history/view",
            params={"path": "a.txt", "version": current["v"]},
        ).json()
        assert any(line["op"] == "add" and line["text"] == "TWO"
                   for line in view["lines"])

        preview = client.get(
            "/api/v2/projects/p1/files/history/at",
            params={"session_id": "s1", "at": _iso(start), "mode": "before"},
        ).json()
        item = next(f for f in preview["files"] if f["path"] == "a.txt")

        service._active.pop("p1")
        restored = client.post(
            "/api/v2/projects/p1/files/history/restore",
            json={"items": [{
                "path": "a.txt", "sha": item["before_sha"],
                "expect_sha": item["current_sha"],
            }]},
        ).json()
        assert restored["results"][0]["status"] == "ok"
        assert (root / "a.txt").read_text(encoding="utf-8") == "one\n"
        assert hashlib.sha256((root / "a.txt").read_bytes()).hexdigest() == \
            item["before_sha"]
    finally:
        _teardown()


def test_restore_is_rejected_while_a_turn_runs(tmp_path: Path) -> None:
    root, service, client = _setup(tmp_path)
    try:
        service._active["p1"] = {("s1", "manager"): time.time()}
        response = client.post(
            "/api/v2/projects/p1/files/history/restore",
            json={"items": [{"path": "a.txt", "sha": None,
                             "expect_sha": None}]},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "session_running"
    finally:
        _teardown()
