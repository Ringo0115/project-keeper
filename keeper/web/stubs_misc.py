# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Empty-shape stubs for deferred keeper web UI endpoints.

Covers the pricing / skills / onboarding / push / network / workbench / update /
blocked / files surfaces (inventory §7) and the sources action / feedback
surfaces (§8). Every read endpoint answers with the empty shape the SPA parses;
every action endpoint answers 501 so the UI shows "not supported in keeper"
rather than failing on the SPA catch-all's HTML.

Route order matters: static path segments are registered before dynamic ones.
"""

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

_NOT_SUPPORTED = {"detail": "not supported in keeper"}


def _not_supported() -> JSONResponse:
    return JSONResponse(status_code=501, content=_NOT_SUPPORTED)


def _empty_source_detail(source_id: str = "") -> dict:
    """A ``SourceDetail`` (sources/types.ts:165) with empty values."""
    return {
        "id": source_id,
        "type": "",
        "family": "",
        "name": "",
        "display_name": "",
        "label": None,
        "on": False,
        "is_new": False,
        "registered_by": None,
        "status": "unavailable",
        "failure": None,
        "last_check_at": None,
        "waiting": 0,
        "held": 0,
        "catch_up": None,
        "created_at": "",
        "kinds": {},
        "account": None,
        "config": {},
        "secrets": {},
        "command": None,
        "instruction": "",
        "history": [],
        "history_more": False,
    }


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
    @app.get("/api/v2/skills")
    async def skills_global():
        return {"groups": []}

    @app.post("/api/v2/skills")
    async def skills_upload():
        return _not_supported()

    @app.put("/api/v2/skills/enabled")
    async def skills_enabled():
        return _not_supported()

    @app.post("/api/v2/skills/from-project")
    async def skills_from_project():
        return _not_supported()

    @app.delete("/api/v2/skills/{skill_id}")
    async def skills_delete(skill_id: str):
        return _not_supported()

    # --- onboarding / push ----------------------------------------------
    @app.post("/api/v2/onboarding/import")
    async def onboarding_import():
        return _not_supported()

    @app.post("/api/v1/push/subscribe")
    async def push_subscribe():
        return _not_supported()

    # --- network / workbench --------------------------------------------
    @app.get("/api/v2/network/lan-url")
    async def network_lan_url():
        return {"ip": ""}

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

    # --- sources: static paths before dynamic ones ----------------------
    @app.get("/api/v2/sources/catalog")
    async def sources_catalog():
        return {"platform": "", "types": []}

    @app.get("/api/v2/sources/accounts")
    async def sources_accounts(type: str | None = None):
        return {"accounts": []}

    @app.get("/api/v2/sources/qr/{qrid}")
    async def sources_qr_status(qrid: str):
        return {"qr_id": qrid, "state": "expired", "label": None}

    @app.post("/api/v2/sources")
    async def sources_create():
        return _not_supported()

    @app.post("/api/v2/sources/open-settings")
    async def sources_open_settings():
        return _not_supported()

    @app.post("/api/v2/sources/qr")
    async def sources_qr_start():
        return _not_supported()

    @app.post("/api/v2/sources/choices")
    async def sources_choices():
        return _not_supported()

    # --- sources: dynamic paths -----------------------------------------
    @app.get("/api/v2/sources/{source_id}")
    async def sources_detail(source_id: str):
        return _empty_source_detail(source_id)

    @app.patch("/api/v2/sources/{source_id}")
    async def sources_update(source_id: str):
        return _not_supported()

    @app.delete("/api/v2/sources/{source_id}")
    async def sources_delete(source_id: str):
        return _not_supported()

    @app.post("/api/v2/sources/{source_id}/check")
    async def sources_check(source_id: str):
        return _not_supported()

    @app.post("/api/v2/sources/{source_id}/reconnect")
    async def sources_reconnect(source_id: str):
        return _not_supported()

    @app.post("/api/v2/sources/{source_id}/catch-up")
    async def sources_catch_up(source_id: str):
        return _not_supported()

    @app.post("/api/v2/sources/{source_id}/dismiss-held")
    async def sources_dismiss_held(source_id: str):
        return _not_supported()

    @app.post("/api/v2/sources/{source_id}/arrivals/{aid}/route")
    async def sources_arrival_route(source_id: str, aid: str):
        return _not_supported()

    @app.post("/api/v2/sources/{source_id}/reveal")
    async def sources_reveal(source_id: str):
        return _not_supported()

