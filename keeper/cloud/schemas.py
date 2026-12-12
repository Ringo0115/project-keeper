# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""控制面 Pydantic v2 请求 / 响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WorkerType = Literal["docker", "local_dir"]


class TaskCreateRequest(BaseModel):
    client_request_id: str = Field(min_length=1, max_length=128)
    owner_user: str = Field(default="", max_length=128)
    repo_url: str = Field(min_length=1, max_length=2048)
    base_branch: str = Field(min_length=1, max_length=255)
    title: str = Field(default="", max_length=512)
    prompt: str = Field(min_length=1)
    acceptance_criteria: list[str] = Field(default_factory=list)
    worker_type: WorkerType = "docker"


class RetryRequest(BaseModel):
    extra_instruction: str | None = Field(default=None, max_length=4000)


class AttemptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attempt_no: int
    status: str
    worker_host: str | None = None
    extra_instruction: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    heartbeat_at: datetime | None = None
    exit_code: int | None = None
    error_code: str | None = None
    error_message: str | None = None


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    client_request_id: str
    owner_user: str
    repo_url: str
    base_branch: str
    target_branch: str
    title: str
    prompt: str
    acceptance_criteria: list[str]
    worker_type: str
    status: str
    current_attempt: int
    commit_sha: str | None = None
    diff_summary: dict | None = None
    result_summary: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class TaskDetailResponse(TaskResponse):
    attempts: list[AttemptResponse] = Field(default_factory=list)


class LogEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    attempt_no: int
    stream: str
    content: str
    created_at: datetime


class LogsResponse(BaseModel):
    logs: list[LogEntryResponse]
    next_after_id: int
    has_more: bool


class HealthResponse(BaseModel):
    ok: bool


class ErrorResponse(BaseModel):
    code: str
    message: str
