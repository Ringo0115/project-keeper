# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""本地任务的确定性验收（Verification）与失败自修闭环。

验收命令来自项目配置 ``Project.verify_commands``：每条命令直接是 argv
数组，不经过 shell，因此没有引号 / 反斜杠 / 管道解析歧义。云端验收
（``keeper/cloud/verification.py``）的纯函数也放在这里共用，云端只保留
沙箱 runner 的编排。

本地执行的两条边界：

- 会话权限为 ``workspace-write`` / ``full-access`` 时，验收固定降回
  ``workspace-write`` 沙箱并设置 ``PYTHONDONTWRITEBYTECODE=1``——验收是
  用户预先配置的可信命令，但也不借验收偷偷扩大写权限；
- ``read-only`` 会话直接跳过验收并返回说明，不静默提权，也不违背 OS
  层的只读语义。

失败计数持久化在 ``Task.verify_failures``：连续失败超过
``verify_max_retries`` 才返回 ``block``；命令不存在、工作目录不存在、
沙箱初始化失败等配置 / 环境错误标成 ``config_error``，不计入重试次数。
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Sequence

from keeper.permissions import PermissionMode, parse_permission_mode
from keeper.sandbox import SandboxUnavailable, env_allow_from_env, run_sandboxed

if TYPE_CHECKING:  # pragma: no cover - 仅类型标注，避免运行时循环依赖
    from keeper.projects import Project
    from keeper.tasks import TaskStore

DEFAULT_MAX_OUTPUT_CHARS = 4000
READ_ONLY_SKIP_NOTE = "只读会话未执行验收"
DEFAULT_FIX_PROMPT_NOTE = (
    "注意：保留上一轮已经正确的修改；不要执行 git commit 或 git push，"
    "平台会自动处理；不要修改 .agent/ 目录。"
)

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
    skipped: bool = False
    skip_reason: str = ""
    config_error: bool = False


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


def outcome_exit_text(outcome: VerificationOutcome) -> str:
    """把失败原因压成一句短文本（供提示词 / block reason 复用）。"""
    if outcome.exit_code is not None:
        return f"exit code {outcome.exit_code}"
    if outcome.timed_out:
        return "timed out"
    return "failed to start"


def build_fix_prompt(
    *,
    task_prompt: str,
    acceptance_criteria: list[str] | tuple[str, ...],
    failure_number: int,
    max_retries: int,
    outcome: VerificationOutcome,
    closing_note: str = DEFAULT_FIX_PROMPT_NOTE,
) -> str:
    """生成自修提示：Agent 在同一个工作区里根据失败输出修复问题。"""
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
        f"结果：{outcome_exit_text(outcome)}",
        f"这是第 {failure_number}/{max_retries} 次自动修复机会，再次失败任务会挂起转人工。",
        "",
        "失败输出：",
        "```",
        outcome.output,
        "```",
        "",
        closing_note,
    ]
    return "\n".join(lines)


def format_command(argv: Sequence[str]) -> str:
    """展示用的命令文本；只用于日志 / 提示，不参与执行。"""
    parts = [str(part) for part in argv]
    try:
        return shlex.join(parts)
    except (TypeError, ValueError):
        return " ".join(parts)


def _resolve_executable(working_root: Path, name: str) -> str | None:
    """解析 argv[0]：裸命令走 PATH；带路径的相对路径相对 working_root。

    Windows 上 ``shutil.which`` 会补齐 ``.exe`` / ``.cmd`` / ``.bat`` 并
    返回真实入口；含反斜杠的相对路径不能按 keeper 进程 cwd 解析，必须按
    会话实际工作目录解析。
    """
    looks_like_path = (
        Path(name).is_absolute()
        or os.sep in name
        or (os.altsep is not None and os.altsep in name)
    )
    if not looks_like_path:
        return shutil.which(name)
    candidate = Path(name)
    if not candidate.is_absolute():
        candidate = working_root / candidate
    return shutil.which(str(candidate))


def _config_error(command: str | None, message: str) -> VerificationOutcome:
    return VerificationOutcome(
        passed=False,
        command=command,
        output=message,
        config_error=True,
    )


def run_local_verification(
    commands: Sequence[Sequence[str]],
    *,
    working_root: Path,
    permission_mode: object = PermissionMode.WORKSPACE_WRITE,
    timeout_seconds: float = 120,
    deadline_seconds: float = 300,
    env_allow: Iterable[str] | None = None,
) -> VerificationOutcome:
    """在 ``working_root`` 里依次执行验收命令；首个失败即停。

    ``working_root`` 必须是会话实际改代码的目录（worktree 会话下不是主
    仓库 root）。``timeout_seconds`` 是单条命令上限，``deadline_seconds``
    是整轮验收总预算：每条命令只能用剩余预算，避免多条命令把一轮总时限
    撑破。
    """
    command_list = [
        tuple(str(part) for part in command)
        for command in commands
        if list(command)
    ]
    if not command_list:
        return VerificationOutcome(passed=True)

    mode = parse_permission_mode(
        permission_mode, default=PermissionMode.WORKSPACE_WRITE
    )
    if mode is PermissionMode.READ_ONLY:
        return VerificationOutcome(
            passed=True, skipped=True, skip_reason=READ_ONLY_SKIP_NOTE
        )

    root = Path(working_root)
    if not root.is_dir():
        return _config_error(
            None, f"验收配置错误：工作目录不存在或不是目录: {root}"
        )

    try:
        deadline = time.monotonic() + max(0.0, float(deadline_seconds))
    except (TypeError, ValueError):
        return _config_error(None, "验收配置错误：verify_deadline_seconds 非法")
    try:
        per_command = max(0.0, float(timeout_seconds))
    except (TypeError, ValueError):
        return _config_error(None, "验收配置错误：verify_timeout_seconds 非法")

    allow = env_allow_from_env() if env_allow is None else tuple(env_allow)

    for argv in command_list:
        label = format_command(argv)
        resolved = _resolve_executable(root, argv[0])
        if resolved is None:
            return _config_error(
                label, f"验收配置错误：找不到可执行文件: {argv[0]!r}"
            )
        spawn_argv = [resolved, *argv[1:]]

        remaining = deadline - time.monotonic()
        if remaining <= 0 or per_command <= 0:
            return VerificationOutcome(
                passed=False,
                command=label,
                exit_code=None,
                output="verification deadline reached before the command could run",
                timed_out=True,
            )
        budget = min(per_command, remaining)

        try:
            result = run_sandboxed(
                spawn_argv,
                cwd=root,
                timeout=budget,
                env_allow=allow,
                # 验收固定 workspace-write：即使会话是 full-access 也不借
                # 验收扩大写边界；也不要生成 .pyc 污染工作区。
                mode=PermissionMode.WORKSPACE_WRITE,
                workspace=root,
                env_extra={"PYTHONDONTWRITEBYTECODE": "1"},
            )
        except FileNotFoundError as exc:
            return _config_error(
                label, f"验收配置错误：找不到可执行文件或工作目录: {exc}"
            )
        except SandboxUnavailable as exc:
            return _config_error(
                label, f"验收环境错误（沙箱不可用）: {exc}"
            )
        except (OSError, ValueError) as exc:
            return _config_error(label, f"验收配置错误：无法启动命令: {exc}")

        if result.timed_out:
            return VerificationOutcome(
                passed=False,
                command=label,
                exit_code=result.returncode,
                output=(
                    f"command timed out after {budget:g}s\n"
                    + clean_failure_output(result.stdout, result.stderr)
                ),
                timed_out=True,
            )
        if result.returncode != 0:
            return VerificationOutcome(
                passed=False,
                command=label,
                exit_code=result.returncode,
                output=clean_failure_output(result.stdout, result.stderr),
            )
    return VerificationOutcome(passed=True)


@dataclass(frozen=True)
class VerificationDecision:
    """一次“任务能否标 done”的统一判定结果。

    ``action``：

    - ``pass``：未配置验收或验收通过，可以完成；
    - ``skip``：只读会话跳过验收，可以完成并在 ``note`` 里注明原因；
    - ``retry``：验收失败且还有自修机会，调用方把 ``message`` 交回模型 /
      worker 继续修；
    - ``block``：验收重试耗尽或配置错误，调用方应把任务转 blocked。
    """

    action: str
    outcome: VerificationOutcome | None = None
    failure_number: int = 0
    max_retries: int = 0
    message: str = ""
    block_reason: str = ""
    note: str = ""
    config_error: bool = False


def evaluate_task_verification(
    project: "Project" | None,
    store: "TaskStore",
    task_id: str,
    *,
    working_root: Path,
    permission_mode: object = PermissionMode.WORKSPACE_WRITE,
) -> VerificationDecision:
    """共享的完成前验收判定：CompleteTaskTool 与 worker 收尾都走这里。

    这里会维护持久化的连续失败计数：通过时清零；普通失败加一，超过
    ``verify_max_retries`` 才返回 ``block``；配置 / 环境错误不计数。
    """
    commands = tuple(getattr(project, "verify_commands", ()) or ())
    if project is None or not commands:
        return VerificationDecision(action="pass")

    mode = parse_permission_mode(
        permission_mode, default=PermissionMode.WORKSPACE_WRITE
    )
    if mode is PermissionMode.READ_ONLY:
        return VerificationDecision(action="skip", note=READ_ONLY_SKIP_NOTE)

    max_retries = max(0, int(getattr(project, "verify_max_retries", 2)))
    outcome = run_local_verification(
        commands,
        working_root=working_root,
        permission_mode=mode,
        timeout_seconds=getattr(project, "verify_timeout_seconds", 120),
        deadline_seconds=getattr(project, "verify_deadline_seconds", 300),
    )

    if outcome.config_error:
        reason = outcome.output or "验收配置错误"
        return VerificationDecision(
            action="block",
            outcome=outcome,
            max_retries=max_retries,
            message=reason,
            block_reason=reason,
            config_error=True,
        )

    if outcome.passed:
        store.reset_verify_failures(task_id)
        if outcome.skipped:
            return VerificationDecision(
                action="skip",
                outcome=outcome,
                max_retries=max_retries,
                note=outcome.skip_reason or READ_ONLY_SKIP_NOTE,
            )
        return VerificationDecision(
            action="pass", outcome=outcome, max_retries=max_retries
        )

    failure_number = store.record_verify_failure(task_id)
    command_text = outcome.command or "(unknown)"
    exit_text = outcome_exit_text(outcome)
    if failure_number > max_retries:
        block_reason = (
            f"验收失败：连续 {failure_number} 次未通过"
            f"（自动修复上限 {max_retries} 次）；"
            f"最后失败命令：{command_text}（{exit_text}）\n{outcome.output}"
        )
        return VerificationDecision(
            action="block",
            outcome=outcome,
            failure_number=failure_number,
            max_retries=max_retries,
            message=outcome.output,
            block_reason=block_reason,
        )
    return VerificationDecision(
        action="retry",
        outcome=outcome,
        failure_number=failure_number,
        max_retries=max_retries,
        message=outcome.output,
    )


def build_retry_message(decision: VerificationDecision) -> str:
    """内置 loop 的 ERROR: 文案：干净报错 + 剩余自修次数。"""
    outcome = decision.outcome
    if outcome is None:
        return decision.message or "verification failed"
    return (
        f"verification failed ({decision.failure_number}/"
        f"{decision.max_retries}): {outcome.command or 'command'} "
        f"{outcome_exit_text(outcome)}\n"
        f"{decision.message}\n"
        "请修复后再次调用 complete_task；任务尚未标记完成。"
    )


__all__ = [
    "DEFAULT_FIX_PROMPT_NOTE",
    "DEFAULT_MAX_OUTPUT_CHARS",
    "READ_ONLY_SKIP_NOTE",
    "VerificationDecision",
    "VerificationOutcome",
    "build_fix_prompt",
    "build_retry_message",
    "clean_failure_output",
    "evaluate_task_verification",
    "format_command",
    "outcome_exit_text",
    "run_local_verification",
]
