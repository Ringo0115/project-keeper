# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Empty stubs for settings / providers / connectors / credentials / pairing
and platform endpoints.

These cover the SPA surface that keeper does not implement yet (see
``docs/UI_PORT_INVENTORY_HTTP.md`` §3–§6). Read endpoints return the shape's
empty value so the UI renders; action endpoints answer 501.

Deliberately *not* registered here (owned by the sub-agent settings module):

- ``GET    /api/v2/settings/sub-agents``
- ``PUT    /api/v2/settings/sub-agents/{slug}/config``
- ``GET    /api/v2/settings/sub-agents/{slug}/locate-prompt``
- ``POST   /api/v2/settings/sub-agents/{slug}/locate/test``
- ``PUT    /api/v2/settings/sub-agents/{slug}/locate``
- ``DELETE /api/v2/settings/sub-agents/{slug}/locate``
- ``POST   /api/v2/settings/sub-agents/refresh``
"""

from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse

_NOT_SUPPORTED = {"detail": "not supported in keeper"}

router = APIRouter()


def _unsupported() -> JSONResponse:
    """Answer an action endpoint keeper cannot serve."""
    return JSONResponse(status_code=501, content=_NOT_SUPPORTED)


# ---------------------------------------------------------------------------
# §3 settings
# ---------------------------------------------------------------------------

# Sub-agent static/prefixed actions (install/login/...) before their dynamic
# tail segments.
@router.post("/api/v2/settings/sub-agents/{slug}/install")
async def settings_sub_agent_install(slug: str):
    return _unsupported()


@router.post("/api/v2/settings/sub-agents/{slug}/login")
async def settings_sub_agent_login(slug: str):
    return _unsupported()


@router.post("/api/v2/settings/sub-agents/{slug}/update")
async def settings_sub_agent_update(slug: str):
    return _unsupported()


@router.post("/api/v2/settings/sub-agents/{slug}/logout")
async def settings_sub_agent_logout(slug: str):
    return _unsupported()


@router.post("/api/v2/settings/sub-agents/{slug}/api-key")
async def settings_sub_agent_api_key(slug: str):
    return _unsupported()


@router.post("/api/v2/settings/sub-agents/{slug}/credential")
async def settings_sub_agent_credential_create(slug: str):
    return _unsupported()


@router.delete("/api/v2/settings/sub-agents/{slug}/credential/{key}")
async def settings_sub_agent_credential_delete(slug: str, key: str):
    return _unsupported()


@router.post("/api/v2/settings/sub-agents/{slug}/login-jobs/{jid}/input")
async def settings_sub_agent_login_job_input(slug: str, jid: str):
    return _unsupported()


# ---------------------------------------------------------------------------
# §5 connectors
# ---------------------------------------------------------------------------

@router.get("/api/v2/connectors")
async def connectors_list():
    # ConnectorListResponse (types.ts:505)
    return {"connectors": []}


@router.get("/api/v2/connectors/agents")
async def connectors_agents():
    # ConnectorAgentsResponse (types.ts:478)
    return {"agents": []}


@router.get("/api/v2/connectors/agent-held")
async def connectors_agent_held():
    # AgentHeldConnectorsResponse (types.ts:500)
    return {"agents": []}


@router.post("/api/v2/connectors/custom")
async def connectors_custom_create():
    return _unsupported()


@router.delete("/api/v2/connectors/custom/{cid}")
async def connectors_custom_delete(cid: str):
    return _unsupported()


@router.post("/api/v2/connectors/{cid}/connect")
async def connectors_connect(cid: str):
    return _unsupported()


@router.post("/api/v2/connectors/{cid}/disconnect")
async def connectors_disconnect(cid: str):
    return _unsupported()


@router.put("/api/v2/connectors/{cid}/access")
async def connectors_access(cid: str):
    return _unsupported()


# ---------------------------------------------------------------------------
# §6 credentials / pairing / platform
# ---------------------------------------------------------------------------

@router.get("/api/v2/credentials")
async def credentials_list():
    # Credential[] @ CredentialStore.tsx:10
    return []


@router.post("/api/v2/credentials")
async def credentials_create():
    return _unsupported()


@router.delete("/api/v2/credentials/{name}")
async def credentials_delete(name: str):
    return _unsupported()


@router.post("/api/v2/credentials/{name}/revoke")
async def credentials_revoke(name: str):
    return _unsupported()


@router.post("/api/v2/pairing/start")
async def pairing_start():
    return _unsupported()


@router.get("/api/v2/pairing/devices")
async def pairing_devices():
    # PairedDevice[] @ PairPhone.tsx:20
    return []


@router.delete("/api/v2/pairing/devices/{id}")
async def pairing_device_delete(id: str):
    return _unsupported()


# Platform: the static read siblings (folders, browse) are registered before
# any dynamic platform segment; there are none today, but keep statics first.
@router.post("/api/v2/platform/setup")
async def platform_setup():
    return _unsupported()


# Folder browsing (browse / folders / mkdir) is a real route set in
# ``keeper/web/platform.py``. Grant/revoke stay stubs: keeper has no sandbox.


def register_settings_stubs(app: FastAPI) -> None:
    """Attach the settings/providers/connectors/platform stub routes."""
    app.include_router(router)