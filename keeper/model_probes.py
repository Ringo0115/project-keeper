# keeper — project-level persistent agent
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Live model-list probes for the sub-agent settings page.

The settings card does not parse the CLIs' config files: it asks each CLI
through its own protocol which models the signed-in account can actually
use. Claude Code answers the stream-json ``initialize`` control request with
``models[]``; Codex's app-server answers ``model/list``. Both probes are
best-effort — any failure returns ``None`` and the page keeps its static
fallback (Claude's whitelist, Codex's free text).

Layering follows the same shape as Orbital's fetchers: a pure protocol layer
that unit-tests over in-memory streams, a spawn layer that never raises, and
a TTL cache so opening Settings does not spawn a CLI every time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from collections import Counter

from keeper import __version__
from keeper.process_kill import kill_process_tree
from keeper.sub_agent_config import claude_model_label
from keeper.subprocess_flags import hidden_window_kwargs

logger = logging.getLogger(__name__)

DEFAULT_CLAUDE_TIMEOUT = 15.0
DEFAULT_CODEX_TIMEOUT = 10.0
CACHE_SUCCESS_TTL = 600.0
CACHE_FAILURE_TTL = 60.0

# The largest protocol line we accept. Claude's initialize response carries
# commands and agents too; 4 MiB leaves generous headroom without letting a
# stray line allocate without bound.
_READER_LIMIT = 4 * 1024 * 1024
_REQUEST_ID = "keeper-models"

# (kind, binary) -> (expires_at monotonic, value or None)
_cache: dict[tuple[str, str], tuple[float, object | None]] = {}
_cache_lock = threading.Lock()

_SPAWN_SESSION_KWARGS = {"start_new_session": True} if os.name != "nt" else {}


# ---------------------------------------------------------------------------
# Protocol layers — pure functions over reader/writer, easy to test
# ---------------------------------------------------------------------------


async def read_claude_models(reader, writer, *, timeout: float = DEFAULT_CLAUDE_TIMEOUT
                             ) -> list[dict]:
    """Send Claude Code's stream-json ``initialize`` and return
    ``[{"value", "label"}]`` in the CLI's order, deduplicated by value.

    ``value`` is exactly what ``--model`` accepts; ``label`` is the CLI's
    ``displayName`` (with a version fallback), so the dropdown never shows a
    raw id when the CLI published a name. Raises on EOF, timeout, or an error
    response.
    """
    async with asyncio.timeout(timeout):
        writer.write((json.dumps({
            "type": "control_request",
            "request_id": _REQUEST_ID,
            "request": {"subtype": "initialize"},
        }) + "\n").encode("utf-8"))
        await writer.drain()
        while True:
            line = await reader.readline()
            if not line:
                raise RuntimeError("claude closed the stream before initializing")
            try:
                msg = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(msg, dict) or msg.get("type") != "control_response":
                continue
            response = msg.get("response") or {}
            if response.get("subtype") != "success":
                raise RuntimeError(f"claude initialize failed: {response}")
            payload = response.get("response")
            models = payload.get("models") if isinstance(payload, dict) else None
            if not isinstance(models, list):
                raise RuntimeError("claude initialize returned no models list")
            return _claude_choices(models)


def _claude_choices(models: list) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for entry in models:
        if not isinstance(entry, dict):
            continue
        value = entry.get("value")
        if (not isinstance(value, str) or not value
                or value == "default" or value in seen):
            continue
        seen.add(value)
        out.append({"value": value, "label": _claude_label(entry, value)})
    # Custom aliases can all resolve to the same display name ("deepseek").
    # A dropdown of four identical labels is unusable; keep the value as the
    # disambiguator only for the entries that collide.
    counts = Counter(choice["label"] for choice in out)
    for choice in out:
        if counts[choice["label"]] > 1:
            choice["label"] = f"{choice['label']} · {choice['value']}"
    return out


def _claude_label(entry: dict, value: str) -> str:
    """The CLI's display name. Recent builds sometimes put the version only in
    ``description`` ("Opus 5.5 · Best for ..."); use that head when the name
    itself carries no digits."""
    name = entry.get("displayName")
    name = name.strip() if isinstance(name, str) and name.strip() else ""
    if name and not any(ch.isdigit() for ch in name):
        description = entry.get("description")
        if isinstance(description, str):
            head = description.split(" · ", 1)[0].strip()
            family = name.split()[0]
            if (head.lower().startswith(family.lower() + " ")
                    and any(ch.isdigit() for ch in head) and len(head) <= 40):
                return head
    return name or claude_model_label(value)


async def read_codex_models(reader, writer, *, timeout: float = DEFAULT_CODEX_TIMEOUT
                            ) -> list[str]:
    """Run Codex app-server's ``initialize → initialized → model/list``
    handshake and return the account's model ids.

    Mirrors the transport's read loop: server notifications and stray output
    are skipped. Raises on EOF, timeout, an error response, or a malformed
    ``model/list`` result — the spawn layer maps every raise to ``None``.
    """
    async with asyncio.timeout(timeout):
        def send(obj: dict) -> None:
            writer.write((json.dumps(obj) + "\n").encode("utf-8"))

        async def read_response(rpc_id: int) -> dict:
            while True:
                line = await reader.readline()
                if not line:
                    raise RuntimeError(
                        "codex app-server closed the stream before responding")
                try:
                    msg = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(msg, dict) and msg.get("id") == rpc_id:
                    return msg

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {
                  "name": "keeper", "title": "keeper", "version": __version__}}})
        await writer.drain()
        init = await read_response(1)
        if "error" in init:
            raise RuntimeError(f"codex initialize failed: {init['error']}")
        send({"jsonrpc": "2.0", "method": "initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "model/list",
              "params": {"includeHidden": False}})
        await writer.drain()
        reply = await read_response(2)
        if "error" in reply:
            raise RuntimeError(f"codex model/list failed: {reply['error']}")
        result = reply.get("result")
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list):
            raise RuntimeError(f"codex model/list returned no data list: {result}")
        return [m["id"] for m in data
                if isinstance(m, dict) and isinstance(m.get("id"), str)
                and m["id"]]


# ---------------------------------------------------------------------------
# Spawn layers — never raise; a failure degrades the settings page
# ---------------------------------------------------------------------------


async def fetch_claude_models(binary: str, *, env: dict[str, str] | None = None,
                              timeout: float = DEFAULT_CLAUDE_TIMEOUT
                              ) -> list[dict] | None:
    """Spawn Claude Code in stream-json mode just long enough to answer
    ``initialize``. Returns choices, or ``None`` on ANY failure."""
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "--output-format", "stream-json", "--verbose",
            "--input-format", "stream-json",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),
            env=env,
            limit=_READER_LIMIT,
            **hidden_window_kwargs(),
            **_SPAWN_SESSION_KWARGS,
        )
        return await read_claude_models(proc.stdout, proc.stdin, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — display data, never raise
        logger.info("claude model list unavailable (%s: %s) — settings fall "
                    "back to the static whitelist", type(exc).__name__, exc)
        return None
    finally:
        await _stop_probe(proc)


async def fetch_codex_models(binary: str, *, env: dict[str, str] | None = None,
                             timeout: float = DEFAULT_CODEX_TIMEOUT
                             ) -> list[str] | None:
    """Spawn ``codex app-server`` and return the account's live model ids, or
    ``None`` on ANY failure."""
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "app-server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            limit=_READER_LIMIT,
            **hidden_window_kwargs(),
            **_SPAWN_SESSION_KWARGS,
        )
        return await read_codex_models(proc.stdout, proc.stdin, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — display data, never raise
        logger.info("codex model/list unavailable (%s: %s) — settings fall "
                    "back to free-text model entry", type(exc).__name__, exc)
        return None
    finally:
        await _stop_probe(proc)


async def _stop_probe(proc) -> None:
    """Kill the probe and its children, then reap it without hanging.

    npm installs ``claude``/``codex`` as ``.cmd`` shims; killing only the shim
    leaves the node child holding the pipes open, so ``wait()`` would block.
    """
    if proc is None:
        return
    kill_process_tree(proc.pid)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except Exception:
            pass
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# TTL cache — success and failure are cached separately
# ---------------------------------------------------------------------------


async def get_claude_models_cached(
    binary: str, *, env: dict[str, str] | None = None,
    ttl: float = CACHE_SUCCESS_TTL, failure_ttl: float = CACHE_FAILURE_TTL,
    timeout: float = DEFAULT_CLAUDE_TIMEOUT,
) -> list[dict] | None:
    return await _get_cached(
        "claude", binary, ttl=ttl, failure_ttl=failure_ttl,
        fetch=lambda: fetch_claude_models(binary, env=env, timeout=timeout))


async def get_codex_models_cached(
    binary: str, *, env: dict[str, str] | None = None,
    ttl: float = CACHE_SUCCESS_TTL, failure_ttl: float = CACHE_FAILURE_TTL,
    timeout: float = DEFAULT_CODEX_TIMEOUT,
) -> list[str] | None:
    return await _get_cached(
        "codex", binary, ttl=ttl, failure_ttl=failure_ttl,
        fetch=lambda: fetch_codex_models(binary, env=env, timeout=timeout))


async def _get_cached(kind: str, binary: str, *, ttl: float, failure_ttl: float,
                      fetch) -> object | None:
    key = (kind, binary)
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is not None and now < entry[0]:
            return entry[1]
    value = await fetch()
    expires = time.monotonic() + (ttl if value is not None else failure_ttl)
    with _cache_lock:
        _cache[key] = (expires, value)
    return value


def clear_model_caches() -> None:
    """Drop every cached list (settings Refresh, tests)."""
    with _cache_lock:
        _cache.clear()


__all__ = [
    "CACHE_FAILURE_TTL",
    "CACHE_SUCCESS_TTL",
    "clear_model_caches",
    "fetch_claude_models",
    "fetch_codex_models",
    "get_claude_models_cached",
    "get_codex_models_cached",
    "read_claude_models",
    "read_codex_models",
]
