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
            "tool_args": {},
            "what": request.summary or request.tool or "tool",
            "recent_activity": [],
            "source": "management",
        }
        self.runtime.status = "pending_approval"
        self.runtime._broadcast_status("pending_approval")
        try:
            return await future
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
    ) -> None:
        self.project_id = project_id
        self.root = Path(root).resolve()
        self.ws = ws_manager
        self.card_id = card_id
        # Quick Tasks: a project-like home whose runs get the global
        # preferences but never project memory (keeper/web/scratch.py).
        try:
            registered = load_registry().projects.get(project_id)
        except Exception:
            registered = None
        self.is_scratch = bool(registered is not None and registered.is_scratch)
        self.config = load_config(card_id=card_id)
        self.status = "idle"
        self.last_terminal_event: str | None = None
        self.task: asyncio.Task | None = None
        self._warm_task: asyncio.Task | None = None
        self._compacting = False

        self.session = self._open_session()
        self.llm = _make_llm(self.config)
        # The settings page is the primary switch; KEEPER_PERMISSION_MODE is
        # only the fallback for headless/CLI runs.
        self.permission_mode = self._resolve_permission_mode()
        self.registry = _build_registry(self.root, self.permission_mode)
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
        )
        self.bridge = EventBridge(self.project_id, self.session.session_id)
        # Set when the default credential card changed while a run was busy;
        # the next idle moment rebuilds the client (D-030).
        self._reload_pending = False

    # ---------- permission mode ----------

    def _resolve_permission_mode(self) -> PermissionMode:
        try:
            stored = load_ui_settings().get("permission_mode")
        except Exception:
            stored = None
        return parse_permission_mode(stored, default=self.config.permission_mode)

    def apply_permission_mode(self, mode: str | PermissionMode) -> None:
        """Switch the live runtime to a new permission preset.

        ``review`` reads the mode on every tool call, so only the registry's
        filesystem boundary needs rebuilding (``allow_outside`` is fixed at
        tool construction). Already-running tool calls keep the tool object
        they started with; the next call sees the new registry.
        """
        resolved = parse_permission_mode(mode, default=self.permission_mode)
        self.permission_mode = resolved
        self.loop.permission_mode = resolved
        self.registry = _build_registry(self.root, resolved)
        self.loop.registry = self.registry

    def rebuild_registry(self) -> None:
        """Rebuild tools after a connector change (connect / remove / enable).

        Same seam as ``apply_permission_mode``: the registry is read at the
        next tool call, so an in-flight call keeps its old tool object.
        """
        self.registry = _build_registry(self.root, self.permission_mode)
        self.loop.registry = self.registry

    # ---------- model switching ----------

    def mark_stale(self) -> None:
        self._reload_pending = True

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
        config = load_config(card_id=self.card_id)
        self.config = config
        self.llm = _make_llm(config)
        self.loop.llm = self.llm
        self.loop.max_steps = config.max_steps
        self.loop.context_window = config.context_window
        self.loop.reserve_tokens = config.reserve_tokens
        self.loop.keep_tokens = config.keep_tokens
        self._reload_pending = False
        try:
            asyncio.get_running_loop().create_task(old.close())
        except Exception:
            pass

    # ---------- session ----------

    def _open_session(self) -> Session:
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
        self._cancel_cache_warming()
        path = self.root / SESSIONS_DIR / f"{session_id}.jsonl"
        if not path.is_file():
            return
        self.session = Session.load(path, self.root)
        self.loop.set_session(self.session)
        self.bridge = EventBridge(self.project_id, self.session.session_id)
        self._broadcast_stats()

    def new_session(self) -> str:
        self.cancel()
        self._cancel_cache_warming()
        self.apply_pending_reload()
        self.session = Session.create(self.root, self.config.model)
        self.loop.set_session(self.session)
        self.bridge = EventBridge(self.project_id, self.session.session_id)
        self._broadcast_stats()
        return self.session.session_id

    # ---------- runs ----------

    async def send(
        self,
        content: str,
        nonce: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        self.switch_session(session_id)
        self.apply_pending_reload()
        self._cancel_cache_warming()
        if self._compacting:
            self.loop.steering_queue.enqueue(content)
            return {"status": "queued", "nonce": nonce}
        if self.task is not None and not self.task.done():
            if self.status == "pending_approval" and self.approver.interrupt(content):
                return {"status": "queued", "nonce": nonce}
            self.loop.steering_queue.enqueue(content)
            return {"status": "queued", "nonce": nonce}
        self.task = asyncio.create_task(self._run(content, nonce))
        return {"status": "started", "nonce": nonce}

    def cancel(self) -> None:
        self._cancel_cache_warming()
        if self.task is not None and not self.task.done():
            self.task.cancel()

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

    async def _run(self, content: str, nonce: str | None) -> None:
        self.status = "running"
        self._broadcast_status("running")
        last_revision = -1
        try:
            async for event in self.loop.run(content):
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
    """Lazily create one runtime per project."""

    def __init__(self, ws_manager) -> None:
        self._ws = ws_manager
        self._runtimes: dict[str, SessionRuntime] = {}

    def get(self, project_id: str) -> SessionRuntime | None:
        return self._runtimes.get(project_id)

    def get_or_create(
        self, project_id: str, root: Path, card_id: str | None = None
    ) -> SessionRuntime:
        runtime = self._runtimes.get(project_id)
        if runtime is None:
            runtime = SessionRuntime(project_id, root, self._ws, card_id)
            self._runtimes[project_id] = runtime
        return runtime

    def reload_llm(self) -> None:
        """Apply a changed default card. Idle runtimes switch now; busy ones
        switch before their next message."""
        for runtime in self._runtimes.values():
            runtime.mark_stale()
            runtime.apply_pending_reload()

    def apply_permission_mode(self, mode: str | PermissionMode) -> None:
        """Apply a settings change to every open project runtime."""
        for runtime in self._runtimes.values():
            runtime.apply_permission_mode(mode)

    def rebuild_registries(self) -> None:
        """Re-read per-project connector enablement for every open runtime."""
        for runtime in self._runtimes.values():
            runtime.rebuild_registry()