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
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from keeper.subprocess_flags import hidden_window_kwargs
from keeper.cloud.runners.base import (
    CommandResult,
    OutputCallback,
    RunnerError,
    SandboxRunner,
    StopCheck,
    Workspace,
    git_auth_env,
    run_process,
    split_http_credentials,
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
    "KEEPER_REASONING_EFFORT",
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


def _parse_user_ids(user: str) -> tuple[int, int] | None:
    """Numeric ``uid[:gid]`` of a container user; None for names/empty."""
    raw = (user or "").strip()
    if not raw:
        return None
    uid_part, _, gid_part = raw.partition(":")
    try:
        uid = int(uid_part)
        gid = int(gid_part) if gid_part else uid
    except ValueError:
        return None
    return uid, gid


def _prepare_workspace_ownership(root: Path, user: str) -> None:
    """Make the per-task workspace writable by the non-root container user.

    The Worker normally runs as root (it owns docker.sock), so the directories
    it creates are root-owned. A task container running as UID 1000 could not
    clone into them without this hand-off. Best-effort outside root Workers;
    when the Worker is root a failure is a real setup error and fails closed.
    """
    ids = _parse_user_ids(user)
    if ids is None or not hasattr(os, "chown"):
        return
    uid, gid = ids
    home = root / "keeper-home"
    try:
        (home / ".cache").mkdir(parents=True, exist_ok=True)
        for path in (root, home, home / ".cache"):
            os.chown(path, uid, gid)
    except OSError as exc:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise RunnerError(
                f"cannot chown workspace to container user {user}: {exc}"
            ) from exc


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
        user: str = "1000:1000",
        read_only_rootfs: bool = True,
        memory: str = "4g",
        cpus: str = "2",
        pids_limit: int = 512,
        llm_proxy_url: str = "",
        egress_proxy_url: str = "",
    ):
        self.workspace_root = Path(workspace_root)
        self.image = image
        self.docker_bin = docker_bin
        self.clone_timeout_seconds = clone_timeout_seconds
        # 容器网络策略：Docker 层面能给的断网/隔离入口。``none`` 完全断网，
        # 也可以指向只连受控出口代理的 Docker network。
        self.network = network
        # 容器加固：默认普通账号；空 user 表示跟 Worker 同 UID。
        self.user = user
        self.read_only_rootfs = read_only_rootfs
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        # 设置后不把真 KEEPER_API_KEY 传进容器，只传代理地址和假 Key。
        self.llm_proxy_url = llm_proxy_url.rstrip("/")
        # 设置后任务容器走出口代理；网络必须是 internal，否则拒绝启动。
        self.egress_proxy_url = egress_proxy_url.rstrip("/")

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
        clean_url, auth_header = split_http_credentials(repo_url)
        workspace = Workspace(
            root=root,
            repo=root / "repo",
            container=container_name(task_id),
            auth_header=auth_header,
        )
        clone_timeout = self.clone_timeout_seconds
        if timeout_seconds is not None:
            clone_timeout = max(1.0, min(clone_timeout, timeout_seconds))

        # 同名容器可能来自上次崩溃；先清掉再起新的。
        try:
            _prepare_workspace_ownership(root, self._container_user())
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
                    clean_url,
                    CONTAINER_REPO,
                ],
                env=git_auth_env(auth_header),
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

    def _container_user(self) -> str:
        user = self.user
        if not user and hasattr(os, "getuid"):
            user = f"{os.getuid()}:{os.getgid()}"
        return user

    def _no_proxy(self) -> str:
        hosts = ["llm-proxy", "localhost", "127.0.0.1", "::1"]
        if self.llm_proxy_url:
            hostname = urlsplit(self.llm_proxy_url).hostname
            if hostname and hostname not in hosts:
                hosts.insert(0, hostname)
        return ",".join(hosts)

    def _start_container(self, workspace: Workspace, task_id: str) -> None:
        if self.egress_proxy_url:
            network = self._docker(
                ["network", "inspect", "--format", "{{.Internal}}", self.network]
            )
            if (
                network is None
                or not network.ok
                or (network.stdout or "").strip().lower() != "true"
            ):
                raise RunnerError(
                    f"network {self.network!r} must be an internal Docker network "
                    "when the egress proxy is enabled"
                )
        self._docker(["rm", "-f", workspace.container])
        env_args: list[str] = []
        proxy_keys = {
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "no_proxy",
        }
        for name in AGENT_ENV_KEYS:
            if self.llm_proxy_url and name in ("KEEPER_BASE_URL", "KEEPER_API_KEY"):
                continue
            if self.egress_proxy_url and name in proxy_keys:
                continue
            value = os.environ.get(name)
            if value:
                env_args += ["-e", f"{name}={value}"]
        if self.llm_proxy_url:
            env_args += [
                "-e",
                f"KEEPER_BASE_URL={self.llm_proxy_url}",
                "-e",
                "KEEPER_API_KEY=keeper-proxy-placeholder",
            ]
        if self.egress_proxy_url:
            no_proxy = self._no_proxy()
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                env_args += ["-e", f"{name}={self.egress_proxy_url}"]
            for name in ("NO_PROXY", "no_proxy"):
                env_args += ["-e", f"{name}={no_proxy}"]
        env_args += [
            "-e",
            f"HOME={CONTAINER_ROOT}/keeper-home",
            "-e",
            f"XDG_CACHE_HOME={CONTAINER_ROOT}/keeper-home/.cache",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
        ]

        hardening: list[str] = [
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
        ]
        user = self._container_user()
        if user:
            hardening += ["--user", user]
        if self.read_only_rootfs:
            hardening += [
                "--read-only",
                "--tmpfs",
                "/tmp:rw,nosuid,noexec,size=1g",
            ]
        if self.memory:
            hardening += ["--memory", self.memory, "--memory-swap", self.memory]
        if self.cpus:
            hardening += ["--cpus", self.cpus]
        if self.pids_limit > 0:
            hardening += ["--pids-limit", str(self.pids_limit)]

        result = run_process(
            [
                self.docker_bin,
                "run",
                "-d",
                "--init",
                "--network",
                self.network,
                *hardening,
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
            # 只读根文件系统下，把 HOME / 缓存放到工作区，pip --user、
            # git 读取 ~/.gitconfig 之类都还能用。
            "HOME": home,
            "XDG_CACHE_HOME": f"{home}/.cache",
            "PYTHONDONTWRITEBYTECODE": "1",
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
        env = {"GIT_TERMINAL_PROMPT": "0"}
        if args and args[0] == "push" and workspace.auth_header:
            env.update(git_auth_env(workspace.auth_header))
        result = self.run_command(
            workspace,
            command,
            env=env,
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
        """失败现场：补丁（含新建文件内容）+ 文件清单，存到工作区外的 snapshots 目录。

        直接读宿主机上的任务工作区（它就是容器的 bind mount），所以即使
        超时/取消时容器已经被杀、``docker exec`` 进不去，现场也能保存。
        """
        safe = "".join(
            char if char.isalnum() or char in "._-" else "_" for char in label
        )
        directory = self.workspace_root / "_snapshots"
        directory.mkdir(parents=True, exist_ok=True)
        if not workspace.repo.exists():
            return []
        saved: list[Path] = []
        # 标记未跟踪文件为 intent-to-add，让 git diff 把新文件内容也带进补丁。
        self._host_git(workspace, ["add", "-N", "--", "."])
        commands = (
            (".patch", ["diff", "--binary", "--no-color"]),
            (".status", ["status", "--porcelain"]),
        )
        for suffix, args in commands:
            result = self._host_git(workspace, args)
            if result is None:
                continue
            text = result.stdout or ""
            if len(text) > SNAPSHOT_LIMIT:
                text = text[:SNAPSHOT_LIMIT] + "\n[snapshot truncated]\n"
            path = directory / f"{safe}{suffix}"
            path.write_text(text, encoding="utf-8")
            saved.append(path)
        return saved

    def _host_git(
        self, workspace: Workspace, args: list[str], *, timeout_seconds: float = 120
    ) -> subprocess.CompletedProcess[str] | None:
        """在宿主机上直接对任务工作区跑 git（不经容器）。"""
        command = [
            "git",
            "-c",
            "safe.directory=*",
            "-C",
            str(workspace.repo),
            *args,
        ]
        try:
            return subprocess.run(
                command,
                cwd=str(workspace.repo),
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                **hidden_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            return None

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
