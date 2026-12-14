# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""DockerRunner：每个任务一个独立容器（生产执行隔离）。

工作区目录挂在容器 ``/workspace``；clone、Agent、git 操作都通过
``docker exec`` 在容器内执行。容器名由 task id 决定，巡检可以据此清理。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from keeper.cloud.runners.base import (
    CommandResult,
    OutputCallback,
    RunnerError,
    SandboxRunner,
    StopCheck,
    Workspace,
    run_process,
)

CONTAINER_PREFIX = "keeper-cloud-task-"
CONTAINER_ROOT = "/workspace"
CONTAINER_REPO = "/workspace/repo"
SNAPSHOT_LIMIT = 1_000_000

# The Agent runs inside the task container. These are the keeper/model
# settings it needs; deliberately excludes the control-plane token, database
# URL and broker URL.
AGENT_ENV_KEYS = (
    "KEEPER_PROVIDER",
    "KEEPER_BASE_URL",
    "KEEPER_API_KEY",
    "KEEPER_MODEL",
    "KEEPER_MAX_TOKENS",
    "KEEPER_MAX_STEPS",
    "KEEPER_CONTEXT_WINDOW",
    "KEEPER_RESERVE_TOKENS",
    "KEEPER_KEEP_TOKENS",
    "KEEPER_TEMPERATURE",
    "KEEPER_CACHE_RETENTION",
    "KEEPER_PROMPT_CACHE_KEY_MODE",
    "KEEPER_SUPPORTS_LONG_CACHE_RETENTION",
    "KEEPER_CACHE_CONTROL_FORMAT",
    "KEEPER_SUPPORTS_CACHE_CONTROL_ON_TOOLS",
    "KEEPER_SUPPORTS_EXPLICIT_PROMPT_CACHE_MODE",
    "KEEPER_SESSION_AFFINITY_FORMAT",
    "KEEPER_CACHE_WARMING",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)


def container_name(task_id: str) -> str:
    return f"{CONTAINER_PREFIX}{task_id[:12]}"


def _force_remove(func, path, _exc_info) -> None:
    try:
        os.chmod(path, 0o700)
        func(path)
    except OSError:
        pass


class DockerRunner(SandboxRunner):
    name = "docker"

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        image: str = "keeper-cloud-worker:latest",
        docker_bin: str = "docker",
        clone_timeout_seconds: float = 600,
        network: str = "bridge",
    ):
        self.workspace_root = Path(workspace_root)
        self.image = image
        self.docker_bin = docker_bin
        self.clone_timeout_seconds = clone_timeout_seconds
        # 容器网络策略：Docker 层面能给的断网/隔离入口。``none`` 完全断网，
        # 也可以指向只连受控出口代理的 Docker network。
        self.network = network

    # ------------------------------------------------------------------ prepare

    def prepare(
        self,
        *,
        task_id: str,
        repo_url: str,
        base_branch: str,
        timeout_seconds: float | None = None,
    ) -> Workspace:
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        root = self.workspace_root / f"task-{task_id}"
        if root.exists():
            shutil.rmtree(root, onerror=_force_remove)
        root.mkdir(parents=True, exist_ok=True)
        workspace = Workspace(root=root, repo=root / "repo", container=container_name(task_id))
        clone_timeout = self.clone_timeout_seconds
        if timeout_seconds is not None:
            clone_timeout = max(1.0, min(clone_timeout, timeout_seconds))

        # 同名容器可能来自上次崩溃；先清掉再起新的。
        try:
            self._start_container(workspace, task_id)
            clone = self.run_command(
                workspace,
                [
                    "git",
                    "-c",
                    "core.autocrlf=false",
                    "clone",
                    "--quiet",
                    "--branch",
                    base_branch,
                    "--",
                    repo_url,
                    CONTAINER_REPO,
                ],
                timeout_seconds=clone_timeout,
            )
            if not clone.ok:
                detail = (clone.stderr or clone.stdout or "").strip()
                raise RunnerError(
                    f"git clone failed (exit {clone.exit_code}): {detail}",
                    command=clone.command,
                    timed_out=clone.timed_out,
                )
            self.git(workspace, ["config", "core.autocrlf", "false"])
            self.git(workspace, ["config", "user.name", "keeper-cloud"])
            self.git(workspace, ["config", "user.email", "keeper-cloud@localhost"])
            self.run_command(
                workspace,
                [
                    "sh",
                    "-c",
                    "cd /workspace/repo && "
                    "(grep -qxF '.agent/' .git/info/exclude 2>/dev/null || "
                    "echo '.agent/' >> .git/info/exclude)",
                ],
                timeout_seconds=30,
            )
            workspace.base_sha = self.git(workspace, ["rev-parse", "HEAD"]).stdout.strip()
            return workspace
        except Exception:
            self.cleanup(workspace)
            raise

    # ---------------------------------------------------------------- container

    def _start_container(self, workspace: Workspace, task_id: str) -> None:
        self._docker(["rm", "-f", workspace.container])
        env_args: list[str] = []
        for name in AGENT_ENV_KEYS:
            value = os.environ.get(name)
            if value:
                env_args += ["-e", f"{name}={value}"]
        result = run_process(
            [
                self.docker_bin,
                "run",
                "-d",
                "--init",
                "--network",
                self.network,
                "--name",
                workspace.container,
                "--label",
                f"keeper.cloud.task_id={task_id}",
                *env_args,
                "-v",
                f"{workspace.root.as_posix()}:{CONTAINER_ROOT}",
                "-w",
                CONTAINER_ROOT,
                self.image,
                "tail",
                "-f",
                "/dev/null",
            ],
            env=os.environ.copy(),
            timeout_seconds=120,
        )
        if not result.ok:
            detail = (result.stderr or result.stdout or "").strip()
            raise RunnerError(
                f"docker run failed (exit {result.exit_code}): {detail}",
                command=result.command,
            )

    # ---------------------------------------------------------------- agent cmd

    def build_agent_command(self, workspace: Workspace, prompt: str) -> list[str]:
        return [
            "python",
            "-m",
            "keeper",
            "--root",
            CONTAINER_REPO,
            "--permission-mode",
            "full-access",
            "--no-tidy",
            "--",
            prompt,
        ]

    def agent_env(self, workspace: Workspace) -> dict[str, str]:
        home = f"{CONTAINER_ROOT}/keeper-home"
        return {
            "KEEPER_HOME": home,
            "KEEPER_SKILLS_HOME": f"{home}/skills",
            "KEEPER_FILE_HISTORY": "0",
            "KEEPER_MEMORY_AUTO": "0",
            "GIT_TERMINAL_PROMPT": "0",
        }

    # ------------------------------------------------------------------ command

    def run_command(
        self,
        workspace: Workspace,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout_seconds: float | None = None,
        on_output: OutputCallback | None = None,
        should_stop: StopCheck | None = None,
    ) -> CommandResult:
        if not workspace.container:
            raise RunnerError("docker workspace has no container")
        docker_command = [self.docker_bin, "exec", "-w", CONTAINER_ROOT]
        for name, value in (env or {}).items():
            docker_command += ["-e", f"{name}={value}"]
        docker_command += [workspace.container, *command]
        try:
            result = run_process(
                docker_command,
                env=os.environ.copy(),
                timeout_seconds=timeout_seconds,
                on_output=on_output,
                should_stop=should_stop,
            )
        except OSError as exc:
            raise RunnerError(
                f"cannot start docker: {exc}", command=docker_command
            ) from exc

        if result.timed_out or result.cancelled:
            # 杀掉 docker exec 客户端不保证容器内进程退出，直接停容器。
            self._docker(["kill", workspace.container])
        return result

    # ---------------------------------------------------------------------- git

    def git(
        self, workspace: Workspace, args: list[str], *, timeout_seconds: float = 300
    ) -> CommandResult:
        command = ["git", "-C", CONTAINER_REPO, *args]
        result = self.run_command(
            workspace,
            command,
            env={"GIT_TERMINAL_PROMPT": "0"},
            timeout_seconds=timeout_seconds,
        )
        if not result.ok:
            detail = (result.stderr or result.stdout or "").strip()
            raise RunnerError(
                f"git {' '.join(args)} failed (exit {result.exit_code}): {detail}",
                command=command,
                timed_out=result.timed_out,
            )
        return result

    # ------------------------------------------------------------------ cleanup

    def cleanup(self, workspace: Workspace | None, *, keep: bool = False) -> None:
        if workspace is None:
            return
        if workspace.container:
            self._docker(["rm", "-f", workspace.container])
        if keep or not workspace.root.exists():
            return
        try:
            shutil.rmtree(workspace.root, onerror=_force_remove)
        except OSError:
            pass

    def snapshot(self, workspace: Workspace, *, label: str) -> list[Path]:
        """失败现场：diff + 未跟踪文件清单，存到工作区外的 snapshots 目录。"""
        safe = "".join(
            char if char.isalnum() or char in "._-" else "_" for char in label
        )
        directory = self.workspace_root / "_snapshots"
        directory.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        commands = (
            (".patch", ["git", "-C", CONTAINER_REPO, "diff", "--binary", "--no-color"]),
            (".status", ["git", "-C", CONTAINER_REPO, "status", "--porcelain"]),
        )
        for suffix, command in commands:
            try:
                result = self.run_command(workspace, command, timeout_seconds=120)
            except RunnerError:
                continue
            text = result.stdout or ""
            if len(text) > SNAPSHOT_LIMIT:
                text = text[:SNAPSHOT_LIMIT] + "\n[snapshot truncated]\n"
            path = directory / f"{safe}{suffix}"
            path.write_text(text, encoding="utf-8")
            saved.append(path)
        return saved

    # ------------------------------------------------------------------ helpers

    def _docker(self, args: list[str], *, timeout_seconds: float = 60) -> CommandResult | None:
        """Best-effort docker 管理命令；失败不抛异常。"""

        try:
            return run_process(
                [self.docker_bin, *args],
                env=os.environ.copy(),
                timeout_seconds=timeout_seconds,
            )
        except OSError:
            return None

    @classmethod
    def remove_container(
        cls, task_id: str, *, docker_bin: str = "docker"
    ) -> bool:
        """巡检用：按任务 id 删除可能残留的容器（跨进程 / 跨主机尽力而为）。"""

        try:
            result = run_process(
                [docker_bin, "rm", "-f", container_name(task_id)],
                env=os.environ.copy(),
                timeout_seconds=60,
            )
        except OSError:
            return False
        return result.ok

    @classmethod
    def cleanup_orphan(
        cls,
        task_id: str,
        *,
        workspace_root: str | Path,
        docker_bin: str = "docker",
    ) -> bool:
        """巡检用：删除残留容器与确定性工作区目录。"""

        removed = cls.remove_container(task_id, docker_bin=docker_bin)
        root = Path(workspace_root) / f"task-{task_id}"
        if root.exists():
            try:
                shutil.rmtree(root, onerror=_force_remove)
                removed = True
            except OSError:
                pass
        return removed
