# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""LocalDirRunner：每任务一个宿主机临时目录（开发联调 / M3）。

生产环境用 M4 的 DockerRunner 获得真正的隔离。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

from keeper.cloud.runners.base import (
    CommandResult,
    OutputCallback,
    RunnerError,
    SandboxRunner,
    StopCheck,
    Workspace,
    agent_env_for,
    run_process,
)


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

    def agent_env(self, workspace: Workspace) -> dict[str, str]:
        return agent_env_for(workspace)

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
        try:
            return run_process(
                command,
                cwd=str(workspace.repo),
                env=full_env,
                timeout_seconds=timeout_seconds,
                on_output=on_output,
                should_stop=should_stop,
            )
        except OSError as exc:
            raise RunnerError(f"cannot start command: {exc}", command=command) from exc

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

    def cleanup(self, workspace: Workspace | None, *, keep: bool = False) -> None:
        if workspace is None or keep or not workspace.root.exists():
            return
        try:
            shutil.rmtree(workspace.root, onerror=_force_remove)
        except OSError:
            # 清理失败不应掩盖任务本身的最终状态。
            pass
