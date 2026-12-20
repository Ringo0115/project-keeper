# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Celery Worker：执行单个云端任务并归档状态、日志与产物。

流程：preparing（clone）→ running（无头 Agent）→ 验收 Hook（可选，失败
回传 Agent 自修，超限转人工）→ pushing（commit/push）→ 成功 / 失败 /
取消，最后无论结果都清理工作区。
"""

from __future__ import annotations

import os
import re
import socket
import threading
import time
from dataclasses import dataclass
from datetime import timedelta, timezone

from sqlalchemy import select

from keeper.cloud import service
from keeper.cloud.celery_app import TASK_EXECUTE_CLOUD_TASK, TASK_REAP_STALE_TASKS, app
from keeper.cloud.config import CloudConfig, load_cloud_config
from keeper.cloud.db import create_db_engine, create_session_factory, session_scope
from keeper.cloud.model_config import agent_env as model_agent_env
from keeper.cloud.model_config import effective_model_config
from keeper.cloud.models import (
    CloudTask,
    CloudTaskAttempt,
    CloudTaskLog,
    LogStream,
    TaskStatus,
    utcnow,
)
from keeper.cloud.runners.base import CommandResult, RunnerError, SandboxRunner, Workspace
from keeper.cloud.runners.docker_runner import DockerRunner
from keeper.cloud.verification import build_fix_prompt, run_verification

HEARTBEAT_INTERVAL_SECONDS = 15
ACTIVE_ATTEMPT_STATUSES = (
    TaskStatus.PREPARING,
    TaskStatus.RUNNING,
    TaskStatus.PUSHING,
)


# --------------------------------------------------------------------- redaction


_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_SECRET_ENV_NAME = re.compile(
    r"(?:^|_)(?:API_?KEY|KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)(?:_|$)",
    re.I,
)
_GENERIC_SECRETS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
)


class Redactor:
    """把凭据从日志 / 错误信息中抹掉（AC-15）。"""

    def __init__(self, extra_secrets: list[str] | None = None):
        secrets = set(extra_secrets or [])
        for name, value in os.environ.items():
            if value and len(value) >= 8 and _SECRET_ENV_NAME.search(name):
                secrets.add(value)
        self._secrets = sorted(secrets, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        if not text:
            return text
        text = _URL_USERINFO.sub(r"\1***@", text)
        text = _BEARER.sub(r"\1***", text)
        for secret in self._secrets:
            text = text.replace(secret, "***")
        for pattern in _GENERIC_SECRETS:
            text = pattern.sub("***", text)
        return text


# ------------------------------------------------------------------ log writer


class TaskLogWriter:
    """缓冲写 ``cloud_task_logs``；内容落库前统一脱敏。"""

    def __init__(
        self,
        session_factory,
        task_id: str,
        attempt_no: int,
        *,
        redact: Redactor | None = None,
        batch_size: int = 50,
    ):
        self.session_factory = session_factory
        self.task_id = task_id
        self.attempt_no = attempt_no
        self.redact = redact or Redactor()
        self.batch_size = batch_size
        self._buffer: list[tuple[str, str]] = []

    def write(self, stream: str, line: str) -> None:
        if line is None:
            return
        content = self.redact(str(line))
        if not content:
            return
        if stream not in LogStream.ALL:
            stream = LogStream.SYSTEM
        self._buffer.append((stream, content))
        if len(self._buffer) >= self.batch_size:
            self.flush()

    def system(self, text: str) -> None:
        self.write(LogStream.SYSTEM, text)
        self.flush()

    def flush(self) -> None:
        if not self._buffer:
            return
        rows, self._buffer = self._buffer, []
        try:
            with session_scope(self.session_factory) as session:
                session.add_all(
                    [
                        CloudTaskLog(
                            task_id=self.task_id,
                            attempt_no=self.attempt_no,
                            stream=stream,
                            content=content,
                        )
                        for stream, content in rows
                    ]
                )
        except Exception:  # noqa: BLE001 - 日志写失败不应改变任务结果
            self._buffer = rows + self._buffer

    def close(self) -> None:
        self.flush()


class _Heartbeat(threading.Thread):
    def __init__(self, session_factory, attempt_id: int, interval: float):
        super().__init__(daemon=True, name="keeper-cloud-heartbeat")
        self.session_factory = session_factory
        self.attempt_id = attempt_id
        self.interval = max(1.0, interval)
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.wait(self.interval):
            try:
                with session_scope(self.session_factory) as session:
                    attempt = session.get(CloudTaskAttempt, self.attempt_id)
                    if attempt is not None and attempt.ended_at is None:
                        attempt.heartbeat_at = utcnow()
            except Exception:  # noqa: BLE001 - 心跳失败交给 M4 巡检兜底
                pass

    def stop(self) -> None:
        self._stop_event.set()


# ---------------------------------------------------------------- task context


@dataclass
class RunContext:
    task_id: str
    attempt_id: int
    attempt_no: int
    worker_type: str
    repo_url: str
    base_branch: str
    target_branch: str
    title: str
    prompt: str
    acceptance_criteria: list[str]
    extra_instruction: str | None


def _begin_attempt(session_factory, task_id: str) -> tuple[RunContext | None, str]:
    """把任务从 queued 推进到 preparing；返回 ``(context, outcome)``。"""

    with session_scope(session_factory) as session:
        task = session.get(CloudTask, task_id)
        if task is None:
            return None, "missing"
        attempt = session.scalar(
            select(CloudTaskAttempt).where(
                CloudTaskAttempt.task_id == task_id,
                CloudTaskAttempt.attempt_no == task.current_attempt,
            )
        )
        if task.status == TaskStatus.CANCELLED:
            if attempt is not None and attempt.status in TaskStatus.CANCELLABLE:
                attempt.status = TaskStatus.CANCELLED
                attempt.ended_at = utcnow()
            return None, "cancelled"
        if task.status != TaskStatus.QUEUED:
            return None, "skipped"

        task.status = TaskStatus.PREPARING
        if attempt is None:
            attempt = CloudTaskAttempt(
                attempt_no=task.current_attempt or 1, status=TaskStatus.PREPARING
            )
            session.add(attempt)
            session.flush()
        attempt.status = TaskStatus.PREPARING
        attempt.started_at = utcnow()
        attempt.heartbeat_at = utcnow()
        attempt.worker_host = socket.gethostname()[:255]

        return (
            RunContext(
                task_id=task.id,
                attempt_id=attempt.id,
                attempt_no=attempt.attempt_no,
                worker_type=task.worker_type,
                repo_url=task.repo_url,
                base_branch=task.base_branch,
                target_branch=task.target_branch,
                title=task.title,
                prompt=task.prompt,
                acceptance_criteria=list(task.acceptance_criteria or []),
                extra_instruction=attempt.extra_instruction,
            ),
            "started",
        )


def _set_phase(session_factory, context: RunContext, phase: str) -> str:
    """推进到 running / pushing。

    成功返回目标 phase；无法推进时返回任务当前状态（可能是 cancelled 或
    巡检已收尾的 failed），调用方据此决定如何收尾。
    """

    with session_scope(session_factory) as session:
        task = session.get(CloudTask, context.task_id)
        attempt = session.get(CloudTaskAttempt, context.attempt_id)
        if task is None or attempt is None:
            return TaskStatus.FAILED
        if not service.can_transition(task.status, phase):
            return task.status
        task.status = phase
        attempt.status = phase
        attempt.heartbeat_at = utcnow()
        return phase


def _is_cancelled(session_factory, task_id: str) -> bool:
    try:
        with session_scope(session_factory) as session:
            status = session.scalar(
                select(CloudTask.status).where(CloudTask.id == task_id)
            )
            return status == TaskStatus.CANCELLED
    except Exception:  # noqa: BLE001 - 读不到状态时继续执行，交给最终收尾
        return False


def _finish(
    session_factory,
    context: RunContext,
    status: str,
    *,
    redact: Redactor,
    commit_sha: str | None = None,
    diff_summary: dict | None = None,
    result_summary: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    exit_code: int | None = None,
) -> str:
    """写最终状态；用户已取消时以 cancelled 为准，不被成功覆盖。"""

    with session_scope(session_factory) as session:
        task = session.get(CloudTask, context.task_id)
        attempt = session.get(CloudTaskAttempt, context.attempt_id)
        if task is None:
            return status
        if task.status in TaskStatus.TERMINAL:
            # 已被用户取消或巡检标记 WORKER_LOST：迟到的结果不能覆盖终态。
            if (
                task.status == TaskStatus.CANCELLED
                and attempt is not None
                and attempt.ended_at is None
            ):
                attempt.status = TaskStatus.CANCELLED
                attempt.ended_at = utcnow()
            return task.status

        task.status = status
        task.commit_sha = commit_sha
        task.diff_summary = diff_summary
        task.result_summary = _cap(redact(result_summary)) if result_summary else None
        task.error_code = error_code
        task.error_message = _cap(redact(error_message)) if error_message else None

        if attempt is not None:
            attempt.status = status
            attempt.ended_at = utcnow()
            attempt.heartbeat_at = utcnow()
            attempt.exit_code = exit_code
            attempt.error_code = error_code
            attempt.error_message = _cap(redact(error_message)) if error_message else None
        return status


# ------------------------------------------------------------------- prompt


def _one_line(text: str, limit: int = 72) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _cap(text: str | None, limit: int = 4000) -> str | None:
    if text is None:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_agent_prompt(context: RunContext) -> str:
    lines = [
        "你正在云端隔离工作区中执行一个任务。请直接修改工作区里的代码，完成后停止。",
        "",
        f"任务：{context.prompt}",
    ]
    if context.acceptance_criteria:
        lines += ["", "验收标准："]
        lines += [f"- {item}" for item in context.acceptance_criteria]
    if context.extra_instruction:
        lines += ["", f"补充说明：{context.extra_instruction}"]
    lines += [
        "",
        "注意：不要执行 git commit 或 git push，平台会自动处理；不要修改 .agent/ 目录。",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------- git ops


def _commit_changes(
    runner: SandboxRunner,
    workspace: Workspace,
    context: RunContext,
    *,
    timeout_seconds: float,
) -> str:
    status = runner.git(
        workspace, ["status", "--porcelain"], timeout_seconds=timeout_seconds
    ).stdout.strip()
    if status:
        runner.git(
            workspace, ["add", "-A", "--", "."], timeout_seconds=timeout_seconds
        )
        message = f"keeper: {_one_line(context.title or context.prompt)}"
        runner.git(
            workspace,
            ["commit", "--no-verify", "-m", message],
            timeout_seconds=timeout_seconds,
        )
    return runner.git(
        workspace, ["rev-parse", "HEAD"], timeout_seconds=timeout_seconds
    ).stdout.strip()


def _diff_summary(
    runner: SandboxRunner,
    workspace: Workspace,
    head_sha: str,
    *,
    timeout_seconds: float,
) -> dict:
    output = runner.git(
        workspace,
        ["diff", "--numstat", f"{workspace.base_sha}..{head_sha}"],
        timeout_seconds=timeout_seconds,
    ).stdout
    files: list[str] = []
    insertions = 0
    deletions = 0
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, removed, path = parts
        insertions += int(added) if added.isdigit() else 0
        deletions += int(removed) if removed.isdigit() else 0
        files.append(path)
    return {
        "files_changed": len(files),
        "insertions": insertions,
        "deletions": deletions,
        "files": files[:100],
    }


def _summary_text(diff_summary: dict) -> str:
    return (
        f"{diff_summary['files_changed']} files changed "
        f"(+{diff_summary['insertions']}/-{diff_summary['deletions']})"
    )


# ---------------------------------------------------------------- orchestration


def run_cloud_task(
    task_id: str,
    *,
    session_factory,
    config: CloudConfig,
    runner: SandboxRunner,
    agent_command_builder=None,
) -> str:
    """执行一个任务；返回最终状态字符串。测试可直接调用并注入 Agent 命令。"""

    context, outcome = _begin_attempt(session_factory, task_id)
    if context is None:
        return outcome

    # 任务开始时读一次生效的模型配置；之后改配置只影响新任务。
    with session_scope(session_factory) as session:
        model_config = effective_model_config(session)
    redact = Redactor(
        extra_secrets=[model_config.api_key] if model_config.api_key else None
    )
    model_env = model_agent_env(
        model_config, include_credentials=not config.llm_proxy_url
    )
    logs = TaskLogWriter(session_factory, task_id, context.attempt_no, redact=redact)
    heartbeat = _Heartbeat(
        session_factory,
        context.attempt_id,
        min(HEARTBEAT_INTERVAL_SECONDS, max(1, config.heartbeat_timeout_seconds / 4)),
    )
    workspace: Workspace | None = None
    deadline = time.monotonic() + max(1.0, float(config.task_timeout_seconds))

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    heartbeat.start()
    try:
        logs.system(
            f"preparing workspace: {context.base_branch} @ {context.repo_url}"
        )
        try:
            workspace = runner.prepare(
                task_id=context.task_id,
                repo_url=context.repo_url,
                base_branch=context.base_branch,
                timeout_seconds=remaining(),
            )
        except RunnerError as exc:
            logs.system(f"git clone failed: {exc.message}")
            final = _finish(
                session_factory,
                context,
                TaskStatus.FAILED,
                redact=redact,
                error_code="TASK_TIMEOUT" if exc.timed_out else "GIT_CLONE_FAILED",
                error_message=exc.message,
            )
            logs.system(f"task finished: {final}")
            return final

        if _is_cancelled(session_factory, task_id):
            final = _finish(session_factory, context, TaskStatus.CANCELLED, redact=redact)
            logs.system(f"task finished: {final}")
            return final
        if remaining() <= 0:
            final = _finish(
                session_factory,
                context,
                TaskStatus.FAILED,
                redact=redact,
                error_code="TASK_TIMEOUT",
                error_message=f"task exceeded {config.task_timeout_seconds}s",
            )
            logs.system(f"task finished: {final}")
            return final

        phase = _set_phase(session_factory, context, TaskStatus.RUNNING)
        if phase != TaskStatus.RUNNING:
            if phase == TaskStatus.CANCELLED:
                final = _finish(
                    session_factory, context, TaskStatus.CANCELLED, redact=redact
                )
            else:
                final = phase
            logs.system(f"task finished: {final}")
            return final

        prompt = build_agent_prompt(context)
        command = (
            agent_command_builder(workspace, prompt)
            if agent_command_builder is not None
            else runner.build_agent_command(workspace, prompt)
        )
        logs.system(
            f"model: {model_config.provider}/{model_config.model or '(unset)'} "
            f"effort={model_config.reasoning_effort}"
        )
        logs.system("agent started")
        agent_run_env = dict(runner.agent_env(workspace))
        agent_run_env.update(model_env)
        result: CommandResult = runner.run_command(
            workspace,
            command,
            env=agent_run_env,
            timeout_seconds=max(1.0, remaining()),
            on_output=logs.write,
            should_stop=lambda: _is_cancelled(session_factory, task_id),
        )
        logs.flush()

        if result.cancelled or _is_cancelled(session_factory, task_id):
            final = _finish(session_factory, context, TaskStatus.CANCELLED, redact=redact)
            logs.system(f"task finished: {final}")
            return final
        if result.timed_out:
            final = _finish(
                session_factory,
                context,
                TaskStatus.FAILED,
                redact=redact,
                error_code="TASK_TIMEOUT",
                error_message=f"task exceeded {config.task_timeout_seconds}s",
                exit_code=result.exit_code,
            )
            logs.system(f"task finished: {final}")
            return final
        if result.exit_code != 0:
            final = _finish(
                session_factory,
                context,
                TaskStatus.FAILED,
                redact=redact,
                error_code="AGENT_EXECUTION_FAILED",
                error_message=f"agent exited with code {result.exit_code}",
                exit_code=result.exit_code,
            )
            logs.system(f"task finished: {final}")
            return final

        # 验收 Hook：commit/push 之前在工作区跑验收命令。失败则把干净的
        # 失败输出回传给 Agent 触发自修；超过最大重试次数挂起转人工。
        verify_commands = tuple(config.verify_commands or ())
        if verify_commands:
            max_retries = max(0, int(config.verify_max_retries))
            failures = 0
            while True:
                outcome = run_verification(
                    runner,
                    workspace,
                    verify_commands,
                    env=agent_run_env,
                    timeout_seconds=float(config.verify_timeout_seconds),
                    deadline=deadline,
                    should_stop=lambda: _is_cancelled(session_factory, task_id),
                )
                if outcome.cancelled or _is_cancelled(session_factory, task_id):
                    final = _finish(
                        session_factory, context, TaskStatus.CANCELLED, redact=redact
                    )
                    logs.system(f"task finished: {final}")
                    return final
                if outcome.passed:
                    logs.system(
                        f"verification passed ({len(verify_commands)} command(s))"
                    )
                    break

                # 任务总时限耗尽（含验收命令用完了剩余时间）：按超时收尾，
                # 不要记成验收失败或再起一轮自修。
                if remaining() <= 0:
                    final = _finish(
                        session_factory,
                        context,
                        TaskStatus.FAILED,
                        redact=redact,
                        error_code="TASK_TIMEOUT",
                        error_message=f"task exceeded {config.task_timeout_seconds}s",
                        exit_code=outcome.exit_code,
                    )
                    logs.system(f"task finished: {final}")
                    return final

                failures += 1
                command_label = _one_line(outcome.command or "", 120)
                if outcome.timed_out and outcome.exit_code is None:
                    reason = f"{command_label} timed out"
                else:
                    reason = f"{command_label} exited {outcome.exit_code}"
                logs.system(
                    f"verification failed ({failures}/{max_retries + 1}): {reason}"
                )
                logs.system(f"verification output:\n{outcome.output}")
                if failures > max_retries:
                    final = _finish(
                        session_factory,
                        context,
                        TaskStatus.FAILED,
                        redact=redact,
                        error_code="VERIFICATION_FAILED",
                        error_message=(
                            f"verification failed after {failures} attempt(s): {reason}"
                        ),
                        exit_code=outcome.exit_code,
                    )
                    logs.system(
                        "verification retries exhausted; handing off to a human"
                    )
                    logs.system(f"task finished: {final}")
                    return final

                fix_prompt = build_fix_prompt(
                    task_prompt=context.prompt,
                    acceptance_criteria=context.acceptance_criteria,
                    failure_number=failures,
                    max_retries=max_retries,
                    outcome=outcome,
                )
                logs.system(
                    f"feeding verification failure back to agent "
                    f"(fix round {failures}/{max_retries})"
                )
                fix_command = (
                    agent_command_builder(workspace, fix_prompt)
                    if agent_command_builder is not None
                    else runner.build_agent_command(workspace, fix_prompt)
                )
                result = runner.run_command(
                    workspace,
                    fix_command,
                    env=agent_run_env,
                    timeout_seconds=max(1.0, remaining()),
                    on_output=logs.write,
                    should_stop=lambda: _is_cancelled(session_factory, task_id),
                )
                logs.flush()
                if result.cancelled or _is_cancelled(session_factory, task_id):
                    final = _finish(
                        session_factory, context, TaskStatus.CANCELLED, redact=redact
                    )
                    logs.system(f"task finished: {final}")
                    return final
                if result.timed_out:
                    final = _finish(
                        session_factory,
                        context,
                        TaskStatus.FAILED,
                        redact=redact,
                        error_code="TASK_TIMEOUT",
                        error_message=f"task exceeded {config.task_timeout_seconds}s",
                        exit_code=result.exit_code,
                    )
                    logs.system(f"task finished: {final}")
                    return final
                if result.exit_code != 0:
                    final = _finish(
                        session_factory,
                        context,
                        TaskStatus.FAILED,
                        redact=redact,
                        error_code="AGENT_EXECUTION_FAILED",
                        error_message=f"agent exited with code {result.exit_code}",
                        exit_code=result.exit_code,
                    )
                    logs.system(f"task finished: {final}")
                    return final

        phase = _set_phase(session_factory, context, TaskStatus.PUSHING)
        if phase != TaskStatus.PUSHING:
            if phase == TaskStatus.CANCELLED:
                final = _finish(
                    session_factory, context, TaskStatus.CANCELLED, redact=redact
                )
            else:
                final = phase
            logs.system(f"task finished: {final}")
            return final

        try:
            if remaining() <= 0:
                logs.system("task deadline reached before push")
                final = _finish(
                    session_factory,
                    context,
                    TaskStatus.FAILED,
                    redact=redact,
                    error_code="TASK_TIMEOUT",
                    error_message=f"task exceeded {config.task_timeout_seconds}s",
                    exit_code=0,
                )
                logs.system(f"task finished: {final}")
                return final

            head_sha = _commit_changes(
                runner, workspace, context, timeout_seconds=max(1.0, remaining())
            )
            if head_sha == workspace.base_sha:
                diff_summary = {
                    "files_changed": 0,
                    "insertions": 0,
                    "deletions": 0,
                    "files": [],
                }
                final = _finish(
                    session_factory,
                    context,
                    TaskStatus.SUCCEEDED,
                    redact=redact,
                    commit_sha=None,
                    diff_summary=diff_summary,
                    result_summary="no code changes",
                    exit_code=0,
                )
                logs.system("no code changes; nothing to push")
                logs.system(f"task finished: {final}")
                return final

            diff_summary = _diff_summary(
                runner, workspace, head_sha, timeout_seconds=max(1.0, remaining())
            )
            try:
                runner.git(
                    workspace,
                    [
                        "push",
                        "--force",
                        "origin",
                        f"HEAD:refs/heads/{context.target_branch}",
                    ],
                    timeout_seconds=max(1.0, min(600.0, remaining())),
                )
            except RunnerError as exc:
                logs.system(f"git push failed: {exc.message}")
                final = _finish(
                    session_factory,
                    context,
                    TaskStatus.FAILED,
                    redact=redact,
                    error_code="TASK_TIMEOUT" if exc.timed_out else "GIT_PUSH_FAILED",
                    error_message=exc.message,
                    exit_code=0,
                )
                logs.system(f"task finished: {final}")
                return final

            final = _finish(
                session_factory,
                context,
                TaskStatus.SUCCEEDED,
                redact=redact,
                commit_sha=head_sha,
                diff_summary=diff_summary,
                result_summary=_summary_text(diff_summary),
                exit_code=0,
            )
            logs.system(
                f"pushed {head_sha[:12]} to {context.target_branch}"
            )
            logs.system(f"task finished: {final}")
            return final
        except RunnerError as exc:
            logs.system(f"git step failed: {exc.message}")
            final = _finish(
                session_factory,
                context,
                TaskStatus.FAILED,
                redact=redact,
                error_code="TASK_TIMEOUT" if exc.timed_out else "AGENT_EXECUTION_FAILED",
                error_message=exc.message,
                exit_code=0,
            )
            logs.system(f"task finished: {final}")
            return final
    except Exception as exc:  # noqa: BLE001 - Worker 不能让异常逃逸成静默卡死
        message = f"{type(exc).__name__}: {exc}"
        logs.system(f"worker error: {message}")
        final = _finish(
            session_factory,
            context,
            TaskStatus.FAILED,
            redact=redact,
            error_code="AGENT_EXECUTION_FAILED",
            error_message=message,
        )
        logs.system(f"task finished: {final}")
        return final
    finally:
        heartbeat.stop()
        if workspace is not None:
            failed = locals().get("final") == TaskStatus.FAILED
            if failed:
                try:
                    snapshots = runner.snapshot(
                        workspace,
                        label=f"{context.task_id}-attempt-{context.attempt_no}",
                    )
                    if snapshots:
                        logs.system(
                            "failure snapshot saved: "
                            + ", ".join(str(path) for path in snapshots)
                        )
                except Exception as exc:  # 快照失败不能掩盖任务终态
                    logs.system(
                        f"failure snapshot failed: {type(exc).__name__}: {exc}"
                    )
            keep = failed and config.keep_failed_workspaces
            logs.system("keeping failed workspace" if keep else "cleaning workspace")
            logs.flush()
            runner.cleanup(workspace, keep=keep)
        logs.close()


# --------------------------------------------------------------------- celery


def build_runner(worker_type: str, config: CloudConfig) -> SandboxRunner:
    if worker_type == "docker":
        return DockerRunner(
            config.workspace_root,
            image=config.task_image,
            docker_bin=config.docker_bin,
            network=config.docker_network,
            user=config.docker_user,
            read_only_rootfs=config.docker_read_only,
            memory=config.docker_memory,
            cpus=config.docker_cpus,
            pids_limit=config.docker_pids_limit,
            llm_proxy_url=config.llm_proxy_url,
            egress_proxy_url=config.egress_proxy_url,
        )
    raise RunnerError(f"unsupported worker_type: {worker_type!r}")


def _fail_unavailable_runner(session_factory, task_id: str, message: str) -> None:
    context = _begin_attempt(session_factory, task_id)[0]
    if context is None:
        return
    redact = Redactor()
    logs = TaskLogWriter(session_factory, task_id, context.attempt_no, redact=redact)
    logs.system(message)
    final = _finish(
        session_factory,
        context,
        TaskStatus.FAILED,
        redact=redact,
        error_code="AGENT_EXECUTION_FAILED",
        error_message=message,
    )
    logs.system(f"task finished: {final}")
    logs.close()


# -------------------------------------------------------------------- reaper


def reap_stale(session_factory, config: CloudConfig, *, now=None) -> list[str]:
    """把心跳超时的活跃任务收尾为 ``failed / WORKER_LOST``。

    返回被收尾的 task id 列表。Docker 任务还会尽力删除可能残留的容器。
    """

    current = now or utcnow()
    cutoff = current - timedelta(seconds=max(1, config.heartbeat_timeout_seconds))
    stale: list[tuple[str, str]] = []

    with session_scope(session_factory) as session:
        rows = session.execute(
            select(CloudTaskAttempt, CloudTask)
            .join(CloudTask, CloudTaskAttempt.task_id == CloudTask.id)
            .where(CloudTaskAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES))
        ).all()
        for attempt, task in rows:
            if task.status not in ACTIVE_ATTEMPT_STATUSES:
                continue
            seen = attempt.heartbeat_at or attempt.started_at or task.updated_at
            if seen is None:
                continue
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            if seen > cutoff:
                continue

            message = (
                f"worker heartbeat timed out after "
                f"{config.heartbeat_timeout_seconds}s"
            )
            task.status = TaskStatus.FAILED
            task.error_code = "WORKER_LOST"
            task.error_message = message
            attempt.status = TaskStatus.FAILED
            attempt.ended_at = current
            attempt.error_code = "WORKER_LOST"
            attempt.error_message = message
            session.add(
                CloudTaskLog(
                    task_id=task.id,
                    attempt_no=attempt.attempt_no,
                    stream=LogStream.SYSTEM,
                    content=f"worker lost: {message}",
                )
            )
            stale.append((task.id, task.worker_type))

    # 容器清理在事务外做，失败不影响任务已落库的终态。
    for task_id, worker_type in stale:
        if worker_type == "docker":
            try:
                DockerRunner.cleanup_orphan(
                    task_id,
                    workspace_root=config.workspace_root,
                    docker_bin=config.docker_bin,
                )
            except Exception:  # noqa: BLE001 - 跨主机清理只能尽力而为
                pass
    return [task_id for task_id, _ in stale]


@app.task(name=TASK_REAP_STALE_TASKS)
def reap_stale_tasks() -> list[str]:
    config = load_cloud_config()
    engine = create_db_engine(config.database_url)
    session_factory = create_session_factory(engine)
    try:
        return reap_stale(session_factory, config)
    finally:
        engine.dispose()


@app.task(name=TASK_EXECUTE_CLOUD_TASK, bind=True)
def execute_cloud_task(self, task_id: str) -> str:
    config = load_cloud_config()
    engine = create_db_engine(config.database_url)
    session_factory = create_session_factory(engine)
    try:
        with session_scope(session_factory) as session:
            task = session.get(CloudTask, task_id)
            if task is None:
                return "missing"
            worker_type = task.worker_type
        try:
            runner = build_runner(worker_type, config)
        except Exception as exc:  # noqa: BLE001 - Runner 未实现时明确失败
            message = f"cannot build runner {worker_type!r}: {exc}"
            _fail_unavailable_runner(session_factory, task_id, message)
            return TaskStatus.FAILED
        return run_cloud_task(
            task_id,
            session_factory=session_factory,
            config=config,
            runner=runner,
        )
    finally:
        engine.dispose()
