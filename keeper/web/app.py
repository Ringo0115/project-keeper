# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""FastAPI app factory for the keeper web UI.

Single-interface vertical slice: serve the copied SPA, a ``/ws`` event
channel, and the project list read from keeper's own registry.
"""

import asyncio
import os
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from keeper import credentials
from keeper.config import load_config
from keeper.loop import COMPACT_AT_WINDOW_RATIO
from keeper.projects import (
    UNSET,
    RegistryError,
    load_registry,
    register_project,
    set_project,
)
from keeper.session import SESSIONS_DIR, session_title
from keeper.session_stats import empty_view
from keeper.tasks import TaskLockError, TaskStore, TaskStoreError
from keeper.web.cards import register_card_routes
from keeper.web.connector_routes import register_connector_routes
from keeper.web.context import project_context_payload
from keeper.web.files import register_file_routes
from keeper.web.history import read_left_off, read_messages
from keeper.web.live_models import augment_sub_agents
from keeper.web.platform import register_platform_routes
from keeper.web.queue import queue_item, queue_snapshot
from keeper.web.provider_routes import register_provider_routes
from keeper.web.queue_runner import QueueRunnerRegistry
from keeper.web.remote_access import register_remote_access
from keeper.web.runtime import RuntimeRegistry
from keeper.web.scratch import (
    configured_scratch_workspace,
    ensure_scratch_project,
)
from keeper.web.settings_store import SettingsError, apply_settings_patch, load_ui_settings
from keeper.web.skills_routes import register_skills_routes
from keeper.web.spa import attach_spa
from keeper.web.stats import read_session_stats
from keeper.web.stubs_misc import register_misc_stubs
from keeper.web.stubs_projects import register_project_stubs
from keeper.web.stubs_settings import register_settings_stubs
from keeper.web.worker_settings import register_worker_settings, sub_agents_payload
from keeper.web.ws import WebSocketManager


def _project(project_id: str):
    project = load_registry().projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _project_payload(project) -> dict:
    return {
        "project_id": project.id,
        "name": project.name,
        "workspace": str(project.root),
        "instructions": project.instructions,
        "card_id": project.card_id,
        "autonomy": "hands_off",
        "agent_name": project.name,
        "is_scratch": project.is_scratch,
        "enabled_connectors": list(project.enabled_connectors),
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
    # Registry insertion order is the project order; only Quick Tasks is
    # hoisted to the front (it is the UI's 快速工作区 entry).
    projects = list(registry.projects.values())
    projects.sort(key=lambda project: not project.is_scratch)
    return [_project_payload(project) for project in projects]


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(title="keeper", version="2.0")
    ws_manager = WebSocketManager()

    # 8. WebSocket endpoint
    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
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

    # New project. The SPA's workspace picker only ever produces an existing
    # absolute directory (browse or "New folder"), so a relative or missing
    # path is a caller bug. keeper-only fields (agent_name, card_id,
    # autonomy…) are accepted and ignored, matching PUT /projects/{id}.
    @app.post("/api/v2/projects", status_code=201)
    async def create_project(request: Request):
        body = await request.json()
        name = body.get("name")
        workspace = body.get("workspace")
        instructions = body.get("instructions")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(status_code=400, detail="name is required")
        if (
            not isinstance(workspace, str)
            or not os.path.isabs(workspace)
            or not os.path.isdir(workspace)
        ):
            raise HTTPException(status_code=400, detail="Workspace path does not exist")
        try:
            project = register_project(
                Path(workspace),
                name=name.strip(),
                instructions=instructions if isinstance(instructions, str) else "",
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

    # Project settings save. keeper owns instructions / workers / default
    # worker and the project's credential card; other keeper-only fields
    # (safe_mode, pins, budgets…) are accepted and ignored so the panel's save
    # does not error. Route order matters: this must stay below /projects and
    # /projects/reorder.
    @app.put("/api/v2/projects/{project_id}")
    async def update_project(project_id: str, request: Request):
        _project(project_id)
        body = await request.json()
        instructions = body.get("instructions")
        workers = body.get("workers")
        default_worker = body.get("default_worker")
        card_present = "card_id" in body
        card_id = body.get("card_id")
        connectors_present = "enabled_connectors" in body
        enabled_connectors = body.get("enabled_connectors")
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
            instructions is not None
            or workers is not None
            or default_worker is not None
            or card_present
            or connectors_present
        ):
            try:
                updated = set_project(
                    project_id,
                    instructions=instructions,
                    workers=tuple(workers) if isinstance(workers, list) else None,
                    default_worker=default_worker,
                    card_id=card_id if card_present else UNSET,
                    enabled_connectors=(
                        tuple(enabled_connectors) if connectors_present else None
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
        # every open project runtime so the next tool call honours it.
        if "permission_mode" in body:
            runtimes.apply_permission_mode(result["permission_mode"])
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
        return {
            "status": "ready",
            "platform": "windows",
            "isolation_method": "none",
            "setup_complete": True,
            "setup_issues": [],
            "supports_network_restriction": False,
            "supports_folder_access": False,
            "sandbox_username": None,
        }

    # Empty JSON stubs: the SPA calls these on mount or when a panel opens. A
    # wrong-shaped body (the SPA catch-all used to return index.html) makes
    # its JSON client log errors or blank the panel, so every one returns the
    # shape from web/src/types.ts. Real data arrives panel by panel.
    @app.get("/api/v2/agents/available")
    async def agents_available():
        return []

    @app.get("/api/v2/workbench/feed")
    async def workbench_feed():
        return {"rows": [], "recent": []}

    @app.get("/api/v2/workbench/{project_id}/session-asks")
    async def session_asks(project_id: str, session_id: str | None = None):
        _project(project_id)
        return {"asks": []}

    @app.get("/api/v2/sources")
    async def sources_list():
        return {"sources": [], "waiting": 0}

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
        return {"session_id": session_id, "agents": []}

    @app.get("/api/v2/agents/{project_id}/sub-agent-params")
    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/sub-agent-params")
    async def sub_agent_params(project_id: str, session_id: str | None = None):
        _project(project_id)
        return {"params": {}}

    # Queue panel reads the project's persistent tasks.json. The snapshot
    # reads disk, so keep it off the event loop.
    @app.get("/api/v2/projects/{project_id}/queue")
    async def project_queue(project_id: str):
        project = _project(project_id)
        try:
            return await asyncio.to_thread(queue_snapshot, project.root)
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
        store = TaskStore.load(project.root)
        try:
            task = await asyncio.to_thread(store.add, content, worker=agent)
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
    async def stop_queue(project_id: str):
        runner = queue_runners.get(project_id)
        if runner is None:
            return {"status": "idle"}
        return await asyncio.to_thread(runner.stop)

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

    @app.get("/api/v2/projects/{project_id}/files/history/status")
    async def files_history_status(project_id: str):
        _project(project_id)
        return {"status": "unavailable", "has_changes": False}

    @app.get("/api/v2/projects/{project_id}/context")
    async def project_context(project_id: str, fresh: int = 0):
        project = _project(project_id)
        return await asyncio.to_thread(project_context_payload, project)

    # ---- chat (3b-1: history, inject, streaming text, cancel, sessions) ----

    runtimes = RuntimeRegistry(ws_manager)
    queue_runners = QueueRunnerRegistry(ws_manager)

    @app.get("/api/v2/projects/{project_id}/sessions")
    async def list_project_sessions(project_id: str):
        project = _project(project_id)
        sessions_dir = Path(project.root).resolve() / SESSIONS_DIR
        runtime = runtimes.get(project_id)
        entries = []
        if sessions_dir.is_dir():
            files = sorted(
                sessions_dir.glob("*.jsonl"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            for path in files:
                session_id = path.stem
                status = "idle"
                if runtime is not None and runtime.session.session_id == session_id:
                    status = runtime.status
                entries.append({
                    "session_id": session_id,
                    "session_uuid": session_id,
                    "status": status,
                    "worker_running": False,
                    "last_terminal_event": (
                        runtime.last_terminal_event
                        if runtime is not None and runtime.session.session_id == session_id
                        else None
                    ),
                    "last_activity_at": datetime.fromtimestamp(
                        path.stat().st_mtime
                    ).isoformat(timespec="seconds"),
                    "name": session_title(path),
                    "pinned": False,
                    "origin": "chat",
                })
        return {"project_id": project_id, "sessions": entries}

    # Composer context ring: the last management call's prompt tokens against
    # the configured window. keeper has no persisted ledger, so a session the
    # live runtime does not own reports ``used: null`` (unmeasured) instead of
    # a confidently wrong number.
    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/context")
    async def session_context(project_id: str, session_id: str):
        _project(project_id)
        config = load_config()
        runtime = runtimes.get(project_id)
        used = None
        if runtime is not None and runtime.session.session_id == session_id:
            if runtime.loop._usage_tokens is not None:
                try:
                    used = int(runtime.loop._context_tokens())
                except Exception:
                    used = None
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
        runtime = runtimes.get(project_id)
        if runtime is not None and runtime.session.session_id == session_id:
            return {"session_id": session_id, **runtime.session.stats_view()}
        stats = await asyncio.to_thread(read_session_stats, project.root, session_id)
        if stats is None:
            return {"session_id": session_id, **empty_view()}
        return stats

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
        if not content:
            raise HTTPException(status_code=400, detail="content is required")
        project = _project(project_id)
        runtime = runtimes.get_or_create(project_id, project.root, project.card_id)
        return await runtime.send(
            content,
            nonce=body.get("nonce"),
            session_id=body.get("session_id"),
        )

    @app.post("/api/v2/agents/{project_id}/cancel")
    async def cancel_message(project_id: str):
        runtime = runtimes.get(project_id)
        if runtime is not None:
            runtime.cancel()
        return {"status": "cancelled"}

    @app.post("/api/v2/agents/{project_id}/compact")
    async def compact_session(project_id: str, request: Request):
        project = _project(project_id)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        runtime = runtimes.get_or_create(project_id, project.root, project.card_id)
        requested = body.get("session_id")
        if isinstance(requested, str) and requested:
            runtime.switch_session(requested)
            if runtime.session.session_id != requested:
                return {"status": "not_found"}
        return await runtime.compact_now()

    @app.post("/api/v2/agents/{project_id}/new-session")
    async def new_session(project_id: str, request: Request):
        project = _project(project_id)
        runtime = runtimes.get_or_create(project_id, project.root, project.card_id)
        session_id = runtime.new_session()
        return {"status": "ok", "session_id": session_id, "session_uuid": session_id}

    @app.get("/api/v2/agents/{project_id}/run-status")
    async def agent_run_status(project_id: str, session_id: str | None = None):
        _project(project_id)
        runtime = runtimes.get(project_id)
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
        sid = runtime.session.session_id
        return {
            "project_id": project_id,
            "status": runtime.status,
            "session_statuses": {sid: runtime.status},
            "current_holder_session_id": sid,
            "pending_count": 0,
            "last_terminal_event": runtime.last_terminal_event,
            "sub_agents_running": False,
        }

    # ---- approval cards (3b-2) ----

    @app.post("/api/v2/agents/{project_id}/approve")
    async def approve_tool_call(project_id: str, request: Request):
        body = await request.json()
        tool_call_id = body.get("tool_call_id")
        runtime = runtimes.get(project_id)
        if runtime is not None and runtime.approver.resolve(tool_call_id, True):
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
        runner = queue_runners.get(project_id)
        if runner is not None and runner.approver.resolve(tool_call_id, False):
            return {"status": "denied"}
        return {"status": "ignored"}

    @app.get("/api/v2/agents/{project_id}/pending-approval")
    async def pending_approval(project_id: str):
        _project(project_id)
        runtime = runtimes.get(project_id)
        if runtime is not None and runtime.approver.current is not None:
            return {"pending": True, **runtime.approver.current}
        runner = queue_runners.get(project_id)
        if runner is not None and runner.approver.current is not None:
            return {"pending": True, **runner.approver.current}
        return {"pending": False}

    @app.get("/api/v2/agents/{project_id}/pending")
    async def get_pending(project_id: str):
        _project(project_id)
        return {"holder": None, "pending": []}

    @app.get("/api/v2/projects/{project_id}/triggers")
    async def project_triggers(project_id: str):
        return []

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
    # Real Settings → Skills routes. Their empty/501 stubs were removed from
    # web/stubs_misc.py; from-project alone still answers 501 there.
    register_skills_routes(app)
    # Real Settings → Connectors routes (custom MCP servers over HTTP).
    register_connector_routes(app, runtimes)
    # Phone access through Tailscale (status + one-click `tailscale serve`).
    register_remote_access(app)
    register_project_stubs(app)
    register_settings_stubs(app)
    register_misc_stubs(app)

    attach_spa(app, str(spa_dir))

    return app