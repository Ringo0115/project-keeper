# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""FastAPI app factory for the keeper web UI.

Single-interface vertical slice: serve the copied SPA, a ``/ws`` event
channel, and the project list read from keeper's own registry.
"""

import asyncio
import json
import logging
import os
import shutil
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from keeper import credentials
from keeper.attachments import normalize_attachments
from keeper.config import load_config
from keeper.history import set_active as set_history_service
from keeper.history.service import HistoryService
from keeper.loop import COMPACT_AT_WINDOW_RATIO
from keeper.projects import (
    DEFAULT_WORKER,
    UNSET,
    RegistryError,
    delete_project as delete_registered_project,
    load_registry,
    register_project,
    reorder_projects,
    set_project,
)
from keeper.session import (
    SESSIONS_DIR,
    Session,
    _normalise_session_id,
    _safe_session_path,
    read_session_meta,
    session_title,
)
from keeper.session_tree import SessionTree
from keeper.session_stats import empty_view
from keeper.skill_catalog import SkillCatalog
from keeper.skill_prefix import format_skill_prefix, inside_root, read_skill_body
from keeper.tasks import TaskLockError, TaskStore, TaskStoreError
from keeper.web import agent_quota
from keeper.web import child_review
from keeper.web.cards import register_card_routes
from keeper.web.child_control import ChildControlError, assert_user_may_send
from keeper.web.cloud_routes import register_cloud_routes
from keeper.web.connector_routes import register_connector_routes
from keeper.web.context import project_context_payload
from keeper.web.files import register_file_routes
from keeper.web.history import read_left_off, read_messages, resolve_session_path
from keeper.web.history_routes import register_history_routes
from keeper.web.live_models import augment_sub_agents
from keeper.web.platform import register_platform_routes
from keeper.web.net_guard import WebSecurityMiddleware, websocket_rejection
from keeper.web.pinned_memory import PinnedMemoryCoordinator
from keeper.web.queue import queue_item, queue_snapshot
from keeper.web.usage import project_usage_payload
from keeper.web.project_skills_routes import register_project_skills_routes
from keeper.web.proposal_routes import register_proposal_routes
from keeper.web.provider_routes import register_provider_routes
from keeper.web.queue_runner import QueueRunnerRegistry
from keeper.web.remote_access import register_remote_access
from keeper.web.runtime import (
    BranchSummaryError,
    RuntimeRegistry,
    SessionBusy,
    TreeTargetNotFound,
)
from keeper.web.scratch import (
    configured_scratch_workspace,
    ensure_scratch_project,
)
from keeper.web.settings_store import SettingsError, apply_settings_patch, load_ui_settings
from keeper.web import session_admin
from keeper.web.skills_routes import register_skills_routes
from keeper.web.spa import attach_spa
from keeper.web.stats import read_session_stats
from keeper.web.trajectory import read_trajectory
from keeper.web.stubs_misc import register_misc_stubs
from keeper.web.stubs_projects import register_project_stubs
from keeper.web.stubs_settings import register_settings_stubs
from keeper.web.sub_agent_setup import (
    available_agents_payload,
    is_cli_slug,
    launch_env,
)
from keeper.web import sub_agent_setup
from keeper.web.worker_settings import register_worker_settings, sub_agents_payload
from keeper.web.ws import WebSocketManager
from keeper import worktrees

logger = logging.getLogger(__name__)


def _project(project_id: str):
    project = load_registry().projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _session_jsonl(project_root: Path, session_id: str) -> Path:
    """Validate a session id and return its flat JSONL path."""
    normalised = _normalise_session_id(session_id)
    if normalised is None:
        raise HTTPException(status_code=404, detail="session_not_found")
    try:
        path = _safe_session_path(Path(project_root), normalised)
    except ValueError as exc:
        raise HTTPException(
            status_code=404, detail="session_not_found") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="session_not_found")
    return path


def _tree_from_file(path: Path) -> dict:
    """Read-only tree payload for a session no live runtime owns."""
    records: list[dict] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return SessionTree.from_records(records).payload()


def _project_payload(project) -> dict:
    try:
        config = load_config(card_id=project.card_id, root=project.root)
        manager_ready = bool(config.api_key) or config.api_key_source == "card"
    except Exception:
        manager_ready = False
    workers = [
        worker for worker in project.workers
        if isinstance(worker, str) and is_cli_slug(worker)
    ]
    default_pin = project.default_pinned_target
    if default_pin in workers:
        effective_pin = default_pin
    elif not manager_ready and workers:
        effective_pin = workers[0]
    else:
        effective_pin = None
    return {
        "project_id": project.id,
        "name": project.name,
        "workspace": str(project.root),
        "sub_agent_deployment_instructions": (
            project.sub_agent_deployment_instructions
        ),
        "card_id": project.card_id,
        "autonomy": "hands_off",
        "agent_name": project.agent_name or project.name,
        "is_scratch": project.is_scratch,
        "enabled_connectors": list(project.enabled_connectors),
        # D-047：pin 的项目级默认与实际生效值（新建会话继承后者）。
        "manager_ready": manager_ready,
        "default_pinned_target": default_pin,
        "effective_pinned_target": effective_pin,
        "available_workers": workers,
        # None = the conventional <workspace>/keeper/ Layer-1 directory.
        "memory_root": project.memory_root,
        "verify_commands": [list(command) for command in project.verify_commands],
        "verify_max_retries": project.verify_max_retries,
        "verify_timeout_seconds": project.verify_timeout_seconds,
        "verify_deadline_seconds": project.verify_deadline_seconds,
    }


def _projects_payload() -> list[dict]:
    try:
        # Quick Tasks is a real registry entry so every project-scoped route
        # works for it; creating it here keeps the SPA's single project fetch
        # the one place the entry is guaranteed to exist.
        ensure_scratch_project()
        registry = load_registry()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    # Sidebar order (Orbital spec 056): Quick Tasks is pinned first, then the
    # manual `sort_key` written by POST /projects/reorder, then registry
    # insertion order for projects that were never dragged (stable sort).
    projects = list(registry.projects.values())
    insertion = {project.id: index for index, project in enumerate(projects)}
    projects.sort(key=lambda project: (
        not project.is_scratch,
        project.sort_key if project.sort_key is not None else len(projects),
        insertion[project.id],
    ))
    return [_project_payload(project) for project in projects]


def _stop_sub_agent_runtime(
    runtimes, project_id: str, slug: str, session_id: str | None = None
) -> dict:
    """Cancel the live turn of one sub-agent handle, if any.

    A worker-owned session cancels its own runtime; a manager session
    cancels the worker actor pinned in this conversation. Cancelling is the
    same thing ``POST /agents/{id}/cancel`` does at the session level — this
    narrows it to one handle. An idle handle answers ``idle``.
    """
    if isinstance(session_id, str) and session_id:
        runtime = runtimes.get_session(project_id, session_id)
        candidates = [runtime] if runtime is not None else []
    else:
        candidates = runtimes.all_for_project(project_id)

    def _running(actor) -> bool:
        return getattr(actor, "status", "idle") in (
            "running", "pending_approval")

    stopped = False
    for runtime in candidates:
        if runtime is None:
            continue
        actor = None
        if getattr(runtime, "agent", None) == slug:
            actor = runtime
        else:
            worker_actor = getattr(runtime, "worker_actor", None)
            if callable(worker_actor):
                actor = worker_actor(slug)
        if actor is not None and _running(actor):
            actor.cancel()
            stopped = True
            break

    return {
        "handle": slug,
        "status": "stopped" if stopped else "idle",
        "background_terminated": [],
        "warning": (
            "Background work launched outside the agent's process tree "
            "(raw shell & / nohup) cannot be guaranteed stopped."
        ) if stopped else "",
    }


def _leading_attachments_end(content: str) -> int:
    """Index just past a leading ``<attached_files>`` block, or 0.

    The composer sends ``<attached_files>…</attached_files>\\n\\n<text>`` and
    the ``<use_skill>`` block must follow it (before the user's text), not
    precede it: the bubble, the editor and the trajectory parser all expect
    the attachments block to stay at the very start of the message.
    """
    opener = "<attached_files>\n"
    if not content.startswith(opener):
        return 0
    close = content.find("\n</attached_files>", len(opener))
    if close == -1:
        return 0
    end = close + len("\n</attached_files>")
    if content.startswith("\n\n", end):
        return end + 2
    if content.startswith("\n", end):
        return end + 1
    return end


def _attachment_root(project_root: Path, session_id: str | None) -> Path:
    """Folder a session's relative attachment paths resolve against.

    A worktree session's composer uploads into its checkout, so its relative
    ``uploads/…`` paths live under the worktree. A brand-new worktree session
    has no meta yet when its first message arrives — those uploads went to
    the project folder (and :func:`_absolutize_attachment_paths` points the
    message at them once the worktree exists).
    """
    if session_id:
        worktree = _session_worktree(project_root, session_id)
        path = worktree.get("path") if isinstance(worktree, dict) else None
        if isinstance(path, str) and os.path.isdir(path):
            return Path(path)
    return Path(project_root)


def _absolutize_attachment_paths(
    content: str, project_root: Path, attachments: list[dict],
) -> str:
    """Point an ``<attached_files>`` block at the project's absolute paths.

    First message of a brand-new worktree session: the composer uploaded
    before the worktree existed, so the file landed in the project folder and
    its workspace-relative name would miss from the worktree. The read tools
    keep the project folder as a read root, so the absolute path works.
    """
    root = Path(project_root).resolve()
    for attachment in attachments:
        path = attachment.get("path") if isinstance(attachment, dict) else None
        if not isinstance(path, str) or not path:
            continue
        try:
            relative = Path(path).resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        content = content.replace(
            f"- {relative} (", f"- {Path(path).resolve().as_posix()} (")
    return content


def _session_worktree(project_root: Path, session_id: str) -> dict | None:
    path = Path(project_root).resolve() / SESSIONS_DIR / f"{session_id}.jsonl"
    worktree = read_session_meta(path).get("worktree")
    return worktree if isinstance(worktree, dict) else None


def _worktree_path_in_use(
    project_root: Path, path: str, *, except_session: str | None = None
) -> bool:
    """Another session of this project already works in ``path``."""
    sessions_dir = Path(project_root).resolve() / SESSIONS_DIR
    try:
        names = os.listdir(sessions_dir)
    except OSError:
        return False
    want = os.path.normcase(os.path.realpath(path))
    for name in names:
        if not name.endswith(".jsonl") or name[:-6] == except_session:
            continue
        worktree = read_session_meta(sessions_dir / name).get("worktree")
        other = worktree.get("path") if isinstance(worktree, dict) else None
        if (
            isinstance(other, str)
            and os.path.normcase(os.path.realpath(other)) == want
        ):
            return True
    return False


def _remove_session_worktree(
    project_root: Path, worktree: dict | None, *,
    except_session: str | None = None,
) -> str:
    """Never lose work: remove a keeper-made worktree only when it is clean
    and merged/pushed, and no other session works in it."""
    if not isinstance(worktree, dict):
        return "not_keeper"
    path = worktree.get("path")
    if (
        isinstance(path, str)
        and _worktree_path_in_use(project_root, path, except_session=except_session)
    ):
        return "in_use"
    return worktrees.remove_worktree(worktree)


def _remove_project_worktrees(project_root: Path) -> dict[str, str]:
    """Project delete: the same rule for every keeper-made worktree."""
    sessions_dir = Path(project_root).resolve() / SESSIONS_DIR
    try:
        names = os.listdir(sessions_dir)
    except OSError:
        return {}
    result: dict[str, str] = {}
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        worktree = read_session_meta(sessions_dir / name).get("worktree")
        if (
            isinstance(worktree, dict)
            and worktree.get("keeper") is True
            and isinstance(worktree.get("path"), str)
            and worktree["path"] not in result
        ):
            result[worktree["path"]] = worktrees.remove_worktree(worktree)
    return result


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    # The file-history service is built below, after the registries it polls;
    # this holder lets the lifespan close over it without reordering startup.
    _life: dict[str, HistoryService | None] = {"history": None}

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        service = _life["history"]
        if service is not None and os.environ.get("KEEPER_FILE_HISTORY", "1") != "0":
            service.start()
        cleanup_task: asyncio.Task | None = None
        try:
            # 受管 worktree 定时清扫：启动先扫一次，之后按间隔重复；单次
            # 失败只记日志，不终止循环（与文件历史服务同寿命）。
            from keeper import worktree_cleanup

            if worktree_cleanup.cleanup_enabled():
                async def _worktree_cleanup_loop() -> None:
                    while True:
                        try:
                            await asyncio.to_thread(
                                worktree_cleanup.sweep_worktrees
                            )
                        except Exception:
                            logger.warning(
                                "worktree cleanup failed", exc_info=True
                            )
                        await asyncio.sleep(
                            worktree_cleanup.cleanup_interval_seconds()
                        )

                cleanup_task = asyncio.create_task(_worktree_cleanup_loop())
            yield
        finally:
            if cleanup_task is not None:
                cleanup_task.cancel()
                try:
                    await cleanup_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.warning("worktree cleanup task failed", exc_info=True)
            if service is not None:
                service.stop()

    app = FastAPI(title="keeper", version="2.0", lifespan=_lifespan)
    # Host / Origin / Content-Type guard for the browser-facing API. Pure ASGI
    # middleware: it inspects headers only and never reads or buffers a body.
    app.add_middleware(WebSecurityMiddleware)
    ws_manager = WebSocketManager()

    # Agent-held connectors (the MCP servers a pinned Claude/Codex session
    # reports as its own) live beside keeper's other runtime state.
    from keeper import agent_connectors

    agent_connectors.configure()

    # 8. WebSocket endpoint
    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        # Browser WebSockets are not covered by the HTTP middleware and are
        # exempt from the same-origin policy: refuse a foreign Host / Origin
        # before accepting so no subscription or event reaches the caller.
        if websocket_rejection(websocket.headers) is not None:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        ws_manager.connect(websocket)

        async def heartbeat():
            """Send application-level pings every 30s."""
            try:
                while True:
                    await asyncio.sleep(30)
                    await websocket.send_json({"type": "ping"})
            except Exception:
                pass

        heartbeat_task = asyncio.create_task(heartbeat())
        try:
            while True:
                data = await websocket.receive_json()
                msg_type = data.get("type")
                if msg_type == "subscribe":
                    project_ids = data.get("project_ids", [])
                    ws_manager.subscribe(websocket, project_ids)
                    await websocket.send_json({
                        "type": "subscribed",
                        "project_ids": project_ids,
                    })
                elif msg_type == "pong":
                    pass  # heartbeat response received
        except WebSocketDisconnect:
            ws_manager.disconnect(websocket)
        except Exception:
            ws_manager.disconnect(websocket)
        finally:
            heartbeat_task.cancel()

    # Project list
    @app.get("/api/v2/projects")
    async def list_projects():
        return _projects_payload()

    # Manual sidebar order (Orbital spec 056). The client sends the complete
    # ordered id list it is reordering and applies it optimistically; the
    # canonical list comes back so a racing GET converges on the same answer.
    # Unknown ids are a 404 — half-applying a stale order would leave the user
    # looking at a list nobody asked for.
    @app.post("/api/v2/projects/reorder")
    async def reorder_projects_route(request: Request):
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        ordered = body.get("ordered_ids") if isinstance(body, dict) else None
        if not isinstance(ordered, list) or any(
            not isinstance(pid, str) or not pid for pid in ordered
        ):
            raise HTTPException(
                status_code=400,
                detail="ordered_ids must be a list of project ids",
            )
        known = load_registry().projects
        unknown = [pid for pid in ordered if pid not in known]
        if unknown:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown project ids: {', '.join(unknown)}",
            )
        try:
            reorder_projects(ordered)
        except RegistryError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return _projects_payload()

    # New project. The SPA's workspace picker only ever produces an existing
    # absolute directory (browse or "New folder"), so a relative or missing
    # path is a caller bug. ``agent_name`` is the manager's display label; it
    # is persisted and falls back to the project name when absent/empty.
    @app.post("/api/v2/projects", status_code=201)
    async def create_project(request: Request):
        body = await request.json()
        name = body.get("name")
        workspace = body.get("workspace")
        agent_name = body.get("agent_name")
        memory_root = body.get("memory_root")
        pin_present = "default_pinned_target" in body
        explicit_pin = body.get("default_pinned_target")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(status_code=400, detail="name is required")
        if pin_present and explicit_pin is not None:
            if not isinstance(explicit_pin, str) or not explicit_pin.strip():
                raise HTTPException(
                    status_code=400,
                    detail="default_pinned_target must be a slug or null",
                )
            explicit_pin = explicit_pin.strip()
            if explicit_pin.lower() in ("manager", "built-in") or not is_cli_slug(explicit_pin):
                raise HTTPException(
                    status_code=422, detail=f"unknown sub-agent {explicit_pin!r}")
        if agent_name is not None and not isinstance(agent_name, str):
            raise HTTPException(
                status_code=400, detail="agent_name must be a string or null"
            )
        if memory_root is not None:
            if not isinstance(memory_root, str):
                raise HTTPException(
                    status_code=400,
                    detail="memory_root must be an absolute path or null",
                )
            memory_root = memory_root.strip() or None
            if memory_root is not None and not os.path.isabs(memory_root):
                raise HTTPException(
                    status_code=400, detail="memory_root must be an absolute path"
                )
        if (
            not isinstance(workspace, str)
            or not os.path.isabs(workspace)
            or not os.path.isdir(workspace)
        ):
            raise HTTPException(status_code=400, detail="Workspace path does not exist")
        # New projects default to a single strong installed CLI agent direct
        # (explicit switch: `default_pinned_target: null` keeps the Manager,
        # a slug pins that worker; clearing/project routing rules can always
        # switch back later).
        if pin_present:
            pinned_target = explicit_pin
        else:
            pinned_target = await asyncio.to_thread(
                sub_agent_setup.default_direct_target)
        workers = (
            (DEFAULT_WORKER, pinned_target)
            if isinstance(pinned_target, str) and pinned_target
            else None
        )
        try:
            project = register_project(
                Path(workspace),
                name=name.strip(),
                workers=workers,
                agent_name=agent_name,
                memory_root=memory_root,
                default_pinned_target=pinned_target,
            )
        except RegistryError as exc:
            message = str(exc)
            status = 409 if ("已存在" in message or "已注册" in message) else 400
            raise HTTPException(status_code=status, detail=message) from exc
        return _project_payload(project)

    # Single project, used by the settings page and after a turn completes.
    @app.get("/api/v2/projects/{project_id}")
    async def get_project(project_id: str):
        return _project_payload(_project(project_id))

    # Project settings save. keeper owns the routing rules / workers / default
    # worker and the project's credential card; other keeper-only fields
    # (safe_mode, pins, budgets…) are accepted and ignored so the panel's save
    # does not error. Route order matters: this must stay below /projects and
    # /projects/reorder.
    @app.put("/api/v2/projects/{project_id}")
    async def update_project(project_id: str, request: Request):
        _project(project_id)
        body = await request.json()
        routing_present = "sub_agent_deployment_instructions" in body
        routing_rules = body.get("sub_agent_deployment_instructions")
        workers = body.get("workers")
        default_worker = body.get("default_worker")
        card_present = "card_id" in body
        card_id = body.get("card_id")
        connectors_present = "enabled_connectors" in body
        enabled_connectors = body.get("enabled_connectors")
        pin_present = "default_pinned_target" in body
        default_pin = body.get("default_pinned_target")
        agent_present = "agent_name" in body
        agent_name = body.get("agent_name")
        memory_present = "memory_root" in body
        memory_root = body.get("memory_root")
        verify_commands_present = "verify_commands" in body
        verify_commands = body.get("verify_commands")
        verify_max_retries_present = "verify_max_retries" in body
        verify_max_retries = body.get("verify_max_retries")
        verify_timeout_present = "verify_timeout_seconds" in body
        verify_timeout = body.get("verify_timeout_seconds")
        verify_deadline_present = "verify_deadline_seconds" in body
        verify_deadline = body.get("verify_deadline_seconds")
        if verify_commands_present and not isinstance(verify_commands, list):
            raise HTTPException(
                status_code=400,
                detail="verify_commands must be a list of argv arrays",
            )
        for field_name, present, value in (
            ("verify_max_retries", verify_max_retries_present, verify_max_retries),
            ("verify_timeout_seconds", verify_timeout_present, verify_timeout),
            ("verify_deadline_seconds", verify_deadline_present, verify_deadline),
        ):
            if present and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                raise HTTPException(
                    status_code=400, detail=f"{field_name} must be an integer"
                )
        if agent_present and agent_name is not None and not isinstance(agent_name, str):
            raise HTTPException(
                status_code=400, detail="agent_name must be a string or null"
            )
        if memory_present:
            if memory_root is not None and not isinstance(memory_root, str):
                raise HTTPException(
                    status_code=400, detail="memory_root must be an absolute path or null"
                )
            if isinstance(memory_root, str):
                memory_root = memory_root.strip() or None
                if memory_root is not None and not os.path.isabs(memory_root):
                    raise HTTPException(
                        status_code=400, detail="memory_root must be an absolute path"
                    )
        if pin_present and default_pin is not None:
            if not isinstance(default_pin, str) or not default_pin.strip():
                raise HTTPException(
                    status_code=400,
                    detail="default_pinned_target must be a slug or null",
                )
            default_pin = default_pin.strip()
            if default_pin.lower() in ("manager", "built-in") or not is_cli_slug(default_pin):
                raise HTTPException(
                    status_code=422, detail=f"unknown sub-agent {default_pin!r}")
        if routing_present and not isinstance(routing_rules, str):
            raise HTTPException(
                status_code=400,
                detail="sub_agent_deployment_instructions must be a string",
            )
        if connectors_present and (
            not isinstance(enabled_connectors, list)
            or any(not isinstance(item, str) or not item for item in enabled_connectors)
        ):
            raise HTTPException(
                status_code=400,
                detail="enabled_connectors must be a list of connector ids",
            )
        if card_present:
            if card_id is not None and not isinstance(card_id, str):
                raise HTTPException(
                    status_code=400, detail="card_id must be a string or null"
                )
            card_id = card_id or None
            if (
                card_id not in (None, credentials.ENV_CARD_ID)
                and credentials.get_card(card_id) is None
            ):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "card_not_found",
                        "message": "This provider no longer exists.",
                    },
                )
        if (
            routing_present
            or workers is not None
            or default_worker is not None
            or card_present
            or connectors_present
            or pin_present
            or agent_present
            or memory_present
            or verify_commands_present
            or verify_max_retries_present
            or verify_timeout_present
            or verify_deadline_present
        ):
            try:
                updated = set_project(
                    project_id,
                    sub_agent_deployment_instructions=(
                        routing_rules.strip()
                        if routing_present and isinstance(routing_rules, str)
                        else None
                    ),
                    workers=tuple(workers) if isinstance(workers, list) else None,
                    default_worker=default_worker,
                    card_id=card_id if card_present else UNSET,
                    enabled_connectors=(
                        tuple(enabled_connectors) if connectors_present else None
                    ),
                    default_pinned_target=(
                        default_pin if pin_present else UNSET
                    ),
                    # Local PATCH-like semantics: omitting agent_name keeps the
                    # stored label; null/empty clears it back to the project
                    # name (SettingsView autosaves the emptied input as "").
                    agent_name=(
                        (agent_name.strip() or None)
                        if agent_present and isinstance(agent_name, str)
                        else (None if agent_present else UNSET)
                    ),
                    memory_root=memory_root if memory_present else UNSET,
                    verify_commands=(
                        verify_commands if verify_commands_present else None
                    ),
                    verify_max_retries=(
                        verify_max_retries
                        if verify_max_retries_present
                        else None
                    ),
                    verify_timeout_seconds=(
                        verify_timeout if verify_timeout_present else None
                    ),
                    verify_deadline_seconds=(
                        verify_deadline if verify_deadline_present else None
                    ),
                )
            except RegistryError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            runtimes.reload_llm()
            runtimes.rebuild_registries()
            queue_runners.reload_configs()
            return _project_payload(updated)
        return _project_payload(_project(project_id))

    # Settings + the global credential-card list. The ``app`` marker is
    # keeper's identity: the desktop shell shares keeper's default port and
    # health route, so it must not mistake a keeper daemon for its own.
    @app.get("/api/v2/settings")
    async def get_settings():
        try:
            config = load_config()
        except Exception:
            config = None
        ui = await asyncio.to_thread(load_ui_settings)
        if config is None:
            cards, default_card_id = [], None
            llm = {
                "model": "unknown",
                "api_key_set": False,
                "api_key_masked": "",
                "provider": "",
                "base_url": "",
                "protocol": "",
            }
        else:
            cards, default_card_id = await asyncio.to_thread(
                credentials.settings_cards, config
            )
            llm = {
                "model": config.model,
                "api_key_set": bool(config.api_key)
                or config.api_key_source == "card",
                "api_key_masked": credentials.mask_key(config.api_key),
                "provider": config.provider_id or config.provider,
                "base_url": config.base_url,
                "protocol": config.provider,
            }
        return {
            "app": "keeper",
            "llm": llm,
            "credential_cards": cards,
            "default_card_id": default_card_id,
            "setup": {"api_key_skipped": True},
            "user_preferences_content": ui["user_preferences_content"],
            # The stored value stays empty when the user never chose a folder;
            # the SPA shows the effective default path instead of keeper's
            # stale placeholder.
            "scratch_workspace": ui["scratch_workspace"],
            "scratch_workspace_default": str(
                await asyncio.to_thread(configured_scratch_workspace)
            ),
            "performance_usage": ui["performance_usage"],
            "permission_mode": ui["permission_mode"],
        }

    # The settings page saves each field as its own partial patch, so a PUT
    # only touches the keys it carries. Unknown keys are ignored (keeper
    # fields keeper does not implement), invalid values answer 400.
    @app.put("/api/v2/settings")
    async def put_settings(request: Request):
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid JSON body") from exc
        try:
            result = await asyncio.to_thread(apply_settings_patch, body)
        except SettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # Permission is live state, not just a stored preference: apply it to
        # every open project runtime so the next tool call honours it, and to
        # every queue runner so the next queued item does too.
        if "permission_mode" in body:
            runtimes.apply_permission_mode(result["permission_mode"])
            queue_runners.apply_permission_mode(result["permission_mode"])
        # The Quick Tasks project's workspace follows the setting: move its
        # registry root (and create the folder) on the next project fetch so
        # new sessions land in the folder the user just chose.
        if "scratch_workspace" in body:
            try:
                await asyncio.to_thread(ensure_scratch_project)
            except RegistryError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        return result

    # The SPA gates its first render on this route: without it the catch-all
    # serves index.html, the JSON parse fails, and the app shows the setup
    # gate instead of the project list.
    @app.get("/api/v2/platform/status")
    async def platform_status():
        windows = os.name == "nt"
        return {
            "status": "ready",
            "platform": "windows",
            # 本地写边界：Windows 用受限令牌；读和进程可见性仍不受限。
            "isolation_method": (
                "windows-restricted-token" if windows else "none"
            ),
            "setup_complete": True,
            "setup_issues": [],
            "supports_network_restriction": False,
            "supports_folder_access": windows,
            "sandbox_username": None,
        }

    # Empty JSON stubs: the SPA calls these on mount or when a panel opens. A
    # wrong-shaped body (the SPA catch-all used to return index.html) makes
    # its JSON client log errors or blank the panel, so every one returns the
    # shape from web/src/types.ts. Real data arrives panel by panel.
    @app.get("/api/v2/agents/available")
    async def agents_available():
        # Real installed-agent list (Orbital parity): the queue composer and
        # the chat pin menu render nothing when this is empty, so a stub here
        # hid worker selection entirely. Login state / quota are best-effort
        # (Batch 5): a probe that cannot answer says "unknown", never fails.
        payload = await asyncio.to_thread(available_agents_payload)
        codex = next(
            (entry for entry in payload
             if entry.get("slug") == "codex" and entry.get("installed")),
            None,
        )
        if codex is not None and codex.get("binary_path"):
            # 读穿刷新，不等待：新值通过 agent.quota_updated 回来。
            from keeper.transports.codex_app_server import fetch_rate_limits

            binary = codex["binary_path"]
            try:
                env = await asyncio.to_thread(launch_env, "codex")
            except Exception:
                env = None

            async def _read() -> dict | None:
                return await fetch_rate_limits(binary, env=env)

            task = agent_quota.ensure_codex_fresh(_read)
            if task is not None:
                task.add_done_callback(_broadcast_codex_quota)
        return payload

    def _broadcast_codex_quota(_task) -> None:
        snapshot = agent_quota.snapshots().get("codex")
        if snapshot is not None:
            ws_manager.broadcast_global({
                "type": "agent.quota_updated",
                "agent": "codex",
                "snapshot": snapshot,
            })

    @app.get("/api/v2/workbench/feed")
    async def workbench_feed():
        return {"rows": [], "recent": []}

    @app.get("/api/v2/workbench/{project_id}/session-asks")
    async def session_asks(project_id: str, session_id: str | None = None):
        _project(project_id)
        return {"asks": []}

    # Onboarding stays outside keeper's scope (D-025): return the keeper
    # shapes as empty state instead of letting the SPA catch-all answer with
    # HTML, which the frontend reports as a JSON parse failure.
    @app.get("/api/v2/onboarding/history")
    async def onboarding_history():
        return {"status": "ready", "sessions_total": 0, "by_agent": {}}

    @app.get("/api/v2/onboarding/importable-projects")
    async def onboarding_importable_projects():
        return {"status": "ready", "candidates": [], "groups": []}

    @app.get("/api/v2/settings/sub-agents")
    async def settings_sub_agents(check: int = 0):
        # 前端打开设置页时带 check=1：那是「现在重新看一眼」的信号；
        # 其余读取走 60 秒缓存。
        entries = await asyncio.to_thread(
            sub_agents_payload, refresh=bool(check))
        # 实时模型列表：150ms 内拿到的直接合并，冷探测在后台完成后通过
        # `sub_agents.updated` 通知页面重取；失败保留静态 schema。
        return await augment_sub_agents(entries, ws_manager)

    @app.post("/api/v2/settings/sub-agents/focus-check")
    async def settings_focus_check():
        return {"status": "ok"}

    @app.put("/api/v2/settings/ui-language")
    async def set_ui_language(request: Request):
        return {"status": "ok"}

    @app.get("/api/v2/agents/{project_id}/sub-agents/status")
    async def sub_agents_status(project_id: str, session_id: str | None = None):
        _project(project_id)
        from keeper.web.worker_runtime import WorkerSessionRuntime

        agents = []
        for runtime in runtimes.all_for_project(project_id):
            if session_id and runtime.session.session_id != session_id:
                continue
            entries = getattr(runtime, "sub_agent_entries", None)
            if callable(entries):
                agents.extend(entries())
            elif isinstance(runtime, WorkerSessionRuntime):
                running = runtime.status in ("running", "pending_approval")
                agents.append({
                    "handle": runtime.agent,
                    "display_name": runtime.agent,
                    "status": "running" if running else "idle",
                    "awaiting_approval": runtime.status == "pending_approval",
                    "background_commands": [],
                })
        return {"session_id": session_id, "agents": agents}

    @app.get("/api/v2/agents/{project_id}/sub-agent-params")
    async def project_sub_agent_params(project_id: str):
        project = _project(project_id)
        return {"params": project.sub_agent_params}

    @app.get(
        "/api/v2/agents/{project_id}/sessions/{session_id}/sub-agent-params")
    async def session_sub_agent_params(project_id: str, session_id: str):
        project = _project(project_id)
        runtime = runtimes.get_session(project_id, session_id)
        if runtime is not None:
            return {"params": runtime.session.sub_agent_params}
        path = Path(project.root).resolve() / SESSIONS_DIR / f"{session_id}.jsonl"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Session not found")
        meta = await asyncio.to_thread(read_session_meta, path)
        return {"params": meta.get("sub_agent_params") or {}}

    def _params_patch(body: dict) -> tuple[str, Any, Any]:
        slug = body.get("slug")
        if not isinstance(slug, str) or not slug.strip():
            raise HTTPException(status_code=400, detail="slug is required")
        slug = slug.strip()
        if not is_cli_slug(slug):
            raise HTTPException(
                status_code=400, detail=f"unknown sub-agent {slug!r}")
        values = []
        for key in ("model", "effort"):
            if key not in body:
                values.append(...)
                continue
            value = body.get(key)
            if value is not None and not isinstance(value, str):
                raise HTTPException(
                    status_code=400, detail=f"{key} must be a string or null")
            values.append(value)
        return slug, values[0], values[1]

    @app.patch("/api/v2/agents/{project_id}/sub-agent-params")
    async def patch_project_sub_agent_params(project_id: str, request: Request):
        project = _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        slug, model, effort = _params_patch(body)
        params = {name: dict(value)
                  for name, value in project.sub_agent_params.items()}
        entry = dict(params.get(slug) or {})
        for key, value in (("model", model), ("effort", effort)):
            if value is ...:
                continue
            text = value.strip() if isinstance(value, str) else None
            if text:
                entry[key] = text
            else:
                entry.pop(key, None)
        if entry:
            params[slug] = entry
        else:
            params.pop(slug, None)
        try:
            set_project(project_id, sub_agent_params=params)
        except RegistryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # Live worker transports rebuild with the new pick on their next turn.
        for runtime in runtimes.all_for_project(project_id):
            if hasattr(runtime, "transport"):
                runtime.mark_stale()
        return {"params": entry}

    @app.patch(
        "/api/v2/agents/{project_id}/sessions/{session_id}/sub-agent-params")
    async def patch_session_sub_agent_params(
        project_id: str, session_id: str, request: Request
    ):
        project = _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        slug, model, effort = _params_patch(body)
        path = Path(project.root).resolve() / SESSIONS_DIR / f"{session_id}.jsonl"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Session not found")
        runtime = runtimes.get_session(project_id, session_id)
        close_after = runtime is None
        session = runtime.session if runtime is not None else Session.load(
            path, Path(project.root))
        try:
            entry = session.set_sub_agent_params(
                slug, model=model, effort=effort)
        finally:
            if close_after:
                session.close()
        if runtime is not None:
            # The live transport was built with the old params; rebuild on
            # the next turn so the pick applies without dropping the current
            # one (no mid-approval kill).
            runtime.mark_stale()
        return {"params": entry}

    # Queue panel reads the project's persistent tasks.json. The snapshot
    # reads disk, so keep it off the event loop.
    @app.get("/api/v2/projects/{project_id}/queue")
    async def project_queue(project_id: str):
        project = _project(project_id)
        runner = queue_runners.get(project_id)
        try:
            return await asyncio.to_thread(
                queue_snapshot,
                project.root,
                runner_state=runner.state() if runner is not None else None,
                paused_until=runner.paused_until() if runner is not None else None,
                progress=runner.progress_snapshot() if runner is not None else None,
            )
        except TaskStoreError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/v2/projects/{project_id}/queue/items")
    async def add_queue_item(project_id: str, request: Request):
        project = _project(project_id)
        body = await request.json()
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(status_code=400, detail="content must be non-empty")
        agent = body.get("agent")
        if agent is not None and not isinstance(agent, str):
            raise HTTPException(status_code=400, detail="agent must be a string or null")
        priority = body.get("priority", 0)
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise HTTPException(status_code=400, detail="priority must be an integer")
        review = body.get("review_before_advance", False)
        if not isinstance(review, bool):
            raise HTTPException(
                status_code=400, detail="review_before_advance must be a boolean"
            )
        file_refs = body.get("file_refs", [])
        if not isinstance(file_refs, list) or any(
            not isinstance(ref, str) or not ref.strip() for ref in file_refs
        ):
            raise HTTPException(
                status_code=400,
                detail="file_refs must be a list of non-empty workspace paths",
            )
        store = TaskStore.load(project.root)
        try:
            task = await asyncio.to_thread(
                store.add,
                content,
                worker=agent,
                priority=priority,
                review_before_advance=review,
                file_refs=file_refs,
            )
        except TaskLockError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TaskStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ws_manager.broadcast(project_id, {
            "type": "queue.item_added",
            "project_id": project_id,
            "item_id": task.id,
        })
        return {"item": queue_item(task)}

    @app.patch("/api/v2/projects/{project_id}/queue/items/{item_id}")
    async def edit_queue_item(project_id: str, item_id: str, request: Request):
        project = _project(project_id)
        body = await request.json()
        kwargs = {}
        if "content" in body:
            kwargs["title"] = body.get("content")
        if "agent" in body:
            # Presence is meaningful: an explicit null hands the item back
            # to the project's default worker, while omitting it leaves the
            # current choice alone (keeper reads model_fields_set the same way).
            if body.get("agent") is None:
                kwargs["clear_worker"] = True
            else:
                kwargs["worker"] = body.get("agent")
        if "priority" in body:
            priority = body.get("priority")
            if isinstance(priority, bool) or not isinstance(priority, int):
                raise HTTPException(
                    status_code=400, detail="priority must be an integer"
                )
            kwargs["priority"] = priority
        if "review_before_advance" in body:
            review = body.get("review_before_advance")
            if not isinstance(review, bool):
                raise HTTPException(
                    status_code=400,
                    detail="review_before_advance must be a boolean",
                )
            kwargs["review_before_advance"] = review
        store = TaskStore.load(project.root)
        try:
            task = await asyncio.to_thread(store.edit_queued, item_id, **kwargs)
        except TaskStoreError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        ws_manager.broadcast(project_id, {
            "type": "queue.item_edited",
            "project_id": project_id,
            "item_id": task.id,
        })
        current = store.get(item_id)
        return {"item": queue_item(current) if current is not None else None}

    @app.delete("/api/v2/projects/{project_id}/queue/items/{item_id}")
    async def delete_queue_item(project_id: str, item_id: str):
        project = _project(project_id)
        store = TaskStore.load(project.root)
        try:
            await asyncio.to_thread(store.remove_queued, item_id)
        except TaskStoreError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        ws_manager.broadcast(project_id, {
            "type": "queue.item_removed",
            "project_id": project_id,
            "item_id": item_id,
        })
        return {"status": "removed"}

    @app.post("/api/v2/projects/{project_id}/queue/stop")
    async def stop_queue(project_id: str, request: Request):
        runner = queue_runners.get(project_id)
        if runner is None:
            return {"status": "idle"}
        body: dict = {}
        try:
            body = await request.json()
        except Exception:
            body = {}
        duration = body.get("duration_seconds")
        if duration is not None and (
            isinstance(duration, bool) or not isinstance(duration, (int, float))
        ):
            raise HTTPException(
                status_code=400, detail="duration_seconds must be a number"
            )
        return await asyncio.to_thread(runner.stop, duration)

    @app.post("/api/v2/projects/{project_id}/queue/resume")
    async def resume_queue(project_id: str):
        project = _project(project_id)
        runner = queue_runners.get_or_create(
            project_id, project.root, project.card_id
        )
        try:
            result = await asyncio.to_thread(runner.start_head)
        except TaskStoreError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if result.get("status") == "busy":
            raise HTTPException(status_code=409, detail="queue already running")
        return result

    @app.get("/api/v2/projects/{project_id}/context")
    async def project_context(project_id: str, fresh: int = 0):
        project = _project(project_id)
        return await asyncio.to_thread(project_context_payload, project)

    # Project usage / cost page. Kept separate from /context: the vendored
    # project page's shape is shared with the Orbital plugin and checked by
    # tests, so this endpoint owns its own payload.
    @app.get("/api/v2/projects/{project_id}/usage")
    async def project_usage(project_id: str):
        project = _project(project_id)
        return await asyncio.to_thread(project_usage_payload, project)

    # ---- chat (3b-1: history, inject, streaming text, cancel, sessions) ----

    # D-048：user_pinned 回合结束后的记忆记录（静默期 + 改 pin 触发）。
    pinned_memory = PinnedMemoryCoordinator()
    runtimes = RuntimeRegistry(ws_manager, memory_coordinator=pinned_memory)
    queue_runners = QueueRunnerRegistry(ws_manager)

    # File version history (U8): one watcher service per app, started with the
    # server's lifespan so a TestClient that never enters the context manager
    # does not spawn observers against the developer's registry.
    history = HistoryService(
        runtimes=runtimes,
        queue_runners=queue_runners,
        debug=os.environ.get("KEEPER_FILE_HISTORY_DEBUG") == "1",
        watch=os.environ.get("KEEPER_FILE_HISTORY", "1") != "0",
    )
    set_history_service(history)
    _life["history"] = history
    app.state.file_history = history

    async def _history_status_hook(_project_id: str, payload: dict) -> None:
        # agent.status / sub_agent.status fire at turn boundaries; polling the
        # registries here closes an interval seconds before the 1s tick would.
        if payload.get("type") in ("agent.status", "sub_agent.status"):
            history.poll_now()

    ws_manager.add_broadcast_hook(_history_status_hook)

    # Delete a project (settings → Danger zone). Ported from Orbital's
    # `DELETE /projects/{id}`, adapted to keeper's data layout:
    #   1. live sessions and the queue stop first, so nothing writes into a
    #      workspace whose keeper bookkeeping is about to disappear;
    #   2. the registry entry is removed;
    #   3. keeper's own `.agent/` (sessions, task queue, locks, run records)
    #      is removed inside the workspace.
    # It deliberately leaves the user's files AND `keeper/` project memory in
    # place: memory is user-facing context, and in the keeper repo itself the
    # workspace's `keeper/` directory is the application source tree.
    @app.delete("/api/v2/projects/{project_id}")
    async def delete_project_route(project_id: str):
        project = _project(project_id)
        if project.is_scratch:
            raise HTTPException(
                status_code=403, detail="The quick workspace cannot be deleted",
            )
        runtimes.close_project(project_id)
        runner = queue_runners.get(project_id)
        if runner is not None:
            try:
                await asyncio.to_thread(runner.stop)
            except Exception:
                pass  # deletion must not be held hostage by a stuck queue
            queue_runners.discard(project_id)
        # Session worktrees: keep anything with unsaved or unmerged work.
        try:
            await asyncio.to_thread(_remove_project_worktrees, Path(project.root))
        except Exception:  # noqa: BLE001 — deletion must not be held hostage
            logger.warning("worktree cleanup failed for project %s", project_id,
                           exc_info=True)
        try:
            removed = delete_registered_project(project_id)
        except RegistryError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        try:
            await asyncio.to_thread(
                shutil.rmtree, Path(removed.root) / ".agent", True,
            )
        except OSError:
            pass  # registry is gone; a leftover folder is harmless
        # Drop the watcher now: a stale observer would recreate the
        # `.agent/file-history` directory the delete just removed.
        history.sync_projects()
        return {"status": "deleted"}

    @app.get("/api/v2/projects/{project_id}/sessions")
    async def list_project_sessions(project_id: str):
        project = _project(project_id)
        sessions_dir = Path(project.root).resolve() / SESSIONS_DIR
        entries = []
        if sessions_dir.is_dir():
            files = sorted(
                sessions_dir.glob("*.jsonl"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            for path in files:
                session_id = path.stem
                meta = read_session_meta(path)
                session_runtime = runtimes.get_session(project_id, session_id)
                status = (
                    session_runtime.status if session_runtime is not None
                    else "idle"
                )
                last_terminal = (
                    session_runtime.last_terminal_event
                    if session_runtime is not None else None
                )
                worktree = meta.get("worktree")
                if isinstance(worktree, dict):
                    # The saved branch never changes; the mark shows what the
                    # checkout has now (the agent may switch branches itself).
                    worktree = {
                        **worktree,
                        "branch": worktrees.current_branch(worktree),
                    }
                entry = {
                    "session_id": session_id,
                    "session_uuid": session_id,
                    "status": status,
                    "worker_running": False,
                    "last_terminal_event": last_terminal,
                    "last_activity_at": datetime.fromtimestamp(
                        path.stat().st_mtime
                    ).isoformat(timespec="seconds"),
                    "name": meta.get("name") or session_title(path),
                    "pinned": bool(meta.get("pinned")),
                    "origin": meta.get("origin") or "chat",
                    # D-046 / D-047：会话归属与当前 pin。
                    "agent": meta.get("agent"),
                    "pinned_target": meta.get("pinned_target"),
                    # 阶段一：Manager 派发的 Worker 独立子会话归属的父会话；
                    # 旧会话缺失该字段时为 None（按顶层会话处理）。
                    "parent_session_id": meta.get("parent_session_id"),
                    # 阶段二：控制权/生命周期（旧会话缺省 manager/queued）。
                    "controller": meta.get("controller") or "manager",
                    "lifecycle_status": meta.get("lifecycle_status") or "queued",
                    "takeover_started_at": meta.get("takeover_started_at"),
                    "handed_back_at": meta.get("handed_back_at"),
                    "last_controller_change_at": meta.get("last_controller_change_at"),
                    # 阶段三：最近一次 Manager 复核决策（旧会话为 None）。
                    "review": (
                        child_review.latest_review_summary_from_path(path)
                        if meta.get("parent_session_id") else None
                    ),
                    "has_messages": bool(meta.get("has_messages")),
                }
                if isinstance(worktree, dict):
                    entry["worktree"] = worktree
                entries.append(entry)
        return {"project_id": project_id, "sessions": entries}

    # Session worktree: the composer's working-folder choices for a session
    # that has not started. {"available": false} hides the control.
    @app.get("/api/v2/projects/{project_id}/worktrees")
    async def project_worktrees(project_id: str):
        project = _project(project_id)
        if project.is_scratch:
            return {"available": False}
        return await asyncio.to_thread(
            worktrees.worktree_options, project.root)

    # Composer context ring: the last management call's prompt tokens against
    # the configured window. keeper has no persisted ledger, so a session the
    # live runtime does not own reports ``used: null`` (unmeasured) instead of
    # a confidently wrong number.
    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/context")
    async def session_context(project_id: str, session_id: str):
        project = _project(project_id)
        config = load_config(root=project.root)
        runtime = runtimes.get_session(project_id, session_id)
        used = None
        if runtime is not None:
            loop = getattr(runtime, "loop", None)
            if loop is not None and getattr(loop, "_usage_tokens", None) is not None:
                try:
                    used = int(loop._context_tokens())
                except Exception:
                    used = None
            else:
                # Worker actor: the turn's own context report (SDK /
                # app-server), or nothing.
                context = getattr(
                    getattr(runtime, "transport", None), "reported_context", None)
                if context is None:
                    context_of = getattr(runtime, "worker_context", None)
                    context = context_of() if callable(context_of) else None
                if isinstance(context, tuple) and len(context) == 2:
                    used = int(context[1])
        return {
            "used": used,
            "window": config.context_window,
            "threshold": max(
                int(config.context_window * COMPACT_AT_WINDOW_RATIO), 1
            ),
            "provider": config.provider,
            "model": config.model,
        }

    # Composer status bar: turns/steps/timing/usage/context, computed by the
    # host from the append-only stat log. The client only formats these
    # finished values; it never counts rendered messages.
    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/stats")
    async def session_stats(project_id: str, session_id: str):
        project = _project(project_id)
        runtime = runtimes.get_session(project_id, session_id)
        if runtime is not None:
            return {"session_id": session_id, **runtime.session.stats_view()}
        stats = await asyncio.to_thread(read_session_stats, project.root, session_id)
        if stats is None:
            return {"session_id": session_id, **empty_view()}
        return stats

    # Trajectory tab: the session JSONL projected into turn sections (user /
    # assistant / tool / compaction rows with timing and usage). Read-only;
    # the projection lives in keeper/web/trajectory.py.
    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/trajectory")
    async def session_trajectory(project_id: str, session_id: str, limit: int = 0):
        project = _project(project_id)
        payload = await asyncio.to_thread(
            read_trajectory, project.root, session_id, limit
        )
        if payload is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return payload

    # Session PATCH: display label, sidebar pin, and the sub-agent pin
    # (spec 067 / 074). ``pinned_target`` is tri-state: absent = untouched,
    # explicit null = unpin (management agent), a slug = pin.
    @app.patch("/api/v2/agents/{project_id}/sessions/{session_id}")
    async def patch_session(project_id: str, session_id: str, request: Request):
        project = _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        name_present = "name" in body
        pinned_present = "pinned" in body
        target_present = "pinned_target" in body
        if not (name_present or pinned_present or target_present):
            raise HTTPException(status_code=400, detail="nothing to update")
        name = body.get("name")
        if name_present:
            if not isinstance(name, str) or not name.strip():
                raise HTTPException(status_code=400, detail="name must not be empty")
            name = name.strip()
        pinned = body.get("pinned")
        if pinned_present and not isinstance(pinned, bool):
            raise HTTPException(status_code=400, detail="pinned must be a boolean")
        target = body.get("pinned_target")
        if target_present and target is not None:
            if not isinstance(target, str) or not target.strip():
                raise HTTPException(
                    status_code=422, detail="pinned_target must be a slug or null")
            target = target.strip()
            if target.lower() in ("manager", "built-in"):
                raise HTTPException(
                    status_code=422,
                    detail="the management agent cannot be pinned",
                )
            if not is_cli_slug(target):
                raise HTTPException(
                    status_code=422, detail=f"unknown sub-agent {target!r}")
            installed = await asyncio.to_thread(
                lambda: {
                    slug for slug, detection in sub_agent_setup.detect_all().items()
                    if detection.installed
                })
            if target not in installed:
                raise HTTPException(
                    status_code=422,
                    detail=f"unknown or uninstalled sub-agent {target!r}",
                )

        # The project's sticky pin follows the user's last choice even before
        # the session file exists (a +-new-session id is minted client-side).
        if target_present:
            try:
                set_project(project_id, default_pinned_target=target)
            except RegistryError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        path = Path(project.root).resolve() / SESSIONS_DIR / f"{session_id}.jsonl"
        runtime = runtimes.get_session(project_id, session_id)
        previous_target = (
            runtime.session.pinned_target if runtime is not None
            else read_session_meta(path).get("pinned_target")
        )
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Session not found")
        close_after = runtime is None
        session = runtime.session if runtime is not None else await asyncio.to_thread(
            lambda: _load_session_quietly(path, project.root))
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            if name_present:
                session.set_name(name)
            if pinned_present:
                session.set_pinned(pinned)
            if target_present:
                session.set_pinned_target(target)
        finally:
            if close_after:
                session.close()

        result: dict = {"status": "patched", "session_id": session_id}
        if name_present:
            result["name"] = name
        if pinned_present:
            result["pinned"] = pinned
        if target_present:
            result["pinned_target"] = target
            # Orbital's model: the session (and its manager) keeps running;
            # the pin only routes the NEXT send. No executor swap.
            if previous_target and previous_target != target:
                pinned_memory.trigger(
                    project_id, project.root, session_id,
                    reason="retarget" if target else "unpin",
                )
        return result

    # ---- phase 2: worker child session takeover / handback ----

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/takeover")
    async def takeover_child_session(project_id: str, session_id: str):
        """User takes control of one Manager-dispatched Worker child session."""
        project = _project(project_id)
        try:
            return runtimes.takeover_child_session(
                project_id, project.root, session_id)
        except ChildControlError as exc:
            raise HTTPException(
                status_code=exc.status, detail=exc.detail) from exc

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/handback")
    async def handback_child_session(project_id: str, session_id: str):
        """User hands control back to Manager, persisting the intervention record."""
        project = _project(project_id)
        try:
            return runtimes.handback_child_session(
                project_id, project.root, session_id)
        except ChildControlError as exc:
            raise HTTPException(
                status_code=exc.status, detail=exc.detail) from exc

    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/handback")
    async def read_child_handback(project_id: str, session_id: str):
        """Manager-readable entry: latest handback event + intervention record."""
        project = _project(project_id)
        try:
            record = runtimes.read_child_handback(
                project_id, project.root, session_id)
        except ChildControlError as exc:
            raise HTTPException(
                status_code=exc.status, detail=exc.detail) from exc
        if record is None:
            raise HTTPException(
                status_code=404, detail="Handback record not found")
        return record

    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/review")
    async def read_child_review(project_id: str, session_id: str):
        """Latest persisted Manager review decision for a child session."""
        project = _project(project_id)
        try:
            review = runtimes.read_child_review(
                project_id, project.root, session_id)
        except ChildControlError as exc:
            raise HTTPException(
                status_code=exc.status, detail=exc.detail) from exc
        if review is None:
            raise HTTPException(
                status_code=404, detail="Manager review not found")
        return review

    def _session_is_running(runtime: Any) -> bool:
        if runtime is None:
            return False
        task = getattr(runtime, "task", None)
        if task is not None and not task.done():
            return True
        return getattr(runtime, "status", "idle") in (
            "running", "pending_approval")

    @app.delete("/api/v2/agents/{project_id}/sessions/{session_id}")
    async def delete_session(project_id: str, session_id: str):
        """Delete one session's JSONL; workspace files stay."""
        project = _project(project_id)
        runtime = runtimes.get_session(project_id, session_id)
        if _session_is_running(runtime):
            raise HTTPException(status_code=409, detail="session_running")
        worktree = await asyncio.to_thread(
            _session_worktree, Path(project.root), session_id)
        runtimes.close_session(project_id, session_id)
        try:
            deleted = await asyncio.to_thread(
                session_admin.delete_session_file, Path(project.root), session_id)
        except session_admin.SessionAdminError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from exc
        if worktree is not None:
            try:
                await asyncio.to_thread(
                    _remove_session_worktree, Path(project.root), worktree,
                    except_session=session_id)
            except Exception:  # noqa: BLE001 — deletion already succeeded
                logger.warning("worktree cleanup failed for %s", session_id,
                               exc_info=True)
        return {"status": "deleted", "session_id": deleted}

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/worktree/restore")
    async def restore_session_worktree(project_id: str, session_id: str):
        """状态还原：丢弃会话的 keeper worktree，会话回到项目目录。

        这是显式的“放弃这次运行”：不检查 dirty/unmerged，直接删 worktree
        和它自己的分支；主工作区从头到尾没被改过。校验与删除逻辑在
        ``keeper.services.restore_session_worktree``，与 CLI / 提议批准共用。
        """
        from keeper import services

        project = _project(project_id)
        runtime = runtimes.get_session(project_id, session_id)
        if _session_is_running(runtime):
            raise HTTPException(status_code=409, detail="session_running")
        project_root = Path(project.root)
        try:
            await asyncio.to_thread(
                services.restore_session_worktree, project_root, session_id
            )
        except services.ServiceError as exc:
            if exc.code == "session_not_found":
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            if exc.code == "no_worktree":
                raise HTTPException(
                    status_code=422,
                    detail="no keeper worktree for this session",
                ) from exc
            if exc.code == "in_use":
                raise HTTPException(
                    status_code=409, detail="worktree_in_use"
                ) from exc
            raise HTTPException(
                status_code=409, detail=f"worktree_{exc.code}"
            ) from exc

        if runtime is not None:
            def clear_runtime_meta() -> None:
                runtime.session.set_worktree(None)
                runtime._rebuild_registry()

            await asyncio.to_thread(clear_runtime_meta)
        ws_manager.broadcast(project_id, {
            "type": "workbench.changed",
            "project_id": project_id,
        })
        return {"status": "restored", "session_id": session_id}

    @app.post(
        "/api/v2/agents/{project_id}/sessions/{session_id}/worktree/merge-check"
    )
    async def merge_check_session_worktree(
        project_id: str, session_id: str, target_branch: str | None = None
    ):
        """合并前集成检查：临时 worktree 合入目标分支 + 跑项目验收。

        不改主工作区和任何分支；结果写回会话 worktree meta 的
        ``merge_check``。校验、临时 worktree 与验收逻辑都在
        ``keeper.services.check_session_merge``。
        """
        from keeper import services

        project = _project(project_id)
        runtime = runtimes.get_session(project_id, session_id)
        if _session_is_running(runtime):
            raise HTTPException(status_code=409, detail="session_running")
        try:
            result = await asyncio.to_thread(
                services.check_session_merge,
                Path(project.root),
                session_id,
                target_branch=target_branch,
            )
        except services.ServiceError as exc:
            if exc.code == "session_not_found":
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            if exc.code == "no_worktree":
                raise HTTPException(
                    status_code=422, detail="no worktree for this session"
                ) from exc
            if exc.code in {"invalid_target", "invalid_worktree"}:
                raise HTTPException(
                    status_code=422, detail=f"merge_check_{exc.code}"
                ) from exc
            raise HTTPException(
                status_code=409, detail=f"merge_check_{exc.code}"
            ) from exc
        if runtime is not None:
            def update_runtime_meta() -> None:
                session = runtime.session
                if isinstance(session.worktree, dict) and isinstance(
                    result, dict
                ):
                    session.worktree = {
                        **session.worktree, "merge_check": result,
                    }

            await asyncio.to_thread(update_runtime_meta)
        ws_manager.broadcast(project_id, {
            "type": "workbench.changed",
            "project_id": project_id,
        })
        return result

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/fork")
    async def fork_session(project_id: str, session_id: str, request: Request):
        """Copy history before an edited row (default) or through any message."""
        project = _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        at = body.get("at")
        if not isinstance(at, str) or not at.strip():
            raise HTTPException(status_code=400, detail="at must not be empty")
        name = body.get("name")
        if name is not None and not isinstance(name, str):
            raise HTTPException(status_code=400, detail="name must be a string")
        mode = body.get("mode", "before")
        if mode not in session_admin.FORK_MODES:
            raise HTTPException(status_code=400, detail="bad_mode")
        role = body.get("role")
        if role is not None and not isinstance(role, str):
            raise HTTPException(status_code=400, detail="role must be a string")
        runtime = runtimes.get_session(project_id, session_id)
        if _session_is_running(runtime):
            raise HTTPException(status_code=409, detail="session_running")
        try:
            result = await asyncio.to_thread(
                session_admin.fork_session_file,
                Path(project.root), session_id,
                at=at, name=name, mode=mode, role=role)
        except session_admin.SessionAdminError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from exc
        # A fork is a new session file: tell open clients so their session
        # list (and the new session's heading) picks up the row at once.
        forked_id = result.get("session_id") if isinstance(result, dict) else None
        if isinstance(forked_id, str) and forked_id:
            ws_manager.broadcast(project_id, {
                "type": "session.created",
                "project_id": project_id,
                "session_id": forked_id,
            })
        return result

    # ---- /tree: session-internal branches (ported from pi's session tree) --
    #
    # GET returns the append-only tree (nodes + leaf + active path). POST moves
    # the leaf to a node; a user message is re-opened for editing (the node's
    # parent becomes the leaf and its text goes back to the composer). Old
    # branches stay in the JSONL and can be selected again at any time.

    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/tree")
    async def get_session_tree(project_id: str, session_id: str):
        project = _project(project_id)
        path = _session_jsonl(Path(project.root), session_id)
        runtime = runtimes.get_session(project_id, session_id)
        if runtime is not None:
            return runtime.session.tree_payload()
        return await asyncio.to_thread(_tree_from_file, path)

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/branch")
    async def branch_session(project_id: str, session_id: str, request: Request):
        project = _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        target_id = body.get("target_id")
        if not isinstance(target_id, str) or not target_id.strip():
            raise HTTPException(
                status_code=400, detail="target_id must not be empty")
        path = _session_jsonl(Path(project.root), session_id)
        meta = await asyncio.to_thread(read_session_meta, path)
        if meta.get("agent") not in (None, "manager"):
            # A worker-owned session's real context lives in the agent's own
            # native thread; moving keeper's leaf would silently desync it.
            raise HTTPException(
                status_code=409, detail="branch_unsupported_for_worker_session")
        runtime = runtimes.get_session(project_id, session_id)
        if runtime is None:
            runtime = runtimes.get_or_create_session(
                project_id, project.root, session_id, project.card_id)
        if runtime is None:
            raise HTTPException(status_code=404, detail="session_not_found")
        summarize = bool(body.get("summarize", False))
        try:
            return await runtime.branch_session(
                target_id.strip(), summarize=summarize)
        except SessionBusy:
            raise HTTPException(status_code=409, detail="session_running")
        except TreeTargetNotFound:
            raise HTTPException(status_code=404, detail="tree_node_not_found")
        except BranchSummaryError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/move")
    async def move_session(project_id: str, session_id: str, request: Request):
        """Move one session to another project, keeping its id."""
        project = _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        to_project_id = body.get("to_project_id")
        if not isinstance(to_project_id, str) or not to_project_id.strip():
            raise HTTPException(
                status_code=400, detail="to_project_id must not be empty")
        to_project_id = to_project_id.strip()
        if to_project_id == project_id:
            raise HTTPException(status_code=400, detail="same_project")
        destination = load_registry().projects.get(to_project_id)
        if destination is None:
            raise HTTPException(status_code=400, detail="destination_missing")
        runtime = runtimes.get_session(project_id, session_id)
        if _session_is_running(runtime):
            raise HTTPException(status_code=409, detail="session_running")
        worktree = await asyncio.to_thread(
            _session_worktree, Path(project.root), session_id)
        if isinstance(worktree, dict) and worktree.get("keeper") is True:
            # A session moving projects cannot keep working in the old
            # repository's checkout: remove it only when nothing would be lost.
            verdict = await asyncio.to_thread(
                worktrees.removal_verdict, worktree)
            if verdict != "remove":
                raise HTTPException(
                    status_code=409, detail=f"worktree_{verdict}")
            await asyncio.to_thread(worktrees.remove_worktree, worktree)
        runtimes.close_session(project_id, session_id)
        try:
            moved = await asyncio.to_thread(
                session_admin.move_session_file,
                Path(project.root), Path(destination.root), session_id)
        except session_admin.SessionAdminError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from exc
        for pid in (project_id, to_project_id):
            ws_manager.broadcast(pid, {"type": "workbench.changed",
                                       "project_id": pid})
        return {"project_id": to_project_id, "session_id": moved}

    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/scope")
    async def get_session_scope(project_id: str, session_id: str):
        project = _project(project_id)
        return await asyncio.to_thread(
            session_admin.read_scope,
            Path(project.root), session_id, is_scratch=project.is_scratch)

    @app.put("/api/v2/agents/{project_id}/sessions/{session_id}/scope")
    async def put_session_scope(project_id: str, session_id: str, request: Request):
        project = _project(project_id)
        if not project.is_scratch:
            raise HTTPException(
                status_code=409,
                detail="Cross-project scope is only settable on the Quick Tasks project")
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        mode = body.get("mode")
        if mode not in session_admin.SCOPE_MODES:
            raise HTTPException(status_code=422, detail="invalid scope mode")
        selected = body.get("selected_project_ids", [])
        if not isinstance(selected, list) or any(
                not isinstance(item, str) or not item for item in selected):
            raise HTTPException(
                status_code=422, detail="selected_project_ids must be strings")
        selected = list(dict.fromkeys(selected))
        known = set(load_registry().projects)
        unknown = [pid for pid in selected if pid not in known]
        if unknown:
            raise HTTPException(
                status_code=422, detail=f"Unknown project ids: {unknown}")
        try:
            result = await asyncio.to_thread(
                session_admin.write_scope,
                Path(project.root), session_id,
                {"mode": mode, "selected_project_ids": selected})
        except session_admin.SessionAdminError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from exc
        runtime = runtimes.get_session(project_id, session_id)
        if runtime is not None:
            runtime.rebuild_registry()
        return result

    @app.get("/api/v2/agents/{project_id}/sub-agents/{handle}/transcript")
    async def sub_agent_transcript(
        project_id: str, handle: str, session_id: str | None = None
    ):
        """Read-only playback for the drill-in view (Orbital spec 009 shape).

        keeper has no separate worker transcript: the worker's turns live in
        the shared session JSONL with per-row provenance (``target`` /
        ``sub_agent_handle``). Return the rows authored by ``handle``.
        """
        project = _project(project_id)
        if not is_cli_slug(handle):
            raise HTTPException(status_code=400, detail="Invalid agent handle")
        path = await asyncio.to_thread(
            resolve_session_path, project.root, session_id)
        if path is None:
            raise HTTPException(
                status_code=404, detail="No transcript found for this handle")
        meta = await asyncio.to_thread(read_session_meta, path)
        rows, _total = await asyncio.to_thread(
            read_messages, project.root, path.stem, 0, 0)
        worker = (
            meta.get("agent") if meta.get("agent") not in (None, "manager")
            else meta.get("pinned_target")
        )

        def authored(row: dict) -> bool:
            if row.get("sub_agent_handle") == handle:
                return True
            if row.get("target") == handle:
                return True
            return worker == handle and row.get("role") in ("user", "assistant")

        entries = [
            {
                "source": handle,
                "content": row.get("content") or "",
                "timestamp": row.get("timestamp") or "",
                "chunk_type": (
                    "user" if row.get("role") == "user" else "response"),
            }
            for row in rows if authored(row)
        ]
        if not entries:
            raise HTTPException(
                status_code=404, detail="No transcript found for this handle")
        return {
            "handle": handle,
            "display_name": handle,
            "kind": "cli",
            "resumable": True,
            "entries": entries,
            "session_uuid": path.stem,
        }

    def _load_session_quietly(path: Path, root):
        try:
            return Session.load(path, root)
        except Exception:
            return None

    @app.get("/api/v2/agents/{project_id}/chat")
    async def chat_history(
        project_id: str,
        limit: int = 0,
        offset: int = 0,
        session_id: str | None = None,
    ):
        project = _project(project_id)
        rows, total = read_messages(project.root, session_id, limit, offset)
        return JSONResponse(content=rows, headers={"X-Total-Count": str(total)})

    @app.post("/api/v2/agents/start")
    async def start_agent(request: Request):
        body = await request.json()
        project_id = body.get("project_id") or ""
        project = _project(project_id)
        runtime = runtimes.get_or_create(project_id, project.root, project.card_id)
        initial = body.get("initial_message")
        if initial:
            await runtime.send(initial, body.get("nonce"))
        return {"status": "started"}

    @app.post("/api/v2/agents/{project_id}/inject")
    async def inject_message(project_id: str, request: Request):
        body = await request.json()
        content = body.get("content") or ""
        project = _project(project_id)
        # Image attachments travel to the manager as content blocks (text
        # path + image_url). A worker target still gets the text path block
        # and opens the files with its own tools. Relative paths resolve
        # against the session's working folder: a worktree session's uploads
        # live in its checkout, not the project folder.
        body_session_id = body.get("session_id")
        attachment_root = await asyncio.to_thread(
            _attachment_root,
            Path(project.root),
            body_session_id if isinstance(body_session_id, str) and body_session_id else None,
        )
        try:
            attachments = await asyncio.to_thread(
                normalize_attachments,
                body.get("attachments"),
                attachment_root,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Spec 132: a skill picked in the composer's `/` menu. Re-resolve its
        # path against this project's catalog (a forged path is refused), then
        # put the pointer block before the user's text. A skill outside the
        # project root (shared global/home) cannot be read by workspace-scoped
        # tools, so its body travels inline instead.
        skill = body.get("skill")
        if skill is not None:
            entry = None
            if isinstance(skill, dict) and isinstance(skill.get("path"), str):
                entry = await asyncio.to_thread(
                    lambda: SkillCatalog(project.root).resolve(skill["path"]))
            if entry is None:
                raise HTTPException(
                    status_code=422,
                    detail="Invalid skill: not in this project's skill catalog",
                )
            inline_body = None
            if not inside_root(project.root, entry["path"]):
                inline_body = await asyncio.to_thread(
                    read_skill_body, entry["path"])
            prefix = format_skill_prefix(
                entry["name"], entry["path"], inline_body=inline_body)
            # Wire order: attachments block → skill block → user text.
            cut = _leading_attachments_end(content)
            content = content[:cut] + prefix + content[cut:]
        if not content:
            raise HTTPException(status_code=400, detail="content is required")
        target_present = "target" in body
        target = body.get("target")
        if target_present and target is not None:
            if not isinstance(target, str) or not target.strip():
                raise HTTPException(
                    status_code=400, detail="target must be a string or null")
            target = target.strip()
            if target.lower() in ("manager", "built-in"):
                raise HTTPException(
                    status_code=422,
                    detail="the management agent cannot be pinned as a target",
                )
            if not is_cli_slug(target):
                raise HTTPException(
                    status_code=422, detail=f"unknown sub-agent {target!r}")
            installed = await asyncio.to_thread(
                lambda: {
                    slug for slug, detection in sub_agent_setup.detect_all().items()
                    if detection.installed
                })
            if target not in installed:
                raise HTTPException(
                    status_code=422,
                    detail=f"sub-agent {target!r} is not installed",
                )
        # Session worktree: the composer's working-folder choice for a session
        # whose first message this is. {"new": true} creates one;
        # {"path": "..."} attaches an existing checkout of the repository.
        worktree_choice = body.get("worktree")
        if worktree_choice is not None:
            if not isinstance(worktree_choice, dict):
                raise HTTPException(
                    status_code=422, detail="worktree must be an object")
            if worktree_choice.get("new") is not True and not (
                isinstance(worktree_choice.get("path"), str)
                and worktree_choice["path"].strip()
            ):
                raise HTTPException(
                    status_code=422,
                    detail="worktree must be {new: true} or {path: '...'}",
                )
        session_id = body.get("session_id")
        if isinstance(session_id, str) and session_id:
            runtime = runtimes.get_or_create_session(
                project_id, project.root, session_id, project.card_id)
            if runtime is None:
                raise HTTPException(status_code=404, detail="Session not found")
            # 阶段二：子会话默认只读；用户接管（controller=user）后才允许
            # 向该 Worker 发消息。Manager 接管期外不可同日而语。
            if getattr(runtime.session, "parent_session_id", None):
                try:
                    assert_user_may_send(runtime.session)
                except ChildControlError as exc:
                    raise HTTPException(
                        status_code=exc.status, detail=exc.detail) from exc
                if target_present and target is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="target pin is not available on a child session",
                    )
            if target_present and target is not None:
                set_project(project_id, default_pinned_target=target)
        elif target is not None:
            # A first send with a pin creates the project's chat session
            # already pinned (D-047) — no management turn runs for it.
            runtime = runtimes.create_chat_session(
                project_id, project.root, project.card_id,
                pinned_target=target)
        else:
            runtime = runtimes.get_or_create(
                project_id, project.root, project.card_id)
        if target_present and target is not None:
            try:
                set_project(project_id, default_pinned_target=target)
            except RegistryError:
                pass
        created_worktree: dict | None = None
        if worktree_choice is not None:
            if not hasattr(runtime, "set_worktree"):
                raise HTTPException(
                    status_code=409,
                    detail="this session is owned by a sub-agent")
            existing = getattr(runtime.session, "worktree", None)
            if existing is not None:
                requested = worktree_choice.get("path")
                same = (
                    isinstance(requested, str)
                    and isinstance(existing.get("path"), str)
                    and os.path.normcase(os.path.realpath(requested))
                    == os.path.normcase(os.path.realpath(existing["path"]))
                )
                if runtime.session.messages and not same:
                    raise HTTPException(
                        status_code=409, detail="session already started")
            elif runtime.session.messages:
                raise HTTPException(
                    status_code=409, detail="session already started")
            else:
                if worktree_choice.get("new") is True:
                    try:
                        meta = await asyncio.to_thread(
                            worktrees.create_worktree,
                            project.root,
                            project_id=project_id,
                            first_message=content,
                            session_id=runtime.session.session_id,
                        )
                    except worktrees.WorktreeError as exc:
                        raise HTTPException(
                            status_code=409, detail=str(exc)) from exc
                    created_worktree = meta
                else:
                    meta = await asyncio.to_thread(
                        worktrees.existing_worktree_meta,
                        project.root,
                        worktree_choice["path"].strip(),
                    )
                    if meta is None:
                        raise HTTPException(
                            status_code=422,
                            detail="not a worktree of this project's repository",
                        )
                try:
                    await asyncio.to_thread(runtime.set_worktree, meta)
                except SessionBusy as exc:
                    if created_worktree is not None:
                        await asyncio.to_thread(
                            _remove_session_worktree, project.root,
                            created_worktree,
                            except_session=runtime.session.session_id)
                    raise HTTPException(
                        status_code=409, detail="session already started") from exc
                except Exception:
                    if created_worktree is not None:
                        await asyncio.to_thread(
                            _remove_session_worktree, project.root,
                            created_worktree,
                            except_session=runtime.session.session_id)
                    raise
        # A worktree session reads project-folder uploads by absolute path.
        if attachments and hasattr(runtime, "working_root") and (
            Path(runtime.working_root).resolve() != Path(project.root).resolve()
        ):
            content = _absolutize_attachment_paths(
                content, project.root, attachments)
        try:
            result = await runtime.send(
                content,
                nonce=body.get("nonce"),
                session_id=body.get("session_id"),
                target=target if target_present else None,
                attachments=attachments or None,
            )
        except Exception:
            # A worktree made for a send that never started must not be left
            # behind. The removal rule still refuses to delete unsaved work.
            if created_worktree is not None:
                await asyncio.to_thread(
                    _remove_session_worktree, project.root, created_worktree,
                    except_session=runtime.session.session_id)
            raise
        if isinstance(result, dict):
            result.setdefault("session_id", runtime.session.session_id)
        return result

    @app.post("/api/v2/agents/{project_id}/cancel")
    async def cancel_message(project_id: str, request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        session_id = body.get("session_id")
        if isinstance(session_id, str) and session_id:
            runtime = runtimes.get_session(project_id, session_id)
        else:
            runtime = runtimes.get(project_id)
        if runtime is not None:
            runtime.cancel()
        return {"status": "cancelled"}

    @app.post("/api/v2/agents/{project_id}/sub-agents/{slug}/stop")
    async def stop_sub_agent(
        project_id: str, slug: str, session_id: str | None = None
    ):
        """Stop one sub-agent's turn (the status bar's stop button).

        A worker-owned session cancels its own runtime; a manager session
        cancels the worker actor pinned in this conversation. Cancelling is
        what ``POST /agents/{id}/cancel`` does at the session level — this
        route narrows it to one handle. Only a live turn is stopped; an idle
        handle answers ``idle`` (the SPA refreshes either way).
        """
        if not is_cli_slug(slug):
            raise HTTPException(
                status_code=422, detail=f"unknown sub-agent {slug!r}")
        return _stop_sub_agent_runtime(
            runtimes, project_id, slug, session_id)

    @app.post("/api/v2/agents/{project_id}/compact")
    async def compact_session(project_id: str, request: Request):
        project = _project(project_id)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        requested = body.get("session_id")
        if isinstance(requested, str) and requested:
            runtime = runtimes.get_session(project_id, requested)
            if runtime is None:
                runtime = runtimes.ensure_executor(
                    project_id, project.root, project.card_id, requested)
                if runtime in (None, "busy"):
                    return {"status": "not_found"}
        else:
            runtime = runtimes.get_or_create(
                project_id, project.root, project.card_id)
        compact_now = getattr(runtime, "compact_now", None)
        if compact_now is None:
            return {"status": "unsupported"}
        return await compact_now()

    @app.post("/api/v2/agents/{project_id}/new-session")
    async def new_session(project_id: str, request: Request):
        project = _project(project_id)
        effective = _project_payload(project).get("effective_pinned_target")
        current = runtimes.get(project_id)
        if current is not None:
            current.cancel()
        runtime = runtimes.create_chat_session(
            project_id, project.root, project.card_id,
            pinned_target=effective)
        session_id = runtime.session.session_id
        return {
            "status": "ok",
            "session_id": session_id,
            "session_uuid": session_id,
            "pinned_target": runtime.session.pinned_target,
        }

    @app.get("/api/v2/agents/{project_id}/run-status")
    async def agent_run_status(project_id: str, session_id: str | None = None):
        _project(project_id)
        runtimes_for_project = runtimes.all_for_project(project_id)
        if session_id:
            runtime = runtimes.get_session(project_id, session_id)
        else:
            runtime = runtimes.get(project_id)
            if runtime is None and runtimes_for_project:
                runtime = runtimes_for_project[0]
        if runtime is None:
            return {
                "project_id": project_id,
                "status": "idle",
                "session_statuses": {},
                "current_holder_session_id": None,
                "pending_count": 0,
                "last_terminal_event": None,
                "sub_agents_running": False,
            }
        statuses = {
            project_runtime.session.session_id: project_runtime.status
            for project_runtime in runtimes_for_project
        }
        sid = runtime.session.session_id
        statuses.setdefault(sid, runtime.status)
        running = any(value != "idle" for value in statuses.values())
        return {
            "project_id": project_id,
            "status": runtime.status,
            "session_statuses": statuses,
            "current_holder_session_id": sid,
            "pending_count": 0,
            "last_terminal_event": runtime.last_terminal_event,
            "sub_agents_running": running,
        }

    # ---- approval cards (3b-2) ----

    @app.post("/api/v2/agents/{project_id}/approve")
    async def approve_tool_call(project_id: str, request: Request):
        body = await request.json()
        tool_call_id = body.get("tool_call_id")
        runtime = runtimes.get(project_id)
        if runtime is not None and runtime.approver.resolve(tool_call_id, True):
            return {"status": "approved"}
        # Session-scoped worker runtimes own their own transport approvals.
        if tool_call_id and runtimes.resolve_permission(
                project_id, tool_call_id, True):
            return {"status": "approved"}
        runner = queue_runners.get(project_id)
        if runner is not None and runner.approver.resolve(tool_call_id, True):
            return {"status": "approved"}
        return {"status": "ignored"}

    @app.post("/api/v2/agents/{project_id}/deny")
    async def deny_tool_call(project_id: str, request: Request):
        body = await request.json()
        tool_call_id = body.get("tool_call_id")
        runtime = runtimes.get(project_id)
        if runtime is not None and runtime.approver.resolve(tool_call_id, False):
            return {"status": "denied"}
        if tool_call_id and runtimes.resolve_permission(
                project_id, tool_call_id, False):
            return {"status": "denied"}
        runner = queue_runners.get(project_id)
        if runner is not None and runner.approver.resolve(tool_call_id, False):
            return {"status": "denied"}
        return {"status": "ignored"}

    @app.get("/api/v2/agents/{project_id}/pending-approval")
    async def pending_approval(project_id: str, session_id: str | None = None):
        _project(project_id)
        if session_id:
            # Session-scoped recovery (the ChatView poll passes ?session_id=):
            # only the viewed session's own approval card may surface.
            candidates = [runtimes.get_session(project_id, session_id)]
        else:
            candidates = []
            legacy = runtimes.get(project_id)
            if legacy is not None:
                candidates.append(legacy)
            candidates.extend(
                runtime for runtime in runtimes.all_for_project(project_id)
                if runtime is not legacy
            )
        for session_runtime in candidates:
            if session_runtime is None:
                continue
            card_of = getattr(session_runtime, "pending_approval_card", None)
            card = card_of() if callable(card_of) else getattr(
                getattr(session_runtime, "approver", None), "current", None)
            if card is not None:
                return {"pending": True, **card}
        if not session_id:
            runner = queue_runners.get(project_id)
            if runner is not None and runner.approver.current is not None:
                return {"pending": True, **runner.approver.current}
        return {"pending": False}

    @app.get("/api/v2/agents/{project_id}/pending")
    async def get_pending(project_id: str, session_id: str | None = None):
        _project(project_id)
        pending = []
        for runtime in runtimes.all_for_project(project_id):
            if session_id and runtime.session.session_id != session_id:
                continue
            entries = getattr(runtime, "pending_entries", None)
            if callable(entries):
                pending.extend(entries())
        return {"holder": None, "pending": pending}

    @app.post("/api/v2/agents/{project_id}/pending/cancel")
    async def cancel_pending_input(project_id: str, request: Request):
        _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
        dispatch_id = body.get("dispatch_id")
        nonce = body.get("nonce")
        runtime = runtimes.get_session(
            project_id, body.get("session_id") or "") or runtimes.get(project_id)
        removed = False
        for candidate in runtimes.all_for_project(project_id):
            cancel = getattr(candidate, "cancel_pending", None)
            if callable(cancel) and cancel(
                dispatch_id=dispatch_id if isinstance(dispatch_id, str) else None,
                nonce=nonce if isinstance(nonce, str) else None,
            ):
                removed = True
        return {"status": "ok", "removed": removed}

    @app.post("/api/v2/agents/{project_id}/pending/send-now")
    async def send_pending_now(project_id: str, request: Request):
        _project(project_id)
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
        dispatch_id = body.get("dispatch_id")
        nonce = body.get("nonce")
        sent = False
        for candidate in runtimes.all_for_project(project_id):
            session = getattr(candidate, "session", None)
            if (
                getattr(session, "parent_session_id", None)
                and getattr(session, "controller", "manager") != "user"
            ):
                continue
            send_now = getattr(candidate, "send_now", None)
            if callable(send_now) and await send_now(
                dispatch_id=dispatch_id if isinstance(dispatch_id, str) else None,
                nonce=nonce if isinstance(nonce, str) else None,
            ):
                sent = True
                break
        return {"status": "ok", "sent": sent}

    # "Pick up where you left off" cards in an empty chat (spec 138). The scan
    # reads the newest session files, so keep it off the event loop.
    @app.get("/api/v2/projects/{project_id}/left-off")
    async def project_left_off(project_id: str):
        project = _project(project_id)
        return await asyncio.to_thread(read_left_off, project.root)

    @app.get("/api/v1/push/vapid-key")
    async def vapid_key():
        raise HTTPException(status_code=404)

    # SPA static files — MUST be last: it is a catch-all.
    spa_dir = Path(os.environ.get("KEEPER_SPA_DIR") or Path(__file__).resolve().parents[2] / "web" / "dist")
    # Deferred-panel routes. S1 (worker settings) is registered first so its
    # real config/locate routes win over any same-path stub; the rest answer
    # empty shapes (reads) or 501 (actions). All must precede the SPA
    # catch-all, which is registered last.
    register_worker_settings(app)
    # Real model-service routes first: the stubs below must not shadow them.
    register_provider_routes(app)
    register_card_routes(app, runtimes, queue_runners)
    # Real folder-picker / file routes. Their stubs were removed from the
    # deferred modules, but keeping the order explicit is cheap insurance.
    register_platform_routes(app)
    register_file_routes(app)
    # Real file version history (U8); registered before the stubs module, whose
    # history entries are gone, so a later duplicate cannot shadow them.
    register_history_routes(app)
    # Real Settings → Skills routes: global, then project-level (the project
    # settings section, composer catalog and from-project copy).
    register_skills_routes(app)
    register_project_skills_routes(app)
    # Real Settings → Connectors routes (custom MCP servers over HTTP).
    register_connector_routes(app, runtimes)
    # External-agent proposals (approval-gated writes from `keeper mcp`).
    register_proposal_routes(app)
    # Cloud execution: dispatch preflight, control-plane proxy and local
    # fetch/diff/checkout/merge acceptance.
    register_cloud_routes(app)
    # Phone access through Tailscale (status + one-click `tailscale serve`).
    register_remote_access(app)
    register_project_stubs(app)
    register_settings_stubs(app)
    register_misc_stubs(app)

    attach_spa(app, str(spa_dir))

    return app