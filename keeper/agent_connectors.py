# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Connectors an agent holds itself (its own MCP servers), as it last said.

A pinned Claude Code or Codex session may have MCP servers of its own — the
claude.ai connectors, a plugin's Figma/Playwright server, a local Codex
server. Only that agent can call them; keeper only needs to know they exist so
Settings can show them and the manager can route a task to the agent that has
it. keeper never scans an agent's config files and never spawns one to ask:
discovery is the agent's own report over its protocol while it runs.

* Claude Code — every turn's ``init`` system message carries
  ``mcp_servers: [{name, status, source}]``. claude.ai servers are often still
  ``pending`` there, so one ``get_mcp_status`` after such a turn settles them.
* Codex — ``mcpServerStatus/list`` (keeper asks once, in the background, after
  the thread opens).
* Anything else — its protocol does not report MCP servers; unsupported.

Only names and a status are kept: no URL, command, env or header is stored or
sent anywhere. Stored in ``keeper_home()/agent-connectors.json`` (atomic write;
a missing or damaged file reads as empty, and an unknown shape is ignored).

The shape follows Orbital's ``agent_os/daemon_v2/agent_connectors.py``
(design only — no code copied).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

from keeper.atomic_write import atomic_write_text
from keeper.projects import keeper_home

logger = logging.getLogger(__name__)

FILE_NAME = "agent-connectors.json"
VERSION = 1

#: Server names an agent reports that are never its own connectors: Codex's
#: built-in runtimes (codex_app = bundled codex-app-tools plugin, codex_apps =
#: ChatGPT's apps runtime, cua_repl = bundled computer-use REPL).
_NOT_CONNECTORS = frozenset({"codex_app", "codex_apps", "cua_repl"})
#: A server the user switched off in that agent is not something it has.
_HIDDEN_STATUSES = frozenset({"disabled"})
_MAX_SERVERS = 64
_MAX_NAME = 120

_lock = threading.RLock()
_path: Path | None = None
# agent id -> {"servers": [{"name", "status"}], "last_seen": str}
_agents: dict[str, dict] = {}
# Agents that reported since this process started (their first report is
# always written, so ``last_seen`` follows the agent's latest start).
_reported: set[str] = set()


def configure(home: Path | str | None = None) -> None:
    """Point the registry at ``home/agent-connectors.json`` and load it.

    ``None`` uses keeper's home. Tests and CLI-only runs that never configure
    it still work: nothing is recorded until both ``configure`` and a report
    happen.
    """
    global _path
    root = Path(home) if home is not None else keeper_home()
    with _lock:
        _agents.clear()
        _reported.clear()
        _path = root / FILE_NAME
        _agents.update(_load(_path))


def _load(path: Path) -> dict[str, dict]:
    try:
        raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    agents = data.get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, dict):
        return {}
    out: dict[str, dict] = {}
    for agent, entry in agents.items():
        if not isinstance(agent, str) or not isinstance(entry, dict):
            continue
        last_seen = entry.get("last_seen")
        out[agent] = {
            "servers": _clean(entry.get("servers")),
            "last_seen": last_seen if isinstance(last_seen, str) else None,
        }
    return out


def _clean(servers) -> list[dict]:
    """``[{name, status}]``: names only, one entry per name, sorted, bounded."""
    if not isinstance(servers, (list, tuple)):
        return []
    seen: dict[str, str] = {}
    for item in servers:
        if isinstance(item, dict):
            name, status = item.get("name"), item.get("status")
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            name, status = item
        else:
            continue
        if not isinstance(name, str):
            continue
        name = " ".join(name.split())[:_MAX_NAME]
        if not name or name in seen:
            continue
        seen[name] = status if isinstance(status, str) and status else "unknown"
        if len(seen) >= _MAX_SERVERS:
            break
    return [{"name": name, "status": seen[name]}
            for name in sorted(seen, key=str.casefold)]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record(agent: str, servers) -> bool:
    """Store what ``agent`` just reported. Writes when the list changed, and
    on the agent's first report in this process (its ``last_seen``). Returns
    True when it wrote. Never raises: discovery must never break a worker."""
    try:
        if not isinstance(agent, str) or not agent:
            return False
        cleaned = _clean(servers)
        with _lock:
            if _path is None:
                return False
            before = _agents.get(agent)
            first = agent not in _reported
            _reported.add(agent)
            if (before is not None and before.get("servers") == cleaned
                    and not first):
                return False
            _agents[agent] = {"servers": cleaned, "last_seen": _now()}
            payload = {
                "version": VERSION,
                "agents": {a: _agents[a] for a in sorted(_agents)},
            }
            atomic_write_text(
                str(_path),
                json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
            )
        return True
    except Exception:  # noqa: BLE001 — discovery must never break a worker
        logger.debug("agent connectors: record failed for %s", agent, exc_info=True)
        return False


def make_sink(agent: str):
    """A transport sink: ``sink(servers)`` stores the report off the event
    loop when one is running (a write never sits on a spawn or a turn)."""

    def sink(servers) -> None:
        try:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is None:
                record(agent, servers)
            else:
                loop.run_in_executor(None, record, agent, list(servers or ()))
        except Exception:  # noqa: BLE001
            logger.debug(
                "agent connectors: sink failed for %s", agent, exc_info=True)

    return sink


def display_name(raw: str) -> str:
    """What a person reads: Claude Code's account connectors drop their
    ``claude.ai `` prefix, a plugin's server (``plugin:<plugin>:<server>``)
    shows its server name. Storage keeps the raw name."""
    name = raw
    if name.startswith("claude.ai "):
        name = name[len("claude.ai "):]
    elif name.startswith("plugin:"):
        name = name.rsplit(":", 1)[-1]
    return name.strip() or raw


def held(agent: str) -> list[dict]:
    """The connectors ``agent`` holds itself, as last reported:
    ``[{name, raw_name, status}]`` by display name, without Codex's built-ins
    or servers switched off in the agent."""
    with _lock:
        entry = _agents.get(agent)
        servers = list(entry.get("servers") or ()) if entry else []
    out = []
    shown: set[str] = set()
    for server in servers:
        raw = server["name"]
        if raw in _NOT_CONNECTORS or server.get("status") in _HIDDEN_STATUSES:
            continue
        name = display_name(raw)
        if name.casefold() in shown:
            continue
        shown.add(name.casefold())
        out.append({
            "name": name,
            "raw_name": raw,
            "status": server.get("status") or "unknown",
        })
    out.sort(key=lambda c: (c["name"].casefold(), c["raw_name"]))
    return out


def last_seen(agent: str) -> str | None:
    with _lock:
        entry = _agents.get(agent)
        return entry.get("last_seen") if entry else None


def known_agents() -> list[str]:
    with _lock:
        return sorted(_agents)


def roster(agent: str) -> dict | None:
    """One ``GET /connectors/agent-held`` row, or None when it holds nothing."""
    connectors = held(agent)
    if not connectors:
        return None
    return {
        "id": agent,
        "name": agent,
        "connectors": connectors,
        "last_seen": last_seen(agent),
    }


# -- What each agent reports, in the registry's form -------------------------


def claude_servers(mcp_servers) -> list[dict] | None:
    """Claude Code's ``init`` ``mcp_servers`` (or ``get_mcp_status``'s
    ``mcpServers``) as ``[{name, status}]``; None when malformed."""
    if not isinstance(mcp_servers, list):
        return None
    out = []
    for server in mcp_servers:
        if isinstance(server, dict) and isinstance(server.get("name"), str):
            status = server.get("status")
            out.append({
                "name": server["name"],
                "status": status if isinstance(status, str) else "unknown",
            })
    return out


def codex_servers(result) -> list[dict] | None:
    """Codex's ``mcpServerStatus/list`` result as ``[{name, status}]``.

    Codex gives no single status, so it is derived: tools listed →
    ``connected``; not signed in → ``needs-auth``; a start error → ``failed``;
    neither tools nor an error → ``idle``. None when malformed."""
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, list):
        return None
    out = []
    for entry in data:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        if entry.get("tools"):
            status = "connected"
        elif entry.get("authStatus") == "notLoggedIn":
            status = "needs-auth"
        elif entry.get("toolsError"):
            status = "failed"
        else:
            status = "idle"
        out.append({"name": entry["name"], "status": status})
    return out
