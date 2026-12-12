# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""控制面业务编排：状态机、幂等、分支命名、取消 / 重试。"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from keeper.cloud.config import CloudConfig
from keeper.cloud.models import (
    CloudTask,
    CloudTaskAttempt,
    CloudTaskLog,
    TaskStatus,
    new_task_id,
)
from keeper.cloud.schemas import TaskCreateRequest

# 6.4 状态机严格流转表。终态只能通过 retry 回到 queued。
_TRANSITIONS: dict[str, frozenset[str]] = {
    TaskStatus.QUEUED: frozenset(
        {TaskStatus.PREPARING, TaskStatus.CANCELLED, TaskStatus.FAILED}
    ),
    TaskStatus.PREPARING: frozenset(
        {TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED}
    ),
    TaskStatus.RUNNING: frozenset(
        {TaskStatus.PUSHING, TaskStatus.CANCELLED, TaskStatus.FAILED}
    ),
    TaskStatus.PUSHING: frozenset({TaskStatus.SUCCEEDED, TaskStatus.FAILED}),
    TaskStatus.SUCCEEDED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


class CloudError(Exception):
    """带统一错误码的业务异常，由 API 层转成 ``{"code","message"}``。"""

    code = "VALIDATION_ERROR"
    status_code = 400

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class Unauthorized(CloudError):
    code = "UNAUTHORIZED"
    status_code = 401


class TaskNotFound(CloudError):
    code = "TASK_NOT_FOUND"
    status_code = 404


class InvalidStateTransition(CloudError):
    code = "INVALID_STATE_TRANSITION"
    status_code = 409


class BrokerUnavailable(CloudError):
    code = "BROKER_UNAVAILABLE"
    status_code = 503


def can_transition(current: str, target: str) -> bool:
    return target in _TRANSITIONS.get(current, frozenset())


def transition(task: CloudTask, target: str) -> None:
    """按冻结状态机变更任务状态；非法流转抛 ``InvalidStateTransition``。"""

    if not can_transition(task.status, target):
        raise InvalidStateTransition(
            f"cannot move task from {task.status!r} to {target!r}"
        )
    task.status = target


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


_SLUG_SEPARATORS = re.compile(r"[^a-z0-9]+")


def slugify(title: str, *, max_length: int = 40) -> str:
    """标题转分支 slug；纯中文等无 ASCII 字符时回落 ``task``。"""

    ascii_text = title.strip().lower().encode("ascii", "ignore").decode("ascii")
    slug = _SLUG_SEPARATORS.sub("-", ascii_text).strip("-")
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip("-")
    return slug or "task"


def _branch_safe(value: str, *, fallback: str, max_length: int = 32) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-.")
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip("-.")
    return cleaned or fallback


def build_target_branch(
    *,
    title: str,
    task_id: str,
    config: CloudConfig,
    owner_user: str = "",
) -> str:
    """``<user>/keeper/<slug>-<id末6位>``；默认单人时省略 ``<user>/``。"""

    suffix = task_id.replace("-", "")[-6:]
    branch = f"{config.result_branch_prefix}{slugify(title)}-{suffix}"
    if config.multi_user:
        owner = _branch_safe(owner_user, fallback="user")
        branch = f"{owner}/{branch}"
    return branch


def enqueue_cloud_task(task_id: str) -> str:
    """默认入队实现；延迟导入，让控制面单测不依赖 Celery / Broker。"""

    from keeper.cloud.celery_app import enqueue_cloud_task as _enqueue

    return _enqueue(task_id)


def revoke_cloud_task(celery_task_id: str) -> None:
    from keeper.cloud.celery_app import revoke_cloud_task as _revoke

    _revoke(celery_task_id)


def _find_by_request_id(session: Session, client_request_id: str) -> CloudTask | None:
    return session.scalar(
        select(CloudTask).where(CloudTask.client_request_id == client_request_id)
    )


def get_task(session: Session, task_id: str, *, with_attempts: bool = False) -> CloudTask:
    stmt = select(CloudTask).where(CloudTask.id == task_id)
    if with_attempts:
        stmt = stmt.options(selectinload(CloudTask.attempts))
    task = session.scalar(stmt)
    if task is None:
        raise TaskNotFound(f"task {task_id!r} not found")
    return task


def _dispatch(
    session: Session,
    task: CloudTask,
    attempt: CloudTaskAttempt,
    enqueue,
) -> CloudTask:
    """提交给 Celery；失败时把任务标为 failed 并抛 503。"""

    try:
        attempt.celery_task_id = enqueue(task.id)
    except Exception as exc:  # noqa: BLE001 - 统一转成 BROKER_UNAVAILABLE
        # 不把异常文本写进库：Broker URL 可能带密码（AC-15）。
        task.status = TaskStatus.FAILED
        task.error_code = "BROKER_UNAVAILABLE"
        task.error_message = "Celery broker is unavailable"
        attempt.status = TaskStatus.FAILED
        attempt.error_code = "BROKER_UNAVAILABLE"
        attempt.error_message = "Celery broker is unavailable"
        attempt.ended_at = utcnow()
        session.commit()
        raise BrokerUnavailable("Celery broker is unavailable") from exc
    session.commit()
    return task


def create_task(
    session: Session,
    request: TaskCreateRequest,
    config: CloudConfig,
    *,
    enqueue=None,
) -> tuple[CloudTask, bool]:
    """创建任务或按 ``client_request_id`` 幂等返回已有任务。

    返回 ``(task, created)``；``created=False`` 表示幂等命中。
    """

    enqueue = enqueue or enqueue_cloud_task
    existing = _find_by_request_id(session, request.client_request_id)
    if existing is not None:
        return existing, False

    task_id = new_task_id()
    task = CloudTask(
        id=task_id,
        client_request_id=request.client_request_id,
        owner_user=request.owner_user,
        repo_url=request.repo_url,
        base_branch=request.base_branch,
        target_branch=build_target_branch(
            title=request.title,
            task_id=task_id,
            config=config,
            owner_user=request.owner_user,
        ),
        title=request.title,
        prompt=request.prompt,
        acceptance_criteria=list(request.acceptance_criteria),
        worker_type=request.worker_type,
        status=TaskStatus.QUEUED,
        current_attempt=1,
    )
    attempt = CloudTaskAttempt(attempt_no=1, status=TaskStatus.QUEUED)
    task.attempts.append(attempt)
    session.add(task)
    try:
        session.commit()
    except IntegrityError:
        # 并发提交同一 client_request_id：唯一约束兜底，返回已有任务。
        session.rollback()
        existing = _find_by_request_id(session, request.client_request_id)
        if existing is not None:
            return existing, False
        raise
    return _dispatch(session, task, attempt, enqueue), True


def list_logs(
    session: Session,
    task_id: str,
    *,
    after_id: int = 0,
    limit: int = 200,
) -> tuple[list[CloudTaskLog], int, bool]:
    """增量日志：返回 ``(logs, next_after_id, has_more)``。"""

    get_task(session, task_id)
    limit = max(1, min(limit, 1000))
    rows = list(
        session.scalars(
            select(CloudTaskLog)
            .where(CloudTaskLog.task_id == task_id, CloudTaskLog.id > after_id)
            .order_by(CloudTaskLog.id)
            .limit(limit + 1)
        )
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    next_after_id = page[-1].id if page else after_id
    return page, next_after_id, has_more


def retry_task(
    session: Session,
    task_id: str,
    *,
    extra_instruction: str | None = None,
    enqueue=None,
) -> CloudTask:
    """终态任务重试：生成新 attempt、复用目标分支、清空上一轮产物。"""

    enqueue = enqueue or enqueue_cloud_task
    task = get_task(session, task_id, with_attempts=True)
    if task.status not in TaskStatus.TERMINAL:
        raise InvalidStateTransition(
            f"task {task_id!r} is {task.status!r}; only terminal tasks can be retried"
        )

    attempt_no = task.current_attempt + 1
    task.current_attempt = attempt_no
    task.status = TaskStatus.QUEUED
    # 上一轮的产物与错误不再代表当前 attempt。
    task.commit_sha = None
    task.diff_summary = None
    task.result_summary = None
    task.error_code = None
    task.error_message = None

    attempt = CloudTaskAttempt(
        attempt_no=attempt_no,
        status=TaskStatus.QUEUED,
        extra_instruction=extra_instruction,
    )
    task.attempts.append(attempt)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise InvalidStateTransition(
            f"task {task_id!r} already has attempt {attempt_no}"
        ) from exc
    return _dispatch(session, task, attempt, enqueue)


def cancel_task(
    session: Session,
    task_id: str,
    *,
    revoke=None,
) -> CloudTask:
    """取消 queued / preparing / running 任务，并尽力撤销 Celery 消息。"""

    revoke = revoke or revoke_cloud_task
    task = get_task(session, task_id, with_attempts=True)
    if task.status not in TaskStatus.CANCELLABLE:
        raise InvalidStateTransition(
            f"task {task_id!r} is {task.status!r}; cannot cancel"
        )

    task.status = TaskStatus.CANCELLED
    celery_ids: list[str] = []
    for attempt in task.attempts:
        if attempt.status in TaskStatus.CANCELLABLE:
            attempt.status = TaskStatus.CANCELLED
            attempt.ended_at = utcnow()
            if attempt.celery_task_id:
                celery_ids.append(attempt.celery_task_id)
    session.commit()

    # 数据库里的 cancelled 才是事实源；revoke 失败不影响取消结果。
    for celery_task_id in celery_ids:
        try:
            revoke(celery_task_id)
        except Exception:  # noqa: BLE001 - Broker 不可达时由 Worker 侧兜底
            pass
    return task
