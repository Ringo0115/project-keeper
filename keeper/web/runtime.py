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
import logging
from pathlib import Path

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
from keeper.session import SESSIONS_DIR, Session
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
    ) -> None:
        self.project_id = project_id
        self.root = Path(root).resolve()
        self.ws = ws_manager
        self.card_id = card_id
        self._requested_session_id = session_id
        self._memory = memory_coordinator
        self._transport_factory = transport_factory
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
        self.registry = _build_registry(
            self.root, self.permission_mode,
            read_roots=self._scope_read_roots(),
            current_session_id=lambda: self.session.session_id,
            working_root=self.working_root)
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

    def _rebuild_registry(self) -> None:
        """Rebuild tools and the loop's working folder after a session or
        worktree change (file tools are rooted at the worktree)."""
        self.registry = _build_registry(
            self.root, self.permission_mode,
            read_roots=self._scope_read_roots(),
            current_session_id=lambda: self.session.session_id,
            working_root=self.working_root)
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
        if not session_id or session_id == self.session.session_id:
            return
        self._close_workers()
        self._cancel_cache_warming()
        path = self.root / SESSIONS_DIR / f"{session_id}.jsonl"
        if not path.is_file():
            return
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
                 memory_coordinator=None) -> None:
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
        existing = self.get_session(project_id, session_id)
        if existing is not None:
            return existing
        root = Path(root).resolve()
        path = root / SESSIONS_DIR / f"{session_id}.jsonl"
        if not path.is_file():
            return None
        return self._runtime_for(
            project_id, root, Session.load(path, root), card_id)

    def close_session(self, project_id: str, session_id: str) -> bool:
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