# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Real routes behind the file-history UI (``/files/history/*``).

The React client was ported from Orbital and already speaks this contract
(``web/src/hooks/useFileHistory.ts`` and ``web/src/types.ts``); this module only
adapts HTTP to ``keeper.history``. The service is process-wide and may be absent
in tests, in which case every read answers the documented ``unavailable`` shape
rather than a 500.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from keeper.history import active as history_service
from keeper.history.service import HistoryBusy, HistoryUnavailable
from keeper.web.net_guard import require_local

UNAVAILABLE = {
    "status": "unavailable",
    "reason": "file_history_disabled",
    "has_changes": False,
}


class RestoreRequest(BaseModel):
    items: list[dict]
    session_id: str | None = None
    from_ts: str | None = None


class NameRequest(BaseModel):
    path: str
    sha: str
    name: str | None = None


def _empty_list(path: str) -> dict:
    return {
        "path": path,
        "status": "unavailable",
        "reason": "file_history_disabled",
        "whole_file_only": False,
        "versions": [],
        "skipped_reason": None,
    }


def _empty_turn(session_id: str, from_ts: str, to_ts: str | None) -> dict:
    return {
        "status": "unavailable",
        "reason": "file_history_disabled",
        "session_id": session_id,
        "from_ts": from_ts,
        "to_ts": to_ts,
        "files": [],
        "no_history": 0,
    }


def register_history_routes(app: FastAPI) -> None:
    @app.get("/api/v2/projects/{project_id}/files/history/status")
    async def files_history_status(project_id: str):
        service = history_service()
        if service is None:
            return UNAVAILABLE
        return service.status(project_id)

    @app.get("/api/v2/projects/{project_id}/files/history")
    async def files_history_list(project_id: str, path: str = ""):
        service = history_service()
        if service is None:
            return _empty_list(path)
        try:
            return service.versions(project_id, path)
        except HistoryUnavailable as exc:
            return {**_empty_list(path), "reason": str(exc)}

    @app.get("/api/v2/projects/{project_id}/files/history/view")
    async def files_history_view(
        project_id: str,
        path: str = "",
        version: int = 0,
        from_version: int | None = None,
    ):
        service = history_service()
        if service is None:
            raise HTTPException(status_code=503, detail="file_history_disabled")
        try:
            view = service.view(project_id, path, version, from_version)
        except HistoryUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if view is None:
            raise HTTPException(status_code=404, detail="version_not_found")
        return view

    @app.get("/api/v2/projects/{project_id}/files/history/turn")
    async def files_history_turn(
        project_id: str,
        session_id: str = "",
        from_ts: str = "",
        to_ts: str | None = None,
    ):
        service = history_service()
        if service is None:
            return _empty_turn(session_id, from_ts, to_ts)
        try:
            return service.turn(project_id, session_id, from_ts, to_ts)
        except HistoryUnavailable as exc:
            return {**_empty_turn(session_id, from_ts, to_ts), "reason": str(exc)}

    @app.get("/api/v2/projects/{project_id}/files/history/at")
    async def files_history_at(
        project_id: str,
        session_id: str | None = None,
        at: str = "",
        mode: str = "before",
        role: str | None = None,
    ):
        """What a rewind to *at* would change (preview; no writes)."""
        service = history_service()
        if service is None:
            return _empty_turn(session_id or "", at, None)
        if mode not in ("before", "through"):
            raise HTTPException(status_code=422, detail="invalid mode")
        try:
            return service.at(
                project_id, session_id=session_id, at=at, mode=mode, role=role
            )
        except HistoryUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v2/projects/{project_id}/files/history/restore")
    async def files_history_restore(
        project_id: str, req: RestoreRequest, request: Request
    ):
        require_local(request)
        service = history_service()
        if service is None:
            raise HTTPException(status_code=503, detail="file_history_disabled")
        try:
            results = service.restore(
                project_id, req.items,
                session_id=req.session_id, from_ts=req.from_ts,
            )
        except HistoryBusy as exc:
            raise HTTPException(status_code=409, detail="session_running") from exc
        except HistoryUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"results": results}

    @app.post("/api/v2/projects/{project_id}/files/history/name")
    async def files_history_name(
        project_id: str, req: NameRequest, request: Request
    ):
        require_local(request)
        service = history_service()
        if service is None:
            raise HTTPException(status_code=503, detail="file_history_disabled")
        if not req.sha:
            raise HTTPException(status_code=422, detail="sha required")
        try:
            return service.set_name(project_id, req.path, req.sha, req.name or "")
        except HistoryUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
