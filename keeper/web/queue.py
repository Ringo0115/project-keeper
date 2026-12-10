# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web 队列面板与 keeper tasks.json 之间的映射。

这里只做纯数据转换与快照读取，不做执行调度：Web 端看到的队列就是
项目工作区 ``.agent/tasks.json`` 里的持久任务。阻塞 IO 由路由层用
``asyncio.to_thread`` 调起，避免卡住事件循环。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from keeper.session import SESSIONS_DIR
from keeper.tasks import Attempt, Task, TaskStore
from keeper.web.usage import attempt_usage

# keeper 的 attempt outcome 只有 done / blocked / interrupted 能一一对应
# keeper 前端的 completed / blocked / interrupted；incomplete 与 failed
# 在前端没有对应值，按 null 展示，由 summary / block_reason 说明经过。
_ATTEMPT_OUTCOMES = {
    "done": "completed",
    "blocked": "blocked",
    "interrupted": "interrupted",
}


def _attempt_payload(attempt: Attempt, root: Path | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "session_id": attempt.session_id or "",
        "started_at": attempt.started_at,
        "ended_at": attempt.ended_at,
        "outcome": _ATTEMPT_OUTCOMES.get(attempt.outcome),
        "summary": attempt.summary,
        "block_reason": attempt.block_reason,
    }
    if root is not None and attempt.session_id:
        # The attempt window, not the whole session: a resumed task reuses
        # the session, so each attempt's tokens must be sliced by time.
        payload["usage"] = attempt_usage(
            root,
            attempt.session_id,
            attempt.started_at,
            attempt.ended_at,
        )
        # A deleted session must not render a link that opens nothing.
        payload["session_exists"] = (
            Path(root) / SESSIONS_DIR / f"{attempt.session_id}.jsonl"
        ).is_file()
    return payload


def queue_item(task: Task, *, root: Path | None = None) -> dict[str, Any]:
    """把一条持久 Task 转成前端 QueueItem。

    keeper 的 Task 保留 Orbital 队列的 priority / review_before_advance /
    file_refs；idempotency_key 没有对应概念，统一给前端稳定的空值。
    interrupted_count 由 attempt 历史实时算出，供面板展示「中断过几次」。
    """
    return {
        "id": task.id,
        "content": task.title,
        "file_refs": list(task.file_refs),
        "priority": task.priority,
        "review_before_advance": task.review_before_advance,
        "state": task.status,
        "source": "user",
        "attempts": [
            _attempt_payload(attempt, root) for attempt in task.attempts
        ],
        "idempotency_key": None,
        "interrupted_count": sum(
            1 for attempt in task.attempts if attempt.outcome == "interrupted"
        ),
        "created_at": task.created_at,
        "agent": task.worker,
    }


def queue_snapshot(
    root: Path,
    *,
    runner_state: str | None = None,
    paused_until: str | None = None,
    progress: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """读取项目 tasks.json，生成前端 QueueSnapshot。

    QueueRunner 的实时状态优先：``paused`` 是用户暂停（可带定时恢复），
    ``running`` 是 drain 线程在跑；没有 runner 时回落到磁盘上的 running。
    """
    store = TaskStore.load(root)
    if runner_state == "paused":
        state = "paused"
    elif runner_state == "running" or store.running() is not None:
        state = "running"
    else:
        state = "idle"
    items = [queue_item(task, root=root) for task in store.tasks]
    if progress:
        for item in items:
            entry = progress.get(item["id"])
            if entry:
                item["progress"] = entry
    return {
        "version": 1,
        "state": state,
        "items": items,
        "chat_session_id": None,
        "paused_until": paused_until if state == "paused" else None,
        "pause_reason": "user" if state == "paused" else None,
    }