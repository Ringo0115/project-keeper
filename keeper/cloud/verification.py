# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端任务的确定性验收 Hook（Verification Hook）。

流程：Agent 修改完工作区 → 在同一个任务容器里依次执行验收命令（单测 /
Build / Lint）→ 全部退出码 0 才进入 commit/push。

任一命令失败（非 0 退出码 / 超时）时：

- 截取干净的失败输出（优先 stderr，去掉 ANSI 控制符，截断到上限）；
- 作为自修提示回传给 Agent，重新进入一轮 Agent 执行；
- 连续失败超过 ``verify_max_retries`` 轮后任务以 ``VERIFICATION_FAILED``
  收尾，挂起转人工（不再自动烧 Token）。

平台无关的纯函数（``VerificationOutcome`` / ``clean_failure_output`` /
``build_fix_prompt``）放在 ``keeper.verification``，本地验收共用同一份。
"""

from __future__ import annotations

import shlex
import time

from keeper.cloud.runners.base import (
    OutputCallback,
    RunnerError,
    SandboxRunner,
    StopCheck,
    Workspace,
)
from keeper.verification import (
    DEFAULT_MAX_OUTPUT_CHARS,
    VerificationOutcome,
    build_fix_prompt,
    clean_failure_output,
)


def split_command(command: str) -> list[str]:
    """把一条验收命令拆成 argv。

    云端容器是 Linux，统一按 POSIX 规则切分；不经过 shell，所以
    ``&&`` / 管道 / 重定向不可用——每条命令单独写进列表。
    """
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def run_verification(
    runner: SandboxRunner,
    workspace: Workspace,
    commands: tuple[str, ...] | list[str],
    *,
    env: dict[str, str] | None = None,
    timeout_seconds: float,
    deadline: float | None = None,
    should_stop: StopCheck | None = None,
    on_output: OutputCallback | None = None,
) -> VerificationOutcome:
    """在任务工作区依次执行验收命令；首个失败即停并返回失败详情。

    ``timeout_seconds`` 是单条命令的上限；给了 ``deadline``（``time.monotonic``
    时间点）时，每条命令只能用剩余时间，预算耗尽直接按超时返回，不让多条
    命令各拿一份完整超时把任务总时限撑破。
    """

    for raw in commands:
        argv = split_command(raw)
        if not argv:
            continue
        budget = float(timeout_seconds)
        if deadline is not None:
            budget = min(budget, deadline - time.monotonic())
            if budget <= 0:
                return VerificationOutcome(
                    passed=False,
                    command=raw,
                    exit_code=None,
                    output="task deadline reached before the command could run",
                    timed_out=True,
                )
        try:
            result = runner.run_command(
                workspace,
                argv,
                env=env,
                timeout_seconds=budget,
                on_output=on_output,
                should_stop=should_stop,
            )
        except RunnerError as exc:
            return VerificationOutcome(
                passed=False,
                command=raw,
                exit_code=None,
                output=clean_failure_output("", exc.message),
                timed_out=exc.timed_out,
            )
        if result.cancelled:
            return VerificationOutcome(
                passed=False,
                command=raw,
                exit_code=result.exit_code,
                output=clean_failure_output(result.stdout, result.stderr),
                cancelled=True,
            )
        if result.timed_out:
            return VerificationOutcome(
                passed=False,
                command=raw,
                exit_code=result.exit_code,
                output=(
                    f"command timed out after {budget:.0f}s\n"
                    + clean_failure_output(result.stdout, result.stderr)
                ),
                timed_out=True,
            )
        if result.exit_code != 0:
            return VerificationOutcome(
                passed=False,
                command=raw,
                exit_code=result.exit_code,
                output=clean_failure_output(result.stdout, result.stderr),
            )
    return VerificationOutcome(passed=True)


__all__ = [
    "DEFAULT_MAX_OUTPUT_CHARS",
    "VerificationOutcome",
    "build_fix_prompt",
    "clean_failure_output",
    "run_verification",
    "split_command",
]
