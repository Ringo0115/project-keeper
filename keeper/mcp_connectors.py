# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""MCP connector client (Settings → Connectors).

keeper's connectors are user-added MCP servers. Three transports are supported:

* ``streamable-http`` (default) — the current remote MCP transport.
* ``sse`` — the older HTTP+SSE remote transport, kept for servers that never
  moved to Streamable HTTP.
* ``stdio`` — a local server spawned as a subprocess (``command`` + ``args`` +
  ``env`` + ``cwd``), the shape most npx/uvx MCP servers ship in.

This module owns three things:

* ``keeper_home()/mcp_connectors.json`` — the custom servers, their last probe
  (connected flag, tool list, error) and per-connector agent access.
* A lazily started background event loop that runs the MCP SDK's async
  transports. keeper's ``Tool.execute`` is synchronous and runs in a worker
  thread, so a call hops onto that loop and blocks the tool thread until the
  server answers.
* ``MCPTool`` shims: every cached remote tool becomes a keeper ``Tool`` named
  ``mcp__<connector-id>__<tool>``. Risk follows the server's MCP
  ``readOnlyHint`` annotation and fails closed to ``external``, so keeper's
  approval layer asks before every remote write.

Authentication: ``none`` (optionally with static headers, e.g. an API key),
or ``oauth2``. OAuth uses the MCP SDK's OAuth 2.1 client (protected-resource
and authorization-server discovery, dynamic client registration, PKCE) with a
loopback callback listener; tokens live in ``keeper_home()/mcp_oauth.json``
(0600 on POSIX). The blocking Connect request the settings SPA already makes
is exactly the right shape for that browser flow.

The shape follows Orbital's ``agent_os/connectors/{manager,reflection,oauth}.py``
(design only — no code copied).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
import webbrowser
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlparse

from keeper.atomic_write import atomic_write_text
from keeper.projects import RegistryError, keeper_home, load_registry
from keeper.tools.base import Tool, ToolResult, error

FILE_NAME = "mcp_connectors.json"
OAUTH_FILE_NAME = "mcp_oauth.json"
VERSION = 1

#: How a connector reaches its server. ``stdio`` is local (no URL); the two
#: HTTP transports are remote. Unknown values fall back to the default so a
#: hand-edited file never makes the whole store unreadable.
TRANSPORTS = ("streamable-http", "sse", "stdio")
DEFAULT_TRANSPORT = "streamable-http"
REMOTE_TRANSPORTS = frozenset({"streamable-http", "sse"})

AUTH_TYPES = {"none", "oauth2"}
ACCESS_MODES = ("all", "selected")
DEFAULT_ACCESS = {"mode": "all", "agents": []}

#: Remote servers are network-bound; these are upper bounds for one probe or
#: one tool call. The MCP SDK keeps its own HTTP timeouts too. An OAuth connect
#: adds a browser round-trip, so it gets the SPA's already-modelled budget.
PROBE_TIMEOUT_SECONDS = 30.0
AUTH_TIMEOUT_SECONDS = 300.0
CALL_TIMEOUT_SECONDS = 60.0

#: OpenAI / Anthropic function names allow ``[A-Za-z0-9_-]{1,64}``.
MAX_TOOL_NAME = 64
_INVALID_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")

CONNECTOR_ICON = "🔌"


class ConnectorError(RuntimeError):
    """A connector lifecycle / probe problem, with a message fit for the card."""


# ---------------------------------------------------------------------------
# Stored shape
# ---------------------------------------------------------------------------


@dataclass
class MCPConnector:
    id: str
    name: str
    url: str = ""
    auth_type: str = "none"
    transport: str = DEFAULT_TRANSPORT
    #: stdio only. ``env`` is merged over the SDK's safe inherited environment.
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    #: Static request headers for the two HTTP transports (an API key, a
    #: tenant header). Never sent to a stdio server.
    headers: dict[str, str] = field(default_factory=dict)
    connected: bool = False
    last_error: str | None = None
    #: Cached output of ``tools/list``: ``{name, description, input_schema,
    #: read_only}``. A tool call still opens a fresh session, so a stale cache
    #: can only mislabel tools, never route a call to the wrong server.
    tools: list[dict] = field(default_factory=list)
    tool_overrides: dict[str, str] = field(default_factory=dict)
    access: dict = field(default_factory=lambda: {
        "mode": DEFAULT_ACCESS["mode"], "agents": list(DEFAULT_ACCESS["agents"])})

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "auth_type": self.auth_type,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "cwd": self.cwd,
            "headers": dict(self.headers),
            "connected": self.connected,
            "last_error": self.last_error,
            "tools": [dict(t) for t in self.tools],
            "tool_overrides": dict(self.tool_overrides),
            "access": {
                "mode": self.access.get("mode", "all"),
                "agents": list(self.access.get("agents", [])),
            },
        }

    @classmethod
    def from_dict(cls, data: Any) -> "MCPConnector":
        if not isinstance(data, dict):
            raise ValueError("connector entry is not an object")
        cid = data.get("id")
        name = data.get("name")
        if not isinstance(cid, str) or not cid:
            raise ValueError("connector id is missing")
        if not isinstance(name, str) or not name:
            raise ValueError(f"connector {cid} name is missing")
        transport = data.get("transport", DEFAULT_TRANSPORT)
        if transport not in TRANSPORTS:
            transport = DEFAULT_TRANSPORT
        url = data.get("url")
        command = data.get("command")
        url = url if isinstance(url, str) else ""
        command = command if isinstance(command, str) else ""
        if transport == "stdio":
            if not command:
                raise ValueError(f"connector {cid} command is missing")
        elif not url:
            raise ValueError(f"connector {cid} url is missing")
        auth_type = data.get("auth_type", "none")
        if auth_type not in AUTH_TYPES:
            raise ValueError(f"connector {cid} auth_type is invalid")
        if transport == "stdio" and auth_type != "none":
            # A local process authenticates through its environment; keeper's
            # browser OAuth flow only applies to an HTTP endpoint.
            auth_type = "none"
        raw_tools = data.get("tools")
        tools = _clean_tools(raw_tools if isinstance(raw_tools, list) else [])
        overrides = data.get("tool_overrides")
        tool_overrides = {
            str(k): str(v) for k, v in overrides.items()
            if isinstance(k, str) and v in ("read", "write")
        } if isinstance(overrides, dict) else {}
        access = data.get("access")
        mode = access.get("mode") if isinstance(access, dict) else None
        agents = access.get("agents") if isinstance(access, dict) else None
        if mode not in ACCESS_MODES:
            mode = "all"
        agents = [a for a in (agents if isinstance(agents, list) else []) if isinstance(a, str) and a]
        return cls(
            id=cid,
            name=name,
            url=url,
            auth_type=auth_type,
            transport=transport,
            command=command,
            args=_clean_str_list(data.get("args")),
            env=_clean_str_map(data.get("env")),
            cwd=data.get("cwd") if isinstance(data.get("cwd"), str) and data.get("cwd") else None,
            headers=_clean_str_map(data.get("headers")),
            connected=bool(data.get("connected", False)),
            last_error=data.get("last_error") if isinstance(data.get("last_error"), str) else None,
            tools=tools,
            tool_overrides=tool_overrides,
            access={"mode": mode, "agents": agents},
        )


def _clean_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, str)]


def _clean_str_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in raw.items()
        if isinstance(key, str) and key and isinstance(value, str)
    }


def _clean_tools(raw: Iterable[Any]) -> list[dict]:
    tools: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name or name in seen:
            continue
        schema = item.get("input_schema")
        tools.append({
            "name": name,
            "description": item.get("description") if isinstance(item.get("description"), str) else "",
            "input_schema": schema if isinstance(schema, dict) else {"type": "object", "properties": {}},
            "read_only": item.get("read_only") is True,
        })
        seen.add(name)
    return tools


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

_LOCK = threading.RLock()


def _path() -> Path:
    return keeper_home() / FILE_NAME


def load_connectors() -> list[MCPConnector]:
    """Read the store; a missing or damaged entry/file reads as empty.

    A hand-edited bad entry is skipped rather than taking the whole file down,
    and the next save writes the cleaned shape back.
    """
    path = _path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return []
    entries = data.get("servers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    out: list[MCPConnector] = []
    seen: set[str] = set()
    for entry in entries:
        try:
            connector = MCPConnector.from_dict(entry)
        except ValueError:
            continue
        if connector.id in seen:
            continue
        seen.add(connector.id)
        out.append(connector)
    return out


def _save(connectors: list[MCPConnector]) -> None:
    payload = {
        "version": VERSION,
        "servers": [connector.to_dict() for connector in connectors],
    }
    path = _path()
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    # The store may hold static headers / stdio env values (API keys).
    if os.name != "nt":
        with suppress(OSError):
            os.chmod(path, 0o600)


def _write(mutate: Callable[[list[MCPConnector]], Any]) -> Any:
    """Read-modify-write the store under one lock (routes run on threads)."""
    with _LOCK:
        connectors = load_connectors()
        result = mutate(connectors)
        _save(connectors)
        return result


def get_connector(connector_id: str) -> MCPConnector | None:
    with _LOCK:
        for connector in load_connectors():
            if connector.id == connector_id:
                return connector
    return None


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug


def validate_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConnectorError("server URL must be an http(s)://host[/path] address")


def add_custom(
    name: str,
    url: str = "",
    auth_type: str = "none",
    *,
    transport: str = DEFAULT_TRANSPORT,
    command: str = "",
    args: Iterable[str] | None = None,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    headers: dict[str, str] | None = None,
) -> MCPConnector:
    """Register a Tier-0 custom server. It starts disconnected; Connect probes.

    ``transport`` picks the shape: a remote URL (Streamable HTTP / SSE) or a
    local stdio command. The keyword arguments keep the old
    ``add_custom(name, url, auth_type)`` call sites working.
    """
    name = (name or "").strip()
    url = (url or "").strip()
    command = (command or "").strip()
    if not name:
        raise ConnectorError("connector name is required")
    if transport not in TRANSPORTS:
        raise ConnectorError(f"unsupported transport {transport!r}")
    if auth_type not in AUTH_TYPES:
        raise ConnectorError(f"unsupported auth_type {auth_type!r}")

    cleaned_args = _clean_str_list(list(args or ()))
    cleaned_env = _clean_str_map(env)
    cleaned_headers = _clean_str_map(headers)
    clean_cwd = (cwd or "").strip() or None

    if transport == "stdio":
        if not command:
            raise ConnectorError("local stdio servers need a command")
        if auth_type != "none":
            raise ConnectorError(
                "stdio servers do not use keeper's OAuth flow; "
                "pass credentials through their environment instead")
        url = ""
        cleaned_headers = {}
    else:
        validate_url(url)
        command = ""
        cleaned_args = []
        cleaned_env = {}
        clean_cwd = None

    slug = slugify(name)
    if not slug:
        raise ConnectorError("connector name must contain at least one letter or digit")
    cid = f"custom-{slug}"

    def mutate(connectors: list[MCPConnector]) -> MCPConnector:
        if any(c.id == cid for c in connectors):
            raise ConnectorError(f"connector {cid} already exists")
        connector = MCPConnector(
            id=cid,
            name=name,
            url=url,
            auth_type=auth_type,
            transport=transport,
            command=command,
            args=cleaned_args,
            env=cleaned_env,
            cwd=clean_cwd,
            headers=cleaned_headers,
        )
        connectors.append(connector)
        return connector

    return _write(mutate)


def remove_connector(connector_id: str) -> bool:
    def mutate(connectors: list[MCPConnector]) -> bool:
        for index, connector in enumerate(connectors):
            if connector.id == connector_id:
                del connectors[index]
                return True
        return False

    removed = _write(mutate)
    if removed:
        clear_oauth(connector_id)
    return removed


def _update(connector_id: str, update: Callable[[MCPConnector], None]) -> MCPConnector:
    def mutate(connectors: list[MCPConnector]) -> MCPConnector:
        for connector in connectors:
            if connector.id == connector_id:
                update(connector)
                return connector
        raise ConnectorError(f"unknown connector: {connector_id}")

    return _write(mutate)


def record_success(connector_id: str, tools: list[dict]) -> MCPConnector:
    def update(connector: MCPConnector) -> None:
        connector.connected = True
        connector.last_error = None
        connector.tools = _clean_tools(tools)

    return _update(connector_id, update)


def record_failure(connector_id: str, message: str) -> MCPConnector:
    def update(connector: MCPConnector) -> None:
        connector.connected = False
        connector.last_error = message[:500]
        connector.tools = []

    return _update(connector_id, update)


def disconnect(connector_id: str) -> MCPConnector:
    def update(connector: MCPConnector) -> None:
        connector.connected = False
        connector.last_error = None
        connector.tools = []

    connector = _update(connector_id, update)
    clear_oauth(connector_id)
    return connector


def set_access(connector_id: str, mode: str, agents: Iterable[str]) -> MCPConnector:
    if mode not in ACCESS_MODES:
        raise ConnectorError(f"access mode must be one of {ACCESS_MODES}")
    cleaned: list[str] = []
    for agent in agents or ():
        if isinstance(agent, str) and agent and agent not in cleaned:
            cleaned.append(agent)

    def update(connector: MCPConnector) -> None:
        connector.access = {"mode": mode, "agents": cleaned}

    return _update(connector_id, update)


def allows(connector: MCPConnector, agent_id: str) -> bool:
    if connector.access.get("mode") != "selected":
        return True
    return agent_id in connector.access.get("agents", [])


# ---------------------------------------------------------------------------
# OAuth 2.1 (MCP SDK) — token store + loopback callback
# ---------------------------------------------------------------------------

_OAUTH_LOCK = threading.RLock()


def _oauth_path() -> Path:
    return keeper_home() / OAUTH_FILE_NAME


def _load_oauth() -> dict:
    """``{connector_id: {"tokens": ..., "client_info": ...}}``; damaged = {}."""
    try:
        raw = _oauth_path().read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    servers = data.get("servers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {
        cid: entry for cid, entry in servers.items()
        if isinstance(cid, str) and isinstance(entry, dict)
    }


def _save_oauth(servers: dict) -> None:
    path = _oauth_path()
    atomic_write_text(
        path,
        json.dumps({"version": VERSION, "servers": servers},
                   ensure_ascii=False, indent=2) + "\n",
    )
    if os.name != "nt":
        with suppress(OSError):
            os.chmod(path, 0o600)


def clear_oauth(connector_id: str) -> None:
    """Drop one connector's tokens and registered client (disconnect/remove)."""
    with _OAUTH_LOCK:
        servers = _load_oauth()
        if connector_id in servers:
            del servers[connector_id]
            _save_oauth(servers)


class _TokenStore:
    """The MCP SDK ``TokenStorage`` protocol over keeper's JSON file."""

    def __init__(self, connector_id: str) -> None:
        self.connector_id = connector_id

    def _entry(self) -> dict:
        with _OAUTH_LOCK:
            entry = _load_oauth().get(self.connector_id)
        return dict(entry) if isinstance(entry, dict) else {}

    def _put(self, key: str, value: dict) -> None:
        with _OAUTH_LOCK:
            servers = _load_oauth()
            entry = servers.get(self.connector_id)
            entry = dict(entry) if isinstance(entry, dict) else {}
            entry[key] = value
            servers[self.connector_id] = entry
            _save_oauth(servers)

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        raw = self._entry().get("tokens")
        if not isinstance(raw, dict):
            return None
        try:
            return OAuthToken.model_validate(raw)
        except Exception:  # noqa: BLE001 — a stale token reads as no token
            return None

    async def set_tokens(self, tokens) -> None:
        self._put("tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        raw = self._entry().get("client_info")
        if not isinstance(raw, dict):
            return None
        try:
            return OAuthClientInformationFull.model_validate(raw)
        except Exception:  # noqa: BLE001
            return None

    async def set_client_info(self, client_info) -> None:
        self._put(
            "client_info",
            client_info.model_dump(mode="json", exclude_none=True))


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    """One ``GET /callback`` from the browser, handed to the waiting flow."""

    loopback: "_OAuthLoopback"

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's name
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        query = parse_qs(parsed.query)
        error = (query.get("error") or [None])[0]
        code = (query.get("code") or [None])[0]
        state = (query.get("state") or [None])[0]
        iss = (query.get("iss") or [None])[0]
        if error:
            self.loopback.fail(f"authorization failed: {error}")
            heading, detail = "Authorization failed", error
        elif not code:
            self.loopback.fail("authorization returned no code")
            heading, detail = "Authorization failed", "no authorization code"
        else:
            self.loopback.resolve(code, state, iss)
            heading, detail = "keeper is authorized", "You can close this tab."
        body = (
            "<!doctype html><meta charset='utf-8'>"
            f"<title>{heading}</title>"
            "<body style='font-family:system-ui;padding:2rem'>"
            f"<h1>{heading}</h1><p>{detail}</p></body>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _OAuthLoopback:
    """A one-shot ``127.0.0.1`` callback listener for the browser flow.

    The MCP SDK's OAuth client asks keeper to open a URL and then to return
    the authorization code. Starting the listener first fixes the redirect
    URI that goes into dynamic client registration.
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._future: asyncio.Future | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.redirect_uri = ""

    def open(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._future = self._loop.create_future()
        handler = type(
            "_BoundOAuthCallbackHandler", (_OAuthCallbackHandler,),
            {"loopback": self},
        )
        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        except OSError as exc:
            raise ConnectorError(
                f"cannot start the OAuth callback listener: {exc}") from exc
        self._server.daemon_threads = True
        port = self._server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{port}/callback"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="keeper-mcp-oauth",
            daemon=True,
        )
        self._thread.start()

    def _settle(self, kind: str, value: Any) -> None:
        loop, future = self._loop, self._future
        if loop is None or future is None or future.done():
            return

        def apply() -> None:
            if future.done():
                return
            if kind == "ok":
                future.set_result(value)
            else:
                future.set_exception(ConnectorError(value))

        loop.call_soon_threadsafe(apply)

    def resolve(self, code: str, state: str | None, iss: str | None) -> None:
        self._settle("ok", (code, state, iss))

    def fail(self, message: str) -> None:
        self._settle("error", message)

    async def redirect(self, url: str) -> None:
        await asyncio.to_thread(webbrowser.open, url)

    async def wait(self):
        from mcp.client.auth import AuthorizationCodeResult

        if self._future is None:
            raise ConnectorError("OAuth callback listener was not started")
        try:
            code, state, iss = await asyncio.wait_for(
                asyncio.shield(self._future), AUTH_TIMEOUT_SECONDS)
        except TimeoutError:
            raise ConnectorError(
                "timed out waiting for browser authorization") from None
        return AuthorizationCodeResult(code=code, state=state, iss=iss)

    def close(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            with suppress(OSError):
                server.shutdown()
            with suppress(OSError):
                server.server_close()


def _oauth_provider(connector: MCPConnector, loopback: _OAuthLoopback | None):
    """The SDK's OAuth client, backed by keeper's token file.

    Without a live ``loopback`` (tool calls after Connect) the provider still
    uses stored tokens and can refresh them; a server demanding a fresh
    browser grant instead surfaces a card-sized error.
    """
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata

    redirect_uri = (
        loopback.redirect_uri if loopback is not None
        else "http://127.0.0.1:33418/callback"
    )
    metadata = OAuthClientMetadata(
        client_name="keeper",
        redirect_uris=[redirect_uri],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )

    async def redirect_handler(url: str) -> None:
        if loopback is None:
            raise ConnectorError(
                "MCP server needs authorization; connect it again in "
                "Settings → Connectors")
        await loopback.redirect(url)

    async def callback_handler():
        if loopback is None:
            raise ConnectorError(
                "MCP server needs authorization; connect it again in "
                "Settings → Connectors")
        return await loopback.wait()

    return OAuthClientProvider(
        connector.url,
        metadata,
        _TokenStore(connector.id),
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )


# ---------------------------------------------------------------------------
# MCP transport (async) + the bridge keeper's sync Tool layer uses
# ---------------------------------------------------------------------------


def _describe_error(exc: BaseException) -> str:
    """A short, card-sized message; anyio wraps transport failures in groups."""
    messages: list[str] = []
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop(0)
        if isinstance(current, BaseExceptionGroup):
            stack[0:0] = list(current.exceptions)
            continue
        text = str(current).strip()
        messages.append(f"{type(current).__name__}: {text}" if text else type(current).__name__)
    joined = "; ".join(messages) or type(exc).__name__
    return joined[:500]


def _tool_info(tool: Any) -> dict:
    annotations = getattr(tool, "annotations", None)
    read_only = getattr(annotations, "read_only_hint", None) if annotations is not None else None
    if read_only is None and annotations is not None:
        read_only = getattr(annotations, "readOnlyHint", None)
    schema = getattr(tool, "input_schema", None)
    if not isinstance(schema, dict):
        schema = getattr(tool, "inputSchema", None)
    return {
        "name": getattr(tool, "name", ""),
        "description": getattr(tool, "description", "") or "",
        "input_schema": schema if isinstance(schema, dict) else {"type": "object", "properties": {}},
        "read_only": read_only is True,
    }


@asynccontextmanager
async def _open_session(connector: MCPConnector, loopback: "_OAuthLoopback | None" = None):
    """Open one initialized MCP session; the context owns the transport.

    Imports live here so keeper still starts (and every non-MCP feature still
    works) when the optional SDK is missing or fails to load.
    """
    from mcp import ClientSession

    if connector.transport == "stdio":
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=connector.command,
            args=list(connector.args),
            env=dict(connector.env) or None,
            cwd=connector.cwd,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
        return

    auth = _oauth_provider(connector, loopback) if connector.auth_type == "oauth2" else None
    headers = dict(connector.headers) or None

    if connector.transport == "sse":
        from mcp.client.sse import sse_client

        async with sse_client(connector.url, headers=headers, auth=auth) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
        return

    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    http_client = create_mcp_http_client(headers=headers, auth=auth)
    async with http_client:
        async with streamable_http_client(
            connector.url, http_client=http_client
        ) as streams:
            # v2 yields ``(read, write)``; tolerate a 3-tuple from older SDKs.
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def _probe_async(connector: MCPConnector) -> list[dict]:
    loopback = None
    if connector.auth_type == "oauth2":
        loopback = _OAuthLoopback()
        loopback.open()
    try:
        async with _open_session(connector, loopback=loopback) as session:
            result = await session.list_tools()
    finally:
        if loopback is not None:
            loopback.close()
    return [_tool_info(tool) for tool in getattr(result, "tools", []) or []]


async def _call_async(connector: MCPConnector, tool: str, arguments: dict):
    async with _open_session(connector) as session:
        return await session.call_tool(tool, arguments or {})


class _LoopThread:
    """One daemon event loop shared by every connector probe/call.

    The MCP transport's context managers are task-bound; each call opens and
    closes its own session inside a single coroutine on this loop, so nothing
    leaks across threads or tasks.
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever,
                name="keeper-mcp",
                daemon=True,
            )
            thread.start()
            self._loop = loop
            self._thread = thread
            return loop

    def run(self, coro, timeout: float):
        future = asyncio.run_coroutine_threadsafe(coro, self._ensure())
        try:
            return future.result(timeout)
        except TimeoutError as exc:
            future.cancel()
            raise ConnectorError(f"MCP request timed out after {timeout:.0f}s") from exc


_RUNTIME = _LoopThread()


def probe_server(connector: MCPConnector) -> list[dict]:
    """Connect, initialize, and list tools. Blocking; called from a thread.

    An OAuth connect also waits for browser consent, so it gets the longer
    budget the SPA's blocking Connect call was designed around.
    """
    timeout = (
        AUTH_TIMEOUT_SECONDS
        if connector.auth_type == "oauth2"
        else PROBE_TIMEOUT_SECONDS
    )
    try:
        return _RUNTIME.run(_probe_async(connector), timeout)
    except ConnectorError:
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced on the settings card
        raise ConnectorError(_describe_error(exc)) from exc


def call_tool(connector: MCPConnector, tool: str, arguments: dict):
    """Invoke one remote tool. Blocking; called from keeper's tool thread."""
    try:
        return _RUNTIME.run(
            _call_async(connector, tool, arguments), CALL_TIMEOUT_SECONDS
        )
    except ConnectorError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ConnectorError(_describe_error(exc)) from exc


def probe_and_record(connector_id: str) -> MCPConnector:
    """Probe a stored connector and persist the result; errors go on the card."""
    connector = get_connector(connector_id)
    if connector is None:
        raise ConnectorError(f"unknown connector: {connector_id}")
    try:
        tools = probe_server(connector)
    except ConnectorError as exc:
        record_failure(connector_id, str(exc))
        raise
    return record_success(connector_id, tools)


# ---------------------------------------------------------------------------
# Remote tools as keeper Tools
# ---------------------------------------------------------------------------


def exposed_tool_name(connector_id: str, tool: str) -> str:
    """``mcp__<connector>__<tool>``, sanitized; hashed when longer than 64."""
    raw = f"mcp__{connector_id}__{tool}"
    name = _INVALID_NAME_CHARS.sub("_", raw)
    if len(name) <= MAX_TOOL_NAME:
        return name
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    return f"{name[:MAX_TOOL_NAME - 9]}_{digest}"


def classify_danger(connector: MCPConnector, info: dict) -> str:
    """Fail-closed: only an explicit read hint / override makes a tool read.

    Writes are ``external``, not ``write``: keeper cannot see the remote
    server's filesystem boundary, so the approval layer must ask every time
    under workspace-write instead of trusting an argument named ``path``.
    """
    override = connector.tool_overrides.get(str(info.get("name", "")))
    if override == "read":
        return "read"
    if override == "write":
        return "external"
    return "read" if info.get("read_only") is True else "external"


def _render_result(result: Any) -> ToolResult:
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(getattr(block, "text", ""))
        elif kind == "resource_link":
            parts.append(f"[resource: {getattr(block, 'uri', '')}]")
        else:
            parts.append(f"[{kind or 'content'} block]")
    text = "\n".join(part for part in parts if part).strip()
    if not text:
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "structuredContent", None)
        if structured is not None:
            text = json.dumps(structured, ensure_ascii=False, default=str)
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        return error(text or "MCP tool call failed")
    return ToolResult(True, text or "(no content)")


class MCPTool(Tool):
    """A keeper Tool that forwards to one remote MCP tool."""

    def __init__(
        self,
        connector: MCPConnector,
        info: dict,
        caller: Callable[[MCPConnector, str, dict], Any] | None = None,
    ) -> None:
        self.connector = connector
        self.remote_name = str(info.get("name", ""))
        self.name = exposed_tool_name(connector.id, self.remote_name)
        self.description = (
            info.get("description")
            or f"{connector.name}: {self.remote_name}"
        )
        self.snippet = f"{connector.name}: {self.remote_name}"
        self.guidelines = (
            "MCP 工具会访问外部服务；写操作每次都需要审批。",
        )
        self.parameters = info.get("input_schema") or {"type": "object", "properties": {}}
        self.danger = classify_danger(connector, info)
        self._caller = caller or call_tool

    def execute(self, args: dict[str, Any]) -> ToolResult:
        try:
            result = self._caller(self.connector, self.remote_name, args or {})
        except Exception as exc:  # noqa: BLE001 — Tool.execute never raises
            return error(
                f"MCP tool '{self.name}' failed: {_describe_error(exc)}"
            )
        return _render_result(result)


# ---------------------------------------------------------------------------
# Which tools a project sees
# ---------------------------------------------------------------------------


def enabled_ids_for_root(root: Path | str) -> list[str]:
    """The connector ids enabled on the project registered at ``root``.

    Project-level enablement rides the existing project settings save
    (``enabled_connectors``); a root that is not a registered project gets
    none. A damaged registry answers none rather than blocking the run.
    """
    try:
        registry = load_registry()
    except RegistryError:
        return []
    real = Path(root).expanduser().resolve()
    for project in registry.projects.values():
        if project.root.expanduser().resolve() == real:
            return list(project.enabled_connectors)
    return []


def tools_for_connectors(
    connector_ids: Iterable[str], agent_id: str = "keeper"
) -> list[MCPTool]:
    """Shims for the cached tools of connected, allowed connectors."""
    wanted = [cid for cid in connector_ids if isinstance(cid, str)]
    if not wanted:
        return []
    by_id = {connector.id: connector for connector in load_connectors()}
    tools: list[MCPTool] = []
    seen: set[str] = set()
    for cid in wanted:
        connector = by_id.get(cid)
        if connector is None or not connector.connected:
            continue
        if not allows(connector, agent_id):
            continue
        for info in connector.tools:
            shim = MCPTool(connector, info)
            if not shim.name or shim.name in seen:
                continue
            seen.add(shim.name)
            tools.append(shim)
    return tools


def tools_for_root(root: Path | str, agent_id: str = "keeper") -> list[MCPTool]:
    """MCP tools a run rooted at ``root`` may use (per-project enablement)."""
    return tools_for_connectors(enabled_ids_for_root(root), agent_id=agent_id)
