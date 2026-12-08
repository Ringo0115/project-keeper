# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Chat history for the web UI.

keeper stores sessions as ``{"type": "message", "ts": ..., "message": {...}}``
JSONL rows (``keeper/session.py``); the keeper frontend expects flat
``ChatMessage`` rows. This module flattens and paginates them the way
keeper's ``_read_chat_messages_single`` does: ``limit``/``offset`` count back
from the newest message, ``limit=0`` returns everything.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from keeper.session import SESSIONS_DIR, Session
from keeper.session_tree import SessionTree

_SOURCE_BY_ROLE = {
    "user": "user",
    "assistant": "management",
    "tool": "management",
    "system": "management",
    "agent": "management",
}


def resolve_session_path(root: Path, session_id: str | None) -> Path | None:
    """The JSONL path for *session_id*; the newest session when None."""
    sessions_dir = Path(root).resolve() / SESSIONS_DIR
    if session_id:
        candidate = sessions_dir / f"{session_id}.jsonl"
        return candidate if candidate.is_file() else None
    latest = Session.latest(root)
    return latest if latest is not None else None


def _iso(ts: float | None, fallback: float) -> str:
    try:
        moment = float(ts) if ts is not None else fallback
    except (TypeError, ValueError):
        moment = fallback
    return datetime.fromtimestamp(moment).isoformat(timespec="seconds")


def _flatten(
    message: dict, ts: float | None, fallback_ts: float, session_id: str,
    worker: str | None = None,
) -> dict:
    role = message.get("role") or "assistant"
    source = message.get("source")
    if source is None:
        if worker and role in ("assistant", "agent"):
            # A worker-owned session's replies render as sub-agent bubbles,
            # like Orbital's read-time synthesis; explicit per-row provenance
            # (a manager session pinned to a worker) wins over this default.
            source = "sub_agent"
        else:
            source = _SOURCE_BY_ROLE.get(role, "management")
    row: dict = {
        "role": role,
        "content": message.get("content"),
        "source": source,
        "timestamp": _iso(ts, fallback_ts),
        "session_id": session_id,
    }
    if source == "sub_agent":
        row["sub_agent_handle"] = (
            message.get("sub_agent_handle") or worker or "sub-agent")
    for key in (
        "tool_calls", "tool_call_id", "reasoning_content", "name",
        "target", "sub_agent_handle",
    ):
        value = message.get(key)
        if value is not None:
            row[key] = value
    return row


def read_left_off(root: Path) -> dict:
    """keeper spec-138 "left-off" shape from keeper's own sessions.

    ``last_time`` is the user's most recent message in the newest session
    that holds one; keeper records no abnormal-stop cause, so ``unfinished``
    stays empty. Blocking file I/O — call from a thread in async routes.
    """
    sessions_dir = Path(root).resolve() / SESSIONS_DIR
    try:
        files = sorted(
            sessions_dir.glob("*.jsonl"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        files = []
    for path in files:
        try:
            fallback_ts = path.stat().st_mtime
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if record.get("type") != "message":
                        continue
                    message = record.get("message")
                    if not isinstance(message, dict) or message.get("role") != "user":
                        continue
                    content = message.get("content")
                    if not isinstance(content, str) or not content.strip():
                        continue
                    last = {
                        "session_id": path.stem,
                        "agent": None,
                        "user_text": content,
                        "at": _iso(record.get("ts"), fallback_ts),
                        "git": None,
                    }
                    return {"last_time": last, "unfinished": []}
        except OSError:
            continue
    return {"last_time": None, "unfinished": []}


def read_messages(
    root: Path,
    session_id: str | None = None,
    limit: int = 0,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """Return ``(messages, total)`` with keeper's newest-last pagination."""
    path = resolve_session_path(root, session_id)
    if path is None:
        return [], 0

    try:
        fallback_ts = path.stat().st_mtime
    except OSError:
        fallback_ts = 0.0

    rows: list[dict] = []
    agent: str | None = None
    records: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("type") in ("meta", "meta_update"):
                    if "agent" in record and isinstance(record.get("agent"), str):
                        agent = record["agent"]
                records.append(record)
    except OSError:
        return [], 0

    # /tree 分支后的会话：只显示当前 leaf 路径上的消息；旧分支仍留在
    # 文件里，由树选择器切回。旧文件（无 id/parent_id）解析成线性链，
    # 结果与按文件顺序读取一致。
    tree = SessionTree.from_records(records)
    raw_rows = [
        (node.message, node.ts)
        for node in tree.active_message_nodes()
        if node.message is not None
    ]

    # A worker-owned session labels every reply with its slug. A manager
    # session pinned to a worker carries per-row provenance instead (a pin
    # can change mid-session; pre-pin manager rows must stay manager rows).
    worker = agent if agent and agent != "manager" else None
    rows = [
        _flatten(message, ts, fallback_ts, path.stem, worker=worker)
        for message, ts in raw_rows
    ]

    total = len(rows)
    if limit <= 0:
        return rows, total

    end = max(0, total - offset)
    start = max(0, end - limit)
    if end <= 0:
        return [], total
    return rows[start:end], total