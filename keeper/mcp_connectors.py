# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""MCP connector client (Settings → Connectors).

keeper's connectors are user-added remote MCP servers (Streamable HTTP). This
module owns three things:

* ``keeper_home()/mcp_connectors.json`` — the custom servers, their last probe
  (connected flag, tool list, error) and per-connector agent access.
* A lazily started background event loop that runs the MCP SDK's async
  transports. keeper's ``Tool.execute`` is synchronous and runs in a worker
  thread, so a call hops onto that loop and blocks the tool thread until the
  remote server answers.
* ``MCPTool`` shims: every cached remote tool becomes a keeper ``Tool`` named
  ``mcp__<connector-id>__<tool>``. Risk follows the server's MCP
  ``readOnlyHint`` annotation and fails closed to ``external``, so keeper's
  approval layer asks before every remote write.

The shape follows Orbital's ``agent_os/connectors/{manager,reflection}.py``
(design only — no code copied). keeper has no OAuth flow: custom servers are
``auth_type="none"``; the field exists so the settings card keeps the shape the
SPA expects.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

from keeper.atomic_write import atomic_write_text
from keeper.projects import RegistryError, keeper_home, load_registry
from keeper.tools.base import Tool, ToolResult, error

FILE_NAME = "mcp_connectors.json"
VERSION = 1

AUTH_TYPES = {"none", "oauth2"}
ACCESS_MODES = ("all", "selected")
DEFAULT_ACCESS = {"mode": "all", "agents": []}

#: Remote servers are network-bound; these are upper bounds for one probe or
#: one tool call. The MCP SDK keeps its own HTTP timeouts too.
PROBE_TIMEOUT_SECONDS = 30.0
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
    url: str
    auth_type: str = "none"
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
        url = data.get("url")
        if not isinstance(cid, str) or not cid:
            raise ValueError("connector id is missing")
        if not isinstance(name, str) or not name:
            raise ValueError(f"connector {cid} name is missing")
        if not isinstance(url, str) or not url:
            raise ValueError(f"connector {cid} url is missing")
        auth_type = data.get("auth_type", "none")
        if auth_type not in AUTH_TYPES:
            raise ValueError(f"connector {cid} auth_type is invalid")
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
            connected=bool(data.get("connected", False)),
            last_error=data.get("last_error") if isinstance(data.get("last_error"), str) else None,
            tools=tools,
            tool_overrides=tool_overrides,
            access={"mode": mode, "agents": agents},
        )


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
    atomic_write_text(_path(), json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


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


def add_custom(name: str, url: str, auth_type: str = "none") -> MCPConnector:
    """Register a Tier-0 custom server. It starts disconnected; Connect probes."""
    name = (name or "").strip()
    url = (url or "").strip()
    if not name:
        raise ConnectorError("connector name is required")
    if auth_type not in AUTH_TYPES:
        raise ConnectorError(f"unsupported auth_type {auth_type!r}")
    validate_url(url)
    slug = slugify(name)
    if not slug:
        raise ConnectorError("connector name must contain at least one letter or digit")
    cid = f"custom-{slug}"

    def mutate(connectors: list[MCPConnector]) -> MCPConnector:
        if any(c.id == cid for c in connectors):
            raise ConnectorError(f"connector {cid} already exists")
        connector = MCPConnector(id=cid, name=name, url=url, auth_type=auth_type)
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

    return _write(mutate)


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

    return _update(connector_id, update)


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
async def _open_session(connector: MCPConnector):
    """Open one initialized MCP session; the context owns the transport.

    Imports live here so keeper still starts (and every non-MCP feature still
    works) when the optional SDK is missing or fails to load.
    """
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(connector.url) as streams:
        # v2 yields ``(read, write)``; tolerate a 3-tuple from older SDKs too.
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def _probe_async(connector: MCPConnector) -> list[dict]:
    if connector.auth_type != "none":
        raise ConnectorError(
            "keeper currently supports unauthenticated custom MCP servers only "
            "(auth_type must be 'none')"
        )
    async with _open_session(connector) as session:
        result = await session.list_tools()
    return [_tool_info(tool) for tool in getattr(result, "tools", []) or []]


async def _call_async(connector: MCPConnector, tool: str, arguments: dict):
    if connector.auth_type != "none":
        raise ConnectorError(
            "keeper currently supports unauthenticated custom MCP servers only "
            "(auth_type must be 'none')"
        )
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
    """Connect, initialize, and list tools. Blocking; called from a thread."""
    try:
        return _RUNTIME.run(_probe_async(connector), PROBE_TIMEOUT_SECONDS)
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
