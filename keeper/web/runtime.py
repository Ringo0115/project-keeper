# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web-side session runtime.

One ``SessionRuntime`` per project drives keeper's existing ``AgentLoop``
inside the uvicorn event loop. The CLI (``keeper/cli.py``) constructs the same
objects and drives them with ``asyncio.run``; here the run is a task so the
HTTP layer stays responsive while events stream to WebSocket subscribers.

3b-1 scope: history, inject/send, streaming text, cancel, new-session.
Tool approval is 3b-2; until then ``approver=None`` keeps keeper's
fail-closed behaviour for ASK-level tools.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from pathlib import Path
from typing import Any

from keeper.approval import ApprovalDecision, ApprovalRequest
from keeper.cache_warming import (
    CACHE_WARMING_MAX_IDLE_AGE_SECONDS,
    evaluate_cache_warming,
    get_cache_warming_delay_seconds,
    get_prompt_cache_ttl_seconds,
)
from keeper.cli import _build_registry, _make_llm
from keeper.compaction import estimate_request_tokens
from keeper.config import load_config
from keeper.model_cache import resolve_cache_profile
from keeper.projects import load_registry
from keeper.loop import AgentLoop
from keeper.permissions import PermissionMode, parse_permission_mode
from keeper.session import (
    SESSIONS_DIR,
    Session,
    _normalise_session_id,
    _safe_session_path,
)
from keeper.web.bridge import EventBridge
from keeper.web.settings_store import load_ui_settings

logger = logging.getLogger(__name__)


class SessionBusy(Exception):
    """A turnaround is still running; the tree cannot move the leaf yet."""


class TreeTargetNotFound(Exception):
    """The selected node is not in this session's tree."""


class BranchSummaryError(Exception):
    """The abandoned branch could not be summarized; the leaf stayed put."""


class WebApprover:
    """Approver backed by the chat panel's approval card.

    ``confirm`` parks the tool call on a Future; ``/approve`` and ``/deny``
    resolve it by ``tool_call_id``. A message injected while the card is up
    is an interruption (keeper's Case 1b): the call is denied and the text
    reaches the loop as steering, which keeper's ``_confirm`` already handles.
    """

    def __init__(self, runtime: "SessionRuntime") -> None:
        self.runtime = runtime
        self._pending: dict[str, asyncio.Future] = {}
        self.current: dict | None = None

    async def confirm(self, request: ApprovalRequest) -> ApprovalDecision:
        loop = asyncio.get_running_loop()
        call_id = request.call_id or ""
        future: asyncio.Future = loop.create_future()
        self._pending[call_id] = future
        self.current = {
            "tool_call_id": call_id,
            "tool_name": request.tool,
            "tool_args": dict(request.tool_args or {}),
            "detail": request.detail or "",
            "what": request.summary or request.tool or "tool",
            "recent_activity": [],
            "source": "management",
        }
        self.runtime.status = "pending_approval"
        self.runtime._broadcast_status("pending_approval")
        timeout = float(
            getattr(self.runtime.config, "approval_timeout", 0.0) or 0.0
        )
        try:
            if timeout <= 0:
                return await future
            try:
                # 浏览器关掉或审批卡丢失时，不能把主循环永久挂住。
                # wait_for 超时会取消 future，之后到达的 /approve 会
                # resolve 失败（no-op），不会把已拒绝的调用又放行。
                return await asyncio.wait_for(future, timeout)
            except asyncio.TimeoutError:
                logger.warning(
                    "web approval timed out after %gs, denied: %s",
                    timeout,
                    request.summary or request.tool or "tool",
                )
                return ApprovalDecision(
                    False, reason=f"approval timed out after {timeout:g}s"
                )
        finally:
            self._pending.pop(call_id, None)
            if self.current is not None and self.current.get("tool_call_id") == call_id:
                self.current = None
            if self.runtime.status == "pending_approval":
                self.runtime.status = "running"
                self.runtime._broadcast_status("running")

    def resolve(self, call_id: str | None, approved: bool) -> bool:
        future = self._pending.get(call_id or "")
        if future is None or future.done():
            return False
        future.set_result(ApprovalDecision(approved))
        return True

    def interrupt(self, text: str) -> bool:
        if self.current is None:
            return False
        future = self._pending.get(self.current.get("tool_call_id") or "")
        if future is None or future.done():
            return False
        future.set_result(ApprovalDecision(False, interruption=text))
        return True


class SessionRuntime:
    def __init__(
        self,
        project_id: str,
        root: Path,
        ws_manager,
        card_id: str | None = None,
        *,
        session_id: str | None = None,
        memory_coordinator=None,
        transport_factory=None,
        worker_dispatcher=None,
    ) -> None:
        self.project_id = project_id
        self.root = Path(root).resolve()
        self.ws = ws_manager
        self.card_id = card_id
        self._requested_session_id = session_id
        self._memory = memory_coordinator
        self._transport_factory = transport_factory
        # Web Manager 子会话派发（阶段一）：由 RuntimeRegistry 注入；None 时
        # 不注册派发工具（例如直接构造的测试 runtime 或非 Web 入口）。
        self._worker_dispatcher = worker_dispatcher
        self._loop: asyncio.AbstractEventLoop | None = None
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        # Registry hook: called with the old session id after switch/new.
        self._on_session_changed = None
        # Quick Tasks: a project-like home whose runs get the global
        # preferences but never project memory (keeper/web/scratch.py).
        try:
            registered = load_registry().projects.get(project_id)
        except Exception:
            registered = None
        self.is_scratch = bool(registered is not None and registered.is_scratch)
        self.config = load_config(card_id=card_id, root=self.root)
        # One chat session, two kinds of actor (Orbital's model): the
        # management loop and one worker transport per pinned slug share this
        # session. ``status`` aggregates them so the composer's stop button
        # and the status bar see a worker turn too.
        self._status = "idle"
        self._workers: dict[str, object] = {}
        self.last_terminal_event: str | None = None
        self.task: asyncio.Task | None = None
        self._warm_task: asyncio.Task | None = None
        self._compacting = False
        # /tree: a branch summary is being generated; sends wait in the
        # steering queue instead of racing the leaf move.
        self._tree_busy = False

        self.session = self._open_session()
        self.llm = _make_llm(self.config)
        # The settings page is the primary switch; KEEPER_PERMISSION_MODE is
        # only the fallback for headless/CLI runs.
        self.permission_mode = self._resolve_permission_mode()
        self.registry = self._build_tool_registry()
        self.approver = WebApprover(self)
        self.loop = AgentLoop(
            llm=self.llm,
            registry=self.registry,
            session=self.session,
            root=self.root,
            max_steps=self.config.max_steps,
            approver=self.approver,
            permission_mode=self.permission_mode,
            context_window=self.config.context_window,
            reserve_tokens=self.config.reserve_tokens,
            keep_tokens=self.config.keep_tokens,
            include_project_memory=not self.is_scratch,
            working_root=self.working_root,
        )
        self.bridge = EventBridge(self.project_id, self.session.session_id)
        # Set when the default credential card changed while a run was busy;
        # the next idle moment rebuilds the client (D-030).
        self._reload_pending = False

    # ---------- working folder (session worktree) ----------

    @property
    def working_root(self) -> Path:
        """The session's working folder: its git worktree when it exists,
        else the project folder. Sessions JSONL and project memory stay in
        ``self.root`` either way; unmanaged or forged worktree paths fall
        back to the project folder."""
        from keeper.services import _working_root_from_meta

        worktree = getattr(self.session, "worktree", None)
        return _working_root_from_meta(
            self.root, {"worktree": worktree} if isinstance(worktree, dict) else {}
        )

    def _build_tool_registry(self):
        """Build the manager's tool registry, including Web-only dispatch."""
        extra_tools: tuple = ()
        if self._worker_dispatcher is not None:
            from keeper.web.worker_dispatch import WebDispatchTaskTool

            extra_tools = (WebDispatchTaskTool(self._dispatch_worker_sync),)
        return _build_registry(
            self.root, self.permission_mode,
            read_roots=self._scope_read_roots(),
            current_session_id=lambda: self.session.session_id,
            working_root=self.working_root,
            extra_tools=extra_tools,
        )

    def _dispatch_worker_sync(
        self, worker: str, task: str, label: str | None = None,
    ) -> dict:
        """Tool-side (executor thread) entry for `dispatch_task`.

        The tool runs in the loop's tool thread pool, so the actual child
        session creation and Worker start are scheduled on the runtime's
        event loop (all RuntimeRegistry state stays on that loop).
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            raise RuntimeError("dispatch requires a running event loop")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise RuntimeError(
                "dispatch_task must run in the tool executor, not on the event loop")
        return self._worker_dispatcher(
            self.project_id, self.root, self.session.session_id,
            worker, task, label, loop=loop,
        )

    def _rebuild_registry(self) -> None:
        """Rebuild tools and the loop's working folder after a session or
        worktree change (file tools are rooted at the worktree)."""
        self.registry = self._build_tool_registry()
        self.loop.working_root = self.working_root
        self.loop.set_registry(self.registry)

    def set_worktree(self, worktree: dict | None) -> None:
        """Fix a not-yet-started session's worktree; no-op after messages."""
        if self.session.messages:
            raise SessionBusy()
        self.session.set_worktree(worktree)
        self._rebuild_registry()

    # ---------- shared-session worker actors (D-052) ----------

    @property
    def status(self) -> str:
        states = [self._status] + [
            getattr(worker, "status", "idle")
            for worker in self._workers.values()
        ]
        if "pending_approval" in states:
            return "pending_approval"
        if "running" in states:
            return "running"
        return self._status

    @status.setter
    def status(self, value: str) -> None:
        self._status = value

    def worker_runtime(self, slug: str):
        """The worker actor for ``slug`` in THIS session (lazy)."""
        from keeper.web.worker_runtime import WorkerSessionRuntime

        worker = self._workers.get(slug)
        if worker is not None:
            return worker
        worker = WorkerSessionRuntime(
            self.project_id,
            self.root,
            self.session,
            self.ws,
            agent_slug=slug,
            memory_coordinator=self._memory,
            owns_session=False,
            transport_factory=self._transport_factory,
        )
        self._workers[slug] = worker
        return worker

    def worker_actor(self, slug: str):
        """The existing worker actor for ``slug`` in THIS session (no lazy
        creation): ``None`` when the pin never dispatched it."""
        return self._workers.get(slug)

    def worker_for_target(self, target: str | None):
        if not target:
            return None
        return self.worker_runtime(target)

    def sub_agent_entries(self) -> list[dict]:
        entries = []
        for worker in self._workers.values():
            running = worker.status in ("running", "pending_approval")
            entries.append({
                "handle": worker.agent,
                "display_name": worker.agent,
                "status": "running" if running else "idle",
                "awaiting_approval": worker.status == "pending_approval",
                "background_commands": [],
            })
        return entries

    def pending_approval_card(self) -> dict | None:
        if self.approver.current is not None:
            return self.approver.current
        for worker in self._workers.values():
            current = getattr(worker.approver, "current", None)
            if current is not None:
                return current
        return None

    def resolve_any_permission(self, permission_id: str, approved: bool) -> bool:
        if self.approver.resolve(permission_id, approved):
            return True
        for worker in self._workers.values():
            if getattr(worker.approver, "current", None) and (
                worker.approver.current.get("tool_call_id") == permission_id
            ):
                return bool(worker.approver.resolve(permission_id, approved))
        return False

    def pending_entries(self) -> list[dict]:
        entries: list[dict] = []
        for worker in self._workers.values():
            entries.extend(worker.pending_entries())
        return entries

    def cancel_pending(self, *, dispatch_id: str | None,
                       nonce: str | None = None) -> bool:
        for worker in self._workers.values():
            if worker.cancel_pending(dispatch_id=dispatch_id, nonce=nonce):
                return True
        return False

    async def send_now(self, *, dispatch_id: str | None,
                       nonce: str | None = None) -> bool:
        for worker in self._workers.values():
            if await worker.send_now(dispatch_id=dispatch_id, nonce=nonce):
                return True
        return False

    def worker_context(self) -> tuple[int, int] | None:
        for worker in self._workers.values():
            context = getattr(worker.transport, "reported_context", None)
            if isinstance(context, tuple) and len(context) == 2:
                return context
        return None

    def _close_workers(self) -> None:
        for worker in self._workers.values():
            try:
                worker.close()
            except Exception:
                logger.exception("worker actor close failed")
        self._workers.clear()

    # ---------- permission mode ----------

    def _resolve_permission_mode(self) -> PermissionMode:
        try:
            stored = load_ui_settings().get("permission_mode")
        except Exception:
            stored = None
        return parse_permission_mode(stored, default=self.config.permission_mode)

    def _scope_read_roots(self) -> tuple[Path, ...]:
        """Extra read-only roots from a Quick Tasks session scope.

        Only the scratch project may widen reads; writes are unaffected
        because ``_build_registry`` passes these roots to read tools only.
        A missing/broken registry simply yields no extra roots.
        """
        if not self.is_scratch:
            return ()
        # New scratch sessions have no stored row yet; their default is
        # "all projects" (SessionScope @ web/src/types.ts).
        scope = self.session.scope or {
            "mode": "all", "selected_project_ids": []}
        mode = scope.get("mode")
        if mode not in ("all", "selected"):
            return ()
        try:
            registry = load_registry()
        except Exception:
            return ()
        if mode == "all":
            project_ids = [
                pid for pid, project in registry.projects.items()
                if not project.is_scratch
            ]
        else:
            project_ids = [
                pid for pid in scope.get("selected_project_ids", [])
                if isinstance(pid, str)
            ]
        roots: list[Path] = []
        for pid in project_ids:
            project = registry.projects.get(pid)
            if project is None or project.is_scratch:
                continue
            roots.append(project.root)
        return tuple(roots)

    def apply_permission_mode(self, mode: str | PermissionMode) -> None:
        """Switch the live runtime to a new permission preset.

        ``review`` reads the mode on every tool call, so only the registry's
        filesystem boundary needs rebuilding (``allow_outside`` is fixed at
        tool construction). Already-running tool calls keep the tool object
        they started with; the next call sees the new registry.
        """
        for worker in self._workers.values():
            worker.apply_permission_mode(mode)
        resolved = parse_permission_mode(mode, default=self.permission_mode)
        self.permission_mode = resolved
        self.loop.permission_mode = resolved
        self._rebuild_registry()

    def rebuild_registry(self) -> None:
        """Rebuild tools after a connector change (connect / remove / enable).

        Same seam as ``apply_permission_mode``: the registry is read at the
        next tool call, so an in-flight call keeps its old tool object.
        """
        self._rebuild_registry()
        for worker in self._workers.values():
            worker.rebuild_registry()

    # ---------- model switching ----------

    def mark_stale(self) -> None:
        self._reload_pending = True
        for worker in self._workers.values():
            worker.mark_stale()

    def apply_pending_reload(self) -> None:
        """Rebuild the LLM client if a card change arrived mid-run.

        Only when idle: a live run keeps the client it started with, so the
        switch lands on the next message instead of splitting one turn across
        two providers.
        """
        if not self._reload_pending:
            return
        if self.task is not None and not self.task.done():
            return
        self.reload_model()

    def reload_model(self) -> None:
        old = self.llm
        try:
            project = load_registry().projects.get(self.project_id)
            if project is not None:
                self.card_id = project.card_id
        except Exception:
            pass
        config = load_config(card_id=self.card_id, root=self.root)
        self.config = config
        self.llm = _make_llm(config)
        self.loop.llm = self.llm
        self.loop.max_steps = config.max_steps
        self.loop.context_window = config.context_window
        self.loop.reserve_tokens = config.reserve_tokens
        self.loop.keep_tokens = config.keep_tokens
        self._reload_pending = False
        for worker in self._workers.values():
            worker.reload_model()
        try:
            asyncio.get_running_loop().create_task(old.close())
        except Exception:
            pass

    # ---------- session ----------

    def _open_session(self) -> Session:
        if self._requested_session_id:
            path = self.root / SESSIONS_DIR / f"{self._requested_session_id}.jsonl"
            if path.is_file():
                session = Session.load(path, self.root)
                try:
                    session.repair_dangling_tool_calls()
                except Exception:
                    pass
                return session
            # A session-bound runtime must never silently fall back to the
            # latest file: that could be a worker session (D-046).
            return Session.create(self.root, self.config.model)
        latest = Session.latest(self.root)
        if latest is None:
            return Session.create(self.root, self.config.model)
        session = Session.load(latest, self.root)
        try:
            session.repair_dangling_tool_calls()
        except Exception:
            pass
        return session

    def switch_session(self, session_id: str | None) -> None:
        normalized_id = _normalise_session_id(session_id)
        if normalized_id is None or normalized_id == self.session.session_id:
            return
        try:
            path = _safe_session_path(self.root, normalized_id)
        except (ValueError, OSError, RuntimeError):
            return
        if not path.is_file():
            return
        self._close_workers()
        self._cancel_cache_warming()
        old_id = self.session.session_id
        self.session = Session.load(path, self.root)
        self.loop.set_session(self.session)
        self._rebuild_registry()
        self.bridge = EventBridge(self.project_id, self.session.session_id)
        self._notify_session_changed(old_id)
        self._broadcast_stats()

    def new_session(self) -> str:
        self.cancel()
        self._close_workers()
        self._cancel_cache_warming()
        self.apply_pending_reload()
        old_id = self.session.session_id
        self.session = Session.create(self.root, self.config.model)
        self.loop.set_session(self.session)
        self._rebuild_registry()
        self.bridge = EventBridge(self.project_id, self.session.session_id)
        self._notify_session_changed(old_id)
        self._broadcast_stats()
        return self.session.session_id

    def _notify_session_changed(self, old_id: str) -> None:
        callback = self._on_session_changed
        if callback is None:
            return
        try:
            callback(old_id, self.session.session_id)
        except Exception:
            logger.exception("runtime session re-key failed")

    def close(self) -> None:
        self.cancel()
        self._close_workers()
        self._cancel_cache_warming()
        try:
            self.session.close()
        except Exception:
            logger.exception("session close failed (session=%s)",
                             self.session.session_id)

    async def aclose(self) -> None:
        self.close()

    # ---------- runs ----------

    async def send(
        self,
        content: str,
        nonce: str | None = None,
        session_id: str | None = None,
        target: str | None = None,
        attachments: list[dict] | None = None,
    ) -> dict:
        self._loop = asyncio.get_running_loop()
        self.switch_session(session_id)
        if target:
            # Orbital's pinned send: straight to the worker, zero management
            # turns. The session (and its history) stays the manager's. The
            # worker CLI opens attached files by the path in `content`; a
            # transport takes a string, so image blocks stay manager-only.
            self.session.set_pinned_target(target)
            return await self.worker_runtime(target).send(content, nonce=nonce)
        self.apply_pending_reload()
        self._cancel_cache_warming()
        if self._compacting or self._tree_busy:
            self.loop.steering_queue.enqueue(
                self._steering_entry(content, attachments))
            return {"status": "queued", "nonce": nonce}
        if self.task is not None and not self.task.done():
            # Attachments need the loop's row shape, so an image send never
            # takes the approval-time text-only interrupt path.
            if (
                not attachments
                and self.status == "pending_approval"
                and self.approver.interrupt(content)
            ):
                return {"status": "queued", "nonce": nonce}
            self.loop.steering_queue.enqueue(
                self._steering_entry(content, attachments))
            return {"status": "queued", "nonce": nonce}
        self.task = asyncio.create_task(
            self._run(content, nonce, attachments))
        return {"status": "started", "nonce": nonce}

    @staticmethod
    def _steering_entry(
        content: str, attachments: list[dict] | None
    ) -> str | dict:
        """The loop's steering queue takes a string or a full user row."""
        if not attachments:
            return content
        return {"role": "user", "content": content, "attachments": attachments}

    def cancel(self) -> None:
        self._cancel_cache_warming()
        if self.task is not None and not self.task.done():
            self.task.cancel()
        for worker in self._workers.values():
            try:
                worker.cancel()
            except Exception:
                logger.exception("worker cancel failed")

    BRANCH_SUMMARY_PROMPT = (
        "用户此前探索了另一条对话分支，现在回到了较早的位置。请为那段被"
        "放弃的对话写一份结构化摘要，供之后继续时参考。只输出摘要本身，"
        "不要调用工具。格式：\n\n"
        "## 目标\n[用户在那条分支里想完成什么]\n\n"
        "## 约束与偏好\n[提到的约束、偏好或要求；没有就写（无）]\n\n"
        "## 进展\n### 已完成\n- [x] …\n### 进行中\n- [ ] …\n"
        "### 受阻\n[阻塞点，没有就写（无）]\n\n"
        "## 关键决定\n- **[决定]**：[简要理由]\n\n"
        "## 下一步\n1. [要继续时应做什么]\n\n"
        "保留精确的文件路径、函数名和错误信息。"
    )

    async def branch_session(
        self, target_id: str, *, summarize: bool = False
    ) -> dict:
        """把会话的 leaf 移到树上某个节点（/tree 的分支动作）。

        正在跑回合时拒绝：和 pi 一样，先等当前响应结束再改上下文。
        ``summarize`` 时先用一次 LLM 调用总结被放弃的分支，再移动 leaf；
        摘要失败则 leaf 不动（和 pi 的 generateBranchSummary 一致）。
        分支后重建 loop 的用量/补丁下标，下一次请求就按新路径组装。
        """
        if self.status != "idle":
            raise SessionBusy()
        from_id = self.session.tree.leaf_id
        summary: str | None = None
        if summarize:
            branch_text = self.session.abandoned_text(target_id)
            if branch_text.strip():
                self._tree_busy = True
                try:
                    summary = await self._summarize_branch(branch_text)
                finally:
                    self._tree_busy = False
        try:
            editor_text = self.session.branch(
                target_id, summary=summary, from_id=from_id)
        except ValueError as exc:
            raise TreeTargetNotFound() from exc
        self.loop.set_session(self.session)
        self._broadcast_stats()
        return {
            "session_id": self.session.session_id,
            "leaf_id": self.session.tree.leaf_id,
            "active_path": self.session.active_path(),
            "editor_text": editor_text,
            "summary": summary,
            "tree": self.session.tree_payload(),
        }

    async def _summarize_branch(self, conversation: str) -> str:
        messages = [{
            "role": "user",
            "content": (
                "<conversation>\n" + conversation + "\n</conversation>\n\n"
                + self.BRANCH_SUMMARY_PROMPT
            ),
        }]
        try:
            response = await self.llm.chat(messages)
        except Exception as exc:
            raise BranchSummaryError("branch_summary_failed") from exc
        message = getattr(response, "message", None)
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(
                block.get("text", "")
                for block in content
                if isinstance(block, dict)
                and block.get("type") == "text"
            )
        if not isinstance(content, str) or not content.strip():
            raise BranchSummaryError("branch_summary_empty")
        return content.strip()

    async def compact_now(self) -> dict:
        """手动压缩（/compact）；空闲时运行，与自动压缩共用 loop 的流程。"""
        self.apply_pending_reload()
        self._cancel_cache_warming()
        if self.task is not None and not self.task.done():
            return {"status": "busy"}
        self._compacting = True
        self.status = "running"
        self._broadcast_status("running")
        last_revision = -1
        compacted = False
        try:
            async for event in self.loop.compact_now():
                for payload in self.bridge.translate(event):
                    self.ws.broadcast(self.project_id, payload)
                last_revision = self._broadcast_stats(last_revision)
                if event.type == "compaction_done":
                    compacted = True
        except Exception as exc:
            self.last_terminal_event = "error"
            self._broadcast_stats(last_revision)
            self._broadcast_status("error", reason=str(exc))
            return {"status": "error", "message": str(exc)}
        finally:
            self._compacting = False
            self.status = "idle"
        self._broadcast_stats(last_revision)
        self._broadcast_status("idle")
        self._schedule_cache_warming()
        return {"status": "compacted" if compacted else "skipped"}

    async def _run(
        self,
        content: str,
        nonce: str | None,
        attachments: list[dict] | None = None,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self.status = "running"
        self._broadcast_status("running")
        last_revision = -1
        try:
            async for event in self.loop.run(
                content, attachments=attachments
            ):
                payloads = self.bridge.translate(event)
                if event.type == "user_message" and nonce:
                    for payload in payloads:
                        payload["nonce"] = nonce
                for payload in payloads:
                    self.ws.broadcast(self.project_id, payload)
                # The loop records step/usage events synchronously; push the
                # finished projection whenever its revision moved.
                last_revision = self._broadcast_stats(last_revision)
                if event.type in ("final_answer", "stop", "error"):
                    self.last_terminal_event = event.type
        except asyncio.CancelledError:
            self.last_terminal_event = "cancelled"
            self._broadcast_stats(last_revision)
            self._broadcast_status("idle", reason="cancelled")
            raise
        except Exception as exc:  # surface a dead runtime instead of hanging
            self.last_terminal_event = "error"
            self._broadcast_stats(last_revision)
            self._broadcast_status("error", reason=str(exc))
        finally:
            self.status = "idle"
        self._broadcast_stats(last_revision)
        self._broadcast_status("idle")
        self._schedule_cache_warming()

    def _broadcast_stats(self, last_revision: int | None = None) -> int:
        """Push the host-computed projection; no client-side domain folding."""
        stats = self.session.stats_view()
        revision = int(stats.get("revision", 0))
        if last_revision is not None and revision == last_revision:
            return revision
        self.ws.broadcast(self.project_id, {
            "type": "chat.stats",
            "project_id": self.project_id,
            "session_id": self.session.session_id,
            "revision": revision,
            "stats": stats,
        })
        return revision

    def _cancel_cache_warming(self) -> None:
        if self._warm_task is not None and not self._warm_task.done():
            self._warm_task.cancel()
        self._warm_task = None

    def _schedule_cache_warming(self) -> None:
        """Keep the last prefix warm while this session sits idle."""
        self._cancel_cache_warming()
        if self.config.cache_warming != "idle":
            return
        if self.loop.last_request is None:
            return
        profile = resolve_cache_profile(self.config.provider, self.config.model)
        ttl = get_prompt_cache_ttl_seconds(profile, self.config.cache_retention)
        delay = get_cache_warming_delay_seconds(ttl)
        if profile is None or delay is None:
            return
        messages, tools = self.loop.last_request
        decision = evaluate_cache_warming(
            profile,
            estimate_request_tokens(messages, tools),
            "idle",
        )
        if decision.action != "warm":
            return
        self._warm_task = asyncio.create_task(
            self._warming_loop(delay, CACHE_WARMING_MAX_IDLE_AGE_SECONDS)
        )

    async def _warming_loop(self, delay: float, max_age: float) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            while True:
                remaining = max_age - (loop.time() - started)
                if remaining <= 0:
                    return
                await asyncio.sleep(min(delay, remaining))
                # A new user message or run cancels this task; this guard is
                # for the race where the run finished but a queued send has
                # not started yet.
                if self.status != "idle":
                    return
                if self.task is not None and not self.task.done():
                    return
                try:
                    warmed = await self.loop.warm_cache()
                except Exception:
                    # Warming is best-effort; a failed replay must not surface
                    # as a chat error or keep retrying in the background.
                    return
                if not warmed:
                    return
        except asyncio.CancelledError:
            raise

    def _broadcast_status(self, status: str, reason: str | None = None) -> None:
        self.ws.broadcast(self.project_id, {
            "type": "agent.status",
            "project_id": self.project_id,
            "session_id": self.session.session_id,
            "status": status,
            "reason": reason,
        })


class RuntimeRegistry:
    """Session-scoped runtimes, plus a legacy per-project manager view.

    D-046: one runtime per session, keyed by ``(project_id, session_id)``.
    A session whose ``agent`` is ``manager`` gets ``SessionRuntime`` (the
    existing ``AgentLoop``); a worker slug gets ``WorkerSessionRuntime``
    (the Batch 1/3 transport). ``get`` / ``get_or_create`` keep the old
    manager-only contract used by the existing routes; session-aware code
    uses ``get_session`` / ``create_session`` / ``get_or_create_session``.
    """

    def __init__(self, ws_manager, transport_factory=None,
                 memory_coordinator=None, reviewer=None) -> None:
        self._ws = ws_manager
        self._runtimes: dict[tuple[str, str], object] = {}
        # Legacy: the runtime the old project-scoped routes talk to. It is
        # the executor of the project's current manager session — which may
        # be a worker transport while that session is pinned (D-047).
        self._legacy_manager: dict[str, SessionRuntime] = {}
        # Tests inject a fake worker transport; production builds the real one.
        self._transport_factory = transport_factory
        # user_pinned 回合结束后的记忆记录协调器（D-048）。
        self._memory = memory_coordinator
        # Phase 3: Manager review policy (deterministic default; tests may
        # inject a fake reviewer). Phase 4: an explicit process-level opt-in
        # via KEEPER_C_REVIEW_MODE=semantic wires the semantic reviewer here
        # for the real Web app entry; injection always takes precedence.
        if reviewer is None:
            from keeper.web.semantic_review import reviewer_from_env

            reviewer = reviewer_from_env()
        self._reviewer = reviewer
        # In-flight guard + task handles; persisted review events remain the
        # source of truth, this only prevents duplicate concurrent work.
        self._review_inflight: set[tuple[str, str, str, str]] = set()
        self._review_tasks: dict[tuple[str, str, str, str], asyncio.Task] = {}

    # ---------- legacy project-scoped view ----------

    def get(self, project_id: str) -> SessionRuntime | None:
        return self._legacy_manager.get(project_id)

    def get_or_create(
        self, project_id: str, root: Path, card_id: str | None = None
    ):
        runtime = self._legacy_manager.get(project_id)
        if runtime is not None:
            return runtime
        root = Path(root).resolve()
        latest = Session.latest(root)
        if latest is not None:
            existing = self._runtimes.get((project_id, latest.stem))
            if isinstance(existing, SessionRuntime) or (
                existing is not None
                and getattr(existing.session, "agent", None) == "manager"
            ):
                # A manager chat session — even while pinned to a worker —
                # is the project's chat; a worker-owned session is not.
                self._legacy_manager[project_id] = existing
                return existing
            # Never bind the manager loop to a worker *session*; a manager
            # session pinned to a worker is still the project's chat.
            try:
                probe = Session.load(latest, root)
                try:
                    if probe.agent != "manager":
                        latest = None
                finally:
                    probe.close()
            except Exception:
                latest = None
        if latest is None:
            runtime = self._runtime_for(
                project_id, root,
                Session.create(root, load_config(card_id=card_id, root=root).model),
                card_id)
        else:
            runtime = self._runtime_for(
                project_id, root, Session.load(latest, root), card_id)
        self._legacy_manager[project_id] = runtime
        if isinstance(runtime, SessionRuntime):
            self._schedule_pending_child_reviews(
                project_id, root, runtime.session.session_id)
        return runtime

    # ---------- session-scoped view ----------

    def get_session(self, project_id: str, session_id: str):
        return self._runtimes.get((project_id, session_id))

    def all_for_project(self, project_id: str) -> list:
        return [
            runtime for (pid, _sid), runtime in self._runtimes.items()
            if pid == project_id
        ]

    def create_session(
        self,
        project_id: str,
        root: Path,
        card_id: str | None = None,
        *,
        agent: str = "manager",
        pinned_target: str | None = None,
        worktree: dict | None = None,
    ):
        """Create a session JSONL plus its runtime (manager or worker)."""
        root = Path(root).resolve()
        session = Session.create(
            root,
            load_config(card_id=card_id, root=root).model,
            agent=agent,
            pinned_target=pinned_target,
            worktree=worktree,
        )
        return self._runtime_for(project_id, root, session, card_id)

    def get_or_create_session(
        self,
        project_id: str,
        root: Path,
        session_id: str,
        card_id: str | None = None,
    ):
        normalized_id = _normalise_session_id(session_id)
        if normalized_id is None:
            return None
        session_id = normalized_id
        existing = self.get_session(project_id, session_id)
        if existing is not None:
            if isinstance(existing, SessionRuntime):
                self._schedule_pending_child_reviews(
                    project_id, Path(root), existing.session.session_id)
            return existing
        root = Path(root).resolve()
        try:
            path = _safe_session_path(root, session_id)
        except (ValueError, OSError, RuntimeError):
            return None
        if not path.is_file():
            return None
        runtime = self._runtime_for(
            project_id, root, Session.load(path, root), card_id)
        if isinstance(runtime, SessionRuntime):
            self._schedule_pending_child_reviews(
                project_id, root, runtime.session.session_id)
        return runtime

    # ---------- Web Manager → Worker child session dispatch (phase 1) ----------

    async def _dispatch_worker_async(
        self,
        project_id: str,
        root: Path,
        parent_session_id: str,
        worker: str,
        task: str,
        label: str | None,
    ) -> dict:
        from keeper.web.worker_dispatch import WEB_WORKER_SLUGS

        root = Path(root).resolve()
        if worker not in WEB_WORKER_SLUGS:
            raise ValueError(
                f"unsupported Web worker {worker!r}; "
                f"supported: {', '.join(WEB_WORKER_SLUGS)}")
        if not isinstance(parent_session_id, str) or not parent_session_id:
            raise ValueError("parent session id is required")
        normalized_parent_id = _normalise_session_id(parent_session_id)
        if normalized_parent_id is None:
            raise ValueError("invalid parent session id")
        parent_session_id = normalized_parent_id
        parent_path = _safe_session_path(root, parent_session_id)
        if not parent_path.is_file():
            raise ValueError(f"parent session not found: {parent_session_id}")
        model = load_config(root=root).model
        session = Session.create(
            root,
            model,
            agent=worker,
            parent_session_id=parent_session_id,
            name=label,
        )
        runtime = self._runtime_for(project_id, root, session, None)
        started = await runtime.send(task)
        if not isinstance(started, dict) or started.get("status") not in (
            "started", "queued",
        ):
            raise RuntimeError(
                f"worker runtime did not start: {started!r}")
        self._ws.broadcast(project_id, {
            "type": "session.created",
            "project_id": project_id,
            "session_id": session.session_id,
            "parent_session_id": parent_session_id,
        })
        return {
            "status": "dispatched",
            "session_id": session.session_id,
            "parent_session_id": parent_session_id,
            "worker": worker,
            "worker_status": started.get("status"),
        }

    def dispatch_worker(
        self,
        project_id: str,
        root: Path,
        parent_session_id: str,
        worker: str,
        task: str,
        label: str | None = None,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> dict:
        """Create a Worker child session and start it on the event loop.

        Called from the Manager's tool executor thread; blocks only until the
        child runtime has been registered and its turn task scheduled — never
        until the Worker finishes.
        """
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None:
            if running is None:
                raise RuntimeError("dispatch requires a running event loop")
            loop = running
        elif running is loop:
            raise RuntimeError(
                "dispatch_task must not run on the event loop thread")
        coro = self._dispatch_worker_async(
            project_id, root, parent_session_id, worker, task, label)
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=15)

    # ---------- Worker child session control (phase 2) ----------

    def _child_session_for_control(
        self, project_id: str, root: Path, child_session_id: str,
    ) -> tuple[Session, bool]:
        """Resolve the live child runtime's session or load it from disk.

        Returns ``(session, close_after)``; a loaded session must be closed
        by the caller when no runtime owns it.
        """
        from keeper.web.child_control import ChildControlError

        normalized_id = _normalise_session_id(child_session_id)
        if normalized_id is None or normalized_id != child_session_id:
            raise ChildControlError(
                "invalid_session_id",
                status=422,
                detail="invalid session_id",
            )
        child_session_id = normalized_id
        runtime = self.get_session(project_id, child_session_id)
        if runtime is not None:
            return runtime.session, False
        root = Path(root).resolve()
        try:
            path = _safe_session_path(root, child_session_id)
        except (ValueError, OSError, RuntimeError) as exc:
            raise ChildControlError(
                "invalid_session_id", status=422, detail="invalid session path"
            ) from exc
        if not path.is_file():
            raise ChildControlError(
                "session_not_found",
                status=404,
                detail="Session not found",
            )
        return Session.load(path, root), True

    def takeover_child_session(
        self, project_id: str, root: Path, child_session_id: str,
    ) -> dict:
        from keeper.web import child_control

        session, loaded = self._child_session_for_control(
            project_id, root, child_session_id)
        try:
            result = child_control.takeover_child_session(
                session, project_id=project_id, ws=self._ws)
        finally:
            if loaded:
                session.close()
        # A new user takeover stops any in-flight Manager review for this
        # child; the review coroutine also re-checks control state itself.
        self._cancel_child_reviews(project_id, child_session_id)
        return result

    def handback_child_session(
        self, project_id: str, root: Path, child_session_id: str,
    ) -> dict:
        from keeper.web import child_control

        session, loaded = self._child_session_for_control(
            project_id, root, child_session_id)
        try:
            result = child_control.handback_child_session(
                session, project_id=project_id, ws=self._ws)
        finally:
            if loaded:
                session.close()
        if result.get("status") in ("handed_back", "already_handed_back"):
            self._schedule_child_review(
                project_id,
                Path(root),
                child_session_id,
                trigger="handback",
                handback_at=result.get("handed_back_at"),
                parent_session_id=result.get("parent_session_id"),
            )
        return result

    def read_child_handback(
        self, project_id: str, root: Path, child_session_id: str,
    ) -> dict | None:
        from keeper.web import child_control

        session, loaded = self._child_session_for_control(
            project_id, root, child_session_id)
        try:
            return child_control.read_handback_record(session)
        finally:
            if loaded:
                session.close()

    def read_child_review(
        self, project_id: str, root: Path, child_session_id: str,
    ) -> dict | None:
        """Latest persisted Manager review event for one child session."""
        from keeper.web import child_review

        session, loaded = self._child_session_for_control(
            project_id, root, child_session_id)
        try:
            event = child_review.latest_review_event(session)
            if event is None:
                return None
            summary = child_review.review_summary(event)
            return {
                "session_id": session.session_id,
                "parent_session_id": session.parent_session_id,
                "controller": session.controller,
                "lifecycle_status": session.lifecycle_status,
                "review": summary,
                "event": event,
            }
        finally:
            if loaded:
                session.close()

    def claim_child_handback(
        self, project_id: str, root: Path, child_session_id: str,
    ) -> dict:
        from keeper.web import child_control

        session, loaded = self._child_session_for_control(
            project_id, root, child_session_id)
        try:
            return child_control.claim_handback_for_manager(
                session, project_id=project_id, ws=self._ws)
        finally:
            if loaded:
                session.close()

    async def manager_send_to_child(
        self,
        project_id: str,
        root: Path,
        child_session_id: str,
        content: str,
    ) -> dict:
        """Minimal Manager control interface for an existing child session.

        Not exposed as a Manager tool in this phase; it enforces the mutual
        exclusion + handback-record-before-control rules for later wiring.
        """
        from keeper.web.child_control import (
            ChildControlError,
            assert_manager_may_send,
        )

        if not isinstance(content, str) or not content.strip():
            raise ChildControlError(
                "empty_content",
                status=422,
                detail="content is required",
            )
        runtime = self.get_session(project_id, child_session_id)
        if runtime is None:
            session, loaded = self._child_session_for_control(
                project_id, root, child_session_id)
            try:
                assert_manager_may_send(session)
            finally:
                if loaded:
                    session.close()
            runtime = self.get_or_create_session(
                project_id, Path(root).resolve(), child_session_id)
            if runtime is None:
                raise ChildControlError(
                    "session_not_found",
                    status=404,
                    detail="Session not found",
                )
        assert_manager_may_send(runtime.session)
        # A manual Manager send after claiming a handback (phase-2 control
        # entry) resumes supervision from manager_review -> running. The
        # Worker runtime itself never downgrades manager_review (phase-3
        # protection against a turn bypassing an in-flight review).
        if (
            getattr(runtime.session, "parent_session_id", None)
            and runtime.session.controller == "manager"
            and runtime.session.lifecycle_status == "manager_review"
        ):
            runtime.session.set_control_state(lifecycle_status="running")
        return await runtime.send(content)

    # ---------- Manager review after handback (phase 3) ----------

    def _sync_session_control_state(self, session) -> None:
        """Refresh control fields from persisted meta before a review decision.

        A review may await an async reviewer while a user takeover (possibly
        through a separately loaded Session object) changes control. The JSONL
        meta is the source of truth, so never trust the in-memory snapshot
        across an await.
        """
        from keeper.session import read_session_meta

        try:
            meta = read_session_meta(session.path)
        except Exception:  # noqa: BLE001 — best-effort refresh
            return
        if not isinstance(meta, dict):
            return
        for attr in (
            "parent_session_id",
            "controller",
            "lifecycle_status",
            "takeover_started_at",
            "handed_back_at",
            "last_controller_change_at",
        ):
            if attr in meta:
                try:
                    setattr(session, attr, meta.get(attr))
                except Exception:  # noqa: BLE001
                    logger.debug("control state refresh failed", exc_info=True)

    @staticmethod
    def _worker_is_active(runtime: Any) -> bool:
        if runtime is None:
            return False
        task = getattr(runtime, "task", None)
        if task is not None and not task.done():
            return True
        return getattr(runtime, "status", None) in ("running", "pending_approval")

    @staticmethod
    def _child_row_count(session) -> int:
        try:
            from keeper.web import child_control

            return len(child_control.read_session_records(session.path))
        except Exception:  # noqa: BLE001
            return 0

    @staticmethod
    def _has_child_activity_since(session, start_row_count: int) -> bool:
        """True when the Worker appended message/tool rows during a review."""
        try:
            from keeper.web import child_control

            rows = child_control.read_session_records(session.path)
        except Exception:  # noqa: BLE001
            return False
        for record in rows[start_row_count:]:
            if record.get("type") in ("message", "worker_event"):
                return True
        return False

    def _cancel_child_reviews(self, project_id: str, child_session_id: str) -> None:
        for key, task in list(self._review_tasks.items()):
            if key[0] == project_id and key[1] == child_session_id:
                if not task.done():
                    task.cancel()
                self._review_tasks.pop(key, None)

    def _schedule_child_review(
        self,
        project_id: str,
        root: Path,
        child_session_id: str,
        *,
        trigger: str = "handback",
        handback_at: str | None = None,
        followup_of_ts: float | None = None,
        parent_session_id: str | None = None,
    ) -> asyncio.Task | None:
        """Schedule one Manager review task on the running event loop.

        Auto review is only armed when the parent Manager runtime is already
        open in this registry (the normal Web dispatch flow); without a
        Manager runtime the handback stays persisted and is not guessed at.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        runtime = self.get_session(project_id, child_session_id)
        if parent_session_id is None and runtime is not None:
            parent_session_id = getattr(runtime.session, "parent_session_id", None)
        if not parent_session_id:
            return None
        parent = self.get_session(project_id, parent_session_id)
        if not isinstance(parent, SessionRuntime):
            legacy = self._legacy_manager.get(project_id)
            if (
                isinstance(legacy, SessionRuntime)
                and getattr(legacy.session, "session_id", None) == parent_session_id
            ):
                parent = legacy
            else:
                return None
        if trigger == "handback" and not handback_at and runtime is not None:
            handback_at = getattr(runtime.session, "handed_back_at", None)
        token = (
            str(handback_at) if trigger == "handback"
            else (str(followup_of_ts) if followup_of_ts is not None else "")
        )
        key = (project_id, child_session_id, trigger, token)
        existing = self._review_tasks.get(key)
        if existing is not None and not existing.done():
            return None
        if key in self._review_inflight:
            return None
        task = loop.create_task(
            self._review_child_handback_async(
                project_id,
                Path(root),
                child_session_id,
                trigger=trigger,
                expected_handback_at=handback_at,
                followup_of_ts=followup_of_ts,
                parent_runtime=parent,
            )
        )
        self._review_tasks[key] = task

        def _done(done_task: asyncio.Task, k: tuple = key) -> None:
            if self._review_tasks.get(k) is done_task:
                self._review_tasks.pop(k, None)
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.warning("child session review task failed: %s", exc)

        task.add_done_callback(_done)
        return task

    def _schedule_pending_child_reviews(
        self, project_id: str, root: Path, parent_session_id: str
    ) -> None:
        """When a Manager runtime opens, consume persisted handoff_pending
        children left by an earlier handback (no restart recovery beyond the
        durable handback event itself)."""
        from keeper.session import read_session_meta

        sessions_dir = Path(root).resolve() / SESSIONS_DIR
        if not sessions_dir.is_dir():
            return
        for path in sessions_dir.glob("*.jsonl"):
            if path.stem == parent_session_id:
                continue
            try:
                meta = read_session_meta(path)
            except Exception:  # noqa: BLE001 — best-effort scan
                continue
            if meta.get("parent_session_id") != parent_session_id:
                continue
            if (meta.get("controller") or "manager") != "handoff_pending":
                continue
            self._schedule_child_review(
                project_id,
                root,
                path.stem,
                trigger="handback",
                handback_at=meta.get("handed_back_at"),
                parent_session_id=parent_session_id,
            )

    def _on_child_turn_finished(
        self, project_id: str, root: Path, child_session_id: str
    ) -> None:
        """Hook fired by WorkerSessionRuntime after a supervised child turn.

        Covers both a follow-up to a continue/retry decision and a deferred
        first review for the current handback (Worker was still running when
        the user handed control back).
        """
        runtime = self.get_session(project_id, child_session_id)
        if runtime is None:
            return
        session = runtime.session
        if (
            not getattr(session, "parent_session_id", None)
            or getattr(session, "controller", "manager") != "manager"
            or getattr(session, "lifecycle_status", "") != "manager_review"
        ):
            return
        try:
            from keeper.web import child_review

            active_followup = child_review.active_followup_review(session)
        except Exception:  # noqa: BLE001 — hook must not break worker turn end
            return
        if active_followup is not None:
            followup_of_ts = active_followup.get("ts")
            if (
                isinstance(followup_of_ts, (int, float))
                and not isinstance(followup_of_ts, bool)
            ):
                self._schedule_child_review(
                    project_id,
                    Path(root),
                    child_session_id,
                    trigger="followup",
                    followup_of_ts=float(followup_of_ts),
                    parent_session_id=getattr(session, "parent_session_id", None),
                )
            return
        handback_at = getattr(session, "handed_back_at", None)
        if handback_at and child_review.review_for_handback(
            session, handback_at
        ) is None:
            self._schedule_child_review(
                project_id,
                Path(root),
                child_session_id,
                trigger="handback",
                handback_at=handback_at,
                parent_session_id=getattr(session, "parent_session_id", None),
            )

    async def review_child_handback(
        self,
        project_id: str,
        root: Path,
        child_session_id: str,
        *,
        trigger: str = "handback",
        handback_at: str | None = None,
        followup_of_ts: float | None = None,
    ) -> dict:
        """Run (or explicitly retry) the Manager review for one child session."""
        return await self._review_child_handback_async(
            project_id,
            Path(root),
            child_session_id,
            trigger=trigger,
            expected_handback_at=handback_at,
            followup_of_ts=followup_of_ts,
            parent_runtime=None,
        )

    async def _review_child_handback_async(
        self,
        project_id: str,
        root: Path,
        child_session_id: str,
        *,
        trigger: str = "handback",
        expected_handback_at: str | None = None,
        followup_of_ts: float | None = None,
        parent_runtime: SessionRuntime | None = None,
    ) -> dict:
        from keeper.web import child_review
        from keeper.web.child_control import ChildControlError

        root = Path(root).resolve()
        try:
            session, loaded = self._child_session_for_control(
                project_id, root, child_session_id)
        except ChildControlError as exc:
            return {"status": "skipped", "reason": exc.code}
        child_runtime = None if loaded else self.get_session(project_id, child_session_id)
        try:
            self._sync_session_control_state(session)
            if (
                not getattr(session, "parent_session_id", None)
                or getattr(session, "agent", None) == "manager"
            ):
                return {"status": "skipped", "reason": "not_worker_child"}
            manager_runtime = parent_runtime
            if manager_runtime is None and session.parent_session_id:
                candidate = self.get_session(project_id, session.parent_session_id)
                if isinstance(candidate, SessionRuntime):
                    manager_runtime = candidate

            if trigger == "followup":
                if followup_of_ts is None:
                    latest = child_review.latest_review_event(session)
                    ts = latest.get("ts") if latest else None
                    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                        followup_of_ts = float(ts)
                if followup_of_ts is None:
                    return {"status": "skipped", "reason": "no_followup_trigger"}
            else:
                trigger = "handback"
                if expected_handback_at is None:
                    expected_handback_at = session.handed_back_at

            token = (
                str(expected_handback_at) if trigger == "handback"
                else str(followup_of_ts)
            )
            key = (project_id, child_session_id, trigger, token)
            if key in self._review_inflight:
                return {"status": "skipped", "reason": "review_in_progress"}
            existing = None
            if trigger == "handback" and expected_handback_at:
                existing = child_review.review_for_handback(
                    session, expected_handback_at)
            elif trigger == "followup" and followup_of_ts is not None:
                existing = child_review.review_for_followup(
                    session, followup_of_ts)
            if existing is not None:
                return {
                    "status": "skipped",
                    "reason": "already_reviewed",
                    "review": child_review.review_summary(existing),
                }
            if session.controller == "user":
                return {"status": "skipped", "reason": "user_control"}
            if session.lifecycle_status == "cancelled":
                return {"status": "skipped", "reason": "session_cancelled"}
            if trigger == "handback":
                if not (
                    session.controller == "handoff_pending"
                    or (
                        session.controller == "manager"
                        and session.lifecycle_status == "manager_review"
                    )
                ):
                    return {"status": "skipped", "reason": "not_handoff_pending"}
            else:
                if not (
                    session.controller == "manager"
                    and session.lifecycle_status == "manager_review"
                ):
                    return {"status": "skipped", "reason": "control_changed"}

            self._review_inflight.add(key)
            try:
                return await self._review_child_handback_inner(
                    project_id,
                    root,
                    child_session_id,
                    session=session,
                    child_runtime=child_runtime,
                    manager_runtime=manager_runtime,
                    trigger=trigger,
                    expected_handback_at=expected_handback_at,
                    followup_of_ts=followup_of_ts,
                )
            finally:
                self._review_inflight.discard(key)
        finally:
            if loaded:
                try:
                    session.close()
                except Exception:
                    logger.debug("review child session close failed", exc_info=True)

    async def _review_child_handback_inner(
        self,
        project_id: str,
        root: Path,
        child_session_id: str,
        *,
        session: Session,
        child_runtime: Any,
        manager_runtime: SessionRuntime | None,
        trigger: str,
        expected_handback_at: str | None,
        followup_of_ts: float | None,
    ) -> dict:
        from keeper.web import child_control, child_review
        from keeper.web.child_control import (
            ChildControlError,
            broadcast_control_change,
        )

        now = time.time()
        handback_data = child_control.read_handback_record(session)
        if handback_data is None:
            context = child_review.build_review_context(
                session, {}, runtime=child_runtime, trigger=trigger,
                followup_of_ts=followup_of_ts,
            )
            retries = int(
                (context.get("review_history") or {}).get("auto_retries") or 0)
            result = child_review.ManagerReviewResult(
                decision="blocked",
                reason="handback_record_missing",
                summary="Handback record is missing; Manager cannot safely review.",
                retryable=False,
                retry_count=retries,
                reviewed_at=child_review._iso(now),
                handback_at=expected_handback_at or session.handed_back_at,
                trigger=trigger,
                followup_of_ts=followup_of_ts,
                manager_session_id=session.parent_session_id,
                worker=session.agent,
            )
            if session.controller in ("handoff_pending", "manager"):
                try:
                    child_review.record_manager_review(
                        session, result, context=context, ts=now)
                    session.set_control_state(lifecycle_status="blocked")
                    broadcast_control_change(
                        self._ws, project_id, "manager_review", session,
                        extra={
                            "decision": "blocked",
                            "reason": result.reason,
                            "retry_count": result.retry_count,
                        },
                    )
                except Exception:  # noqa: BLE001
                    logger.warning("missing-record review persist failed", exc_info=True)
            return {
                "status": "reviewed",
                **result.event_fields(),
            }

        # Handback record is always read BEFORE claiming control.
        if expected_handback_at is None:
            expected_handback_at = session.handed_back_at
        try:
            child_control.claim_handback_for_manager(
                session, project_id=project_id, ws=self._ws)
        except ChildControlError as exc:
            return {"status": "aborted", "reason": exc.code}

        # A handback can arrive while the Worker is still running. Reviewing
        # now would either be stale or permanently block on worker_running;
        # keep Manager review pending and let the turn-end hook re-open it.
        if self._worker_is_active(child_runtime):
            defer_ts = time.time()
            try:
                already_deferred = child_review.review_marker_exists(
                    session,
                    "manager_review_deferred",
                    handback_at=expected_handback_at,
                    followup_of_ts=followup_of_ts,
                )
            except Exception:  # noqa: BLE001 — idempotency probe is best-effort
                already_deferred = False
            if not already_deferred:
                try:
                    session.record_control_event(
                        "manager_review_deferred",
                        ts=defer_ts,
                        at=child_review._iso(defer_ts),
                        trigger=trigger,
                        handback_at=expected_handback_at,
                        followup_of_ts=followup_of_ts,
                        reason="worker_running",
                        worker_status=getattr(child_runtime, "status", None),
                        controller=session.controller,
                        lifecycle_status=session.lifecycle_status,
                    )
                    broadcast_control_change(
                        self._ws, project_id, "manager_review_deferred", session,
                        extra={"reason": "worker_running"},
                    )
                except Exception:  # noqa: BLE001 — audit cannot break the review loop
                    logger.debug("review defer audit failed", exc_info=True)
            return {"status": "deferred", "reason": "worker_running"}

        context = child_review.build_review_context(
            session,
            handback_data,
            runtime=child_runtime,
            trigger=trigger,
            followup_of_ts=followup_of_ts,
        )
        reviewer = self._reviewer or child_review.default_manager_reviewer()
        from keeper.web.semantic_review import SemanticManagerReviewer, preflight

        semantic = isinstance(reviewer, SemanticManagerReviewer)
        parent_client = getattr(manager_runtime, "llm", None) if semantic else None

        def current_parent():
            return (self.get_session(project_id, session.parent_session_id)
                    or self._legacy_manager.get(project_id))

        if semantic and current_parent() is not manager_runtime:
            manager_runtime = None  # Do not call a parent closed before dispatch.
        retries = int(
            (context.get("review_history") or {}).get("auto_retries") or 0)
        review_start_row_count = self._child_row_count(session)
        try:
            raw = reviewer(context, manager_runtime=manager_runtime)
            if inspect.isawaitable(raw):
                raw = await raw
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — reviewer failure is blocked
            # Never persist raw exception text (may contain model output,
            # prompts, or credentials); keep a stable reason and audit summary.
            logger.warning(
                "manager reviewer failed: %s", type(exc).__name__)
            raw = child_review.ManagerReviewResult(
                decision="blocked",
                reason="reviewer_error",
                summary="Manager reviewer failed before returning a decision.",
                retryable=False,
                retry_count=retries,
                reviewed_at=child_review._iso(time.time()),
            )

        if semantic and child_runtime is not None and (
            self.get_session(project_id, child_session_id) is not child_runtime
        ):
            return {"status": "aborted", "reason": "worker_runtime_changed"}
        # Refresh persisted control state across the reviewer await: a user
        # takeover may have used a separately loaded Session object.
        self._sync_session_control_state(session)
        abort_reason: str | None = None
        if session.controller != "manager":
            abort_reason = f"controller_{session.controller}"
        elif expected_handback_at and session.handed_back_at != expected_handback_at:
            abort_reason = "handback_changed"
        elif session.lifecycle_status != "manager_review":
            abort_reason = f"lifecycle_{session.lifecycle_status}"
        elif self._worker_is_active(child_runtime):
            abort_reason = "worker_running"
        elif self._has_child_activity_since(session, review_start_row_count):
            abort_reason = "worker_activity_during_review"
        if abort_reason:
            try:
                session.record_control_event(
                    "manager_review_aborted",
                    ts=time.time(),
                    at=child_review._iso(time.time()),
                    trigger=trigger,
                    handback_at=expected_handback_at,
                    followup_of_ts=followup_of_ts,
                    reason=abort_reason,
                    controller=session.controller,
                    lifecycle_status=session.lifecycle_status,
                )
            except Exception:  # noqa: BLE001
                logger.debug("review abort audit failed", exc_info=True)
            if abort_reason in ("worker_running", "worker_activity_during_review"):
                # The Worker moved during review. Re-open the pending review
                # once this task has released its in-flight slot; if the
                # Worker is still running, the inner review defers again and
                # the turn-end hook picks it up when the turn completes.
                def _reopen_review(
                    pid: str = project_id,
                    root_path: Path = Path(root),
                    child_id: str = child_session_id,
                    trg: str = trigger,
                    hb: str | None = expected_handback_at,
                    fts: float | None = followup_of_ts,
                    parent_id: str | None = session.parent_session_id,
                ) -> None:
                    try:
                        self._schedule_child_review(
                            pid,
                            root_path,
                            child_id,
                            trigger=trg,
                            handback_at=hb if trg == "handback" else None,
                            followup_of_ts=fts if trg == "followup" else None,
                            parent_session_id=parent_id,
                        )
                    except Exception:  # noqa: BLE001
                        logger.debug("review reopen scheduling failed", exc_info=True)

                try:
                    asyncio.get_running_loop().call_later(0.02, _reopen_review)
                except RuntimeError:
                    pass
            return {"status": "aborted", "reason": abort_reason}

        result = child_review.coerce_review_result(raw, context)
        # A settings change or closed/reopened parent can invalidate an
        # outstanding decision even when the child's control token is intact.
        if semantic and result.llm_called and (
            current_parent() is not manager_runtime
            or preflight(context, manager_runtime)[0] is not parent_client
        ):
            result.decision = "blocked"
            result.reason = "semantic_review_manager_changed"
            result.summary = "Manager session or model changed during review."
            result.next_instruction = None
        result.handback_at = expected_handback_at
        result.trigger = trigger
        result.followup_of_ts = followup_of_ts
        result.manager_session_id = session.parent_session_id
        result.worker = session.agent
        result = child_review.enforce_review_rules(result, context)

        if result.decision == "accept":
            event = child_review.record_manager_review(
                session, result, context=context)
            session.set_control_state(lifecycle_status="succeeded")
            broadcast_control_change(
                self._ws, project_id, "manager_review", session,
                extra={
                    "decision": result.decision,
                    "reason": result.reason,
                    "retry_count": result.retry_count,
                },
            )
            return {"status": "reviewed", **result.event_fields(), "event": event}

        if result.decision == "blocked":
            event = child_review.record_manager_review(
                session, result, context=context)
            session.set_control_state(lifecycle_status="blocked")
            broadcast_control_change(
                self._ws, project_id, "manager_review", session,
                extra={
                    "decision": result.decision,
                    "reason": result.reason,
                    "retry_count": result.retry_count,
                },
            )
            return {"status": "reviewed", **result.event_fields(), "event": event}

        # continue / retry: must reuse the live child runtime and same session.
        live = self.get_session(project_id, child_session_id)
        if live is None or not callable(getattr(live, "send", None)):
            result.decision = "blocked"
            result.reason = "worker_runtime_missing"
            result.summary = (
                "Worker runtime is not available; cannot continue the same Worker session."
            )
            result.next_instruction = None
            result.retry_count = retries
            result.retryable = bool(
                ((context.get("evidence") or {}).get("failure") or {}).get("retryable")
            )
            event = child_review.record_manager_review(
                session, result, context=context)
            session.set_control_state(lifecycle_status="blocked")
            broadcast_control_change(
                self._ws, project_id, "manager_review", session,
                extra={
                    "decision": result.decision,
                    "reason": result.reason,
                    "retry_count": result.retry_count,
                },
            )
            return {"status": "reviewed", **result.event_fields(), "event": event}

        instruction = result.next_instruction
        if not isinstance(instruction, str) or not instruction.strip():
            # Defensive: enforce_review_rules already rejects missing text.
            result.decision = "blocked"
            result.reason = "continue_instruction_missing"
            result.summary = "No instruction is available to continue the Worker."
            event = child_review.record_manager_review(
                session, result, context=context)
            session.set_control_state(lifecycle_status="blocked")
            broadcast_control_change(
                self._ws, project_id, "manager_review", session,
                extra={"decision": result.decision, "reason": result.reason},
            )
            return {"status": "reviewed", **result.event_fields(), "event": event}

        # Persist the decision before starting the Worker turn so retry_count
        # and follow-up-review detection are durable facts even if the Worker
        # finishes immediately. Control guard is re-checked synchronously.
        if session.controller != "manager" or (
            expected_handback_at
            and session.handed_back_at != expected_handback_at
        ):
            return {"status": "aborted", "reason": "control_changed"}
        event = child_review.record_manager_review(
            session, result, context=context)
        session.set_control_state(lifecycle_status="running")
        broadcast_control_change(
            self._ws, project_id, "manager_review", session,
            extra={
                "decision": result.decision,
                "reason": result.reason,
                "retry_count": result.retry_count,
            },
        )
        try:
            sent = await self.manager_send_to_child(
                project_id, root, child_session_id, instruction)
            if not isinstance(sent, dict) or sent.get("status") not in (
                "started", "queued",
            ):
                raise RuntimeError(f"worker send did not start: {sent!r}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — audit and block safely
            fail_now = time.time()
            try:
                session.record_control_event(
                    "manager_review_send_failed",
                    ts=fail_now,
                    at=child_review._iso(fail_now),
                    trigger=trigger,
                    handback_at=expected_handback_at,
                    followup_of_ts=followup_of_ts,
                    decision=result.decision,
                    retry_count=result.retry_count,
                    error=f"{type(exc).__name__}: {exc}",
                )
                if (
                    session.controller == "manager"
                    and (
                        not expected_handback_at
                        or session.handed_back_at == expected_handback_at
                    )
                ):
                    session.set_control_state(lifecycle_status="blocked")
                    broadcast_control_change(
                        self._ws, project_id, "manager_review", session,
                        extra={
                            "decision": "blocked",
                            "reason": "review_send_failed",
                            "retry_count": result.retry_count,
                        },
                    )
            except Exception:  # noqa: BLE001
                logger.warning("review send failure audit failed", exc_info=True)
            return {
                "status": "send_failed",
                "decision": result.decision,
                "reason": f"{type(exc).__name__}: {exc}",
                "event": event,
            }
        return {"status": "reviewed", **result.event_fields(), "event": event}

    def close_session(self, project_id: str, session_id: str) -> bool:
        self._cancel_child_reviews(project_id, session_id)
        runtime = self._runtimes.pop((project_id, session_id), None)
        if runtime is None:
            return False
        if self._legacy_manager.get(project_id) is runtime:
            self._legacy_manager.pop(project_id, None)
        close = getattr(runtime, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                logger.exception("runtime close failed (session=%s)",
                                 session_id)
        return True

    def close_project(self, project_id: str) -> None:
        for key, task in list(self._review_tasks.items()):
            if key[0] == project_id:
                if not task.done():
                    task.cancel()
                self._review_tasks.pop(key, None)
        for _pid, session_id in [
            (pid, sid) for (pid, sid) in self._runtimes if pid == project_id
        ]:
            self.close_session(project_id, session_id)
        self._legacy_manager.pop(project_id, None)

    def resolve_permission(
        self, project_id: str, permission_id: str, approved: bool
    ) -> bool:
        """Find the session runtime that owns ``permission_id`` and answer it."""
        for runtime in self.all_for_project(project_id):
            resolve_any = getattr(runtime, "resolve_any_permission", None)
            if callable(resolve_any):
                if resolve_any(permission_id, approved):
                    return True
                continue
            approver = getattr(runtime, "approver", None)
            current = getattr(approver, "current", None)
            if current and current.get("tool_call_id") == permission_id:
                return bool(approver.resolve(permission_id, approved))
        return False

    # ---------- registry plumbing ----------

    def _runtime_for(
        self, project_id: str, root: Path, session: Session,
        card_id: str | None,
    ):
        if session.agent == "manager":
            runtime = SessionRuntime(
                project_id, root, self._ws, card_id,
                session_id=session.session_id,
                memory_coordinator=self._memory,
                transport_factory=self._transport_factory,
                worker_dispatcher=self.dispatch_worker,
            )
            self._legacy_manager.setdefault(project_id, runtime)
        else:
            from keeper.web.worker_runtime import WorkerSessionRuntime
            runtime = WorkerSessionRuntime(
                project_id, root, session, self._ws,
                transport_factory=self._transport_factory,
                agent_slug=session.agent,
                memory_coordinator=self._memory,
            )
        self._register(runtime)
        return runtime

    def _register(self, runtime) -> None:
        self._runtimes[(runtime.project_id, runtime.session.session_id)] = runtime
        runtime._on_session_changed = (
            lambda old_id, new_id, r=runtime: self._rekey(r, old_id, new_id)
        )
        if hasattr(runtime, "_on_child_turn_finished"):
            runtime._on_child_turn_finished = (
                lambda session_id, pid=runtime.project_id, root=runtime.root:
                    self._on_child_turn_finished(pid, root, session_id)
            )

    def _rekey(self, runtime, old_id: str, new_id: str) -> None:
        self._runtimes.pop((runtime.project_id, old_id), None)
        self._runtimes[(runtime.project_id, new_id)] = runtime

    def create_chat_session(
        self, project_id: str, root: Path, card_id: str | None = None,
        *, pinned_target: str | None = None, worktree: dict | None = None,
    ):
        """Create a chat session (``agent="manager"``); its pin only routes."""
        root = Path(root).resolve()
        session = Session.create(
            root, load_config(card_id=card_id, root=root).model,
            agent="manager", pinned_target=pinned_target, worktree=worktree,
        )
        runtime = self._runtime_for(project_id, root, session, card_id)
        self._legacy_manager[project_id] = runtime
        return runtime

    # ---------- settings fan-out ----------

    def reload_llm(self) -> None:
        """Apply a changed default card. Idle runtimes switch now; busy ones
        switch before their next message."""
        for runtime in set(self._runtimes.values()):
            runtime.mark_stale()
            runtime.apply_pending_reload()

    def apply_permission_mode(self, mode: str | PermissionMode) -> None:
        """Apply a settings change to every open session runtime."""
        for runtime in set(self._runtimes.values()):
            runtime.apply_permission_mode(mode)

    def rebuild_registries(self) -> None:
        """Re-read per-project connector enablement for every open runtime."""
        for runtime in set(self._runtimes.values()):
            runtime.rebuild_registry()
