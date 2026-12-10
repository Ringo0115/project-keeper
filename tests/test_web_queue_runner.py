# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""QueueRunner drain loop: auto-advance, pause/resume, timed pause."""

from __future__ import annotations

from pathlib import Path

from keeper.tasks import TaskStore
from keeper.web.queue_runner import QueueRunner


class FakeWS:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def broadcast(self, _project_id: str, event: dict) -> None:
        self.events.append(event)


def _runner(tmp_path: Path) -> QueueRunner:
    return QueueRunner("demo", tmp_path, FakeWS())


def _join(runner: QueueRunner) -> None:
    thread = runner._thread
    assert thread is not None
    thread.join(timeout=5)
    assert not thread.is_alive()


def _mark_done(tmp_path: Path, task_id: str) -> None:
    store = TaskStore.load(tmp_path)
    task = store.get(task_id)
    assert task is not None
    task.status = "done"
    store.save()


def test_drain_runs_every_queued_item_in_order(tmp_path: Path) -> None:
    store = TaskStore.load(tmp_path)
    first = store.add("第一")
    second = store.add("第二")
    runner = _runner(tmp_path)
    seen: list[str] = []

    def run_one(task_id: str) -> None:
        seen.append(task_id)
        _mark_done(tmp_path, task_id)

    runner._run_task = run_one  # type: ignore[method-assign]

    assert runner.start_head()["status"] == "started"
    _join(runner)

    assert seen == [first.id, second.id]
    assert runner.state() == "idle"
    states = [e["state"] for e in runner.ws.events if e["type"] == "queue.state_changed"]
    assert states == ["running", "idle"]


def test_stop_pauses_after_the_current_item_and_resume_continues(tmp_path: Path) -> None:
    store = TaskStore.load(tmp_path)
    first = store.add("第一")
    second = store.add("第二")
    runner = _runner(tmp_path)
    seen: list[str] = []

    def run_one(task_id: str) -> None:
        seen.append(task_id)
        _mark_done(tmp_path, task_id)
        runner.stop()

    runner._run_task = run_one  # type: ignore[method-assign]
    assert runner.start_head()["status"] == "started"
    _join(runner)

    assert seen == [first.id]
    assert runner.state() == "paused"

    # Resume clears the pause and drains the remaining item.
    def run_rest(task_id: str) -> None:
        seen.append(task_id)
        _mark_done(tmp_path, task_id)

    runner._run_task = run_rest  # type: ignore[method-assign]
    assert runner.start_head()["status"] == "started"
    _join(runner)
    assert seen == [first.id, second.id]
    assert runner.state() == "idle"


def test_progress_is_broadcast_and_snapshotted(tmp_path: Path) -> None:
    runner = _runner(tmp_path)

    runner._set_progress("t-1", status="running", step=1, tokens=10)
    runner._set_progress("t-1", step=1, tokens=10)  # no change: no event

    events = [e for e in runner.ws.events if e["type"] == "queue.item_progress"]
    assert len(events) == 1
    assert events[0]["item_id"] == "t-1"
    assert events[0]["step"] == 1
    assert runner.progress_snapshot()["t-1"]["tokens"] == 10

    runner._clear_progress("t-1")
    assert runner.progress_snapshot() == {}


def test_timed_pause_records_a_deadline(tmp_path: Path) -> None:
    store = TaskStore.load(tmp_path)
    store.add("第一")
    runner = _runner(tmp_path)
    runner._run_task = lambda task_id: runner.stop(3600)  # type: ignore[method-assign]
    assert runner.start_head()["status"] == "started"
    _join(runner)

    assert runner.state() == "paused"
    assert runner.paused_until() is not None
    if runner._timer is not None:
        runner._timer.cancel()
