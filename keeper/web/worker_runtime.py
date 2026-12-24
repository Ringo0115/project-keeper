# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Session-scoped worker runtime: one external agent session over a transport.

D-046: every chat session has its own runtime. A session whose metadata says
``agent="manager"`` is driven by ``SessionRuntime``'s ``AgentLoop``; a session
whose ``agent`` is a worker slug (``claude-code`` / ``codex``) is driven by
this class over the transport from Batch 1/3.

The transport is long-lived across turns. ``send`` starts one turn and streams
the transport's events to the SPA; the keeper session JSONL keeps the user and
assistant text (one assistant row per turn), while the native thread id and
the already-seen native uuids are persisted in the session meta for resume.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from keeper.session import Session
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web import agent_quota
from keeper.web.bridge import EventBridge

logger = logging.getLogger(__name__)

# 直连回合的 initiator（D-047 / Orbital spec 074/091）：管理者不参与该回合。
USER_PINNED = "user_pinned"


class TransportApprover:
    """Route-facing shim: ``resolve`` forwards to the worker's transport.

    The manager's ``WebApprover`` parks a Future; a worker's transport owns
    its own pending requests, so this object only forwards the id and tracks
    the card currently shown (``current``) for ``/pending-approval``.
    """

    def __init__(self, runtime: "WorkerSessionRuntime") -> None:
        self.runtime = runtime
        self.current: dict | None = None

    def resolve(self, permission_id: str | None, approved: bool) -> bool:
        return self.runtime.resolve_permission(permission_id or "", approved)


class WorkerSessionRuntime:
    """One worker session, backed by an ``AgentTransport``."""

    def __init__(
        self,
        project_id: str,
        root: Path,
        session: Session,
        ws_manager,
        *,
        transport: AgentTransport | None = None,
        transport_factory: Callable[[], tuple[AgentTransport, list[str]]] | None = None,
        agent_slug: str | None = None,
        memory_coordinator=None,
        owns_session: bool = True,
    ) -> None:
        self.project_id = project_id
        self.root = Path(root).resolve()
        self.session = session
        # 执行体 slug：worker 会话用会话的 agent；管理者会话被 pin 时用
        # pinned_target（D-047：pin 只改路由，不改会话的 agent 归属）。
        self.agent = (
            agent_slug
            or (session.pinned_target if session.agent == "manager" else None)
            or session.agent
        )
        self.ws = ws_manager
        self.bridge = EventBridge(project_id, session.session_id)
        self.transport = transport
        self._transport_factory = transport_factory or self._default_transport
        self._memory = memory_coordinator
        self._owns_session = bool(owns_session)
        self.status = "idle"
        self.last_terminal_event: str | None = None
        self.task: asyncio.Task | None = None
        self.approver = TransportApprover(self)
        self._argv: list[str] = []
        self._needs_start = True
        self._closing = False
        # Queued sends keep their wire metadata so GET /pending can rebuild
        # the composer's queue block (Orbital spec 006/195). A plain list:
        # the runtime drains it sequentially at turn boundaries and the HTTP
        # routes read/remove entries by dispatch id.
        self._queue: list[dict] = []
        self._text_parts: list[str] = []
        self._dispatch_id: str | None = None
        self._error_text: str | None = None
        self._turn_started = False
        # Registry hooks (set by RuntimeRegistry).
        self._on_session_changed = None
        self._on_child_turn_finished = None
        # Session worktree: the worker process starts in the session's working
        # folder; project memory and lifecycle rows stay in ``self.root``.
        self.working_root = self._resolve_working_root()

    def _resolve_working_root(self) -> Path:
        from keeper.services import _working_root_from_meta

        worktree = getattr(self.session, "worktree", None)
        return _working_root_from_meta(
            self.root, {"worktree": worktree} if isinstance(worktree, dict) else {}
        )

    # ---------- session / lifecycle ----------

    @property
    def session_id(self) -> str:
        return self.session.session_id

    def close(self) -> None:
        """Cancel the run, stop the transport, and close the session file."""
        self._closing = True
        if self.task is not None and not self.task.done():
            self.task.cancel()
        if self.transport is not None:
            try:
                asyncio.create_task(self.transport.stop())
            except RuntimeError:
                pass
        if self._owns_session:
            try:
                self.session.close()
            except Exception:
                logger.exception("worker session close failed (session=%s)",
                                 self.session.session_id)

    async def aclose(self) -> None:
        """Awaitable close for async callers (routes, tests)."""
        self._closing = True
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.transport is not None:
            try:
                await self.transport.stop()
            except Exception:
                logger.warning("worker transport stop failed", exc_info=True)
        if self._owns_session:
            try:
                self.session.close()
            except Exception:
                logger.exception("worker session close failed (session=%s)",
                                 self.session.session_id)

    def apply_permission_mode(self, mode: Any) -> None:
        """Stored for the next transport start; a live transport keeps its
        thread-level policy (the transport owns it)."""
        self._permission_mode = mode

    def rebuild_registry(self) -> None:
        """No-op: workers run in their own process, not keeper's tool registry."""

    def reload_model(self) -> None:
        """Next turn re-reads the card/config through the transport factory."""

    def mark_stale(self) -> None:
        self._needs_start = True

    def apply_pending_reload(self) -> None:
        return None

    # ---------- phase 2: lifecycle + takeover-period records ----------

    def _persist_lifecycle(self, status: str) -> None:
        """Record the supervision lifecycle for Manager-dispatched child sessions.

        While the user controls the worker (or it is waiting for Manager
        review after handback), controller != manager and the control state
        owns lifecycle_status; runtime completion must not overwrite it.
        Phase 3 additionally protects Manager review decisions: runtime finish
        must not overwrite manager_review / blocked / a previously accepted
        terminal state, and must not turn awaiting_approval into succeeded.
        """
        if not getattr(self.session, "parent_session_id", None):
            return
        if getattr(self.session, "controller", "manager") != "manager":
            return
        current = getattr(self.session, "lifecycle_status", "queued")
        if status in ("running", "awaiting_approval"):
            # Never let Worker-side telemetry downgrade an in-progress Manager
            # review into running/awaiting; an aborted review must stay
            # reviewable instead of becoming an unreviewed success.
            if current not in ("queued", "running", "awaiting_approval"):
                return
        elif status == "succeeded":
            if current in (
                "manager_review", "blocked", "succeeded", "failed",
                "cancelled", "user_takeover", "awaiting_approval",
            ):
                return
        elif status in ("failed", "cancelled"):
            if current in (
                "manager_review", "blocked", "succeeded", "failed",
                "cancelled", "user_takeover",
            ):
                return
        try:
            self.session.set_control_state(lifecycle_status=status)
        except Exception:  # noqa: BLE001 — telemetry write cannot break a turn
            logger.debug("worker lifecycle persist failed", exc_info=True)

    def _persist_worker_event(self, event: str, **fields: Any) -> None:
        """Persist a tool/approval event in the child JSONL for the record."""
        if not getattr(self.session, "parent_session_id", None):
            return
        try:
            self.session.record_worker_event(event, **fields)
        except Exception:  # noqa: BLE001 — event audit cannot break a turn
            logger.debug("worker event persist failed", exc_info=True)

    # ---------- runs ----------

    async def send(
        self,
        content: str,
        nonce: str | None = None,
        session_id: str | None = None,
        target: str | None = None,
        attachments: list[dict] | None = None,
    ) -> dict:
        # ``target`` / ``attachments`` are accepted for /inject compatibility:
        # worker-owned sessions are always the target themselves and transport
        # prompts are text (attachments are already in the content block).
        _ = target, attachments
        if self._closing:
            return {"status": "closed"}
        if session_id and session_id != self.session.session_id:
            return {"status": "not_found"}
        running = self.task is not None and not self.task.done()
        if running:
            # D-049 / Orbital: only an approval-time interruption steers into
            # the running turn (deny the pending tool, then send the text).
            # An ordinary mid-turn send is held and goes out afterwards.
            if self.status == "pending_approval" and self.transport is not None:
                try:
                    steered = await self.transport.steer(content)
                except Exception:
                    steered = False
                if steered:
                    self._persist_user(content)
                    return {"status": "queued", "nonce": nonce}
            entry = self._queue_entry(content, nonce)
            self._queue.append(entry)
            return {
                "status": "queued",
                "nonce": nonce,
                "dispatch_id": entry["dispatch_id"],
            }
        self.task = asyncio.create_task(self._run(content, nonce))
        return {"status": "started", "nonce": nonce}

    def _queue_entry(self, content: str, nonce: str | None) -> dict:
        return {
            "content": content,
            "nonce": nonce,
            "dispatch_id": f"{self.session.session_id}:{uuid.uuid4().hex[:8]}",
            "queued_at": datetime.now(timezone.utc).isoformat(),
        }

    def pending_entries(self) -> list[dict]:
        """Queued sends, in order (GET /pending's `kind: worker` rows)."""
        entries: list[dict] = []
        for position, entry in enumerate(list(self._queue)):
            entries.append({
                "kind": "worker",
                "session_id": self.session.session_id,
                "handle": self.agent,
                "content": entry["content"],
                "nonce": entry.get("nonce"),
                "dispatch_id": entry["dispatch_id"],
                "queued_at": entry["queued_at"],
                "position": position,
                "steers": self.status == "pending_approval",
            })
        return entries

    def _drop_pending(self, *, dispatch_id: str | None, nonce: str | None) -> dict | None:
        found: dict | None = None
        kept: list[dict] = []
        for entry in self._queue:
            match = (
                (dispatch_id is not None and entry["dispatch_id"] == dispatch_id)
                or (dispatch_id is None and nonce is not None
                    and entry.get("nonce") == nonce)
            )
            if match and found is None:
                found = entry
            else:
                kept.append(entry)
        self._queue[:] = kept
        return found

    async def send_now(self, *, dispatch_id: str | None,
                       nonce: str | None = None) -> bool:
        """Put a held send into the running turn (Orbital's "send now")."""
        entry = self._drop_pending(dispatch_id=dispatch_id, nonce=nonce)
        if entry is None:
            return False
        if self.transport is not None:
            try:
                steered = await self.transport.steer(entry["content"])
            except Exception:
                steered = False
            if steered:
                self._persist_user(entry["content"])
                return True
        # Not steerable: it stays queued, at the back.
        self._queue.append(entry)
        return False

    def cancel_pending(self, *, dispatch_id: str | None,
                       nonce: str | None = None) -> bool:
        return self._drop_pending(
            dispatch_id=dispatch_id, nonce=nonce) is not None

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
        self._queue.clear()
        if self.transport is not None:
            try:
                asyncio.create_task(self.transport.interrupt())
            except RuntimeError:
                return
        self._needs_start = True

    async def compact_now(self) -> dict:
        return {"status": "unsupported"}

    def resolve_permission(self, permission_id: str, approved: bool) -> bool:
        """Schedule the transport's answer; the permission sink broadcasts the
        resolved card and clears ``approver.current``."""
        if self.transport is None or not permission_id:
            return False
        try:
            asyncio.create_task(
                self.transport.respond_to_permission(permission_id, approved))
        except RuntimeError:
            return False
        return True

    # ---------- turn execution ----------

    async def _run(self, content: str, nonce: str | None) -> None:
        try:
            await self._run_turn(content, nonce)
            while not self._closing and self._queue:
                nxt = self._queue.pop(0)
                await self._run_turn(nxt["content"], nxt.get("nonce"))
        finally:
            self.status = "idle"
            self._broadcast_status("idle")

    async def _run_turn(self, content: str, nonce: str | None) -> None:
        self.status = "running"
        self._persist_lifecycle("running")
        self.last_terminal_event = None
        self._text_parts = []
        self._error_text = None
        self._turn_started = False
        self._dispatch_id = f"{self.session.session_id}:{uuid.uuid4().hex[:8]}"
        if self._memory is not None:
            self._memory.note_dispatch(self.project_id, self.session.session_id)
        self._broadcast_status("running")
        # 交接 recap 必须在写入本轮用户消息与派发标记之前构建：水位线停在
        # 上一次派发，补的是这个 agent 期间错过的对话。
        handoff = self._handoff_block(content)
        self._persist_user(content)
        self._persist_marker(f"[Sub-agent] {self.agent} started")
        self._broadcast_sub_agent("sub_agent.dispatched",
                                  preview=content[:100])
        try:
            await self._ensure_started()
            self._turn_started = True
            await self.transport.send(
                f"{handoff}\n\n{content}" if handoff else content)
            async for event in self.transport.read_stream():
                self._handle_event(event)
                if event.event_type == "turn_complete":
                    break
        except asyncio.CancelledError:
            self.last_terminal_event = "cancelled"
            raise
        except Exception as exc:
            self.last_terminal_event = "error"
            self._error_text = str(exc)
            self._broadcast_status("error", str(exc))
        finally:
            text = "".join(self._text_parts).strip()
            self._text_parts = []
            if text:
                self._persist_assistant(text)
                self.ws.broadcast(
                    self.project_id,
                    self.bridge.sub_agent_message_payload(
                        text,
                        source=self.agent,
                        dispatch_id=self._dispatch_id,
                        initiator=USER_PINNED,
                    ),
                )
            self._finish_turn(self.last_terminal_event or "error", text)
            if self._memory is not None:
                self._memory.note_terminal(
                    self.project_id, self.root, self.session.session_id)
            self._persist_native_session()
            if self.status == "pending_approval":
                self.status = "running"
            self._dispatch_id = None
            self._turn_started = False

    def _handoff_block(self, content: str) -> str:
        """给这个执行体补上继承提示、对话增量与完成记录。

        对齐 Orbital 的两条通道：记忆只给路径（不内联正文），对话增量
        按派发水位线裁剪，完成记录取项目里最近 done 的任务。整块只在
        执行体第一次派发时带记忆与完成记录，之后每轮只补对话增量。
        失败绝不影响本轮派发。
        """
        try:
            from keeper.handoff import (
                build_completed_block,
                build_handoff_recap,
                build_memory_block,
                handoff_budget_bytes,
                recent_completions,
            )

            first_dispatch = self.transport is None or self._needs_start
            native_id, _ = self.session.native_session_for(self.agent)
            # transport 还活着 = 上一次派发之后线程一直在续，按续跑处理；
            # 否则看有没有可恢复的原生线程，没有就是全新线程。
            live = self.transport is not None and not self._needs_start
            fresh = False if live else native_id is None
            budget = handoff_budget_bytes(
                message_bytes=len(content.encode("utf-8")),
                reported=getattr(self.transport, "reported_context", None),
            )
            parts: list[str] = []
            if first_dispatch:
                parts.append(build_memory_block(self.root, self.agent))
            recap = build_handoff_recap(
                self.session.messages,
                self.agent,
                fresh=fresh,
                chat_log_path=str(self.session.path),
                budget_bytes=budget,
            )
            if recap:
                parts.append(recap)
            if first_dispatch:
                completed = build_completed_block(
                    recent_completions(self.root))
                if completed:
                    parts.append(completed)
            return "\n\n".join(part for part in parts if part)
        except Exception:  # noqa: BLE001 — 交接块不能阻断派发
            logger.warning("handoff block failed", exc_info=True)
            return ""

    def _persist_marker(self, text: str) -> None:
        self.session.append({
            "role": "system",
            "source": "daemon",
            "content": text,
        })

    def _persist_user(self, content: str) -> None:
        self.session.append({
            "role": "user",
            "content": content,
            "target": self.agent,
        })

    def _persist_assistant(self, text: str) -> None:
        self.session.append({
            "role": "assistant",
            "content": text,
            "source": "sub_agent",
            "sub_agent_handle": self.agent,
        })

    def _broadcast_sub_agent(self, kind: str, **fields) -> None:
        self.ws.broadcast(
            self.project_id,
            self.bridge.sub_agent_lifecycle_payload(
                kind,
                source=self.agent,
                dispatch_id=self._dispatch_id,
                initiator=USER_PINNED,
                **fields,
            ),
        )

    def _finish_turn(self, cause: str, text: str) -> None:
        """Persist the durable lifecycle marker and broadcast the terminal.

        The persisted rows use Orbital's ``[Sub-agent]`` prefixes so the
        copied chat transform renders them after a reload too.
        """
        error = self._error_text or cause
        followup_pending = False
        if getattr(self.session, "parent_session_id", None):
            try:
                from keeper.web.child_review import (
                    should_followup_review_on_turn_end,
                )

                # Any terminal cause (success/error/stopped/cancelled/
                # interrupted) on a continue/retry or pending-review turn must
                # still reach Manager review; dropping non-success/error causes
                # left the automatic loop silently stuck.
                followup_pending = should_followup_review_on_turn_end(self.session)
            except Exception:  # noqa: BLE001 — review hook must not break turn end
                followup_pending = False
        if followup_pending:
            # A review decision (continue/retry) opened this turn; its final
            # result must be reviewed by Manager before succeeded/failed is
            # recorded. Keep the lifecycle in manager_review and let the
            # registry schedule the follow-up review after markers persist.
            try:
                self.session.set_control_state(lifecycle_status="manager_review")
                from keeper.web.child_control import broadcast_control_change

                broadcast_control_change(
                    self.ws,
                    self.project_id,
                    "manager_review_pending",
                    self.session,
                    extra={"reason": "worker_turn_finished"},
                )
            except Exception:  # noqa: BLE001
                logger.debug("follow-up review lifecycle persist failed", exc_info=True)
        elif cause == "success":
            self._persist_lifecycle("succeeded")
        elif cause in ("stopped", "cancelled"):
            self._persist_lifecycle("cancelled")
        else:
            self._persist_lifecycle("failed")
        if cause == "success":
            self._persist_marker(
                f"[Sub-agent] {self.agent} completed. "
                f"Summary: {text or '(no output)'}")
            self._broadcast_sub_agent(
                "sub_agent.completed",
                summary=text[:200] if text else None)
        elif cause == "interrupted":
            self._persist_marker(
                f"[Sub-agent] {self.agent} was stopped before completing "
                "its current task")
            self._broadcast_sub_agent("sub_agent.turn_interrupted")
        elif cause in ("stopped", "cancelled"):
            self._persist_marker(f"[Sub-agent] {self.agent} stopped by user.")
            self._broadcast_sub_agent("sub_agent.stopped", reason=cause)
        elif self._turn_started:
            self._persist_marker(
                f"[Sub-agent] {self.agent} stopped with error: {error}")
            self._broadcast_sub_agent("sub_agent.error", error=error)
        else:
            self._persist_marker(
                f"[Sub-agent] {self.agent} could not start: {error}")
            self._broadcast_sub_agent("sub_agent.failed", reason=error)
        if followup_pending:
            hook = self._on_child_turn_finished
            if callable(hook):
                try:
                    hook(self.session.session_id)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "follow-up review scheduling failed", exc_info=True)

    async def _ensure_started(self) -> None:
        if not self._needs_start:
            return
        if self.transport is None:
            self.transport, self._argv = self._transport_factory()
        env = None
        try:
            from keeper.dispatch import _worker_env
            env = _worker_env(self.agent)
        except Exception:
            env = None
        # A worktree can be fixed after this actor was created (session not
        # started), so resolve again at launch time.
        self.working_root = self._resolve_working_root()
        await self.transport.start(
            self._argv[0], list(self._argv[1:]), str(self.working_root), env)
        self._needs_start = False
        native = self.transport.session_id
        if native:
            self.session.set_native_session(native, agent=self.agent)

    def _handle_event(self, event: TransportEvent) -> None:
        kind = event.event_type
        if kind == "message":
            self._text_parts.append(
                event.data.get("text") or event.raw_text)
        elif kind == "permission_request":
            self.status = "pending_approval"
            self._persist_lifecycle("awaiting_approval")
            request_id = event.data.get("request_id") or ""
            self.approver.current = {
                "tool_call_id": request_id,
                "tool_name": event.data.get("tool_name"),
                "tool_args": event.data.get("tool_input") or {},
                "detail": event.data.get("detail") or "",
                "what": event.data.get("tool_name") or "tool",
                "recent_activity": [],
                "source": self.agent,
            }
            self._persist_worker_event(
                "permission_request",
                request_id=request_id,
                tool_name=event.data.get("tool_name") or "",
                tool_input=event.data.get("tool_input") or {},
                detail=event.data.get("detail") or "",
            )
            self._broadcast_status("pending_approval")
        elif kind == "tool_use":
            self._persist_worker_event(
                "tool_use",
                tool_name=event.data.get("tool_name") or "",
                tool_call_id=(
                    event.data.get("tool_call_id")
                    or event.data.get("tool_id")
                    or ""
                ),
                tool_input=event.data.get("tool_input") or {},
            )
        elif kind == "tool_result":
            content = event.data.get("content")
            if not isinstance(content, str):
                content = "" if content is None else str(content)
            if len(content) > 4000:
                content = content[:4000] + "…"
            fields: dict[str, Any] = {
                "tool_name": event.data.get("tool_name") or "",
                "tool_call_id": event.data.get("tool_call_id") or "",
                "content": content,
                "is_error": bool(event.data.get("is_error", False)),
            }
            # Keep structured execution outcome from real transports
            # (Codex exit_code/status; Claude omits them).
            for key in ("exit_code", "status"):
                value = event.data.get(key)
                if key == "exit_code" and isinstance(value, int) and not isinstance(value, bool):
                    fields[key] = value
                elif key == "status" and isinstance(value, str) and value.strip():
                    fields[key] = value.strip()[:64]
            self._persist_worker_event("tool_result", **fields)
        elif kind == "error":
            self.last_terminal_event = "error"
            self._error_text = event.data.get("error") or event.raw_text
        elif kind == "turn_complete":
            self.last_terminal_event = event.data.get("cause") or "done"
            self.approver.current = None
        payloads = self.bridge.translate_worker_event(
            event, source=self.agent)
        for payload in payloads:
            self.ws.broadcast(self.project_id, payload)

    def _record_rate_limit(self, raw: Any) -> None:
        """Feed a transport's rate-limit reading into the shared snapshot."""
        if self.agent == "codex":
            agent_quota.record_codex(raw, push=True)
        else:
            agent_quota.record_claude(raw)
        snapshot = agent_quota.snapshots().get(self.agent)
        if snapshot is not None:
            broadcast = getattr(self.ws, "broadcast_global", None)
            if broadcast is not None:
                broadcast({
                    "type": "agent.quota_updated",
                    "agent": self.agent,
                    "snapshot": snapshot,
                })

    def _persist_native_session(self) -> None:
        transport = self.transport
        if transport is None:
            return
        seen = getattr(transport, "seen_native_uuids", None)
        native_id, stored_seen = self.session.native_session_for(self.agent)
        self.session.set_native_session(
            transport.session_id or native_id,
            seen if isinstance(seen, (set, frozenset)) else stored_seen,
            agent=self.agent,
        )

    # ---------- broadcasts / transport factory ----------

    def _broadcast_status(self, status: str, reason: str | None = None) -> None:
        self.ws.broadcast(self.project_id, {
            "type": "agent.status",
            "project_id": self.project_id,
            "session_id": self.session.session_id,
            "status": status,
            "reason": reason,
            "source": self.agent,
        })
        # Batch 5: the status bar's own channel (Orbital Piece 3 Part D).
        running = status in ("running", "pending_approval")
        self.ws.broadcast(self.project_id, {
            "type": "sub_agent.status",
            "project_id": self.project_id,
            "session_id": self.session.session_id,
            "handle": self.agent,
            "display_name": self.agent,
            "status": "running" if running else "idle",
            "awaiting_approval": status == "pending_approval",
            "background_commands": [],
        })

    def _on_thread_started(self, thread_id: str) -> None:
        self.session.set_native_session(thread_id, agent=self.agent)

    def _on_permission_resolved(
        self, permission_id: str, approved: bool, reason: str
    ) -> None:
        self._persist_worker_event(
            "approval_resolved",
            permission_id=permission_id,
            approved=bool(approved),
            reason=reason,
        )
        if (self.approver.current is not None
                and self.approver.current.get("tool_call_id") == permission_id):
            self.approver.current = None
        if self.status == "pending_approval":
            self.status = "running"
            self._persist_lifecycle("running")
            self._broadcast_status("running")
        self.ws.broadcast(
            self.project_id,
            self.bridge.approval_resolved_payload(
                permission_id, approved, reason),
        )

    def _default_transport(self) -> tuple[AgentTransport, list[str]]:
        """Build the transport for this session's agent slug.

        Model / effort come from ``keeper/sub_agent_config.py``; the command
        and env come from the same helpers the queue dispatch path uses.
        """
        from keeper.dispatch import _cli_argv, _config_store

        slug = self.agent
        if slug not in ("claude-code", "codex"):
            raise RuntimeError(
                f"worker session agent {slug!r} has no session transport; "
                "supported: claude-code, codex")
        argv = _cli_argv(slug, "")
        store = _config_store()
        settings = store.get(slug) if store is not None else {}
        # spec 149 precedence: this conversation > the project's pick >
        # Settings. Empty / null at a level falls through.
        project_params: dict = {}
        try:
            from keeper.projects import load_registry
            project = load_registry().projects.get(self.project_id)
            if project is not None:
                project_params = (project.sub_agent_params or {}).get(slug, {})
        except Exception:
            project_params = {}
        session_params = self.session.sub_agent_params.get(slug, {})

        def pick(key: str) -> str | None:
            for source in (session_params, project_params, settings or {}):
                value = source.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return None

        model = pick("model")
        effort = pick("effort")
        # 原生线程按 agent 分开取：管理者会话被 pin 时，同一个会话里
        # Claude 和 Codex 各有自己的线程，不能互相 resume。
        native_id, native_seen = self.session.native_session_for(slug)
        if slug == "claude-code":
            from keeper.transports.claude_sdk_transport import ClaudeSDKTransport
            transport = ClaudeSDKTransport(
                model=model,
                effort=effort,
                resume_session_id=native_id,
                approval_mode="interactive",
                permission_sink=self._on_permission_resolved,
                thread_sink=self._on_thread_started,
                rate_limit_sink=self._record_rate_limit,
                seen_native_uuids=native_seen,
            )
            self._attach_mcp_sink(transport, slug)
            return transport, argv
        if slug == "codex":
            from keeper.transports.codex_app_server import CodexAppServerTransport
            transport = CodexAppServerTransport(
                model=model,
                effort=effort,
                resume_thread_id=native_id,
                approval_mode="interactive",
                permission_sink=self._on_permission_resolved,
                thread_sink=self._on_thread_started,
                rate_limit_sink=self._record_rate_limit,
            )
            self._attach_mcp_sink(transport, slug)
            return transport, argv
        raise RuntimeError(f"unsupported worker agent: {slug}")

    @staticmethod
    def _attach_mcp_sink(transport: AgentTransport, slug: str) -> None:
        """Route the agent's own MCP-server reports into keeper's registry."""
        try:
            from keeper.agent_connectors import make_sink

            transport.set_mcp_servers_sink(make_sink(slug))
        except Exception:  # noqa: BLE001 — discovery is optional
            import logging
            logging.getLogger(__name__).debug(
                "could not attach the MCP-server sink", exc_info=True)


__all__ = ["TransportApprover", "WorkerSessionRuntime"]
