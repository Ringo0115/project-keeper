# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M4 僵尸任务巡检：心跳超时收尾、Docker 残留清理、迟到结果不覆盖终态。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("celery")

from sqlalchemy import select  # noqa: E402

from keeper.cloud import db, service, worker_tasks  # noqa: E402
from keeper.cloud.celery_app import TASK_REAP_STALE_TASKS, app  # noqa: E402
from keeper.cloud.config import CloudConfig  # noqa: E402
from keeper.cloud.models import CloudTask, CloudTaskAttempt, CloudTaskLog, TaskStatus  # noqa: E402
from keeper.cloud.runners.docker_runner import DockerRunner  # noqa: E402
from keeper.cloud.schemas import TaskCreateRequest  # noqa: E402
from keeper.cloud.worker_tasks import RunContext  # noqa: E402


@pytest.fixture()
def cloud(tmp_path):
    url = f"sqlite+pysqlite:///{(tmp_path / 'cloud.db').as_posix()}"
    engine = db.create_db_engine(url)
    db.init_db(engine)
    factory = db.create_session_factory(engine)
    config = CloudConfig(
        database_url=url,
        broker_url="memory://",
        token="t",
        workspace_root=str(tmp_path / "ws"),
        heartbeat_timeout_seconds=60,
    )
    yield SimpleNamespace(engine=engine, factory=factory, config=config)
    engine.dispose()


def _create(cloud, *, worker_type="local_dir"):
    request = TaskCreateRequest(
        client_request_id=uuid.uuid4().hex,
        repo_url="https://example.com/a/b.git",
        base_branch="main",
        title="Task",
        prompt="do it",
        worker_type=worker_type,
    )
    with db.session_scope(cloud.factory) as session:
        task, _ = service.create_task(
            session, request, cloud.config, enqueue=lambda task_id: "celery-1"
        )
        return task.id


def _make_active(cloud, task_id, *, heartbeat_age_seconds: float, status=TaskStatus.RUNNING):
    heartbeat = datetime.now(timezone.utc) - timedelta(seconds=heartbeat_age_seconds)
    with db.session_scope(cloud.factory) as session:
        task = session.get(CloudTask, task_id)
        attempt = session.scalar(
            select(CloudTaskAttempt).where(CloudTaskAttempt.task_id == task_id)
        )
        task.status = status
        attempt.status = status
        attempt.started_at = heartbeat
        attempt.heartbeat_at = heartbeat
        return attempt.id


def _snapshot(cloud, task_id):
    with db.session_scope(cloud.factory) as session:
        task = session.get(CloudTask, task_id)
        attempt = session.scalar(
            select(CloudTaskAttempt).where(CloudTaskAttempt.task_id == task_id)
        )
        logs = list(
            session.scalars(
                select(CloudTaskLog)
                .where(CloudTaskLog.task_id == task_id)
                .order_by(CloudTaskLog.id)
            )
        )
        return SimpleNamespace(
            status=task.status,
            error_code=task.error_code,
            error_message=task.error_message,
            attempt_status=attempt.status,
            attempt_ended_at=attempt.ended_at,
            attempt_error=attempt.error_code,
            logs=[(row.stream, row.content) for row in logs],
        )


def test_reap_stale_marks_worker_lost(cloud):
    task_id = _create(cloud)
    _make_active(cloud, task_id, heartbeat_age_seconds=120)

    reaped = worker_tasks.reap_stale(cloud.factory, cloud.config)

    assert reaped == [task_id]
    snapshot = _snapshot(cloud, task_id)
    assert snapshot.status == TaskStatus.FAILED
    assert snapshot.error_code == "WORKER_LOST"
    assert snapshot.attempt_status == TaskStatus.FAILED
    assert snapshot.attempt_error == "WORKER_LOST"
    assert snapshot.attempt_ended_at is not None
    assert any("worker lost" in content for _, content in snapshot.logs)


def test_reap_ignores_fresh_heartbeat_and_terminal_tasks(cloud):
    fresh = _create(cloud)
    _make_active(cloud, fresh, heartbeat_age_seconds=10)

    finished = _create(cloud)
    _make_active(cloud, finished, heartbeat_age_seconds=120, status=TaskStatus.SUCCEEDED)

    assert worker_tasks.reap_stale(cloud.factory, cloud.config) == []
    assert _snapshot(cloud, fresh).status == TaskStatus.RUNNING
    assert _snapshot(cloud, finished).status == TaskStatus.SUCCEEDED


def test_reap_cleans_docker_container(cloud, monkeypatch):
    calls = []
    monkeypatch.setattr(
        DockerRunner,
        "cleanup_orphan",
        lambda task_id, *, workspace_root, docker_bin="docker": calls.append(
            (task_id, str(workspace_root), docker_bin)
        )
        or True,
    )
    task_id = _create(cloud, worker_type="docker")
    _make_active(cloud, task_id, heartbeat_age_seconds=120)

    assert worker_tasks.reap_stale(cloud.factory, cloud.config) == [task_id]
    assert calls == [(task_id, cloud.config.workspace_root, "docker")]


def test_late_finish_does_not_overwrite_worker_lost(cloud):
    task_id = _create(cloud)
    attempt_id = _make_active(cloud, task_id, heartbeat_age_seconds=120)
    worker_tasks.reap_stale(cloud.factory, cloud.config)

    context = RunContext(
        task_id=task_id,
        attempt_id=attempt_id,
        attempt_no=1,
        worker_type="local_dir",
        repo_url="https://example.com/a/b.git",
        base_branch="main",
        target_branch="keeper/task-123456",
        title="Task",
        prompt="do it",
        acceptance_criteria=[],
        extra_instruction=None,
    )
    final = worker_tasks._finish(
        cloud.factory,
        context,
        TaskStatus.SUCCEEDED,
        redact=worker_tasks.Redactor(),
        commit_sha="deadbeef",
        result_summary="should not land",
    )

    assert final == TaskStatus.FAILED
    with db.session_scope(cloud.factory) as session:
        task = session.get(CloudTask, task_id)
        assert task.status == TaskStatus.FAILED
        assert task.error_code == "WORKER_LOST"
        assert task.commit_sha is None
        assert task.result_summary is None


def test_reaper_is_registered_with_beat():
    assert TASK_REAP_STALE_TASKS in app.tasks
    schedule = app.conf.beat_schedule
    assert schedule["keeper-cloud-reap-stale-tasks"]["task"] == TASK_REAP_STALE_TASKS
