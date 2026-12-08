# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Build the tinted version view the history column renders.

v1 attributes changed lines to the *selected* version only (one editor entry);
unchanged lines carry ``editor: null``. That is the whole contract the client
needs, and it keeps the first implementation honest: no pretending we know which
older turn last touched a surviving line.
"""

from __future__ import annotations

import difflib
from typing import Any

from . import rules
from .store import HistoryStore


def _editor_of(record: dict[str, Any]) -> dict[str, Any]:
    attrib = record.get("attrib") or {}
    kind = attrib.get("kind") or "outside"
    sessions = attrib.get("sessions") or []
    agents: list[str] = []
    session_id = record.get("session_id")
    session_name = None
    for item in sessions:
        if isinstance(item, dict):
            for agent in item.get("agents") or []:
                if isinstance(agent, str) and agent and agent not in agents:
                    agents.append(agent)
            if item.get("name"):
                session_name = item["name"]
    neutral = kind in ("outside", "user", "restore", "closed", "baseline")
    return {
        "v": record.get("v"),
        "ts": _iso(record.get("ts")),
        "kind": kind,
        "agents": [] if neutral else agents,
        "ambiguous": bool(attrib.get("ambiguous")),
        "session_id": session_id,
        "session_name": session_name,
        "neutral": neutral,
    }


def _iso(ts: Any) -> str:
    try:
        from datetime import datetime
        return datetime.fromtimestamp(float(ts)).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


def build_view(
    store: HistoryStore,
    path: str,
    record: dict[str, Any],
    *,
    from_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One version's diff against the version before it."""
    target_sha = record.get("sha")
    target_data = store.get_blob(target_sha) if isinstance(target_sha, str) else None
    from_sha = from_record.get("sha") if from_record else record.get("prev_sha")
    from_data = store.get_blob(from_sha) if isinstance(from_sha, str) else None

    whole_file_only = bool(record.get("whole_file_only")) or rules.is_binary(
        from_data or b""
    ) or rules.is_binary(target_data or b"")
    old_text = rules.text_of(from_data)
    new_text = rules.text_of(target_data)
    if old_text is None or new_text is None:
        whole_file_only = True

    editor = _editor_of(record)
    lines: list[dict[str, Any]] = []
    if not whole_file_only:
        old_lines = (old_text or "").splitlines()
        new_lines = (new_text or "").splitlines()
        matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for text in old_lines[i1:i2]:
                    lines.append({"text": text, "op": "same", "editor": None})
            elif tag == "delete":
                for text in old_lines[i1:i2]:
                    lines.append({"text": text, "op": "del", "editor": 0})
            elif tag == "insert":
                for text in new_lines[j1:j2]:
                    lines.append({"text": text, "op": "add", "editor": 0})
            else:  # replace
                for text in old_lines[i1:i2]:
                    lines.append({"text": text, "op": "del", "editor": 0})
                for text in new_lines[j1:j2]:
                    lines.append({"text": text, "op": "add", "editor": 0})

    first_change = None
    for earlier in store.versions_for(path):
        if earlier.get("kind") != "baseline":
            first_change = earlier.get("v")
    return {
        "path": path,
        "v": record.get("v"),
        "sha": target_sha,
        "from_v": from_record.get("v") if from_record else record.get("prev_v"),
        "from_sha": from_sha,
        "editors": [editor],
        "whole_file_only": whole_file_only,
        "size": record.get("size"),
        "from_size": from_record.get("size") if from_record else record.get("prev_size"),
        "lines": lines,
        "first_change": first_change,
    }
