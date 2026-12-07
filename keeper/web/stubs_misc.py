# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Empty-shape stubs for deferred keeper web UI endpoints.

Covers the pricing / skills / onboarding / push / network / workbench / update /
blocked / files surfaces (inventory §7). Every read endpoint answers with the empty shape the SPA parses;
every action endpoint answers 501 so the UI shows "not supported in keeper"
rather than failing on the SPA catch-all's HTML.

Route order matters: static path segments are registered before dynamic ones.
"""

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

_NOT_SUPPORTED = {"detail": "not supported in keeper"}


def _not_supported() -> JSONResponse:
    return JSONResponse(status_code=501, content=_NOT_SUPPORTED)


def register_misc_stubs(app: FastAPI) -> None:
    """Register the remaining deferred UI endpoints on ``app``."""

    # --- pricing ---------------------------------------------------------
    @app.get("/api/v2/pricing")
    async def pricing_table():
        return {"override_path": "", "providers": {}}

    @app.put("/api/v2/pricing/overrides")
    async def pricing_overrides():
        return _not_supported()

    # --- skills ----------------------------------------------------------
    # The real global routes live in web/skills_routes.py. Only the
    # project→global copy stays deferred (project Skills is a later batch).
    @app.post("/api/v2/skills/from-project")
    async def skills_from_project():
        return _not_supported()

    # --- onboarding / push ----------------------------------------------
    @app.post("/api/v2/onboarding/import")
    async def onboarding_import():
        return _not_supported()

    @app.post("/api/v1/push/subscribe")
    async def push_subscribe():
        return _not_supported()

    # --- network / workbench --------------------------------------------
    # /api/v2/network/lan-url is gone: keeper no longer exposes the SPA on the
    # LAN. Remote phone access goes through Tailscale (web/remote_access.py).
    @app.post("/api/v2/workbench/checked")
    async def workbench_checked():
        return _not_supported()

    @app.post("/api/v2/workbench/route")
    async def workbench_route():
        return _not_supported()

    @app.post("/api/v2/workbench/{pid}/entries/{eid}/exit")
    async def workbench_entry_exit(pid: str, eid: str):
        return _not_supported()

    # --- blocked ---------------------------------------------------------
    @app.get("/api/v2/blocked")
    async def blocked_count():
        return {"blocked_count": 0, "blocked_sessions": []}

    # --- files -----------------------------------------------------------
    # Raw file read is outside keeper's served scope: answer JSON 404, never
    # let the SPA catch-all return HTML.
    @app.get("/api/v2/files/{file_id}")
    async def file_read(file_id: str):
        raise HTTPException(status_code=404, detail="file not found")

