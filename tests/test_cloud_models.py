# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M1 数据层：ORM 在 SQLite 内存库建表、读写与约束。

PG 侧验证是集成测试：设置 ``KEEPER_CLOUD_TEST_DATABASE_URL`` 后运行，
例如 ``postgresql+psycopg://keeper:keeper@127.0.0.1:55432/keeper_cloud_test``。
未设置时跳过。
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy import inspect, select  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from keeper.cloud import db, models  # noqa: E402
from keeper.cloud.config import DEFAULT_TASK_TIMEOUT_SECONDS, load_cloud_config  # noqa: E402
from keeper.cloud.models import (  # noqa: E402
    CloudTask,
    CloudTaskAttempt,
    CloudTaskLog,
    LogStream,
    TaskStatus,
)


@pytest.fixture()
def engine():
    eng = db.create_db_engine("sqlite+pysqlite:///:memory:")
    db.init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def factory(engine):
    return db.create_session_factory(engine)


def _new_task(**overrides) -> CloudTask:
    values = {
        "client_request_id": "req-1",
        "owner_user": "alice",
        "repo_url": "https://example.com/acme/app.git",
        "base_branch": "main",
        "target_branch": "keeper/fix-login-3f2a1c",
        "title": "修复登录",
        "prompt": "修复登录失败的问题",
        "acceptance_criteria": ["登录成功", "现有测试全绿"],
    }
    values.update(overrides)
    return CloudTask(**values)


def test_sqlite_create_all_has_three_tables(engine):
    names = set(inspect(engine).get_table_names())
    assert {"cloud_tasks", "cloud_task_attempts", "cloud_task_logs"} <= names


def test_task_defaults_and_json_roundtrip(factory):
    with db.session_scope(factory) as session:
        task = _new_task()
        session.add(task)
        session.flush()
        task_id = task.id

    with db.session_scope(factory) as session:
        loaded = session.get(CloudTask, task_id)
        assert loaded is not None
        assert loaded.status == TaskStatus.QUEUED
        assert loaded.current_attempt == 0
        assert loaded.acceptance_criteria == ["登录成功", "现有测试全绿"]
        assert loaded.created_at is not None
        assert loaded.updated_at is not None
        assert loaded.commit_sha is None
        assert loaded.diff_summary is None
        assert len(loaded.id) == 36


def test_client_request_id_is_unique(factory):
    with db.session_scope(factory) as session:
        session.add(_new_task())

    with pytest.raises(IntegrityError):
        with db.session_scope(factory) as session:
            session.add(_new_task(prompt="另一个请求"))
            session.flush()


def test_attempt_and_log_children(factory):
    with db.session_scope(factory) as session:
        task = _new_task()
        session.add(task)
        session.flush()
        attempt = CloudTaskAttempt(
            task_id=task.id,
            attempt_no=1,
            status=TaskStatus.RUNNING,
            worker_host="worker-1",
        )
        session.add(attempt)
        session.flush()
        session.add_all(
            [
                CloudTaskLog(task_id=task.id, attempt_no=1, stream=LogStream.SYSTEM, content="start"),
                CloudTaskLog(task_id=task.id, attempt_no=1, stream=LogStream.STDOUT, content="hello"),
                CloudTaskLog(task_id=task.id, attempt_no=1, stream=LogStream.STDERR, content="warn"),
            ]
        )
        task_id = task.id

    with db.session_scope(factory) as session:
        task = session.get(CloudTask, task_id)
        assert [a.attempt_no for a in task.attempts] == [1]
        logs = session.scalars(
            select(CloudTaskLog)
            .where(CloudTaskLog.task_id == task_id)
            .order_by(CloudTaskLog.id)
        ).all()
        assert [log.stream for log in logs] == [
            LogStream.SYSTEM,
            LogStream.STDOUT,
            LogStream.STDERR,
        ]
        # 增量游标：只取 id 大于上一页最后一条的记录。
        after_id = logs[0].id
        tail = session.scalars(
            select(CloudTaskLog)
            .where(CloudTaskLog.task_id == task_id, CloudTaskLog.id > after_id)
            .order_by(CloudTaskLog.id)
        ).all()
        assert [log.content for log in tail] == ["hello", "warn"]


def test_attempt_number_unique_per_task(factory):
    with db.session_scope(factory) as session:
        task = _new_task()
        session.add(task)
        session.flush()
        task_id = task.id
        session.add(CloudTaskAttempt(task_id=task_id, attempt_no=1))

    with pytest.raises(IntegrityError):
        with db.session_scope(factory) as session:
            session.add(CloudTaskAttempt(task_id=task_id, attempt_no=1))
            session.flush()


def test_delete_task_cascades_children(factory):
    with db.session_scope(factory) as session:
        task = _new_task()
        session.add(task)
        session.flush()
        task_id = task.id
        session.add(CloudTaskAttempt(task_id=task_id, attempt_no=1))
        session.add(CloudTaskLog(task_id=task_id, attempt_no=1, content="x"))

    with db.session_scope(factory) as session:
        task = session.get(CloudTask, task_id)
        session.delete(task)

    with db.session_scope(factory) as session:
        assert session.get(CloudTask, task_id) is None
        assert session.scalar(
            select(CloudTaskAttempt).where(CloudTaskAttempt.task_id == task_id)
        ) is None
        assert session.scalar(select(CloudTaskLog).where(CloudTaskLog.task_id == task_id)) is None


def test_config_reads_environment_overrides():
    config = load_cloud_config(
        {
            "KEEPER_CLOUD_DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "KEEPER_CLOUD_TOKEN": "secret",
            "KEEPER_CLOUD_TASK_TIMEOUT": "90",
            "KEEPER_CLOUD_HEARTBEAT_TIMEOUT": "15",
            "KEEPER_CLOUD_WORKSPACE_ROOT": "D:/workspace",
            "KEEPER_CLOUD_WORKER_TYPE": "local_dir",
            "KEEPER_CLOUD_LOG_PAGE_SIZE": "50",
            "KEEPER_CLOUD_BRANCH_PREFIX": "cloud/",
        }
    )
    assert config.database_url == "sqlite+pysqlite:///:memory:"
    assert config.token == "secret"
    assert config.task_timeout_seconds == 90
    assert config.heartbeat_timeout_seconds == 15
    assert config.workspace_root == "D:/workspace"
    assert config.worker_type == "local_dir"
    assert config.log_page_size == 50
    assert config.result_branch_prefix == "cloud/"


def test_config_falls_back_on_invalid_int():
    config = load_cloud_config({"KEEPER_CLOUD_TASK_TIMEOUT": "not-a-number"})
    assert config.task_timeout_seconds == DEFAULT_TASK_TIMEOUT_SECONDS


PG_URL = os.environ.get("KEEPER_CLOUD_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not PG_URL, reason="set KEEPER_CLOUD_TEST_DATABASE_URL to run on PostgreSQL")
def test_postgres_create_all_and_jsonb():
    assert PG_URL.startswith("postgresql")
    engine = db.create_db_engine(PG_URL)
    try:
        models.Base.metadata.drop_all(engine)
        db.init_db(engine)
        names = set(inspect(engine).get_table_names())
        assert {"cloud_tasks", "cloud_task_attempts", "cloud_task_logs"} <= names
        # 确认 JSONB 真正生效，而不是退化成了 JSON。
        column = inspect(engine).get_columns("cloud_tasks")
        by_name = {c["name"]: c for c in column}
        assert "JSONB" in str(by_name["acceptance_criteria"]["type"]).upper()
        pk = inspect(engine).get_pk_constraint("cloud_tasks")
        assert pk["constrained_columns"] == ["id"]
    finally:
        models.Base.metadata.drop_all(engine)
        engine.dispose()
