# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""SandboxRunner 抽象：工作区准备、命令执行、Git 操作与清理。

M3 的 ``LocalDirRunner`` 用宿主机临时目录；M4 的 ``DockerRunner`` 每任务
一个独立容器。两者共用这里的 ``run_process`` 流式执行器。
"""

from __future__ import annotations

import base64
import queue
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit, urlunsplit

from keeper.process_kill import kill_process_tree
from keeper.subprocess_flags import hidden_window_kwargs

# on_output(stream, line)，stream 为 "stdout" / "stderr"。
OutputCallback = Callable[[str, str], None]
# should_stop() 返回 True 时 Runner 终止当前命令。
StopCheck = Callable[[], bool]

_CAPTURE_LIMIT = 1_000_000  # 每个流最多保留 1MB，避免 Agent 长输出吃内存。
_POLL_SECONDS = 0.05
_STOP_CHECK_SECONDS = 0.5


@dataclass
class Workspace:
    """一个任务独占的工作区。"""

    root: Path
    repo: Path
    base_sha: str = ""
    container: str = ""
    # Only kept in Worker memory; injected into git only for clone/push.
    auth_header: str = field(default="", repr=False)


@dataclass
class CommandResult:
    command: list[str]
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    cancelled: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.cancelled


def split_http_credentials(url: str) -> tuple[str, str]:
    """Split ``user:token@`` out of an HTTP(S) URL into a clean URL + Basic header.

    Non-HTTP URLs (local paths, file://, ssh) are returned unchanged.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url, ""
    if parts.scheme.lower() not in {"http", "https"} or parts.username is None:
        return url, ""
    username = unquote(parts.username or "")
    password = unquote(parts.password or "")
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port else host
    clean = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return clean, f"Authorization: Basic {token}"


def git_auth_env(auth_header: str) -> dict[str, str]:
    """Temporary git config env for one command (never written to .git/config)."""
    if not auth_header:
        return {}
    return {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": auth_header,
    }


class RunnerError(Exception):
    """Runner 无法完成准备 / 命令执行时抛出，消息会被脱敏后落日志。"""

    def __init__(
        self,
        message: str,
        *,
        command: list[str] | None = None,
        timed_out: bool = False,
    ):
        self.message = message
        self.command = command or []
        self.timed_out = timed_out
        super().__init__(message)


def run_process(
    command: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_seconds: float | None = None,
    on_output: OutputCallback | None = None,
    should_stop: StopCheck | None = None,
) -> CommandResult:
    """执行子进程，逐行回调输出；超时 / 取消时杀掉整个进程树。"""

    kwargs: dict = {
        "cwd": cwd,
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
        **hidden_window_kwargs(),
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True

    process = subprocess.Popen(command, **kwargs)

    lines: queue.Queue[tuple[str, str]] = queue.Queue()
    captured = {"stdout": [], "stderr": []}
    captured_bytes = {"stdout": 0, "stderr": 0}

    def reader(stream, name: str) -> None:
        try:
            for line in iter(stream.readline, ""):
                lines.put((name, line.rstrip("\r\n")))
        finally:
            stream.close()

    readers = [
        threading.Thread(target=reader, args=(process.stdout, "stdout"), daemon=True),
        threading.Thread(target=reader, args=(process.stderr, "stderr"), daemon=True),
    ]
    for thread in readers:
        thread.start()

    deadline = (
        time.monotonic() + timeout_seconds if timeout_seconds is not None else None
    )
    last_stop_check = 0.0
    timed_out = False
    cancelled = False

    def drain() -> None:
        while True:
            try:
                stream, line = lines.get_nowait()
            except queue.Empty:
                return
            if captured_bytes[stream] < _CAPTURE_LIMIT:
                captured[stream].append(line)
                captured_bytes[stream] += len(line) + 1
            if on_output is not None:
                on_output(stream, line)

    try:
        while True:
            drain()
            if process.poll() is not None:
                break
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                timed_out = True
                kill_process_tree(process.pid)
                break
            if should_stop is not None and now - last_stop_check >= _STOP_CHECK_SECONDS:
                last_stop_check = now
                if should_stop():
                    cancelled = True
                    kill_process_tree(process.pid)
                    break
            time.sleep(_POLL_SECONDS)

        try:
            exit_code = process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            kill_process_tree(process.pid)
            try:
                exit_code = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                exit_code = None
        for thread in readers:
            thread.join(timeout=2)
        drain()
    finally:
        if process.poll() is None:
            kill_process_tree(process.pid)

    return CommandResult(
        command=command,
        exit_code=exit_code,
        stdout="\n".join(captured["stdout"]),
        stderr="\n".join(captured["stderr"]),
        timed_out=timed_out,
        cancelled=cancelled,
    )


class SandboxRunner(ABC):
    name = "base"

    @abstractmethod
    def prepare(
        self,
        *,
        task_id: str,
        repo_url: str,
        base_branch: str,
        timeout_seconds: float | None = None,
    ) -> Workspace:
        """创建隔离工作区并克隆基准分支。"""

    @abstractmethod
    def build_agent_command(self, workspace: Workspace, prompt: str) -> list[str]:
        """构造在沙箱内运行无头 Agent 的命令。"""

    @abstractmethod
    def agent_env(self, workspace: Workspace) -> dict[str, str]:
        """Agent 进程需要的隔离环境变量（宿主机路径或容器内路径）。"""

    @abstractmethod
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
        """执行命令并流式输出；超时 / 取消时终止整个进程树。"""

    @abstractmethod
    def git(self, workspace: Workspace, args: list[str], *, timeout_seconds: float = 300):
        """在仓库内跑 git；失败抛 ``RunnerError``，成功返回 ``CommandResult``。"""

    @abstractmethod
    def cleanup(self, workspace: Workspace | None, *, keep: bool = False) -> None:
        """删除工作区与容器；``keep`` 只保留宿主工作区目录（失败现场）。"""

    def snapshot(self, workspace: Workspace, *, label: str) -> list[Path]:
        """失败现场快照（补丁 / 状态）；默认不产生，远端 Runner 覆盖。"""
        return []


def agent_env_for(workspace: Workspace) -> dict[str, str]:
    """宿主机路径下的 Agent 隔离环境（LocalDirRunner 与 DockerRunner 共用规则）。"""

    home = workspace.root / "keeper-home"
    return {
        "KEEPER_HOME": str(home),
        "KEEPER_SKILLS_HOME": str(home / "skills"),
        "KEEPER_FILE_HISTORY": "0",
        "KEEPER_MEMORY_AUTO": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }


__all__ = [
    "CommandResult",
    "OutputCallback",
    "RunnerError",
    "SandboxRunner",
    "StopCheck",
    "Workspace",
    "agent_env_for",
    "git_auth_env",
    "run_process",
    "split_http_credentials",
]
