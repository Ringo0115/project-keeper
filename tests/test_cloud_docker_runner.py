# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M4 DockerRunner：用假 docker CLI 还原容器生命周期。

假 CLI 把 ``docker exec`` 的 ``/workspace`` 映射到宿主临时目录后真实执行，
因此 clone / git / 清理都是真实进程，只有隔离层是模拟的。
"""

from __future__ import annotations

import os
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

from keeper.cloud import db, service, worker_tasks  # noqa: E402
from keeper.cloud.config import CloudConfig  # noqa: E402
from keeper.cloud.models import CloudTask, TaskStatus  # noqa: E402
from keeper.cloud.runners import docker_runner  # noqa: E402
from keeper.cloud.runners.base import CommandResult, Workspace  # noqa: E402
from keeper.cloud.runners.docker_runner import DockerRunner, container_name  # noqa: E402
from keeper.cloud.schemas import TaskCreateRequest  # noqa: E402


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class FakeDocker:
    """模拟 ``docker run/exec/rm/kill``，exec 实际在宿主临时目录里跑。"""

    def __init__(self):
        self.containers: dict[str, Path] = {}
        self.commands: list[list[str]] = []
        self.killed: list[str] = []

    def __call__(
        self,
        command,
        *,
        cwd=None,
        env=None,
        timeout_seconds=None,
        on_output=None,
        should_stop=None,
    ):
        self.commands.append(list(command))
        assert command[0] == "docker", command
        args = list(command[1:])
        action = args[0]
        if action == "run":
            name = args[args.index("--name") + 1]
            volume = args[args.index("-v") + 1]
            source = volume.rsplit(":", 1)[0]
            self.containers[name] = Path(source)
            return CommandResult(command=list(command), exit_code=0, stdout="fake-container-id")
        if action == "exec":
            return self._exec(
                list(command),
                args,
                on_output,
                timeout_seconds=timeout_seconds,
                should_stop=should_stop,
            )
        if action == "rm":
            name = args[-1]
            self.containers.pop(name, None)
            return CommandResult(command=list(command), exit_code=0)
        if action == "kill":
            name = args[-1]
            self.killed.append(name)
            return CommandResult(command=list(command), exit_code=0)
        raise AssertionError(f"unexpected docker command: {args}")

    def _exec(self, command, args, on_output, *, timeout_seconds=None, should_stop=None):
        index = 1
        workdir = "/workspace"
        extra_env: dict[str, str] = {}
        while index < len(args):
            if args[index] == "-w":
                workdir = args[index + 1]
                index += 2
            elif args[index] == "-e":
                name, _, value = args[index + 1].partition("=")
                extra_env[name] = value
                index += 2
            else:
                break
        name = args[index]
        remote = args[index + 1 :]
        root = self.containers[name]

        def map_path(value: str) -> str:
            return value.replace("/workspace", root.as_posix())

        if remote and remote[0] == "sh" and remote[1:2] == ["-c"]:
            # prepare 里唯一用到的 shell 片段：把 .agent/ 写进 info/exclude。
            exclude = root / "repo" / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
            if ".agent/" not in existing.splitlines():
                with exclude.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(".agent/\n")
            return CommandResult(command=command, exit_code=0)

        host_command = [map_path(part) for part in remote]
        full_env = os.environ.copy()
        full_env.update(extra_env)
        process = subprocess.Popen(
            host_command,
            cwd=map_path(workdir),
            env=full_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        deadline = (
            time.monotonic() + timeout_seconds
            if timeout_seconds is not None
            else None
        )
        timed_out = False
        cancelled = False
        while True:
            try:
                stdout, stderr = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    timed_out = True
                    process.kill()
                    stdout, stderr = process.communicate()
                    break
                if should_stop is not None and should_stop():
                    cancelled = True
                    process.kill()
                    stdout, stderr = process.communicate()
                    break

        if on_output is not None:
            for line in stdout.splitlines():
                on_output("stdout", line)
            for line in stderr.splitlines():
                on_output("stderr", line)
        return CommandResult(
            command=command,
            exit_code=process.returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            cancelled=cancelled,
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
    return SimpleNamespace(bare=bare, url=str(bare))


@pytest.fixture()
def cloud(tmp_path, monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(docker_runner, "run_process", fake)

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
        task_image="keeper-cloud-worker:test",
    )
    yield SimpleNamespace(
        engine=engine,
        factory=factory,
        config=config,
        workspaces=Path(config.workspace_root),
        fake=fake,
    )
    engine.dispose()


def _create_task(cloud, repo_url, *, title="Add hello"):
    request = TaskCreateRequest(
        client_request_id=uuid.uuid4().hex,
        repo_url=repo_url,
        base_branch="main",
        title=title,
        prompt="创建文件",
        acceptance_criteria=["ok"],
        worker_type="docker",
    )
    with db.session_scope(cloud.factory) as session:
        task, _ = service.create_task(
            session, request, cloud.config, enqueue=lambda task_id: "celery-test"
        )
        return SimpleNamespace(id=task.id, target_branch=task.target_branch)


def _builder(filename: str):
    def build(workspace, prompt):
        target = f"/workspace/repo/{filename}"
        return [
            sys.executable,
            "-c",
            f"from pathlib import Path; Path('{target}').write_text('hi', encoding='utf-8'); print('agent done')",
        ]

    return build


def _run(cloud, task_id, builder):
    runner = DockerRunner(
        cloud.workspaces,
        image=cloud.config.task_image,
        docker_bin="docker",
    )
    return worker_tasks.run_cloud_task(
        task_id,
        session_factory=cloud.factory,
        config=cloud.config,
        runner=runner,
        agent_command_builder=builder,
    )


def _branch_sha(bare: Path, branch: str) -> str | None:
    result = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _snapshot(cloud, task_id):
    with db.session_scope(cloud.factory) as session:
        task = session.get(CloudTask, task_id)
        return SimpleNamespace(
            status=task.status,
            commit_sha=task.commit_sha,
            error_code=task.error_code,
            target_branch=task.target_branch,
        )


def test_docker_runner_runs_task_in_named_container_and_cleans(cloud, repo):
    task = _create_task(cloud, repo.url)
    final = _run(cloud, task.id, _builder("hello.txt"))

    assert final == TaskStatus.SUCCEEDED
    snapshot = _snapshot(cloud, task.id)
    assert snapshot.commit_sha
    assert _branch_sha(repo.bare, snapshot.target_branch) == snapshot.commit_sha

    name = container_name(task.id)
    assert cloud.fake.containers == {}
    assert any(
        command[:3] == ["docker", "run", "-d"] and name in command
        for command in cloud.fake.commands
    )
    assert any(
        command[:3] == ["docker", "exec", "-w"] for command in cloud.fake.commands
    )
    assert list(cloud.workspaces.iterdir()) == []


def test_docker_runner_two_concurrent_tasks_do_not_interfere(cloud, repo):
    first = _create_task(cloud, repo.url, title="Task one")
    second = _create_task(cloud, repo.url, title="Task two")
    results: dict[str, str] = {}

    def run(task_id, filename):
        results[task_id] = _run(cloud, task_id, _builder(filename))

    threads = [
        threading.Thread(target=run, args=(first.id, "one.txt")),
        threading.Thread(target=run, args=(second.id, "two.txt")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert results == {
        first.id: TaskStatus.SUCCEEDED,
        second.id: TaskStatus.SUCCEEDED,
    }
    first_snapshot = _snapshot(cloud, first.id)
    second_snapshot = _snapshot(cloud, second.id)
    assert first_snapshot.target_branch != second_snapshot.target_branch
    assert _branch_sha(repo.bare, first_snapshot.target_branch) == first_snapshot.commit_sha
    assert _branch_sha(repo.bare, second_snapshot.target_branch) == second_snapshot.commit_sha
    # 容器互不复用，结束后没有残留。
    assert cloud.fake.containers == {}
    assert list(cloud.workspaces.iterdir()) == []


def test_cleanup_orphan_removes_container_and_workspace(cloud):
    task_id = "orphan-1111-2222-3333-444444444444"
    root = cloud.workspaces / f"task-{task_id}"
    root.mkdir(parents=True)
    (root / "leftover.txt").write_text("x", encoding="utf-8")
    cloud.fake.containers[container_name(task_id)] = root

    assert DockerRunner.cleanup_orphan(
        task_id, workspace_root=cloud.workspaces
    )
    assert not root.exists()
    assert container_name(task_id) not in cloud.fake.containers


def test_start_container_forwards_agent_env_but_not_control_plane_secrets(
    cloud, monkeypatch
):
    monkeypatch.setenv("KEEPER_PROVIDER", "anthropic")
    monkeypatch.setenv("KEEPER_API_KEY", "sk-test-agent-key")
    monkeypatch.setenv("KEEPER_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setenv("KEEPER_CLOUD_TOKEN", "must-not-enter-task-container")

    task_id = "env-1111-2222-3333-444444444444"
    root = cloud.workspaces / f"task-{task_id}"
    root.mkdir(parents=True)
    workspace = Workspace(
        root=root, repo=root / "repo", container=container_name(task_id)
    )
    runner = DockerRunner(cloud.workspaces, image="keeper-cloud-worker:test")
    runner._start_container(workspace, task_id)

    run_command = next(
        command for command in cloud.fake.commands if command[:2] == ["docker", "run"]
    )
    assert "KEEPER_PROVIDER=anthropic" in run_command
    assert "KEEPER_API_KEY=sk-test-agent-key" in run_command
    assert "KEEPER_MODEL=deepseek-v4.1-flash" in run_command
    assert not any("KEEPER_CLOUD_TOKEN" in part for part in run_command)
    assert "--network" in run_command
    assert run_command[run_command.index("--network") + 1] == "bridge"


def test_start_container_honours_network_policy(cloud):
    task_id = "net-1111-2222-3333-444444444444"
    root = cloud.workspaces / f"task-{task_id}"
    root.mkdir(parents=True)
    workspace = Workspace(
        root=root, repo=root / "repo", container=container_name(task_id)
    )
    runner = DockerRunner(
        cloud.workspaces, image="keeper-cloud-worker:test", network="none"
    )
    runner._start_container(workspace, task_id)

    run_command = next(
        command for command in cloud.fake.commands if command[:2] == ["docker", "run"]
    )
    assert run_command[run_command.index("--network") + 1] == "none"


def test_docker_runner_timeout_kills_container(cloud, repo):
    cloud.config = CloudConfig(
        database_url=cloud.config.database_url,
        broker_url="memory://",
        token="test-token",
        workspace_root=str(cloud.workspaces),
        task_timeout_seconds=3,
        task_image="keeper-cloud-worker:test",
    )
    task = _create_task(cloud, repo.url)
    final = _run(
        cloud,
        task.id,
        lambda workspace, prompt: [
            sys.executable,
            "-c",
            "import time; time.sleep(10)",
        ],
    )

    assert final == TaskStatus.FAILED
    assert _snapshot(cloud, task.id).error_code == "TASK_TIMEOUT"
    assert container_name(task.id) in cloud.fake.killed
    assert cloud.fake.containers == {}
    # 工作区目录已清理；失败现场留在 _snapshots 里。
    assert not (cloud.workspaces / f"task-{task.id}").exists()
    snapshots = list((cloud.workspaces / "_snapshots").iterdir())
    assert snapshots and all(path.suffix in {".patch", ".status"} for path in snapshots)
