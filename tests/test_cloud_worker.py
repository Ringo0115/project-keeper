# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M3 Worker：本地裸仓库端到端（clone → Agent → commit/push → 清理）。

不调用真实 LLM：Agent 命令由测试注入；Git 与工作区都是真实进程 / 真实目录。
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("celery")

from sqlalchemy import select  # noqa: E402

from keeper.cloud import db, service, worker_tasks  # noqa: E402
from keeper.cloud.config import CloudConfig  # noqa: E402
from keeper.cloud.models import (  # noqa: E402
    CloudTask,
    CloudTaskAttempt,
    CloudTaskLog,
    TaskStatus,
)
from keeper.cloud.runners.base import RunnerError  # noqa: E402
from keeper.cloud.runners.local_dir import LocalDirRunner  # noqa: E402
from keeper.cloud.schemas import TaskCreateRequest  # noqa: E402
from keeper.cloud.worker_tasks import Redactor, build_agent_prompt  # noqa: E402


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


@pytest.fixture()
def repo(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-b", "main")
    _git(source, "config", "user.name", "Test")
    _git(source, "config", "user.email", "test@example.com")
    (source / "README.md").write_text("hello\n", encoding="utf-8")
    _git(source, "add", "-A")
    _git(source, "commit", "-m", "init")
    bare = tmp_path / "remote.git"
    _git(tmp_path, "clone", "--bare", str(source), str(bare))
    return SimpleNamespace(source=source, bare=bare, url=str(bare))


@pytest.fixture()
def cloud(tmp_path):
    db_path = tmp_path / "cloud.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    engine = db.create_db_engine(url)
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    db.init_db(engine)
    factory = db.create_session_factory(engine)
    config = CloudConfig(
        database_url=url,
        broker_url="memory://",
        token="test-token",
        workspace_root=str(tmp_path / "workspaces"),
        task_timeout_seconds=60,
    )
    yield SimpleNamespace(
        engine=engine,
        factory=factory,
        config=config,
        workspaces=Path(config.workspace_root),
    )
    engine.dispose()


def _create_task(
    cloud,
    repo_url: str,
    *,
    worker_type: str = "docker",
    title: str = "Add hello",
    prompt: str = "创建 hello.txt",
    criteria: list[str] | None = None,
) -> SimpleNamespace:
    request = TaskCreateRequest(
        client_request_id=uuid.uuid4().hex,
        repo_url=repo_url,
        base_branch="main",
        title=title,
        prompt=prompt,
        acceptance_criteria=criteria or ["hello.txt 存在"],
        worker_type=worker_type,
    )
    with db.session_scope(cloud.factory) as session:
        task, _ = service.create_task(
            session, request, cloud.config, enqueue=lambda task_id: "celery-test"
        )
        return SimpleNamespace(id=task.id, target_branch=task.target_branch)


def _run(cloud, task_id, builder, runner=None) -> str:
    return worker_tasks.run_cloud_task(
        task_id,
        session_factory=cloud.factory,
        config=cloud.config,
        runner=runner or LocalDirRunner(cloud.workspaces),
        agent_command_builder=builder,
    )


def _snapshot(cloud, task_id):
    with db.session_scope(cloud.factory) as session:
        task = session.get(CloudTask, task_id)
        attempts = list(
            session.scalars(
                select(CloudTaskAttempt)
                .where(CloudTaskAttempt.task_id == task_id)
                .order_by(CloudTaskAttempt.attempt_no)
            )
        )
        return SimpleNamespace(
            status=task.status,
            commit_sha=task.commit_sha,
            diff_summary=task.diff_summary,
            result_summary=task.result_summary,
            error_code=task.error_code,
            error_message=task.error_message,
            target_branch=task.target_branch,
            attempts=[
                SimpleNamespace(
                    status=attempt.status,
                    exit_code=attempt.exit_code,
                    error_code=attempt.error_code,
                    started_at=attempt.started_at,
                    ended_at=attempt.ended_at,
                    heartbeat_at=attempt.heartbeat_at,
                )
                for attempt in attempts
            ],
        )


def _logs(cloud, task_id) -> list[tuple[str, str]]:
    with db.session_scope(cloud.factory) as session:
        rows = session.scalars(
            select(CloudTaskLog)
            .where(CloudTaskLog.task_id == task_id)
            .order_by(CloudTaskLog.id)
        )
        return [(row.stream, row.content) for row in rows]


def _branch_sha(bare: Path, branch: str) -> str | None:
    result = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _write_hello(workspace, prompt):
    return [
        sys.executable,
        "-c",
        "from pathlib import Path; Path('hello.txt').write_text('hi', encoding='utf-8'); print('agent done')",
    ]


# ------------------------------------------------------------------ happy path


def test_worker_end_to_end_clone_agent_push_cleanup(cloud, repo):
    task = _create_task(cloud, repo.url)
    final = _run(cloud, task.id, _write_hello)

    assert final == TaskStatus.SUCCEEDED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.status == TaskStatus.SUCCEEDED
    assert snapshot.commit_sha
    assert snapshot.diff_summary["files_changed"] == 1
    assert snapshot.diff_summary["files"] == ["hello.txt"]
    assert snapshot.attempts[0].status == TaskStatus.SUCCEEDED
    assert snapshot.attempts[0].exit_code == 0
    assert snapshot.attempts[0].heartbeat_at is not None

    # 分支真的推到了远端，且指向任务 commit。
    assert _branch_sha(repo.bare, snapshot.target_branch) == snapshot.commit_sha
    message = _git(
        repo.bare, "log", "-1", "--format=%s", snapshot.commit_sha
    ).stdout.strip()
    assert message == "keeper: Add hello"

    # 日志完整落库。
    logs = _logs(cloud, task.id)
    joined = "\n".join(content for _, content in logs)
    assert "preparing workspace" in joined
    assert "agent started" in joined
    assert "agent done" in joined
    assert f"pushed {snapshot.commit_sha[:12]}" in joined
    assert "task finished: succeeded" in joined
    assert "cleaning workspace" in joined

    # 工作区被清理。
    assert list(cloud.workspaces.iterdir()) == []


def test_worker_no_changes_succeeds_without_branch(cloud, repo):
    task = _create_task(cloud, repo.url, title="Noop", prompt="什么也不改")
    final = _run(
        cloud,
        task.id,
        lambda workspace, prompt: [sys.executable, "-c", "print('nothing')"],
    )

    assert final == TaskStatus.SUCCEEDED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.commit_sha is None
    assert snapshot.diff_summary["files_changed"] == 0
    assert snapshot.result_summary == "no code changes"
    assert _branch_sha(repo.bare, snapshot.target_branch) is None
    assert list(cloud.workspaces.iterdir()) == []


# -------------------------------------------------------------------- failures


def test_worker_clone_failure_marks_git_clone_failed_and_cleans(cloud, tmp_path):
    task = _create_task(cloud, str(tmp_path / "missing.git"))
    final = _run(cloud, task.id, _write_hello)

    assert final == TaskStatus.FAILED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.error_code == "GIT_CLONE_FAILED"
    assert snapshot.attempts[0].status == TaskStatus.FAILED
    assert list(cloud.workspaces.iterdir()) == []


def test_worker_agent_failure_marks_agent_execution_failed(cloud, repo):
    task = _create_task(cloud, repo.url)
    final = _run(
        cloud,
        task.id,
        lambda workspace, prompt: [
            sys.executable,
            "-c",
            "import sys; print('boom'); sys.exit(3)",
        ],
    )

    assert final == TaskStatus.FAILED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.error_code == "AGENT_EXECUTION_FAILED"
    assert snapshot.attempts[0].exit_code == 3
    assert list(cloud.workspaces.iterdir()) == []


def test_worker_timeout_marks_task_timeout(cloud, repo):
    cloud.config = CloudConfig(
        database_url=cloud.config.database_url,
        broker_url="memory://",
        token="test-token",
        workspace_root=str(cloud.workspaces),
        task_timeout_seconds=1,
    )
    task = _create_task(cloud, repo.url)
    started = time.monotonic()
    final = _run(
        cloud,
        task.id,
        lambda workspace, prompt: [
            sys.executable,
            "-c",
            "import time; time.sleep(10)",
        ],
    )
    elapsed = time.monotonic() - started

    assert final == TaskStatus.FAILED
    assert _snapshot(cloud, task.id).error_code == "TASK_TIMEOUT"
    assert elapsed < 15
    assert list(cloud.workspaces.iterdir()) == []


def test_worker_push_failure_marks_git_push_failed(cloud, repo):
    class FailingPushRunner(LocalDirRunner):
        def git(self, workspace, args, *, timeout_seconds=300):
            if args and args[0] == "push":
                raise RunnerError("remote rejected push")
            return super().git(workspace, args, timeout_seconds=timeout_seconds)

    task = _create_task(cloud, repo.url)
    final = _run(cloud, task.id, _write_hello, runner=FailingPushRunner(cloud.workspaces))

    assert final == TaskStatus.FAILED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.error_code == "GIT_PUSH_FAILED"
    assert snapshot.commit_sha is None
    assert list(cloud.workspaces.iterdir()) == []


def test_worker_cancel_stops_agent_and_cleans(cloud, repo):
    task = _create_task(cloud, repo.url)
    result: dict[str, str] = {}

    def run():
        result["final"] = _run(
            cloud,
            task.id,
            lambda workspace, prompt: [
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
            ],
        )

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(1.2)
    with db.session_scope(cloud.factory) as session:
        session.get(CloudTask, task.id).status = TaskStatus.CANCELLED
    thread.join(timeout=30)

    assert result["final"] == TaskStatus.CANCELLED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.status == TaskStatus.CANCELLED
    assert snapshot.attempts[0].status == TaskStatus.CANCELLED
    assert list(cloud.workspaces.iterdir()) == []


# ------------------------------------------------------------------- security


def test_logs_redact_api_keys(cloud, repo, monkeypatch):
    secret = "sk-supersecret1234567890abcd"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    task = _create_task(cloud, repo.url)
    final = _run(
        cloud,
        task.id,
        lambda workspace, prompt: [
            sys.executable,
            "-c",
            "import os; print(os.environ['OPENAI_API_KEY'])",
        ],
    )

    assert final == TaskStatus.SUCCEEDED
    joined = "\n".join(content for _, content in _logs(cloud, task.id))
    assert secret not in joined
    assert "***" in joined


def test_redactor_scrubs_url_credentials_and_bearer_tokens():
    redact = Redactor(extra_secrets=[])
    text = (
        "clone https://alice:token123@github.com/acme/app.git "
        "Authorization: Bearer abc.def.ghi"
    )
    cleaned = redact(text)
    assert "alice:token123" not in cleaned
    assert "abc.def.ghi" not in cleaned
    assert "https://***@github.com/acme/app.git" in cleaned


# ---------------------------------------------------------------------- prompt


def test_agent_prompt_contains_task_criteria_and_extra_instruction():
    context = worker_tasks.RunContext(
        task_id="t",
        attempt_id=1,
        attempt_no=2,
        worker_type="docker",
        repo_url="https://example.com/a/b.git",
        base_branch="main",
        target_branch="keeper/x-123456",
        title="Fix login",
        prompt="修复登录",
        acceptance_criteria=["登录成功", "测试全绿"],
        extra_instruction="补充单元测试",
    )
    prompt = build_agent_prompt(context)
    assert "修复登录" in prompt
    assert "登录成功" in prompt
    assert "补充单元测试" in prompt
    assert "不要执行 git commit" in prompt


# ------------------------------------------------------------- model config


def test_worker_injects_saved_model_config_env_into_agent(cloud, repo):
    import json

    from keeper.cloud import model_config

    with db.session_scope(cloud.factory) as session:
        model_config.update_model_config(
            session,
            {
                "provider": "anthropic",
                "base_url": "https://upstream.example/api",
                "api_key": "sk-cloud-secret-9876",
                "model": "cloud-model-x",
                "max_tokens": 4096,
                "max_steps": 12,
                "context_window": 200000,
                "reasoning_effort": "high",
            },
            env={},
        )
    task = _create_task(cloud, repo.url)
    keys = [
        "KEEPER_PROVIDER",
        "KEEPER_MODEL",
        "KEEPER_MAX_TOKENS",
        "KEEPER_MAX_STEPS",
        "KEEPER_CONTEXT_WINDOW",
        "KEEPER_REASONING_EFFORT",
    ]
    script = (
        "import os,json;"
        f"print('ENVJSON:' + json.dumps({{k: os.environ.get(k) for k in {keys!r}}}))"
    )
    final = _run(cloud, task.id, lambda workspace, prompt: [sys.executable, "-c", script])
    assert final == TaskStatus.SUCCEEDED
    joined = "\n".join(content for _, content in _logs(cloud, task.id))
    line = next(line for line in joined.splitlines() if line.startswith("ENVJSON:"))
    payload = json.loads(line[len("ENVJSON:"):])
    assert payload == {
        "KEEPER_PROVIDER": "anthropic",
        "KEEPER_MODEL": "cloud-model-x",
        "KEEPER_MAX_TOKENS": "4096",
        "KEEPER_MAX_STEPS": "12",
        "KEEPER_CONTEXT_WINDOW": "200000",
        "KEEPER_REASONING_EFFORT": "high",
    }
    assert "sk-cloud-secret-9876" not in joined
    assert "model: anthropic/cloud-model-x effort=high" in joined
