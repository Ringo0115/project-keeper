# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""验收 Hook（Verification Hook）：单元 + Worker 端到端。

不调用真实 LLM：Agent 命令由测试注入；Git 与工作区都是真实进程 / 真实目录。
"""

from __future__ import annotations

import dataclasses
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("celery")

from sqlalchemy import select  # noqa: E402

from keeper.cloud import db, service, worker_tasks  # noqa: E402
from keeper.cloud.config import CloudConfig, load_cloud_config  # noqa: E402
from keeper.cloud.models import CloudTask, CloudTaskAttempt, CloudTaskLog, TaskStatus  # noqa: E402
from keeper.cloud.runners.base import CommandResult  # noqa: E402
from keeper.cloud.runners.local_dir import LocalDirRunner  # noqa: E402
from keeper.cloud.schemas import TaskCreateRequest  # noqa: E402
from keeper.cloud.verification import (  # noqa: E402
    build_fix_prompt,
    clean_failure_output,
    run_verification,
    split_command,
    VerificationOutcome,
)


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
    url = f"sqlite+pysqlite:///{(tmp_path / 'cloud.db').as_posix()}"
    engine = db.create_db_engine(url)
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
        engine=engine, factory=factory, config=config, workspaces=Path(config.workspace_root)
    )
    engine.dispose()


def _create_task(cloud, repo_url: str, prompt: str = "创建 hello.txt"):
    request = TaskCreateRequest(
        client_request_id=uuid.uuid4().hex,
        repo_url=repo_url,
        base_branch="main",
        title="Add hello",
        prompt=prompt,
        acceptance_criteria=["hello.txt 内容为 hi"],
    )
    with db.session_scope(cloud.factory) as session:
        task, _ = service.create_task(
            session, request, cloud.config, enqueue=lambda task_id: "celery-test"
        )
        return task.id


def _run(cloud, task_id, builder) -> str:
    return worker_tasks.run_cloud_task(
        task_id,
        session_factory=cloud.factory,
        config=cloud.config,
        runner=LocalDirRunner(cloud.workspaces),
        agent_command_builder=builder,
    )


def _snapshot(cloud, task_id):
    with db.session_scope(cloud.factory) as session:
        task = session.get(CloudTask, task_id)
        attempt = session.scalar(
            select(CloudTaskAttempt).where(CloudTaskAttempt.task_id == task_id)
        )
        return SimpleNamespace(
            status=task.status,
            commit_sha=task.commit_sha,
            error_code=task.error_code,
            error_message=task.error_message,
            target_branch=task.target_branch,
            attempt=attempt,
        )


def _logs(cloud, task_id) -> str:
    with db.session_scope(cloud.factory) as session:
        rows = session.scalars(
            select(CloudTaskLog)
            .where(CloudTaskLog.task_id == task_id)
            .order_by(CloudTaskLog.id)
        )
        return "\n".join(row.content for row in rows)


def _branch_sha(bare: Path, branch: str) -> str | None:
    result = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _write_hello(value: str) -> list[str]:
    return [
        sys.executable,
        "-c",
        f"from pathlib import Path; Path('hello.txt').write_text({value!r}, encoding='utf-8')",
    ]


def _check_hello_command(expected: str = "hi") -> str:
    code = (
        "import pathlib, sys\n"
        "p = pathlib.Path('hello.txt')\n"
        "text = p.read_text(encoding='utf-8') if p.exists() else '<missing>'\n"
        f"expected = {expected!r}\n"
        "if text != expected:\n"
        "    sys.stderr.write('AssertionError: hello.txt should be ' "
        "+ repr(expected) + ', got ' + repr(text) + '\\n')\n"
        "    sys.exit(3)\n"
    )
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


# ---------------------------------------------------------------- unit: config


def test_config_parses_verify_commands_json_and_lines():
    cfg = load_cloud_config(
        {
            "KEEPER_CLOUD_VERIFY_COMMANDS": '["python -m pytest -q", "npm run build"]',
            "KEEPER_CLOUD_VERIFY_MAX_RETRIES": "3",
            "KEEPER_CLOUD_VERIFY_TIMEOUT": "120",
        }
    )
    assert cfg.verify_commands == ("python -m pytest -q", "npm run build")
    assert cfg.verify_max_retries == 3
    assert cfg.verify_timeout_seconds == 120

    lines = load_cloud_config(
        {"KEEPER_CLOUD_VERIFY_COMMANDS": "pytest -q\n\nruff check .\n"}
    )
    assert lines.verify_commands == ("pytest -q", "ruff check .")
    assert lines.verify_max_retries == 2
    assert lines.verify_timeout_seconds == 300

    defaults = load_cloud_config({})
    assert defaults.verify_commands == ()
    assert load_cloud_config({"KEEPER_CLOUD_VERIFY_MAX_RETRIES": "-4"}).verify_max_retries == 0


# ---------------------------------------------------------------- unit: helpers


def test_split_command_and_clean_output():
    assert split_command("python -m pytest -q") == ["python", "-m", "pytest", "-q"]
    assert split_command('py -c "print(1)"') == ["py", "-c", "print(1)"]

    assert clean_failure_output("", "\x1b[31mFAILED\x1b[0m  test_a\r\n") == "FAILED  test_a"
    assert clean_failure_output("only stdout", "  ") == "only stdout"
    assert clean_failure_output("", "") == "(no output)"
    long = "x" * 100 + "TAIL"
    clipped = clean_failure_output("", long, max_chars=10)
    assert clipped.endswith("TAIL") and len(clipped) <= 10 + len("…(earlier output truncated)…\n")


def test_run_verification_runs_in_order_and_stops_at_first_failure():
    calls: list[list[str]] = []

    class StubRunner:
        def run_command(self, workspace, command, **kwargs):
            calls.append(command)
            if command[0] == "lint":
                return CommandResult(command=command, exit_code=2, stderr="  lint boom  ")
            return CommandResult(command=command, exit_code=0)

    outcome = run_verification(
        StubRunner(),
        workspace=SimpleNamespace(),
        commands=("test -q", "lint", "build"),
        timeout_seconds=5,
    )
    assert calls == [["test", "-q"], ["lint"]]
    assert outcome.passed is False
    assert outcome.command == "lint"
    assert outcome.exit_code == 2
    assert outcome.output == "lint boom"


def test_run_verification_deadline_shrinks_each_commands_timeout(monkeypatch):
    calls: list[tuple[list[str], float]] = []

    class StubRunner:
        def run_command(self, workspace, command, **kwargs):
            calls.append((command, kwargs["timeout_seconds"]))
            return CommandResult(command=command, exit_code=0)

    clock = iter([100.0, 110.0])
    monkeypatch.setattr("keeper.cloud.verification.time.monotonic", lambda: next(clock))
    outcome = run_verification(
        StubRunner(),
        workspace=SimpleNamespace(),
        commands=("test -q", "lint"),
        timeout_seconds=300,
        deadline=150.0,
    )
    assert outcome.passed is True
    # Each command gets what is left of the task deadline, not a fresh 300s.
    assert calls == [(["test", "-q"], 50.0), (["lint"], 40.0)]


def test_run_verification_deadline_exhausted_fails_without_running(monkeypatch):
    calls: list[list[str]] = []

    class StubRunner:
        def run_command(self, workspace, command, **kwargs):
            calls.append(command)
            return CommandResult(command=command, exit_code=0)

    monkeypatch.setattr(
        "keeper.cloud.verification.time.monotonic", lambda: 200.0)
    outcome = run_verification(
        StubRunner(),
        workspace=SimpleNamespace(),
        commands=("test -q", "lint"),
        timeout_seconds=300,
        deadline=150.0,
    )
    assert calls == []
    assert outcome.passed is False
    assert outcome.timed_out is True
    assert outcome.command == "test -q"


# ------------------------------------------------------------ worker e2e


def test_worker_verification_failure_feeds_back_and_agent_self_fixes(cloud, repo):
    cloud.config = dataclasses.replace(
        cloud.config,
        verify_commands=(_check_hello_command("hi"),),
        verify_max_retries=2,
    )
    prompts: list[str] = []

    def builder(workspace, prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            return _write_hello("oops")
        return _write_hello("hi")

    task_id = _create_task(cloud, repo.url)
    final = _run(cloud, task_id, builder)

    assert final == TaskStatus.SUCCEEDED
    assert len(prompts) == 2
    # 第二次 Agent 调用拿到的是带失败输出的自修提示。
    assert "原始任务：创建 hello.txt" in prompts[1]
    assert "AssertionError: hello.txt should be 'hi', got 'oops'" in prompts[1]
    assert "1/2" in prompts[1]

    snapshot = _snapshot(cloud, task_id)
    assert snapshot.commit_sha
    assert _branch_sha(repo.bare, snapshot.target_branch) == snapshot.commit_sha
    blob = _git(repo.bare, "show", f"{snapshot.commit_sha}:hello.txt").stdout
    assert blob == "hi"

    logs = _logs(cloud, task_id)
    assert "verification failed (1/3):" in logs
    assert "feeding verification failure back to agent (fix round 1/2)" in logs
    assert "verification passed (1 command(s))" in logs


def test_worker_verification_passes_first_time_without_rerun(cloud, repo):
    cloud.config = dataclasses.replace(
        cloud.config,
        verify_commands=(_check_hello_command("hi"),),
        verify_max_retries=2,
    )
    prompts: list[str] = []

    def builder(workspace, prompt):
        prompts.append(prompt)
        return _write_hello("hi")

    task_id = _create_task(cloud, repo.url)
    final = _run(cloud, task_id, builder)

    assert final == TaskStatus.SUCCEEDED
    assert len(prompts) == 1
    assert "verification passed (1 command(s))" in _logs(cloud, task_id)
    assert "feeding verification failure" not in _logs(cloud, task_id)


def test_worker_verification_retry_limit_hands_off_to_human(cloud, repo):
    cloud.config = dataclasses.replace(
        cloud.config,
        verify_commands=(_check_hello_command("hi"),),
        verify_max_retries=2,
    )
    prompts: list[str] = []

    def builder(workspace, prompt):
        prompts.append(prompt)
        return _write_hello("still broken")

    task_id = _create_task(cloud, repo.url)
    final = _run(cloud, task_id, builder)

    assert final == TaskStatus.FAILED
    # 首次执行 + 2 次自修 = 3 轮，熔断后不再调用 Agent。
    assert len(prompts) == 3
    snapshot = _snapshot(cloud, task_id)
    assert snapshot.status == TaskStatus.FAILED
    assert snapshot.error_code == "VERIFICATION_FAILED"
    assert "verification failed after 3 attempt(s)" in snapshot.error_message
    assert snapshot.commit_sha is None
    assert _branch_sha(repo.bare, snapshot.target_branch) is None

    logs = _logs(cloud, task_id)
    assert "verification failed (3/3):" in logs
    assert "verification retries exhausted; handing off to a human" in logs
    assert "task finished: failed" in logs


def test_build_fix_prompt_contains_command_exit_and_output():
    prompt = build_fix_prompt(
        task_prompt="修复登录接口",
        acceptance_criteria=["单测通过"],
        failure_number=2,
        max_retries=3,
        outcome=VerificationOutcome(
            passed=False, command="pytest -q", exit_code=1, output="FAILED test_login"
        ),
    )
    assert "原始任务：修复登录接口" in prompt
    assert "- 单测通过" in prompt
    assert "pytest -q" in prompt
    assert "exit code 1" in prompt
    assert "2/3" in prompt
    assert "FAILED test_login" in prompt
    assert "不要执行 git commit 或 git push" in prompt
