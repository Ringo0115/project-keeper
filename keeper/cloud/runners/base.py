# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""SandboxRunner 抽象：工作区准备、命令执行、Git 操作与清理。

M3 只有 ``LocalDirRunner``（宿主机临时目录）；M4 增加 Docker 容器实现。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# on_output(stream, line)，stream 为 "stdout" / "stderr"。
OutputCallback = Callable[[str, str], None]
# should_stop() 返回 True 时 Runner 终止当前命令。
StopCheck = Callable[[], bool]


@dataclass
class Workspace:
    """一个任务独占的工作区。"""

    root: Path
    repo: Path
    base_sha: str = ""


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
    def cleanup(self, workspace: Workspace | None) -> None:
        """删除工作区；必须可重复调用。"""
