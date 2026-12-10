# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Project usage aggregation, queue attempt usage, and the queue session mark."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.session import Session
from keeper.task_runner import prepare_task_run
from keeper.tasks import TaskStore
from keeper.web.app import create_app
from keeper.web.queue import queue_snapshot
from keeper.web.usage import project_usage_payload


def _pricing(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / "pricing.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "deepseek": {
                        "deepseek-chat": {
                            "input_per_1m": 1.0,
                            "cached_input_per_1m": 0.1,
                            "cache_write_per_1m": 1.2,
                            "output_per_1m": 2.0,
                            "currency": "USD",
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KEEPER_PRICING_FILE", str(path))


def _record_usage(session: Session) -> None:
    session.record_stat(
        {
            "type": "usage",
            "turn": 1,
            "step": 1,
            "uncachedInputTokens": 100,
            "cacheReadTokens": 50,
            "cacheWriteTokens": 10,
            "outputTokens": 20,
            "sampledSurfaceTokens": 0,
            "provider_id": "deepseek",
            "model": "deepseek-chat",
        }
    )


def test_project_usage_aggregates_buckets_and_cost(tmp_path: Path, monkeypatch) -> None:
    _pricing(monkeypatch, tmp_path)
    project = register_project(tmp_path, project_id="demo")
    session = Session.create(project.root, "deepseek-chat")
    _record_usage(session)
    session.close()

    payload = project_usage_payload(project)

    assert payload["pricing_available"] is True
    assert payload["today"]["total"] == 180
    assert payload["today"]["buckets"] == {
        "uncached_input": 100,
        "cache_read": 50,
        "cache_write": 10,
        "output": 20,
    }
    assert payload["total"]["total"] == 180
    assert payload["cache_hit_rate"] == 50 / 160
    assert payload["by_model"][0]["provider"] == "deepseek"
    assert payload["by_model"][0]["model"] == "deepseek-chat"
    # (100*1 + 50*0.1 + 10*1.2 + 20*2) / 1e6
    cost = payload["today"]["costs"][0]
    assert cost["currency"] == "USD"
    assert abs(cost["amount"] - 0.000157) < 1e-9
    assert payload["today"]["uncosted_tokens"] == 0
    assert payload["days"][-1]["day"] == payload["now"][:10]
    assert payload["days"][-1]["total"] == 180
    assert payload["sessions"][0]["total"] == 180


def test_project_usage_without_pricing_keeps_tokens(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "no-pricing.json"
    monkeypatch.setenv("KEEPER_PRICING_FILE", str(missing))
    project = register_project(tmp_path, project_id="demo")
    session = Session.create(project.root, "unknown-model")
    _record_usage(session)
    session.close()

    payload = project_usage_payload(project)

    assert payload["pricing_available"] is False
    assert payload["today"]["total"] == 180
    assert payload["today"]["costs"] == []
    assert payload["today"]["uncosted_tokens"] == 180


def test_usage_route(tmp_path: Path, monkeypatch) -> None:
    _pricing(monkeypatch, tmp_path)
    project = register_project(tmp_path, project_id="demo")
    session = Session.create(project.root, "deepseek-chat")
    _record_usage(session)
    session.close()

    client = TestClient(create_app())
    response = client.get(f"/api/v2/projects/{project.id}/usage")

    assert response.status_code == 200
    body = response.json()
    assert body["total"]["total"] == 180
    assert body["today"]["costs"][0]["currency"] == "USD"


def test_queue_session_is_marked_and_named(tmp_path: Path) -> None:
    project = register_project(tmp_path, project_id="demo")
    store = TaskStore.load(project.root)
    task = store.add("整理一下 README 的结构")

    prepared = prepare_task_run(store, task.id, project.root, "deepseek-chat")
    assert prepared.session.origin == "queue"
    assert prepared.session.name == "整理一下 README 的结构"
    _record_usage(prepared.session)
    prepared.session.close()
    store.complete(task.id, summary="done")

    snapshot = queue_snapshot(project.root)
    attempt = snapshot["items"][0]["attempts"][0]
    assert attempt["session_id"] == prepared.session.session_id
    assert attempt["usage"]["total"] == 180
    assert attempt["usage"]["costs"] == []

    client = TestClient(create_app())
    sessions = client.get(f"/api/v2/projects/{project.id}/sessions").json()["sessions"]
    row = next(item for item in sessions if item["session_id"] == prepared.session.session_id)
    assert row["origin"] == "queue"
    assert row["name"] == "整理一下 README 的结构"


def test_queue_session_resume_upgrades_old_meta(tmp_path: Path) -> None:
    project = register_project(tmp_path, project_id="demo")
    store = TaskStore.load(project.root)
    task = store.add("继续跑")

    first = prepare_task_run(store, task.id, project.root, "deepseek-chat")
    first.session.close()
    # Simulate a task session written before origin existed.
    path = first.session.path
    lines = path.read_text(encoding="utf-8").splitlines()
    rewritten = []
    for line in lines:
        record = json.loads(line)
        if record.get("type") == "meta":
            record.pop("origin", None)
        rewritten.append(json.dumps(record, ensure_ascii=False))
    path.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    store.mark_incomplete(task.id)

    second = prepare_task_run(store, task.id, project.root, "deepseek-chat")
    assert second.session.origin == "queue"
    second.session.close()
    reloaded = Session.load(path, project.root)
    assert reloaded.origin == "queue"
    reloaded.close()
