# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web 队列执行驱动：把 Start / Stop 接到 keeper 的真实执行路径。

为什么需要这一层：

- 聊天面板的 ``WebApprover`` 用 asyncio Future 等待审批，它绑定在 uvicorn
  的事件循环和单个 ``SessionRuntime`` 上，不能从后台线程调用。队列执行由
  独立线程驱动 ``run_task_once`` / ``run_task_worker``，所以这里另写一个
  基于 ``threading.Event`` 的审批器：后台线程阻塞等待，HTTP 路由在事件循环
  线程里通过 ``resolve`` 放行。
- 同一项目一次只跑一条 queued 任务（与 keeper 队列状态机一致：同时最多
  一个 running）。``start_head`` 起一个 drain 线程：跑完一条自动取下一条，
  直到队列空或被暂停；线程结束前 ``is_running()`` 为真，重复的 Start 返回
  busy。

事件使用 ``queue.*`` 命名，审批仍复用聊天那套
``approval.request`` / ``/agents/{pid}/approve|deny``，因此前端不需要区分
聊天审批和队列审批（任务页的 ``QueueApprovalPanel`` 消费 session 为空的
那部分）。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from keeper.approval import ApprovalDecision, SyncApproverAdapter
from keeper.cli import _build_registry, _close_llm, _make_llm, _registered_project
from keeper.config import load_config
from keeper.permissions import PermissionMode, parse_permission_mode
from keeper.web.bridge import EventBridge
from keeper.web.settings_store import load_ui_settings
from keeper.dispatch import kill_live_workers
from keeper.projects import load_registry
from keeper.task_runner import (
    TaskRunError,
    prepare_task_run,
    run_manager_verdict,
    run_task_once,
    run_task_worker,
    session_working_root,
)
from keeper.tasks import TaskStore, TaskStoreError

_NO_PENDING = object()
from keeper.workers import roster_for

logger = logging.getLogger(__name__)


class ThreadApprover:
    """线程安全的审批器：后台执行线程阻塞，HTTP 路由线程放行。

    与 ``WebApprover`` 的协议相同（``async def confirm`` / ``resolve``），
    但内部状态用锁和 ``threading.Event``，可以跨线程使用。超时按拒绝
    （fail-closed）处理，并广播 ``approval.resolved``，让前端收起审批卡。
    """

    def __init__(self, ws_manager, project_id: str, timeout: float) -> None:
        self.ws = ws_manager
        self.project_id = project_id
        self.timeout = timeout
        self._lock = threading.Lock()
        # call_id -> (event, holder)；holder 由 resolve 写入 decision。
        self._pending: dict[str, tuple[threading.Event, dict]] = {}
        self.current: dict | None = None

    async def confirm(self, request) -> ApprovalDecision:
        call_id = getattr(request, "call_id", None) or ""
        event = threading.Event()
        holder: dict = {}
        current = {
            "tool_call_id": call_id,
            "tool_name": getattr(request, "tool", None),
            "tool_args": dict(getattr(request, "tool_args", None) or {}),
            "detail": getattr(request, "detail", None) or "",
            "what": (
                getattr(request, "summary", None)
                or getattr(request, "tool", None)
                or "tool"
            ),
            "recent_activity": [],
            "source": "management",
        }
        with self._lock:
            self._pending[call_id] = (event, holder)
            self.current = current
        self.ws.broadcast(self.project_id, {
            "type": "approval.request",
            "project_id": self.project_id,
            "session_id": None,
            **current,
        })
        try:
            ready = await asyncio.to_thread(event.wait, self.timeout)
            if not ready:
                # 超时：fail-closed，并让前端收起已经过期的审批卡。
                self.ws.broadcast(self.project_id, {
                    "type": "approval.resolved",
                    "project_id": self.project_id,
                    "tool_call_id": call_id,
                    "resolution": "denied",
                })
                return ApprovalDecision(
                    False, reason=f"approval timed out after {self.timeout:g}s"
                )
            return holder.get("decision") or ApprovalDecision(False)
        finally:
            with self._lock:
                self._pending.pop(call_id, None)
                if (
                    self.current is not None
                    and self.current.get("tool_call_id") == call_id
                ):
                    self.current = None

    def resolve(self, call_id, approved: bool) -> bool:
        """按 call_id 放行 / 拒绝；找不到或已结束返回 False。"""
        key = call_id or ""
        with self._lock:
            entry = self._pending.get(key)
            if entry is None:
                return False
            event, holder = entry
            if event.is_set():
                return False
            holder["decision"] = ApprovalDecision(approved)
            event.set()
        self.ws.broadcast(self.project_id, {
            "type": "approval.resolved",
            "project_id": self.project_id,
            "tool_call_id": call_id,
            "resolution": "approved" if approved else "denied",
        })
        return True


class QueueRunner:
    """一个项目一个执行驱动：照 Orbital dispatcher 一次一条、跑完自动取下一条。

    ``start_head`` 在后台线程里循环驱动 keeper 的执行函数；Web 层只负责
    启停并广播 ``queue.*`` 事件。异常只记录日志，不向前端抛出。
    """

    def __init__(
        self, project_id: str, root: Path, ws_manager, card_id: str | None = None
    ) -> None:
        self.project_id = project_id
        self.root = Path(root).resolve()
        self.ws = ws_manager
        self.card_id = card_id
        self.config = load_config(card_id=card_id, root=self.root)
        # The chat panel's permission selector is the single user-facing
        # switch (D-031/D-033). Queue runs must follow it too; env
        # ``KEEPER_PERMISSION_MODE`` is only the fallback for runners created
        # before any value was stored.
        self.permission_mode = self._resolve_permission_mode()
        # A card change while a task is running waits for the next start; the
        # current task must not switch models between steps.
        self._pending_card_id: object = _NO_PENDING
        self.approver = ThreadApprover(
            ws_manager, project_id, self.config.approval_timeout
        )
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._paused = False
        self._paused_until: datetime | None = None
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        # Live progress for the running item (task_id -> fields). Read by the
        # snapshot route and pushed as ``queue.item_progress``; never persisted.
        self._progress: dict[str, dict] = {}
        self._progress_lock = threading.Lock()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def state(self) -> str:
        """Queue run state for the snapshot: running / paused / idle."""
        if self.is_running():
            return "paused" if self._stop.is_set() else "running"
        if self._paused and self._has_queued():
            return "paused"
        return "idle"

    def paused_until(self) -> str | None:
        deadline = self._paused_until
        return (
            deadline.astimezone(timezone.utc).isoformat()
            if deadline is not None
            else None
        )

    def _has_queued(self) -> bool:
        try:
            return TaskStore.load(self.root).next_queued() is not None
        except TaskStoreError:
            return False

    # ---------- live progress ----------

    def progress_snapshot(self) -> dict[str, dict]:
        with self._progress_lock:
            return {task_id: dict(fields) for task_id, fields in self._progress.items()}

    def _set_progress(self, task_id: str, **fields) -> None:
        """Merge progress and broadcast only when a field actually changed."""
        with self._progress_lock:
            current = self._progress.setdefault(task_id, {})
            changed = any(current.get(key) != value for key, value in fields.items())
            current.update(fields)
            snapshot = dict(current)
        if not changed:
            return
        self.ws.broadcast(self.project_id, {
            "type": "queue.item_progress",
            "project_id": self.project_id,
            "item_id": task_id,
            **snapshot,
        })

    def _clear_progress(self, task_id: str) -> None:
        with self._progress_lock:
            self._progress.pop(task_id, None)

    def _progress_fields(self, session, event) -> dict:
        """Step / token / last-tool fields for one loop event.

        ``Session.stats_view`` is the same projection the chat status bar
        reads, so the task card and the session show one number.
        """
        stats = session.stats_view()
        usage = stats.get("usage") or {}
        tokens = sum(
            int(usage.get(key) or 0)
            for key in (
                "uncachedInputTokens",
                "cacheReadTokens",
                "cacheWriteTokens",
                "outputTokens",
            )
        )
        fields: dict = {
            "step": int(stats.get("steps") or 0),
            "tokens": tokens,
        }
        data = event.to_dict() if hasattr(event, "to_dict") else {}
        kind = data.get("type")
        if kind == "tool_call" and data.get("name"):
            fields["tool"] = data.get("name")
        elif kind == "final_answer":
            fields["status"] = "finishing"
        elif kind == "error":
            fields["status"] = "error"
        return fields

    def _broadcast_session_status(self, session_id: str, status: str) -> None:
        """Same wire shape as SessionRuntime, so the sidebar row goes live."""
        self.ws.broadcast(self.project_id, {
            "type": "agent.status",
            "project_id": self.project_id,
            "session_id": session_id,
            "status": status,
            "reason": None,
        })

    def reload_config(self, card_id: str | None = None) -> None:
        """Pick up a changed project card before the next queue start."""
        if self.is_running():
            self._pending_card_id = card_id
            return
        self._apply_card(card_id)

    def _apply_card(self, card_id: str | None) -> None:
        self.card_id = card_id
        self.config = load_config(card_id=card_id, root=self.root)
        self._pending_card_id = _NO_PENDING

    # ---------- permission mode ----------

    def _resolve_permission_mode(self) -> PermissionMode:
        """Stored UI setting first, ``KEEPER_PERMISSION_MODE`` as fallback."""
        try:
            stored = load_ui_settings().get("permission_mode")
        except Exception:
            stored = None
        return parse_permission_mode(stored, default=self.config.permission_mode)

    def apply_permission_mode(self, mode: str | PermissionMode) -> None:
        """Next queue item follows the new preset.

        A task already running keeps the mode its loop was built with; the
        selector is read again at the start of the next item.
        """
        self.permission_mode = parse_permission_mode(
            mode, default=self.permission_mode
        )

    def start_head(self) -> dict:
        """开始 drain：先收尾上次进程留下的 running，再一条条跑到队列空。

        先 ``recover()`` 与 CLI 启动时同口径：把上次进程留下的 running
        收尾。已知限制：如果同一项目同时有 CLI 进程在跑，recover 会把它
        正在执行的 running 标记为 interrupted。keeper 的队列本来就是
        「一次一条」，这里不额外做跨进程互斥。
        """
        with self._lock:
            if self.is_running():
                return {"status": "busy"}
            if self._pending_card_id is not _NO_PENDING:
                self._apply_card(self._pending_card_id)  # type: ignore[arg-type]
            self._stop.clear()
            self._paused = False
            self._paused_until = None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._thread = threading.Thread(
                target=self._drain,
                name=f"keeper-queue-{self.project_id}",
                daemon=True,
            )
            self._thread.start()
        return {"status": "started"}

    def stop(self, duration_seconds: float | None = None) -> dict:
        """暂停队列：当前这条跑完后不再取下一 条。

        内置管理者 loop 在事件边界检查 ``_stop`` 后退出；外部 worker 子进程
        由 ``kill_live_workers()`` 杀掉。注意它的口径是全局的：会杀掉所有
        仍在运行（不限本项目）的 worker 子进程树，属于已知限制。
        """
        with self._lock:
            if not self.is_running() and not self._has_queued():
                return {"status": "idle"}
            self._stop.set()
            self._paused = True
            if duration_seconds and duration_seconds > 0:
                self._paused_until = datetime.now(timezone.utc) + timedelta(
                    seconds=duration_seconds
                )
                if self._timer is not None:
                    self._timer.cancel()
                self._timer = threading.Timer(
                    duration_seconds, self._auto_resume
                )
                self._timer.daemon = True
                self._timer.start()
            else:
                self._paused_until = None
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
        killed = kill_live_workers()
        self._broadcast_state("paused", pause_reason="user")
        return {"status": "paused", "killed": killed}

    def _auto_resume(self) -> None:
        """Timed pause deadline reached: clear pause and start draining again."""
        with self._lock:
            if not self._paused:
                return
            deadline = self._paused_until
            if deadline is not None and datetime.now(timezone.utc) < deadline:
                remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
                self._timer = threading.Timer(max(0.1, remaining), self._auto_resume)
                self._timer.daemon = True
                self._timer.start()
                return
            self._paused = False
            self._paused_until = None
            self._stop.clear()
            self._timer = None
        self.start_head()

    # ---------- 后台执行 ----------

    def _drain(self) -> None:
        """Orbital dispatcher loop: one item at a time, then the next queued."""
        attempted: set[str] = set()
        first = True
        self._broadcast_state("running")
        try:
            while not self._stop.is_set():
                store = TaskStore.load(self.root)
                if first:
                    store.recover()
                    first = False
                task = next(
                    (
                        item
                        for item in store.tasks
                        if item.status == "queued" and item.id not in attempted
                    ),
                    None,
                )
                if task is None:
                    break
                # Guard against a hot loop when an item ends non-terminal
                # (mark_incomplete puts it back to queued).
                attempted.add(task.id)
                self._run_task(task.id)
        except Exception:
            logger.exception("queue drain for %s crashed", self.project_id)
        finally:
            with self._lock:
                paused = self._stop.is_set()
                self._thread = None
                if not paused:
                    self._paused = False
                    self._paused_until = None
            if paused:
                # A timed pause keeps its deadline; otherwise the user paused.
                self._broadcast_state("paused", pause_reason="user")
            else:
                self._broadcast_state("idle")

    def _run_task(self, task_id: str) -> None:
        try:
            store = TaskStore.load(self.root)
            task = store.get(task_id)
            if task is not None:
                if task.worker:
                    self._run_worker(store, task_id, task.worker)
                else:
                    self._run_management(store, task_id)
        except TaskRunError as exc:
            logger.exception("queue task %s failed: %s", task_id, exc)
        except TaskStoreError as exc:
            logger.exception("queue task %s store error: %s", task_id, exc)
        except Exception:
            logger.exception("queue task %s crashed", task_id)
        finally:
            # Clear before the advance broadcast: the refresh it triggers must
            # see the item as finished, not as still running.
            self._clear_progress(task_id)
            self._broadcast_finish(task_id)

    def _run_worker(self, store: TaskStore, task_id: str, worker_slug: str) -> None:
        project = _registered_project(self.root)
        if project is None:
            raise TaskRunError("worker 派发需要已注册项目")
        spec = next(
            (item for item in roster_for(project) if item.slug == worker_slug),
            None,
        )
        if spec is None:
            raise TaskRunError(f"worker {worker_slug!r} 不在项目启用的名册里")

        # External workers do not expose a keeper event stream; show that the
        # run is alive and which agent owns it. The attempt row (session id,
        # duration, result) lands in the snapshot when it finishes.
        self._set_progress(task_id, status="running", worker=worker_slug)

        llm = None
        verdict_llm = None
        try:
            if spec.kind == "built-in":
                if not self.config.api_key:
                    raise TaskRunError("内置 worker 需要 API key")
                llm = _make_llm(self.config)

            task = store.get(task_id)
            # Orbital parity: review_before_advance only applies to a worker
            # the user assigned; keeper's own loop already declares a verdict
            # through complete_task/block_task.
            review = bool(
                task is not None
                and task.review_before_advance
                and spec.kind != "built-in"
            )
            verdict = None
            if review:
                if not self.config.api_key:
                    raise TaskRunError(
                        "review_before_advance 需要管理者 API key"
                    )
                verdict_llm = _make_llm(self.config)

                def verdict(record):
                    # Drive the manager review turn to completion. Events are
                    # not translated for the queue; the verdict tools update
                    # the task store, and run_manager_verdict fail-closes to
                    # blocked when the manager gives no verdict.
                    for _event in run_manager_verdict(
                        project,
                        store,
                        task_id,
                        record,
                        llm=verdict_llm,
                        approver=self.approver,
                        model=self.config.model,
                        max_steps=self.config.max_steps,
                        permission_mode=self.permission_mode,
                        context_window=self.config.context_window,
                        reserve_tokens=self.config.reserve_tokens,
                        keep_tokens=self.config.keep_tokens,
                    ):
                        pass

            run_task_worker(
                project,
                store,
                task_id,
                worker_slug,
                retry=False,
                # dispatch_one() is a synchronous boundary and calls the
                # approver with bool(); the async ThreadApprover must be
                # adapted or the coroutine is silently truthy.
                approver=SyncApproverAdapter(self.approver),
                llm=llm,
                max_steps=self.config.max_steps,
                review=review,
                verdict=verdict,
                permission_mode=self.permission_mode,
            )
        finally:
            if llm is not None:
                _close_llm(llm)
            if verdict_llm is not None:
                _close_llm(verdict_llm)

    def _run_management(self, store: TaskStore, task_id: str) -> None:
        if not self.config.api_key:
            raise TaskRunError("缺少 API key，无法运行内置管理者 loop")

        llm = _make_llm(self.config)
        prepared = None
        events = None
        try:
            prepared = prepare_task_run(
                store, task_id, self.root, self.config.model
            )
            events = run_task_once(
                prepared,
                llm=llm,
                registry=_build_registry(
                    self.root,
                    self.permission_mode,
                    current_session_id=prepared.session.session_id,
                    working_root=session_working_root(
                        self.root, prepared.session
                    )),
                approver=self.approver,
                max_steps=self.config.max_steps,
                # Chat and the queue must honour the same project/global
                # permission mode; this path used to fall through to the
                # DEFAULT_* constant and ignore the setting entirely.
                permission_mode=self.permission_mode,
                context_window=self.config.context_window,
                reserve_tokens=self.config.reserve_tokens,
                keep_tokens=self.config.keep_tokens,
            )
            # Translate the same loop events chat uses, so an open session
            # (or the task card) is no longer a black box. The bridge stamps
            # every payload with the queue session's id.
            bridge = EventBridge(self.project_id, prepared.session.session_id)
            self._set_progress(
                task_id,
                status="running",
                session_id=prepared.session.session_id,
                step=0,
                tokens=0,
            )
            self._broadcast_session_status(prepared.session.session_id, "running")
            for event in events:
                for payload in bridge.translate(event):
                    self.ws.broadcast(self.project_id, payload)
                self._set_progress(
                    task_id, **self._progress_fields(prepared.session, event)
                )
                if self._stop.is_set():
                    self._set_progress(task_id, status="paused")
                    break
        finally:
            if events is not None:
                try:
                    events.close()
                except Exception:
                    logger.exception("queue task %s event close failed", task_id)
            if prepared is not None:
                self._broadcast_session_status(prepared.session.session_id, "idle")
                try:
                    prepared.session.close()
                except Exception:
                    logger.exception("queue task %s session close failed", task_id)
            _close_llm(llm)

        if self._stop.is_set():
            current = store.get(task_id)
            if current is not None and current.status == "running":
                try:
                    store.mark_incomplete(task_id)
                except TaskStoreError:
                    logger.exception(
                        "queue task %s could not be marked incomplete", task_id
                    )

    def _broadcast_finish(self, task_id: str) -> None:
        try:
            store = TaskStore.load(self.root)
        except TaskStoreError:
            store = None
        task = store.get(task_id) if store is not None else None
        if task is not None:
            if task.status == "done":
                outcome = "completed"
            elif task.status == "blocked":
                outcome = "blocked"
            else:
                outcome = "interrupted"
            self.ws.broadcast(self.project_id, {
                "type": "queue.item_advanced",
                "project_id": self.project_id,
                "item_id": task_id,
                "outcome": outcome,
            })

    def _broadcast_state(
        self, state: str, *, pause_reason: str | None = None
    ) -> None:
        self.ws.broadcast(self.project_id, {
            "type": "queue.state_changed",
            "project_id": self.project_id,
            "state": state,
            "pause_reason": pause_reason,
        })


class QueueRunnerRegistry:
    """Lazily create one queue runner per project."""

    def __init__(self, ws_manager) -> None:
        self._ws = ws_manager
        self._runners: dict[str, QueueRunner] = {}

    def get(self, project_id: str) -> QueueRunner | None:
        return self._runners.get(project_id)

    def get_or_create(
        self, project_id: str, root: Path, card_id: str | None = None
    ) -> QueueRunner:
        runner = self._runners.get(project_id)
        if runner is None:
            runner = QueueRunner(project_id, root, self._ws, card_id)
            self._runners[project_id] = runner
        return runner

    def discard(self, project_id: str) -> None:
        """Forget a project's runner (after its project was deleted).

        The caller stops it first; this only drops the registry entry so a
        deleted project cannot leave a runner behind.
        """
        self._runners.pop(project_id, None)

    def reload_configs(self) -> None:
        """Re-read every live runner's project card (after a card change)."""
        try:
            projects = load_registry().projects
        except Exception:
            return
        for project_id, runner in self._runners.items():
            project = projects.get(project_id)
            runner.reload_config(project.card_id if project is not None else None)

    def apply_permission_mode(self, mode: str | PermissionMode) -> None:
        """Fan a settings change out to every live project runner.

        Runners created later read the stored setting themselves, so a runner
        that does not exist yet does not need to be tracked here.
        """
        for runner in self._runners.values():
            runner.apply_permission_mode(mode)
