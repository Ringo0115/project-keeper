"""Web 队列面板与 keeper tasks.json 之间的映射。

这里只做纯数据转换与快照读取，不做执行调度：Web 端看到的队列就是
项目工作区 ``.agent/tasks.json`` 里的持久任务。阻塞 IO 由路由层用
``asyncio.to_thread`` 调起，避免卡住事件循环。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from keeper.tasks import Attempt, Task, TaskStore

# keeper 的 attempt outcome 只有 done / blocked / interrupted 能一一对应
# Orbital 前端的 completed / blocked / interrupted；incomplete 与 failed
# 在前端没有对应值，按 null 展示，由 summary / block_reason 说明经过。
_ATTEMPT_OUTCOMES = {
    "done": "completed",
    "blocked": "blocked",
    "interrupted": "interrupted",
}


def _attempt_payload(attempt: Attempt) -> dict[str, Any]:
    return {
        "session_id": attempt.session_id or "",
        "started_at": attempt.started_at,
        "ended_at": attempt.ended_at,
        "outcome": _ATTEMPT_OUTCOMES.get(attempt.outcome),
        "summary": attempt.summary,
        "block_reason": attempt.block_reason,
    }


def queue_item(task: Task) -> dict[str, Any]:
    """把一条持久 Task 转成前端 QueueItem。

    keeper 的 Task 没有 file_refs / priority / idempotency_key 这些
    Orbital 概念，统一给前端稳定的空值；interrupted_count 由 attempt
    历史实时算出，供面板展示「中断过几次」。
    """
    return {
        "id": task.id,
        "content": task.title,
        "file_refs": [],
        "priority": 0,
        "review_before_advance": False,
        "state": task.status,
        "source": "user",
        "attempts": [_attempt_payload(attempt) for attempt in task.attempts],
        "idempotency_key": None,
        "interrupted_count": sum(
            1 for attempt in task.attempts if attempt.outcome == "interrupted"
        ),
        "created_at": task.created_at,
        "agent": task.worker,
    }


def queue_snapshot(root: Path) -> dict[str, Any]:
    """读取项目 tasks.json，生成前端 QueueSnapshot。

    keeper 没有持久 dispatcher，因此 ``running`` 只反映 tasks.json 里
    是否有正在跑的那一条任务；``paused`` 在 keeper 中没有对应概念，
    所以 paused_until / pause_reason 恒为 None。
    """
    store = TaskStore.load(root)
    return {
        "version": 1,
        "state": "running" if store.running() is not None else "idle",
        "items": [queue_item(task) for task in store.tasks],
        "chat_session_id": None,
        "paused_until": None,
        "pause_reason": None,
    }