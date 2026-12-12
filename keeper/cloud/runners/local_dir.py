# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""LocalDirRunner：每任务一个宿主机临时目录（开发联调 / M3）。

生产环境用 M4 的 DockerRunner 获得真正的隔离。
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from keeper.cloud.runners.base import (
    CommandResult,
    OutputCallback,
    RunnerError,
    SandboxRunner,
    StopCheck,
    Workspace,
)
from keeper.process_kill import kill_process_tree
from keeper.subprocess_flags import hidden_window_kwargs

_CAPTURE_LIMIT = 1_000_000  # 每个流最多保留 1MB，避免 Agent 长输出吃内存。
_POLL_SECONDS = 0.05
_STOP_CHECK_SECONDS = 0.5


def _force_remove(func, path, _exc_info) -> None:
    try:
        os.chmod(path, 0o700)
        func(path)
    except OSError:
        pass


class LocalDirRunner(SandboxRunner):
    name = "local_dir"

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        git_executable: str = "git",
        clone_timeout_seconds: float = 600,
    ):
        self.workspace_root = Path(workspace_root)
        self.git_executable = git_executable
        self.clone_timeout_seconds = clone_timeout_seconds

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
        root = Path(
            tempfile.mkdtemp(
                prefix=f"keeper-{task_id[:8]}-", dir=str(self.workspace_root)
            )
        )
        repo = root / "repo"
        bootstrap = Workspace(root=root, repo=root)
        clone_timeout = self.clone_timeout_seconds
        if timeout_seconds is not None:
            clone_timeout = max(1.0, min(clone_timeout, timeout_seconds))
        try:
            result = self.run_command(
                bootstrap,
                [
                    self.git_executable,
                    "-c",
                    "core.autocrlf=false",
                    "clone",
                    "--quiet",
                    "--branch",
                    base_branch,
                    "--",
                    repo_url,
                    str(repo),
                ],
                timeout_seconds=clone_timeout,
            )
            if not result.ok:
                detail = (result.stderr or result.stdout or "").strip()
                raise RunnerError(
                    f"git clone failed (exit {result.exit_code}): {detail}",
                    command=result.command,
                    timed_out=result.timed_out,
                )
            workspace = Workspace(root=root, repo=repo)
            self.git(workspace, ["config", "core.autocrlf", "false"])
            self.git(workspace, ["config", "user.name", "keeper-cloud"])
            self.git(workspace, ["config", "user.email", "keeper-cloud@localhost"])
            # Agent 会话 / 记忆写进仓库内的 .agent/，不能进入任务 diff。
            self._ensure_excluded(workspace, ".agent/")
            workspace.base_sha = self.git(workspace, ["rev-parse", "HEAD"]).stdout.strip()
            return workspace
        except Exception:
            self.cleanup(bootstrap)
            raise

    def _ensure_excluded(self, workspace: Workspace, pattern: str) -> None:
        exclude = workspace.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if pattern not in existing.splitlines():
            with exclude.open("a", encoding="utf-8", newline="\n") as handle:
                if existing and not existing.endswith("\n"):
                    handle.write("\n")
                handle.write(pattern + "\n")

    # ---------------------------------------------------------------- agent cmd

    def build_agent_command(self, workspace: Workspace, prompt: str) -> list[str]:
        return [
            sys.executable,
            "-m",
            "keeper",
            "--root",
            str(workspace.repo),
            "--permission-mode",
            "full-access",
            "--no-tidy",
            "--",
            prompt,
        ]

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
        full_env = os.environ.copy()
        full_env["GIT_TERMINAL_PROMPT"] = "0"
        if env:
            full_env.update(env)

        kwargs: dict = {
            "cwd": str(workspace.repo),
            "env": full_env,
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

        try:
            process = subprocess.Popen(command, **kwargs)
        except OSError as exc:
            raise RunnerError(f"cannot start command: {exc}", command=command) from exc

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
            threading.Thread(
                target=reader, args=(process.stdout, "stdout"), daemon=True
            ),
            threading.Thread(
                target=reader, args=(process.stderr, "stderr"), daemon=True
            ),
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
                if (
                    should_stop is not None
                    and now - last_stop_check >= _STOP_CHECK_SECONDS
                ):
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

    # ---------------------------------------------------------------------- git

    def git(
        self, workspace: Workspace, args: list[str], *, timeout_seconds: float = 300
    ) -> CommandResult:
        command = [self.git_executable, "-C", str(workspace.repo), *args]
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

    def cleanup(self, workspace: Workspace | None) -> None:
        if workspace is None or not workspace.root.exists():
            return
        try:
            shutil.rmtree(workspace.root, onerror=_force_remove)
        except OSError:
            # 清理失败不应掩盖任务本身的最终状态。
            pass
