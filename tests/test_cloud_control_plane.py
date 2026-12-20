# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M2 控制面：鉴权、5 个 REST 接口、幂等、状态机、日志游标、错误码。

全部用 SQLite 内存库 + 假 Celery，不接触真实 Broker。
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from keeper.cloud import api, db, service  # noqa: E402
from keeper.cloud.config import CloudConfig, load_cloud_config  # noqa: E402
from keeper.cloud.models import (  # noqa: E402
    CloudTask,
    CloudTaskLog,
    TaskStatus,
)
from keeper.cloud.schemas import TaskCreateRequest  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}


def _payload(**overrides) -> dict:
    values = {
        "client_request_id": "req-001",
        "owner_user": "alice",
        "repo_url": "https://example.com/acme/app.git",
        "base_branch": "main",
        "title": "Fix login",
        "prompt": "修复登录失败",
        "acceptance_criteria": ["登录成功", "测试全绿"],
        "worker_type": "docker",
    }
    values.update(overrides)
    return values


@pytest.fixture()
def ctx(monkeypatch):
    engine = db.create_db_engine("sqlite+pysqlite:///:memory:")
    db.init_db(engine)
    factory = db.create_session_factory(engine)
    config = CloudConfig(
        database_url="sqlite+pysqlite:///:memory:",
        broker_url="memory://",
        token="test-token",
    )
    calls = {"enqueued": [], "revoked": []}

    def fake_enqueue(task_id: str) -> str:
        calls["enqueued"].append(task_id)
        return f"celery-{len(calls['enqueued'])}"

    monkeypatch.setattr(service, "enqueue_cloud_task", fake_enqueue)
    monkeypatch.setattr(service, "revoke_cloud_task", calls["revoked"].append)

    app = api.create_app(config=config, session_factory=factory)
    yield SimpleNamespace(
        app=app,
        client=TestClient(app),
        factory=factory,
        config=config,
        calls=calls,
    )
    engine.dispose()


def _create(client: TestClient, **overrides):
    return client.post("/api/v1/tasks", json=_payload(**overrides), headers=AUTH)


# ---------------------------------------------------------------- health / auth


def test_healthz_needs_no_auth(ctx):
    response = ctx.client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_api_requires_bearer_token(ctx):
    response = ctx.client.get("/api/v1/tasks/does-not-exist")
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"

    bad = ctx.client.get(
        "/api/v1/tasks/does-not-exist", headers={"Authorization": "Bearer wrong"}
    )
    assert bad.status_code == 401
    assert bad.json()["code"] == "UNAUTHORIZED"


def test_missing_server_token_rejects_everything():
    engine = db.create_db_engine("sqlite+pysqlite:///:memory:")
    db.init_db(engine)
    factory = db.create_session_factory(engine)
    app = api.create_app(config=CloudConfig(token=""), session_factory=factory)
    client = TestClient(app)
    response = client.get("/healthz")
    assert response.status_code == 200
    response = client.get("/api/v1/tasks/x", headers={"Authorization": "Bearer anything"})
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"
    engine.dispose()


# ---------------------------------------------------------------------- create


def test_create_task_201_and_branch_naming(ctx):
    response = _create(ctx.client)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == TaskStatus.QUEUED
    assert data["current_attempt"] == 1
    assert data["owner_user"] == "alice"
    assert data["acceptance_criteria"] == ["登录成功", "测试全绿"]
    assert re.fullmatch(r"keeper/fix-login-[0-9a-f]{6}", data["target_branch"])
    assert len(data["attempts"]) == 1
    attempt = data["attempts"][0]
    assert attempt["attempt_no"] == 1
    assert attempt["status"] == TaskStatus.QUEUED
    assert ctx.calls["enqueued"] == [data["id"]]


def test_create_is_idempotent_on_client_request_id(ctx):
    first = _create(ctx.client)
    assert first.status_code == 201
    second = _create(ctx.client, title="Changed title", prompt="changed")
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["title"] == "Fix login"
    assert len(ctx.calls["enqueued"]) == 1


def test_create_validation_error_format(ctx):
    response = ctx.client.post(
        "/api/v1/tasks",
        json={"client_request_id": "req-x", "repo_url": "https://e/x.git"},
        headers=AUTH,
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["message"]


def test_create_rejects_unknown_worker_type(ctx):
    response = _create(ctx.client, worker_type="shell")
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_create_rejects_local_dir_runner(ctx):
    response = _create(ctx.client, worker_type="local_dir")
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_broker_failure_marks_task_failed_without_leaking_credentials(ctx, monkeypatch):
    secret = "amqp://keeper:supersecret@rabbitmq:5672//"

    def broken_enqueue(task_id: str) -> str:
        raise RuntimeError(secret)

    monkeypatch.setattr(service, "enqueue_cloud_task", broken_enqueue)
    response = _create(ctx.client, client_request_id="req-broker")
    assert response.status_code == 503
    assert response.json()["code"] == "BROKER_UNAVAILABLE"
    assert secret not in response.text
    assert "supersecret" not in response.text

    with db.session_scope(ctx.factory) as session:
        task = session.query(CloudTask).filter_by(client_request_id="req-broker").one()
        assert task.status == TaskStatus.FAILED
        assert task.error_code == "BROKER_UNAVAILABLE"
        assert "supersecret" not in (task.error_message or "")


# ------------------------------------------------------------------------- get


def test_get_task_detail_and_404(ctx):
    task_id = _create(ctx.client).json()["id"]
    response = ctx.client.get(f"/api/v1/tasks/{task_id}", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["id"] == task_id
    assert response.json()["target_branch"].startswith("keeper/")

    missing = ctx.client.get("/api/v1/tasks/nope", headers=AUTH)
    assert missing.status_code == 404
    assert missing.json()["code"] == "TASK_NOT_FOUND"


# ------------------------------------------------------------------------ logs


def test_logs_incremental_cursor(ctx):
    task_id = _create(ctx.client).json()["id"]
    with db.session_scope(ctx.factory) as session:
        for index in range(3):
            session.add(
                CloudTaskLog(
                    task_id=task_id,
                    attempt_no=1,
                    stream="stdout",
                    content=f"line-{index}",
                )
            )

    first = ctx.client.get(
        f"/api/v1/tasks/{task_id}/logs", params={"after_id": 0, "limit": 2}, headers=AUTH
    )
    assert first.status_code == 200
    page = first.json()
    assert [log["content"] for log in page["logs"]] == ["line-0", "line-1"]
    assert page["has_more"] is True
    assert page["next_after_id"] == page["logs"][-1]["id"]

    second = ctx.client.get(
        f"/api/v1/tasks/{task_id}/logs",
        params={"after_id": page["next_after_id"], "limit": 2},
        headers=AUTH,
    )
    rest = second.json()
    assert [log["content"] for log in rest["logs"]] == ["line-2"]
    assert rest["has_more"] is False
    assert rest["next_after_id"] == rest["logs"][-1]["id"]

    empty = ctx.client.get(
        f"/api/v1/tasks/{task_id}/logs",
        params={"after_id": rest["next_after_id"]},
        headers=AUTH,
    ).json()
    assert empty["logs"] == []
    assert empty["has_more"] is False
    assert empty["next_after_id"] == rest["next_after_id"]


def test_logs_for_missing_task_404(ctx):
    response = ctx.client.get("/api/v1/tasks/missing/logs", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"


# ----------------------------------------------------------------------- retry


def test_retry_terminal_task_creates_new_attempt(ctx):
    created = _create(ctx.client).json()
    task_id = created["id"]
    with db.session_scope(ctx.factory) as session:
        task = session.get(CloudTask, task_id)
        task.status = TaskStatus.SUCCEEDED
        task.commit_sha = "abc123"
        task.result_summary = "old result"

    response = ctx.client.post(
        f"/api/v1/tasks/{task_id}/retry",
        json={"extra_instruction": "补充单元测试"},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == TaskStatus.QUEUED
    assert data["current_attempt"] == 2
    assert data["target_branch"] == created["target_branch"]
    assert data["commit_sha"] is None
    assert data["result_summary"] is None
    assert [a["attempt_no"] for a in data["attempts"]] == [1, 2]
    assert data["attempts"][1]["extra_instruction"] == "补充单元测试"
    assert len(ctx.calls["enqueued"]) == 2


def test_retry_non_terminal_conflicts(ctx):
    task_id = _create(ctx.client).json()["id"]
    response = ctx.client.post(f"/api/v1/tasks/{task_id}/retry", headers=AUTH)
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE_TRANSITION"


def test_retry_missing_task_404(ctx):
    response = ctx.client.post("/api/v1/tasks/missing/retry", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"


# ---------------------------------------------------------------------- cancel


def test_cancel_queued_task_and_revoke(ctx):
    task_id = _create(ctx.client).json()["id"]
    response = ctx.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == TaskStatus.CANCELLED
    assert data["attempts"][0]["status"] == TaskStatus.CANCELLED
    assert ctx.calls["revoked"] == ["celery-1"]


def test_cancel_terminal_conflicts(ctx):
    task_id = _create(ctx.client).json()["id"]
    assert ctx.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH).status_code == 200
    again = ctx.client.post(f"/api/v1/tasks/{task_id}/cancel", headers=AUTH)
    assert again.status_code == 409
    assert again.json()["code"] == "INVALID_STATE_TRANSITION"


# ------------------------------------------------------------- state machine


@pytest.mark.parametrize(
    ("source", "target", "allowed"),
    [
        (TaskStatus.QUEUED, TaskStatus.PREPARING, True),
        (TaskStatus.QUEUED, TaskStatus.CANCELLED, True),
        (TaskStatus.QUEUED, TaskStatus.FAILED, True),
        (TaskStatus.PREPARING, TaskStatus.RUNNING, True),
        (TaskStatus.RUNNING, TaskStatus.PUSHING, True),
        (TaskStatus.PUSHING, TaskStatus.SUCCEEDED, True),
        (TaskStatus.PUSHING, TaskStatus.FAILED, True),
        (TaskStatus.QUEUED, TaskStatus.RUNNING, False),
        (TaskStatus.RUNNING, TaskStatus.SUCCEEDED, False),
        (TaskStatus.SUCCEEDED, TaskStatus.QUEUED, False),
        (TaskStatus.FAILED, TaskStatus.PUSHING, False),
    ],
)
def test_state_machine_table(source, target, allowed):
    task = CloudTask(status=source)
    if allowed:
        service.transition(task, target)
        assert task.status == target
    else:
        with pytest.raises(service.InvalidStateTransition):
            service.transition(task, target)
        assert task.status == source


# ----------------------------------------------------------- branch / config


def test_slugify_handles_ascii_and_chinese():
    assert service.slugify("Fix Login Page!") == "fix-login-page"
    assert service.slugify("修复登录") == "task"
    assert service.slugify("!!!") == "task"
    assert len(service.slugify("a" * 100)) == 40


def test_build_target_branch_single_and_multi_user():
    task_id = "3f2a1c9e-8b7d-4c55-9a10-2d6e4f8b1a20"
    single = CloudConfig()
    assert (
        service.build_target_branch(
            title="Fix login", task_id=task_id, config=single, owner_user="alice"
        )
        == "keeper/fix-login-8b1a20"
    )

    multi = CloudConfig(multi_user=True)
    assert (
        service.build_target_branch(
            title="Fix login", task_id=task_id, config=multi, owner_user="alice"
        )
        == "alice/keeper/fix-login-8b1a20"
    )
    assert (
        service.build_target_branch(
            title="Fix login", task_id=task_id, config=multi, owner_user="张三"
        )
        == "user/keeper/fix-login-8b1a20"
    )


def test_config_multi_user_flag():
    assert load_cloud_config({}).multi_user is False
    assert load_cloud_config({"KEEPER_CLOUD_MULTI_USER": "1"}).multi_user is True
    assert load_cloud_config({"KEEPER_CLOUD_MULTI_USER": "false"}).multi_user is False


def test_config_docker_network():
    assert load_cloud_config({}).docker_network == "bridge"
    assert (
        load_cloud_config({"KEEPER_CLOUD_DOCKER_NETWORK": "none"}).docker_network
        == "none"
    )


def test_config_docker_hardening():
    defaults = load_cloud_config({})
    assert defaults.docker_user == "1000:1000"
    assert defaults.docker_read_only is True
    assert defaults.docker_memory == "4g"
    assert defaults.docker_cpus == "2"
    assert defaults.docker_pids_limit == 512
    assert defaults.llm_proxy_url == ""
    assert (
        load_cloud_config(
            {"KEEPER_CLOUD_LLM_PROXY_URL": "http://llm-proxy:8787/"}
        ).llm_proxy_url
        == "http://llm-proxy:8787"
    )
    assert defaults.egress_proxy_url == ""
    assert (
        load_cloud_config(
            {"KEEPER_CLOUD_EGRESS_PROXY_URL": "http://egress-proxy:8888/"}
        ).egress_proxy_url
        == "http://egress-proxy:8888"
    )

    custom = load_cloud_config(
        {
            "KEEPER_CLOUD_DOCKER_USER": "2000:2000",
            "KEEPER_CLOUD_DOCKER_READ_ONLY": "0",
            "KEEPER_CLOUD_DOCKER_MEMORY": "2g",
            "KEEPER_CLOUD_DOCKER_CPUS": "1.5",
            "KEEPER_CLOUD_DOCKER_PIDS_LIMIT": "256",
        }
    )
    assert custom.docker_user == "2000:2000"
    assert custom.docker_read_only is False
    assert custom.docker_memory == "2g"
    assert custom.docker_cpus == "1.5"
    assert custom.docker_pids_limit == 256


# ---------------------------------------------------------------- service API


def test_task_create_request_schema_defaults():
    request = TaskCreateRequest(
        client_request_id="r",
        repo_url="https://e/x.git",
        base_branch="main",
        prompt="do it",
    )
    assert request.owner_user == ""
    assert request.title == ""
    assert request.acceptance_criteria == []
    assert request.worker_type == "docker"
