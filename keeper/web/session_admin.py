# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Session management: delete, fork, move, and Quick Tasks read scope.

Ported from Orbital's ``agents_v2`` session routes (GPL-3.0-or-later, same
licence as keeper). keeper's sessions are flat ``.agent/sessions/<id>.jsonl``
files, so the heavy lifting is file work around the append-only log:

- ``delete_session_file`` unlinks the JSONL; workspace files stay put.
- ``fork_session_file`` copies the parent's records before the edited user
  row into a new session. The parent is never written.
- ``move_session_file`` moves the JSONL to another project, keeping its id.
- ``read_scope`` / ``write_scope`` store the per-session Quick Tasks scope as
  an append-only ``meta_update`` row.

Routes stay in ``app.py`` so they can consult the live ``RuntimeRegistry``;
this module only owns validation and disk I/O.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from keeper.session import (
    SESSIONS_DIR,
    Session,
    _normalise_session_id,
    _safe_session_path,
    new_session_id,
    session_title,
)
from keeper.session_tree import TREE_RECORD_TYPES, SessionTree

SCOPE_MODES = ("all", "selected", "off")
DEFAULT_SCRATCH_SCOPE: dict[str, Any] = {
    "mode": "all",
    "selected_project_ids": [],
}


class SessionAdminError(Exception):
    """Base error: ``status`` becomes the HTTP status, ``code`` the detail."""

    status = 400
    code = "bad_request"

    def __init__(self, code: str | None = None) -> None:
        if code is not None:
            self.code = code
        super().__init__(self.code)


class SessionNotFound(SessionAdminError):
    status = 404
    code = "session_not_found"


class SessionRunning(SessionAdminError):
    status = 409
    code = "session_running"


class MessageNotFound(SessionAdminError):
    status = 404
    code = "message_not_found"


class MessageNotEditable(SessionAdminError):
    status = 400
    code = "message_not_editable"


class MoveError(SessionAdminError):
    status = 400
    code = "not_movable"


def _path(root: Path, session_id: str) -> Path:
    normalised = _normalise_session_id(session_id)
    if normalised is None:
        raise SessionNotFound()
    try:
        return _safe_session_path(root, normalised)
    except ValueError as exc:
        raise SessionNotFound() from exc


def _require_file(path: Path) -> None:
    if not path.is_file():
        raise SessionNotFound()


def delete_session_file(root: Path, session_id: str) -> str:
    """Remove one session's JSONL. Parent dirs and workspace files stay."""
    path = _path(root, session_id)
    _require_file(path)
    try:
        path.unlink()
    except OSError as exc:
        raise SessionAdminError("delete_failed") from exc
    return path.stem


def _iso(ts: Any, fallback: float) -> str:
    """Same rendering as ``keeper/web/history.py`` so ``at`` matches."""
    try:
        moment = float(ts) if ts is not None else fallback
    except (TypeError, ValueError):
        moment = fallback
    return datetime.fromtimestamp(moment).isoformat(timespec="seconds")


def _read_records(path: Path) -> tuple[list[str], list[dict[str, Any] | None]]:
    """Raw lines plus parsed records (``None`` for a corrupt line)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    parsed: list[dict[str, Any] | None] = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            record = None
        parsed.append(record if isinstance(record, dict) else None)
    return lines, parsed


def _fork_name(parent_name: str | None, fallback: str, requested: Any) -> str:
    if isinstance(requested, str) and requested.strip():
        return " ".join(requested.split())
    base = (parent_name or fallback or "Session").strip()
    return f"{base} (fork)"


FORK_MODES = ("before", "through")


def fork_session_file(
    root: Path,
    session_id: str,
    *,
    at: str,
    name: Any = None,
    mode: str = "before",
    role: str | None = None,
) -> dict[str, Any]:
    """Copy the parent history into a new session.

    ``mode="before"`` (the edit flow): copy everything *before* the user row at
    ``at``; the edited message is re-sent into the fork, as Orbital spec 156
    does. ``mode="through"`` (plain "fork from here"): copy the selected
    message itself too, and accept any message role, so a fork can start after
    an assistant reply as well as from a user turn. ``role`` disambiguates two
    rows that share a second.

    Returns ``{session_id, session_uuid, target, name}``.
    """
    if mode not in FORK_MODES:
        raise SessionAdminError("bad_mode")
    path = _path(root, session_id)
    _require_file(path)
    fallback_ts = path.stat().st_mtime
    lines, records = _read_records(path)

    target_index: int | None = None
    fallback_index: int | None = None
    for index, record in enumerate(records):
        if record is None or record.get("type") != "message":
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        if mode == "before" and message.get("role") != "user":
            continue
        if _iso(record.get("ts"), fallback_ts) != at:
            continue
        if fallback_index is None:
            fallback_index = index
        if role is not None and message.get("role") != role:
            continue
        # Orbital's cut_for_fork takes the first row with this stamp.
        target_index = index
        break
    if target_index is None and mode == "through":
        target_index = fallback_index
    if target_index is None:
        raise MessageNotFound()
    target = records[target_index]
    assert target is not None
    target_message = target.get("message")
    if mode == "before" and isinstance(target_message, dict) and (
            target_message.get("source") not in (None, "user")):
        raise MessageNotEditable()

    parent = Session.load(path, root)
    try:
        parent_meta: dict[str, Any] = {}
        for record in records:
            if record is not None and record.get("type") == "meta":
                parent_meta = record
                break
        meta_record = {
            "type": "meta",
            "version": 1,
            "session_id": new_session_id(),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "cwd": str(Path(root).resolve()),
            "model": parent_meta.get("model") or "worker",
            "agent": parent.agent,
            "pinned_target": parent.pinned_target,
            # A native worker thread belongs to the parent; the fork starts
            # a fresh one so resume cannot pull the parent's later turns in.
            "native_session_id": None,
            "seen_native_uuids": [],
            "name": _fork_name(
                parent.name or session_title(path), path.stem, name),
            "pinned": False,
            "sub_agent_params": parent.sub_agent_params,
            "scope": parent.scope,
            "forked_from": path.stem,
            "forked_at": at,
            "forked_mode": mode,
        }
        target_agent = (
            parent.pinned_target if parent.agent == "manager" else parent.agent
        )
    finally:
        parent.close()

    cut = target_index + 1 if mode == "through" else target_index
    # Copy the ACTIVE path, not every line before the cut: after `/tree` a
    # file can hold records from abandoned branches, and copying them would
    # give the fork a leaf somewhere the user never was. Linear/legacy files
    # have every record on the active path, so behavior is unchanged there.
    on_path = {id(node.record) for node in SessionTree.from_records(records).active_path()}
    new_path = path.parent / f"{meta_record['session_id']}.jsonl"
    out: list[str] = [json.dumps(meta_record, ensure_ascii=False)]
    for line, record in zip(lines[:cut], records[:cut]):
        if record is not None and record.get("type") in (
            "meta", "meta_update", "branch",
        ):
            # Effective metadata is already written into the new meta row; a
            # copied branch pointer would fight the new linear leaf.
            continue
        if (
            record is not None
            and record.get("type") in TREE_RECORD_TYPES
            and id(record) not in on_path
        ):
            continue
        out.append(line)
    tmp = new_path.with_name(f"{new_path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, new_path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise SessionAdminError("fork_failed") from exc
    return {
        "session_id": meta_record["session_id"],
        "session_uuid": meta_record["session_id"],
        "target": target_agent,
        "name": meta_record["name"],
    }


def move_session_file(
    source_root: Path, destination_root: Path, session_id: str
) -> str:
    """Move the JSONL to another project, keeping its id."""
    source = _path(source_root, session_id)
    _require_file(source)
    destination_dir = Path(destination_root).resolve() / SESSIONS_DIR
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / f"{source.stem}.jsonl"
    if destination.exists():
        raise MoveError("destination_exists")
    try:
        shutil.move(str(source), str(destination))
    except OSError as exc:
        raise MoveError("move_failed") from exc
    # Orbital spec 180 drops the parent's sub-agent thread rows. keeper keeps
    # the native ids in meta, so clear them: the moved session must not resume
    # a worker thread that belonged to the old project.
    session = Session.load(destination, destination_root)
    try:
        session.clear_native_threads()
        # The worktree belonged to the old project's repository. The caller
        # removed it first when safe; either way the session starts over in
        # the destination project folder.
        session.set_worktree(None)
    finally:
        session.close()
    return source.stem


def read_scope(root: Path, session_id: str, *, is_scratch: bool) -> dict[str, Any]:
    """Per-session scope; scratch defaults to ``all``, others to ``off``."""
    if not is_scratch:
        return {"mode": "off", "selected_project_ids": []}
    path = _path(root, session_id)
    if not path.is_file():
        return dict(DEFAULT_SCRATCH_SCOPE)
    session = Session.load(path, root)
    try:
        return dict(session.scope or DEFAULT_SCRATCH_SCOPE)
    finally:
        session.close()


def write_scope(
    root: Path, session_id: str, scope: dict[str, Any]
) -> dict[str, Any]:
    """Persist the scope as an append-only ``meta_update`` row."""
    path = _path(root, session_id)
    _require_file(path)
    session = Session.load(path, root)
    try:
        stored = session.set_scope(scope)
    finally:
        session.close()
    return dict(stored or scope)
