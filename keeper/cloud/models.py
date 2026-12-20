# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端控制面 ORM：任务、attempt、增量日志。

生产环境用 PostgreSQL 的 ``JSONB`` 与 ``BIGSERIAL``；单元测试用 SQLite
内存库时分别退化为 ``JSON`` 与自增 ``INTEGER`` 主键。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeEngine


class TaskStatus:
    """任务状态取值（状态机流转由 ``service.py`` 负责）。"""

    QUEUED = "queued"
    PREPARING = "preparing"
    RUNNING = "running"
    PUSHING = "pushing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    ALL = frozenset(
        {QUEUED, PREPARING, RUNNING, PUSHING, SUCCEEDED, FAILED, CANCELLED}
    )
    TERMINAL = frozenset({SUCCEEDED, FAILED, CANCELLED})
    CANCELLABLE = frozenset({QUEUED, PREPARING, RUNNING})


class LogStream:
    """日志流取值。"""

    STDOUT = "stdout"
    STDERR = "stderr"
    SYSTEM = "system"

    ALL = frozenset({STDOUT, STDERR, SYSTEM})


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_task_id() -> str:
    """任务 id：UUID4 字符串，分支后缀取其最后 6 位十六进制。"""

    return str(uuid.uuid4())


def json_type() -> TypeEngine:
    """生产用 PostgreSQL ``JSONB``，测试用通用 ``JSON``。"""

    return JSON().with_variant(JSONB, "postgresql")


def bigint_pk_type() -> TypeEngine:
    """生产用 ``BIGSERIAL``；SQLite 只有 INTEGER 主键才能自增。"""

    return BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass


class CloudModelConfig(Base):
    """云端模型配置（单行，id 固定为 1；字段为空时回落到环境变量）。"""

    __tablename__ = "cloud_model_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    base_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_steps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class CloudTask(Base):
    __tablename__ = "cloud_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_task_id)
    client_request_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    owner_user: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    repo_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    base_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    target_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    acceptance_criteria: Mapped[list] = mapped_column(json_type(), nullable=False, default=list)
    worker_type: Mapped[str] = mapped_column(String(32), nullable=False, default="docker")
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TaskStatus.QUEUED, index=True
    )
    current_attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    diff_summary: Mapped[dict | None] = mapped_column(json_type(), nullable=True)
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    attempts: Mapped[list["CloudTaskAttempt"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="CloudTaskAttempt.attempt_no",
    )
    logs: Mapped[list["CloudTaskLog"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="CloudTaskLog.id",
    )


class CloudTaskAttempt(Base):
    __tablename__ = "cloud_task_attempts"
    __table_args__ = (
        UniqueConstraint("task_id", "attempt_no", name="uq_cloud_task_attempts_task_attempt"),
        Index("ix_cloud_task_attempts_status", "status"),
        Index("ix_cloud_task_attempts_heartbeat_at", "heartbeat_at"),
    )

    id: Mapped[int] = mapped_column(bigint_pk_type(), primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("cloud_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    celery_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=TaskStatus.QUEUED)
    worker_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    extra_instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    task: Mapped[CloudTask] = relationship(back_populates="attempts")


class CloudTaskLog(Base):
    __tablename__ = "cloud_task_logs"
    __table_args__ = (
        Index("ix_cloud_task_logs_task_id_id", "task_id", "id"),
        Index("ix_cloud_task_logs_task_attempt", "task_id", "attempt_no"),
    )

    id: Mapped[int] = mapped_column(bigint_pk_type(), primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("cloud_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    stream: Mapped[str] = mapped_column(String(16), nullable=False, default=LogStream.STDOUT)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    task: Mapped[CloudTask] = relationship(back_populates="logs")
