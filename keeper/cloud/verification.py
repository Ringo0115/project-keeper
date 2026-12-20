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
"""

from __future__ import annotations

import re
import shlex
import time
from dataclasses import dataclass

from keeper.cloud.runners.base import (
    OutputCallback,
    RunnerError,
    SandboxRunner,
    StopCheck,
    Workspace,
)

DEFAULT_MAX_OUTPUT_CHARS = 4000

_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass(frozen=True)
class VerificationOutcome:
    """一次完整验收（跑完全部命令或首个失败即停）的结果。"""

    passed: bool
    command: str | None = None
    exit_code: int | None = None
    output: str = ""
    cancelled: bool = False
    timed_out: bool = False


def split_command(command: str) -> list[str]:
    """把一条验收命令拆成 argv。

    云端容器是 Linux，统一按 POSIX 规则切分；不经过 shell，所以
    ``&&`` / 管道 / 重定向不可用——每条命令单独写进列表。
    """
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def clean_failure_output(
    stdout: str, stderr: str, *, max_chars: int = DEFAULT_MAX_OUTPUT_CHARS
) -> str:
    """提取干净的失败输出：优先 stderr，无内容回落 stdout，保留尾部。"""
    text = _ANSI_ESCAPE.sub("", stderr or "").strip()
    if not text:
        text = _ANSI_ESCAPE.sub("", stdout or "").strip()
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return "(no output)"
    if len(text) <= max_chars:
        return text
    return "…(earlier output truncated)…\n" + text[-max_chars:]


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


def build_fix_prompt(
    *,
    task_prompt: str,
    acceptance_criteria: list[str],
    failure_number: int,
    max_retries: int,
    outcome: VerificationOutcome,
) -> str:
    """生成自修提示：Agent 在同一个工作区里根据失败输出修复问题。"""
    exit_text = (
        f"exit code {outcome.exit_code}"
        if outcome.exit_code is not None
        else ("timed out" if outcome.timed_out else "failed to start")
    )
    lines = [
        "你上一轮对工作区的修改没有通过平台的验收检查。",
        "请直接在当前工作区修复下面报告的问题，修好后停止。",
        "",
        f"原始任务：{task_prompt}",
    ]
    if acceptance_criteria:
        lines += ["", "验收标准："]
        lines += [f"- {item}" for item in acceptance_criteria]
    lines += [
        "",
        f"失败的验收命令：{outcome.command}",
        f"结果：{exit_text}",
        f"这是第 {failure_number}/{max_retries} 次自动修复机会，再次失败任务会挂起转人工。",
        "",
        "失败输出：",
        "```",
        outcome.output,
        "```",
        "",
        "注意：保留上一轮已经正确的修改；不要执行 git commit 或 git push，平台会自动处理；不要修改 .agent/ 目录。",
    ]
    return "\n".join(lines)


__all__ = [
    "DEFAULT_MAX_OUTPUT_CHARS",
    "VerificationOutcome",
    "build_fix_prompt",
    "clean_failure_output",
    "run_verification",
    "split_command",
]
