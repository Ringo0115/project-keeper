"""Chat history for the web UI.

keeper stores sessions as ``{"type": "message", "ts": ..., "message": {...}}``
JSONL rows (``keeper/session.py``); the Orbital frontend expects flat
``ChatMessage`` rows. This module flattens and paginates them the way
Orbital's ``_read_chat_messages_single`` does: ``limit``/``offset`` count back
from the newest message, ``limit=0`` returns everything.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from keeper.session import SESSIONS_DIR, Session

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


def _flatten(message: dict, ts: float | None, fallback_ts: float, session_id: str) -> dict:
    role = message.get("role") or "assistant"
    row: dict = {
        "role": role,
        "content": message.get("content"),
        "source": _SOURCE_BY_ROLE.get(role, "management"),
        "timestamp": _iso(ts, fallback_ts),
        "session_id": session_id,
    }
    for key in ("tool_calls", "tool_call_id", "reasoning_content", "name"):
        value = message.get(key)
        if value is not None:
            row[key] = value
    return row


def read_left_off(root: Path) -> dict:
    """Orbital spec-138 "left-off" shape from keeper's own sessions.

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
    """Return ``(messages, total)`` with Orbital's newest-last pagination."""
    path = resolve_session_path(root, session_id)
    if path is None:
        return [], 0

    try:
        fallback_ts = path.stat().st_mtime
    except OSError:
        fallback_ts = 0.0

    rows: list[dict] = []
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
                if record.get("type") != "message":
                    continue
                message = record.get("message")
                if not isinstance(message, dict):
                    continue
                rows.append(
                    _flatten(message, record.get("ts"), fallback_ts, path.stem)
                )
    except OSError:
        return [], 0

    total = len(rows)
    if limit <= 0:
        return rows, total

    end = max(0, total - offset)
    start = max(0, end - limit)
    if end <= 0:
        return [], total
    return rows[start:end], total