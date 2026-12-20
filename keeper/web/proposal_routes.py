# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""外部 Agent 提议的 Web API：列出 / 查看 / 批准 / 拒绝。

批准是人在环的明确动作；实际执行复用 ``keeper.services``，与 CLI 的
``keeper proposal approve`` 走同一套校验。这里的路由只是把项目 id 解析成
项目根目录并把 ``ServiceError`` 映射成 HTTP 状态码。
"""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException, Request

from keeper import services
from keeper.projects import load_registry


def _http_error(exc: services.ServiceError) -> HTTPException:
    if exc.code == "not_found":
        return HTTPException(status_code=404, detail=str(exc))
    if exc.code in {"in_use", "discard_failed", "retry", "blocked"}:
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


def register_proposal_routes(app: FastAPI) -> None:
    def _project_root(project_id: str):
        project = load_registry().projects.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Project not found")
        return project.root

    @app.get("/api/v2/projects/{project_id}/proposals")
    async def list_proposals(
        project_id: str, status: str | None = None
    ):
        root = _project_root(project_id)
        try:
            items = await asyncio.to_thread(
                services.list_proposals, root, status
            )
        except services.ServiceError as exc:
            raise _http_error(exc) from exc
        return {"project_id": project_id, "proposals": items}

    @app.get("/api/v2/projects/{project_id}/proposals/{proposal_id}")
    async def get_proposal(project_id: str, proposal_id: str):
        root = _project_root(project_id)
        try:
            proposal = await asyncio.to_thread(
                services.get_proposal, root, proposal_id
            )
        except services.ServiceError as exc:
            raise _http_error(exc) from exc
        return proposal

    @app.post(
        "/api/v2/projects/{project_id}/proposals/{proposal_id}/approve"
    )
    async def approve_proposal(project_id: str, proposal_id: str):
        root = _project_root(project_id)
        try:
            proposal = await asyncio.to_thread(
                services.approve_proposal, root, proposal_id
            )
        except services.ServiceError as exc:
            raise _http_error(exc) from exc
        return proposal

    @app.post(
        "/api/v2/projects/{project_id}/proposals/{proposal_id}/reject"
    )
    async def reject_proposal(
        project_id: str, proposal_id: str, request: Request
    ):
        root = _project_root(project_id)
        body: dict = {}
        try:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            body = {}
        reason = body.get("reason", "")
        if not isinstance(reason, str):
            raise HTTPException(status_code=400, detail="reason must be a string")
        try:
            proposal = await asyncio.to_thread(
                services.reject_proposal, root, proposal_id, reason
            )
        except services.ServiceError as exc:
            raise _http_error(exc) from exc
        return proposal
