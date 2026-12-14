# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""QueueRunner drain loop: auto-advance, pause/resume, timed pause."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from keeper.permissions import PermissionMode
from keeper.tasks import TaskStore
from keeper.web import queue_runner as queue_runner_module
from keeper.web.queue_runner import QueueRunner, QueueRunnerRegistry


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


def test_permission_mode_follows_stored_ui_setting(monkeypatch, tmp_path: Path) -> None:
    # 输入区的选择器存在 UI settings 里；队列 runner 创建时必须跟着它，
    # 而不是只认 KEEPER_PERMISSION_MODE。
    monkeypatch.setattr(
        queue_runner_module,
        "load_ui_settings",
        lambda: {"permission_mode": "read-only"},
    )
    runner = _runner(tmp_path)
    assert runner.permission_mode is PermissionMode.READ_ONLY


def test_apply_permission_mode_updates_the_next_item(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        queue_runner_module,
        "load_ui_settings",
        lambda: {"permission_mode": "workspace-write"},
    )
    runner = _runner(tmp_path)
    runner.apply_permission_mode("full-access")
    assert runner.permission_mode is PermissionMode.FULL_ACCESS
    # 非法值保持当前模式，不静默放宽。
    runner.apply_permission_mode("nonsense")
    assert runner.permission_mode is PermissionMode.FULL_ACCESS


def test_registry_apply_permission_mode_reaches_each_runner(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        queue_runner_module,
        "load_ui_settings",
        lambda: {"permission_mode": "workspace-write"},
    )
    registry = QueueRunnerRegistry(FakeWS())
    first = registry.get_or_create("one", tmp_path)
    second = registry.get_or_create("two", tmp_path)
    registry.apply_permission_mode("read-only")
    assert first.permission_mode is PermissionMode.READ_ONLY
    assert second.permission_mode is PermissionMode.READ_ONLY


def test_management_run_uses_live_permission_mode(
    monkeypatch, tmp_path: Path
) -> None:
    """队列内置 loop 的 registry 和 review 必须拿到同一个模式。"""
    runner = _runner(tmp_path)
    runner.permission_mode = PermissionMode.FULL_ACCESS
    runner.config = SimpleNamespace(  # type: ignore[assignment]
        api_key="test-key",
        model="test-model",
        max_steps=1,
        context_window=1000,
        reserve_tokens=10,
        keep_tokens=10,
    )
    session = SimpleNamespace(session_id="s-test", close=lambda: None)
    prepared = SimpleNamespace(session=session)
    monkeypatch.setattr(queue_runner_module, "_make_llm", lambda config: object())
    monkeypatch.setattr(queue_runner_module, "_close_llm", lambda llm: None)
    monkeypatch.setattr(
        queue_runner_module, "prepare_task_run", lambda *args, **kwargs: prepared
    )
    captured: dict = {}

    def fake_build_registry(root, permission_mode=None, **kwargs):
        captured["permission_mode"] = permission_mode
        raise RuntimeError("stop before the loop starts")

    monkeypatch.setattr(queue_runner_module, "_build_registry", fake_build_registry)
    with pytest.raises(RuntimeError):
        runner._run_management(store=SimpleNamespace(), task_id="t-1")
    assert captured["permission_mode"] is PermissionMode.FULL_ACCESS
