# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Settings → Connectors: keep keeper's custom MCP servers over HTTP.

Replaces the empty stubs keeper shipped while porting the SPA:

    GET    /api/v2/connectors                     custom server cards
    GET    /api/v2/connectors/agents              agents that can mount one
    POST   /api/v2/connectors/custom              add a server (name + URL)
    DELETE /api/v2/connectors/custom/{cid}        remove a custom server
    POST   /api/v2/connectors/{cid}/connect       probe it, cache tools/list
    POST   /api/v2/connectors/{cid}/disconnect    drop the cached connection
    PUT    /api/v2/connectors/{cid}/access        who may use it

Wire shapes follow ``web/src/types.ts`` (Connector, ConnectorListResponse,
ConnectorAgentsResponse). A connector becomes usable per project only after it
is connected here and switched on in that project's settings
(``enabled_connectors``); the manager loop then sees its tools as
``mcp__<connector>__<tool>`` (``keeper/mcp_connectors.py``).

Probing does real network I/O, so every MCP call is pushed to a worker thread;
the FastAPI event loop never blocks on a remote server.
"""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from keeper import mcp_connectors as mcp

#: keeper's only mountable agent today: the built-in manager loop. External
#: workers (Claude Code / Codex / pi) get their MCP servers from their own CLI
#: configuration; keeper does not mount connectors into them.
_MANAGER_AGENT = {
    "id": "keeper",
    "name": "keeper",
    "kind": "manager",
    "installed": True,
    "supported": True,
    "reason": None,
}


class CustomConnectorRequest(BaseModel):
    """Body of ``POST /api/v2/connectors/custom`` (the SPA's add form).

    ``url`` is required for the two HTTP transports and ignored for ``stdio``;
    a stdio entry supplies ``command`` / ``args`` / ``env`` / ``cwd`` instead.
    ``headers`` are static request headers for an HTTP server (an API key or
    tenant header) and are never echoed back with their values.
    """

    name: str
    url: str = ""
    auth_type: str = "none"
    transport: str = "streamable-http"
    command: str = ""
    args: list[str] = []
    env: dict[str, str] = {}
    cwd: str | None = None
    headers: dict[str, str] = {}


class AccessRequest(BaseModel):
    """Body of ``PUT /api/v2/connectors/{id}/access``."""

    mode: str
    agents: list[str] = []


def _serialize(connector: mcp.MCPConnector) -> dict:
    """One card, flattened the way ``Connector`` in types.ts expects."""
    return {
        "id": connector.id,
        "name": connector.name,
        "icon": mcp.CONNECTOR_ICON,
        "auth_provider": connector.id,
        "auth_type": connector.auth_type,
        "server_url": connector.url or None,
        "transport": connector.transport,
        "command": connector.command,
        "args": list(connector.args),
        "cwd": connector.cwd,
        # Names only: the values are secrets (an API key), and the card has no
        # editor that would need them back.
        "header_names": sorted(connector.headers),
        "env_names": sorted(connector.env),
        "oauth_scopes": [],
        "tool_overrides": dict(connector.tool_overrides),
        "featured": False,
        "status": "available",
        "connected": connector.connected,
        "account": None,
        "enabled_error": connector.last_error,
        "access": {
            "mode": connector.access.get("mode", "all"),
            "agents": list(connector.access.get("agents", [])),
        },
    }


def _not_found(connector_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"unknown connector: {connector_id}")


def register_connector_routes(app: FastAPI, runtimes=None) -> None:
    """Register the real connector routes on ``app``.

    ``runtimes`` (``RuntimeRegistry``) is optional so unit tests can build the
    routes without a WebSocket manager; when present, a connect / disconnect /
    remove / access change refreshes the live sessions' tool registries.
    """

    def _changed() -> None:
        if runtimes is not None:
            runtimes.rebuild_registries()

    @app.get("/api/v2/connectors")
    async def list_connectors():
        connectors = await asyncio.to_thread(mcp.load_connectors)
        return {"connectors": [_serialize(connector) for connector in connectors]}

    @app.get("/api/v2/connectors/agents")
    async def list_connector_agents():
        return {"agents": [dict(_MANAGER_AGENT)]}

    @app.get("/api/v2/connectors/agent-held")
    async def list_agent_held_connectors():
        """The MCP servers a pinned Claude/Codex session reported as its own.

        Read-only and names-only: the agent keeps its credentials; keeper just
        shows what exists (``keeper/agent_connectors.py``).
        """
        from keeper import agent_connectors

        rows = []
        for agent in agent_connectors.known_agents():
            row = agent_connectors.roster(agent)
            if row is not None:
                rows.append(row)
        return {"agents": rows}

    @app.post("/api/v2/connectors/custom")
    async def add_custom_connector(body: CustomConnectorRequest):
        try:
            connector = await asyncio.to_thread(
                lambda: mcp.add_custom(
                    body.name,
                    body.url,
                    body.auth_type,
                    transport=body.transport,
                    command=body.command,
                    args=body.args,
                    env=body.env,
                    cwd=body.cwd,
                    headers=body.headers,
                )
            )
        except mcp.ConnectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _changed()
        return _serialize(connector)

    @app.delete("/api/v2/connectors/custom/{connector_id}")
    async def remove_custom_connector(connector_id: str):
        if not connector_id.startswith("custom-"):
            raise HTTPException(status_code=400, detail="not a custom connector")
        removed = await asyncio.to_thread(mcp.remove_connector, connector_id)
        if not removed:
            raise _not_found(connector_id)
        _changed()
        return {"deleted": connector_id}

    @app.post("/api/v2/connectors/{connector_id}/connect")
    async def connect_connector(connector_id: str):
        try:
            await asyncio.to_thread(mcp.probe_and_record, connector_id)
        except mcp.ConnectorError as exc:
            detail = str(exc)
            status = 404 if detail.startswith("unknown connector") else 502
            raise HTTPException(status_code=status, detail=detail) from exc
        _changed()
        connector = await asyncio.to_thread(mcp.get_connector, connector_id)
        if connector is None:
            raise _not_found(connector_id)
        return _serialize(connector)

    @app.post("/api/v2/connectors/{connector_id}/disconnect")
    async def disconnect_connector(connector_id: str):
        try:
            connector = await asyncio.to_thread(mcp.disconnect, connector_id)
        except mcp.ConnectorError as exc:
            raise _not_found(connector_id) from exc
        _changed()
        return _serialize(connector)

    @app.put("/api/v2/connectors/{connector_id}/access")
    async def set_connector_access(connector_id: str, body: AccessRequest):
        try:
            connector = await asyncio.to_thread(
                mcp.set_access, connector_id, body.mode, body.agents
            )
        except mcp.ConnectorError as exc:
            if "unknown connector" in str(exc):
                raise _not_found(connector_id) from exc
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _changed()
        return {
            "id": connector.id,
            "access": {
                "mode": connector.access.get("mode", "all"),
                "agents": list(connector.access.get("agents", [])),
            },
        }
