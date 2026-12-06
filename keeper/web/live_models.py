# keeper — project-level persistent agent
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Fill the sub-agent settings schema with each CLI's live model list.

The settings route returns at once. A probe that answers within
``LIVE_MODEL_WAIT_S`` is merged into this reply; a cold probe (a CLI start)
keeps running in the background and announces itself with
``sub_agents.updated`` when its list changes what the page shows. While a
probe runs, the last live schema is served so a menu opened after the cache
expired still shows names rather than raw ids.

Probe failures change nothing: the static SCHEMA remains the fallback.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging

from keeper.model_probes import (
    get_claude_models_cached,
    get_codex_models_cached,
)
from keeper.sub_agent_config import claude_model_label
from keeper.web.sub_agent_setup import launch_env

logger = logging.getLogger(__name__)

LIVE_MODEL_WAIT_S = 0.15
SUB_AGENTS_UPDATED = "sub_agents.updated"

# The last live schemas each augmenter produced, per (slug, binary). A read
# that misses the wait budget serves these while the new probe runs.
_last_live_schemas: dict[tuple[str, str], dict] = {}
_late_tasks: set[asyncio.Task] = set()
# The last late answer announced per augmenter: a refetch that misses the
# budget again with the same answer must not announce again (announcing every
# time would loop).
_late_digests: dict[str, str] = {}


def _live_key(entry: dict) -> tuple[str, str]:
    return (str(entry.get("slug") or ""), str(entry.get("binary_path") or ""))


def _schemas_digest(entries: list[dict]) -> str:
    payload = json.dumps(
        [(e.get("slug"), e.get("param_schema")) for e in entries],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def augment_sub_agents(entries: list[dict], ws_manager=None) -> list[dict]:
    """Run the Claude / Codex model probes concurrently and merge what lands
    within the budget. Pending probes finish in the background and broadcast
    a global ``sub_agents.updated`` when their result changes the schema."""
    original = copy.deepcopy(entries)
    jobs = []
    for name, augment in (("claude", _augment_claude), ("codex", _augment_codex)):
        mine = copy.deepcopy(original)
        before = _schemas_digest(mine)
        task = asyncio.ensure_future(augment(mine))
        jobs.append((name, mine, before, task))

    await asyncio.wait([task for *_, task in jobs], timeout=LIVE_MODEL_WAIT_S)

    for name, mine, before, task in jobs:
        if not task.done():
            _serve_last_live(name, entries)
            _finish_late(name, mine, original, before, task, ws_manager)
            continue
        if task.cancelled():
            continue
        exc = task.exception()
        if exc is not None:
            logger.warning("live model list failed (%s)", name, exc_info=exc)
            continue
        _merge_live(name, entries, original, mine)
        _late_digests[name] = _schemas_digest(mine)
    return entries


async def _augment_claude(entries: list[dict]) -> list[dict]:
    entry = next((e for e in entries if e.get("slug") == "claude-code"), None)
    if entry is None:
        return entries
    schema = (entry.get("param_schema") or {}).get("model")
    binary = entry.get("binary_path")
    if schema is None or not binary:
        return entries
    models = await get_claude_models_cached(
        str(binary), env=launch_env("claude-code"))
    if not models:
        return entries
    allowed = [m["value"] for m in models]
    labels = {m["value"]: m["label"] for m in models}
    saved = (entry.get("config") or {}).get("model")
    if saved and saved not in allowed:
        allowed.append(saved)
        labels.setdefault(saved, claude_model_label(saved))
    schema["allowed"] = allowed
    schema["labels"] = labels
    return entries


async def _augment_codex(entries: list[dict]) -> list[dict]:
    entry = next((e for e in entries if e.get("slug") == "codex"), None)
    if entry is None:
        return entries
    schema = (entry.get("param_schema") or {}).get("model")
    binary = entry.get("binary_path")
    if schema is None or not binary:
        return entries
    models = await get_codex_models_cached(str(binary), env=launch_env("codex"))
    if not models:
        return entries
    allowed = list(models)
    saved = (entry.get("config") or {}).get("model")
    if saved and saved not in allowed:
        allowed.append(saved)
    schema["allowed"] = allowed
    return entries


def _merge_live(name: str, entries: list[dict], original: list[dict],
                mine: list[dict]) -> None:
    """Copy only the schemas this augmenter changed into ``entries`` and
    remember them for a later read that misses the budget."""
    for entry, untouched, augmented in zip(entries, original, mine):
        if augmented.get("param_schema") != untouched.get("param_schema"):
            entry["param_schema"] = augmented.get("param_schema")
            _last_live_schemas[_live_key(entry)] = copy.deepcopy(
                augmented.get("param_schema"))


def _serve_last_live(name: str, entries: list[dict]) -> None:
    """While a probe is still running, serve the schema it produced last
    time. A model saved since then stays listed."""
    for entry in entries:
        remembered = _last_live_schemas.get(_live_key(entry))
        if remembered is None:
            continue
        schema = copy.deepcopy(remembered)
        for param, param_schema in schema.items():
            if not isinstance(param_schema, dict):
                continue
            allowed = param_schema.get("allowed")
            saved = (entry.get("config") or {}).get(param)
            if isinstance(allowed, list) and saved and saved not in allowed:
                allowed.append(saved)
                labels = param_schema.get("labels")
                if (isinstance(labels, dict)
                        and entry.get("slug") == "claude-code"):
                    labels.setdefault(saved, claude_model_label(saved))
        entry["param_schema"] = schema


def _finish_late(name: str, mine: list[dict], original: list[dict],
                 before: str, task: asyncio.Task, ws_manager) -> None:
    _late_tasks.add(task)

    def _done(t: asyncio.Task) -> None:
        _late_tasks.discard(t)
        if t.cancelled() or t.exception() is not None:
            return
        after = _schemas_digest(mine)
        if after == before:
            return
        for untouched, augmented in zip(original, mine):
            if augmented.get("param_schema") != untouched.get("param_schema"):
                _last_live_schemas[_live_key(augmented)] = copy.deepcopy(
                    augmented.get("param_schema"))
        if _late_digests.get(name) == after:
            return
        _late_digests[name] = after
        if ws_manager is not None:
            ws_manager.broadcast_global(
                {"type": SUB_AGENTS_UPDATED, "reason": "models"})

    task.add_done_callback(_done)


__all__ = [
    "LIVE_MODEL_WAIT_S",
    "SUB_AGENTS_UPDATED",
    "augment_sub_agents",
]
