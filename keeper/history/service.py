# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Per-project file history: watcher, attribution, queries, restore.

One watchdog ``Observer`` watches every registered workspace. Events are only a
doorbell: the path and the moment it fired are remembered, and a settle window
later the file is read once, hashed and (if it changed) appended as a version.
A periodic reconcile catches events the OS dropped and changes made while keeper
was not running.

Attribution is time-based. The service keeps the intervals during which each
``(session_id, agent)`` was running (polled from ``RuntimeRegistry`` and the
queue runner, with ``agent.status`` broadcasts as an early hint). A version is
attributed to the interval that contains the *event's* timestamp, so a write
that lands while a turn ends still belongs to that turn.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import rules
from .diffview import _editor_of, build_view
from .store import HistoryStore, _atomic_write, sha256_bytes

SETTLE_SECONDS = 1.5
POLL_SECONDS = 1.0
RECONCILE_SECONDS = 600.0
RUNNING_STATUSES = frozenset({"running", "waiting", "pending_approval"})
CLOSED_KEEP = 300


class HistoryUnavailable(RuntimeError):
    pass


class HistoryBusy(RuntimeError):
    pass


@dataclass
class _Active:
    session_id: str
    agent: str
    start: float
    end: float | None = None


@dataclass
class _Pending:
    ts: float


@dataclass
class _Project:
    pid: str
    root: Path
    store: HistoryStore
    status: str = "building"
    reason: str | None = None
    ready: bool = False
    baseline: bool = True
    watch: Any = None
    pending: dict[str, _Pending] = field(default_factory=dict)
    last_event: float = 0.0
    last_reconcile: float = 0.0
    skipped_size: int = 0
    skipped_binary: int = 0


def _iso(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


def iso_to_epoch(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _read_file(abs_path: Path) -> bytes | None:
    try:
        if not abs_path.is_file():
            return None
        return abs_path.read_bytes()
    except OSError:
        return None


def _session_boundary(root: Path, session_id: str | None, at: str, role: str | None) -> float | None:
    """The message row's own epoch timestamp, matched the way /fork matches it."""
    if not session_id:
        return None
    from keeper.session import SESSIONS_DIR

    path = Path(root) / SESSIONS_DIR / f"{session_id}.jsonl"
    if not path.is_file():
        return None
    fallback = path.stat().st_mtime
    first_any: float | None = None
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
                if not isinstance(record, dict) or record.get("type") != "message":
                    continue
                message = record.get("message")
                if not isinstance(message, dict):
                    continue
                if _iso(record.get("ts")) != at:
                    continue
                ts = record.get("ts")
                stamp = float(ts) if isinstance(ts, (int, float)) else fallback
                if first_any is None:
                    first_any = stamp
                if role is None or message.get("role") == role:
                    return stamp
    except OSError:
        return None
    return first_any


class HistoryService:
    def __init__(
        self,
        *,
        runtimes: Any = None,
        queue_runners: Any = None,
        debug: bool = False,
        watch: bool = True,
    ) -> None:
        self.runtimes = runtimes
        self.queue_runners = queue_runners
        self.debug = debug
        self.use_watch = watch
        self.projects: dict[str, _Project] = {}
        self._lock = threading.RLock()
        self._observer = None
        self._observer_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active: dict[str, dict[tuple[str, str], float]] = {}
        self._closed: list[_Active] = []
        self._last_sync = 0.0
        self.started = False

    # ---------- lifecycle ----------

    def start(self) -> None:
        self.started = True
        if self.use_watch:
            try:
                from watchdog.observers import Observer

                self._observer = Observer()
                self._observer.daemon = True
                self._observer.start()
            except Exception as exc:  # noqa: BLE001
                self._observer = None
                self._observer_error = f"observer_failed: {exc}"
        self.sync_projects()
        self._thread = threading.Thread(
            target=self._loop, name="keeper-file-history", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=2)
            except Exception:  # noqa: BLE001
                pass

    def sync_projects(self) -> None:
        try:
            from keeper.projects import load_registry

            projects = load_registry().projects
        except Exception:  # noqa: BLE001
            return
        known = {pid: Path(project.root) for pid, project in projects.items()}
        with self._lock:
            for pid in list(self.projects):
                if pid not in known:
                    self._remove_project(pid)
            for pid, root in known.items():
                existing = self.projects.get(pid)
                if existing is not None and existing.root == root.resolve():
                    continue
                if existing is not None:
                    self._remove_project(pid)
                self._add_project(pid, root)

    def _add_project(self, pid: str, root: Path) -> None:
        root = root.resolve()
        if not root.is_dir():
            proj = _Project(pid, root, HistoryStore(root), status="unavailable",
                            reason="workspace_missing")
            self.projects[pid] = proj
            return
        store = HistoryStore(root)
        first = not store.exists()
        try:
            store.load()
        except Exception as exc:  # noqa: BLE001
            proj = _Project(pid, root, store, status="unavailable",
                            reason=f"store_unreadable: {exc}")
            self.projects[pid] = proj
            return
        proj = _Project(
            pid, root, store,
            status="building" if first else "watching",
            ready=not first,
            baseline=first,
        )
        self.projects[pid] = proj
        if self._observer is not None:
            try:
                proj.watch = self._observer.schedule(
                    _Doorbell(self, proj), str(root), recursive=True
                )
            except Exception as exc:  # noqa: BLE001
                proj.status = "unavailable"
                proj.reason = f"observer_failed: {exc}"
        elif self.use_watch:
            proj.status = "unavailable"
            proj.reason = self._observer_error or "observer_failed"

    def _remove_project(self, pid: str) -> None:
        proj = self.projects.pop(pid, None)
        if proj is None:
            return
        if proj.watch is not None and self._observer is not None:
            try:
                self._observer.unschedule(proj.watch)
            except Exception:  # noqa: BLE001
                pass
        self._active.pop(pid, None)

    # ---------- watcher thread ----------

    def _loop(self) -> None:
        while not self._stop.wait(0.2):
            now = time.time()
            try:
                self._poll_active(now)
                # A project created since startup gets its watcher without
                # waiting for its first history request.
                if now - self._last_sync >= 15:
                    self._last_sync = now
                    self.sync_projects()
            except Exception:  # noqa: BLE001
                if self.debug:
                    raise
            for proj in list(self.projects.values()):
                try:
                    if proj.baseline and not proj.ready:
                        self._reconcile(proj, "baseline")
                        continue
                    if proj.pending and now - proj.last_event >= SETTLE_SECONDS:
                        self._flush(proj)
                    if proj.ready and now - proj.last_reconcile >= RECONCILE_SECONDS:
                        self._reconcile(proj, "closed")
                except Exception:  # noqa: BLE001
                    if self.debug:
                        raise

    def poll_now(self) -> None:
        """Early convergence from a status broadcast (the 1s poll is the base)."""
        self._poll_active(time.time())

    def _poll_active(self, now: float) -> None:
        seen: dict[str, set[tuple[str, str]]] = {}
        for pid, proj in self.projects.items():
            keys: set[tuple[str, str]] = set()
            if self.runtimes is not None:
                try:
                    for runtime in self.runtimes.all_for_project(pid) or []:
                        if getattr(runtime, "status", None) not in RUNNING_STATUSES:
                            continue
                        session = getattr(runtime, "session", None)
                        sid = getattr(session, "session_id", None)
                        if not sid:
                            continue
                        agent = getattr(runtime, "agent", None) or "manager"
                        keys.add((str(sid), str(agent)))
                except Exception:  # noqa: BLE001
                    pass
            if self.queue_runners is not None:
                try:
                    runner = self.queue_runners.get(pid)
                    if runner is not None and runner.state() == "running":
                        from keeper.tasks import TaskStore

                        task = TaskStore.load(proj.root).running()
                        if task is not None and task.last_session_id:
                            keys.add((str(task.last_session_id), str(task.agent or "manager")))
                except Exception:  # noqa: BLE001
                    pass
            seen[pid] = keys
        with self._lock:
            for pid, keys in seen.items():
                live = self._active.setdefault(pid, {})
                for key in list(live):
                    if key not in keys:
                        self._closed.append(_Active(key[0], key[1], live[key], now))
                        del live[key]
                for key in keys:
                    live.setdefault(key, now)
            if len(self._closed) > CLOSED_KEEP:
                self._closed = self._closed[-CLOSED_KEEP:]

    def _attribute(self, pid: str, ts: float) -> dict[str, Any]:
        matches: list[tuple[str, str]] = []
        starts: dict[tuple[str, str], float] = {}
        with self._lock:
            for (sid, agent), start in self._active.get(pid, {}).items():
                if start <= ts:
                    matches.append((sid, agent))
                    starts[(sid, agent)] = start
            # A turn that ended within the settle window still owns the write.
            for item in self._closed:
                key = (item.session_id, item.agent)
                if item.start <= ts <= (item.end or ts) and key not in starts:
                    matches.append(key)
                    starts[key] = item.start
        if not matches:
            return {"attrib": {"kind": "outside"}, "session_id": None,
                    "agent": None, "turn": None, "group": None}
        sessions = [
            {"session_id": sid, "agents": [agent]} for sid, agent in matches
        ]
        ambiguous = len(matches) > 1
        attrib: dict[str, Any] = {
            "kind": "tool",
            "sessions": sessions,
        }
        if ambiguous:
            attrib["ambiguous"] = True
        if len(matches) == 1:
            sid, agent = matches[0]
            start = starts.get((sid, agent))
            turn = (
                {"session_id": sid, "from_ts": start, "to_ts": None}
                if start is not None else None
            )
            group = f"{sid}:{int(start)}" if start is not None else None
            return {"attrib": attrib, "session_id": sid, "agent": agent,
                    "turn": turn, "group": group}
        return {"attrib": attrib, "session_id": None, "agent": None,
                "turn": None, "group": None}

    # ---------- event -> version ----------

    def note_event(self, pid: str, rel: str, ts: float | None = None) -> None:
        proj = self.projects.get(pid)
        if proj is None or not proj.ready:
            return
        rel = rules.to_rel(rel)
        if rules.is_denied(rel):
            return
        with self._lock:
            proj.pending[rel] = _Pending(time.time() if ts is None else ts)
            proj.last_event = time.time()

    def _flush(self, proj: _Project) -> None:
        with self._lock:
            pending = list(proj.pending.items())
            proj.pending.clear()
        for rel, meta in pending:
            if rules.is_denied(rel):
                continue
            abs_path = proj.root / rel
            try:
                stat = abs_path.stat()
            except OSError:
                stat = None
            if stat is not None and stat.st_size > rules.MAX_TRACK_BYTES:
                proj.skipped_size += 1
                continue
            data = _read_file(abs_path) if stat is not None else None
            current = proj.store.current(rel)
            if data is None and (current is None or current.get("sha") is None):
                continue
            same = (
                data is not None
                and current is not None
                and current.get("sha") == sha256_bytes(data)
            )
            if same:
                continue
            attribution = self._attribute(proj.pid, meta.ts)
            proj.store.record(
                rel,
                data,
                attrib=attribution["attrib"],
                ts=meta.ts,
                mtime_ns=stat.st_mtime_ns if stat is not None else None,
                session_id=attribution["session_id"],
                agent=attribution["agent"],
                turn=attribution["turn"],
                group=attribution["group"],
            )
        proj.store.prune_if_needed()

    def _reconcile(self, proj: _Project, mode: str) -> None:
        root = proj.root
        seen: set[str] = set()
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                name for name in dirnames
                if not rules.is_denied(
                    rules.to_rel(os.path.relpath(os.path.join(dirpath, name), root))
                )
            ]
            for name in filenames:
                full = Path(dirpath) / name
                rel = rules.to_rel(os.path.relpath(full, root))
                if rules.is_denied(rel):
                    continue
                scanned += 1
                if scanned > 200_000:
                    break
                try:
                    stat = full.stat()
                except OSError:
                    continue
                if stat.st_size > rules.MAX_TRACK_BYTES:
                    proj.skipped_size += 1
                    continue
                seen.add(rel)
                current = proj.store.current(rel)
                # A full reconcile does not need to re-read a file whose size
                # and mtime match what the last version recorded; that is the
                # whole point of the periodic pass being cheap.
                if (
                    mode != "baseline"
                    and current is not None
                    and current.get("sha") is not None
                    and current.get("size") == stat.st_size
                    and current.get("mtime_ns") == stat.st_mtime_ns
                ):
                    continue
                data = _read_file(full)
                if data is None:
                    continue
                if current is not None and current.get("sha") == sha256_bytes(data):
                    continue
                if mode == "baseline":
                    proj.store.record(
                        rel, data, kind="baseline",
                        attrib={"kind": "baseline"},
                        ts=time.time(), mtime_ns=stat.st_mtime_ns,
                    )
                else:
                    attribution = self._attribute(proj.pid, time.time())
                    proj.store.record(
                        rel, data,
                        attrib=attribution["attrib"],
                        ts=time.time(), mtime_ns=stat.st_mtime_ns,
                        session_id=attribution["session_id"],
                        agent=attribution["agent"],
                        turn=attribution["turn"],
                        group=attribution["group"],
                    )
                if rules.is_binary(data):
                    proj.skipped_binary += 1
            if scanned > 200_000:
                break
        for rel, current in list(self._current_paths(proj)):
            if current.get("sha") is None or rel in seen:
                continue
            if rules.is_denied(rel):
                continue
            attribution = self._attribute(proj.pid, time.time())
            proj.store.record(
                rel, None,
                attrib=attribution["attrib"],
                ts=time.time(),
                session_id=attribution["session_id"],
                agent=attribution["agent"],
                turn=attribution["turn"],
                group=attribution["group"],
            )
        proj.store.prune_if_needed()
        proj.last_reconcile = time.time()
        if mode == "baseline":
            proj.baseline = False
            proj.ready = True
            proj.status = "watching"

    @staticmethod
    def _current_paths(proj: _Project) -> list[tuple[str, dict[str, Any]]]:
        with proj.store.lock:
            return list(proj.store._current.items())

    def reconcile_now(self, pid: str, mode: str = "closed") -> None:
        """Test/smoke helper: run one synchronous pass."""
        proj = self.projects[pid]
        self._reconcile(proj, mode)

    def wait_ready(self, pid: str, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            proj = self.projects.get(pid)
            if proj is None:
                return False
            if proj.ready or proj.status == "unavailable":
                return proj.ready
            time.sleep(0.05)
        return False

    # ---------- read APIs ----------

    def _project(self, pid: str) -> _Project:
        proj = self.projects.get(pid)
        if proj is None:
            # A project created since the last poll: pick up the registry now.
            self.sync_projects()
            proj = self.projects.get(pid)
        if proj is None:
            raise HistoryUnavailable("project_not_found")
        if proj.status == "unavailable":
            raise HistoryUnavailable(proj.reason or "unavailable")
        return proj

    def status(self, pid: str) -> dict[str, Any]:
        if self.use_watch and not self.started:
            return {"status": "unavailable", "reason": "file_history_disabled",
                    "has_changes": False}
        try:
            proj = self._project(pid)
        except HistoryUnavailable as exc:
            return {"status": "unavailable", "reason": str(exc),
                    "has_changes": False}
        return {
            "status": "building" if not proj.ready else "watching",
            "reason": proj.reason,
            "has_changes": proj.store.has_changes(),
            "store_bytes": proj.store.total_bytes,
            "tracked_files": proj.store.tracked_files,
            "skipped": {"binary": proj.skipped_binary, "size": proj.skipped_size},
        }

    def versions(self, pid: str, path: str) -> dict[str, Any]:
        proj = self._project(pid)
        rel = rules.to_rel(path)
        if rules.is_denied(rel):
            return {"path": rel, "status": proj.status,
                    "whole_file_only": False, "versions": [],
                    "skipped_reason": "ignored"}
        records = proj.store.versions_for(rel)
        current = proj.store.current(rel)
        current_v = current.get("v") if current else None
        out = []
        for record in records:
            out.append(self._version_payload(record, current_v))
        skipped = None
        if current is None or current.get("sha") is None:
            skipped = "missing"
        return {
            "path": rel,
            "status": "building" if not proj.ready else "watching",
            "whole_file_only": bool(current and current.get("whole_file_only")),
            "versions": out,
            "skipped_reason": skipped,
        }

    @staticmethod
    def _version_payload(record: dict[str, Any], current_v: int | None) -> dict[str, Any]:
        return {
            "v": record.get("v"),
            "ts": _iso(record.get("ts")),
            "kind": record.get("kind"),
            "sha": record.get("sha"),
            "prev_sha": record.get("prev_sha"),
            "size": record.get("size"),
            "added": record.get("added"),
            "removed": record.get("removed"),
            "lines": record.get("lines"),
            "attrib": record.get("attrib") or {"kind": "outside"},
            "ambiguous": bool((record.get("attrib") or {}).get("ambiguous")),
            "name": record.get("name"),
            "turn": record.get("turn"),
            "group": record.get("group") or f"v{record.get('v')}",
            "current": record.get("v") == current_v,
            "whole_file_only": bool(record.get("whole_file_only")),
        }

    def view(
        self, pid: str, path: str, version: int, from_version: int | None = None
    ) -> dict[str, Any] | None:
        proj = self._project(pid)
        rel = rules.to_rel(path)
        record = proj.store.version_by_id(version)
        if record is None or record.get("path") != rel:
            return None
        from_record = (
            proj.store.version_by_id(from_version) if from_version is not None else None
        )
        return build_view(proj.store, rel, record, from_record=from_record)

    # ---------- turn ----------

    def turn(
        self, pid: str, session_id: str, from_ts: str, to_ts: str | None
    ) -> dict[str, Any]:
        proj = self._project(pid)
        # The client sends the row's ISO stamp, which is truncated to whole
        # seconds. Resolve the row's real epoch timestamp from the session so a
        # baseline written in the same second is still "before the turn".
        start = _session_boundary(proj.root, session_id, from_ts, "user")
        if start is None:
            start = iso_to_epoch(from_ts)
        end = (
            _session_boundary(proj.root, session_id, to_ts, "user")
            if to_ts else None
        )
        if end is None:
            end = iso_to_epoch(to_ts)
        if start is None:
            start = 0.0
        if end is None:
            end = float("inf")
        records: list[dict[str, Any]] = []
        with proj.store.lock:
            for record in proj.store.records:
                if record.get("session_id") != session_id:
                    continue
                ts = record.get("ts")
                if not isinstance(ts, (int, float)):
                    continue
                if start <= float(ts) < end:
                    records.append(record)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            grouped.setdefault(record.get("path"), []).append(record)
        files = []
        for path, items in grouped.items():
            items.sort(key=lambda rec: rec.get("v") or 0)
            before = self._before(proj, path, start)
            last = items[-1]
            current = proj.store.current(path)
            current_sha = current.get("sha") if current else None
            turn_sha = last.get("sha")
            kind = (
                "delete" if last.get("kind") == "delete"
                else "create" if before is None or before.get("sha") is None
                else "modify"
            )
            later = None
            if current_sha != turn_sha:
                later = self._later_editor(proj, path, last.get("ts") or 0)
            files.append({
                "path": path,
                "kind": kind,
                "added": last.get("added"),
                "removed": last.get("removed"),
                "lines": last.get("lines"),
                "before_sha": before.get("sha") if before else None,
                "turn_sha": turn_sha,
                "current_sha": current_sha,
                "before_size": before.get("size") if before else None,
                "turn_size": last.get("size"),
                "clean": current_sha == turn_sha,
                "later_editor": later,
                "ambiguous": any(
                    (item.get("attrib") or {}).get("ambiguous") for item in items
                ),
                "whole_file_only": bool(last.get("whole_file_only")),
                "first_v": items[0].get("v"),
                "last_v": last.get("v"),
                "editor": _editor_of(last),
            })
        files.sort(key=lambda item: item["path"])
        return {
            "status": "building" if not proj.ready else "watching",
            "session_id": session_id,
            "from_ts": from_ts,
            "to_ts": to_ts,
            "files": files,
            "no_history": 0,
        }

    @staticmethod
    def _before(proj: _Project, path: str, start: float) -> dict[str, Any] | None:
        with proj.store.lock:
            for record in reversed(proj.store.by_path.get(path, [])):
                ts = record.get("ts")
                if isinstance(ts, (int, float)) and float(ts) < start:
                    return record
        return None

    @staticmethod
    def _later_editor(proj: _Project, path: str, after: float) -> dict[str, Any] | None:
        with proj.store.lock:
            for record in proj.store.by_path.get(path, []):
                ts = record.get("ts")
                if isinstance(ts, (int, float)) and float(ts) > after:
                    return _editor_of(record)
        return None

    # ---------- rewind preview ----------

    def at(
        self,
        pid: str,
        *,
        session_id: str | None,
        at: str,
        mode: str = "before",
        role: str | None = None,
    ) -> dict[str, Any]:
        proj = self._project(pid)
        boundary = _session_boundary(proj.root, session_id, at, role)
        if boundary is None:
            boundary = iso_to_epoch(at)
        if boundary is None:
            raise HistoryUnavailable("bad_timestamp")
        strict = mode != "through"
        files = []
        with proj.store.lock:
            paths = list(proj.store.by_path.keys())
        for rel in paths:
            if rules.is_denied(rel) or rules.is_protected_memory(rel):
                continue
            versions = proj.store.by_path.get(rel, [])
            target: dict[str, Any] | None = None
            first_ts: float | None = None
            for record in versions:
                ts = record.get("ts")
                if not isinstance(ts, (int, float)):
                    continue
                if first_ts is None or float(ts) < first_ts:
                    first_ts = float(ts)
                if (float(ts) < boundary) if strict else (float(ts) <= boundary):
                    # Versions are ordered by v, and a delayed flush can carry
                    # an earlier wall-clock stamp than a later reconcile, so do
                    # not break on the first out-of-window record.
                    target = record
            if target is None:
                if first_ts is None or first_ts <= boundary:
                    continue
                # The file's first recorded version is a baseline taken when
                # history began; a rewind to before that moment cannot know
                # whether the file existed. Leave it alone rather than delete.
                if versions and versions[0].get("kind") == "baseline":
                    continue
                target_sha = None
            else:
                target_sha = target.get("sha") if target.get("kind") != "delete" else None
            current_data = _read_file(proj.root / rel)
            current_sha = sha256_bytes(current_data) if current_data is not None else None
            if current_sha == target_sha:
                continue
            kind = (
                "delete" if target_sha is None and current_sha is not None
                else "create" if current_sha is None and target_sha is not None
                else "modify"
            )
            editor = _editor_of(target) if target is not None else {
                "v": 0, "ts": "", "kind": "outside", "agents": [],
                "ambiguous": False, "session_id": None, "session_name": None,
                "neutral": True,
            }
            files.append({
                "path": rel,
                "kind": kind,
                "added": None,
                "removed": None,
                "lines": None,
                "before_sha": target_sha,
                "turn_sha": target_sha,
                "current_sha": current_sha,
                # "before" is what the file is now; "turn" is what the rewind
                # writes, so the sheet's size label reads current → target.
                "before_size": len(current_data) if current_data is not None else None,
                "turn_size": target.get("size") if target else None,
                "clean": True,
                "later_editor": None,
                "ambiguous": False,
                "whole_file_only": bool(target and target.get("whole_file_only")),
                "first_v": versions[0].get("v") if versions else 0,
                "last_v": target.get("v") if target else 0,
                "editor": editor,
            })
        files.sort(key=lambda item: item["path"])
        return {
            "status": "building" if not proj.ready else "watching",
            "session_id": session_id or "",
            "from_ts": at,
            "to_ts": None,
            "files": files,
            "no_history": 0,
        }

    # ---------- restore ----------

    def restore(
        self,
        pid: str,
        items: list[dict[str, Any]],
        *,
        session_id: str | None = None,
        from_ts: str | None = None,
    ) -> list[dict[str, Any]]:
        proj = self._project(pid)
        if self._project_busy(pid):
            raise HistoryBusy("session_running")
        results = []
        for item in items:
            results.append(
                self._restore_one(proj, item, session_id=session_id, from_ts=from_ts)
            )
        proj.store.prune_if_needed()
        return results

    def _project_busy(self, pid: str) -> bool:
        with self._lock:
            if self._active.get(pid):
                return True
        # The interval poll runs once a second; a turn that started since then
        # must still block a restore.
        if self.runtimes is not None:
            try:
                for runtime in self.runtimes.all_for_project(pid) or []:
                    if getattr(runtime, "status", None) in RUNNING_STATUSES:
                        return True
            except Exception:  # noqa: BLE001
                pass
        if self.queue_runners is not None:
            try:
                runner = self.queue_runners.get(pid)
                if runner is not None and runner.state() == "running":
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _restore_one(
        self,
        proj: _Project,
        item: dict[str, Any],
        *,
        session_id: str | None,
        from_ts: str | None,
    ) -> dict[str, Any]:
        rel = rules.to_rel(str(item.get("path") or ""))
        out: dict[str, Any] = {"path": rel}
        if not rel or rules.is_denied(rel):
            return {**out, "status": "refused", "reason": "not_tracked"}
        if rules.is_protected_memory(rel):
            return {**out, "status": "refused", "reason": "protected_memory"}
        abs_path = (proj.root / rel).resolve()
        try:
            abs_path.relative_to(proj.root)
        except ValueError:
            return {**out, "status": "refused", "reason": "outside_workspace"}
        known = proj.store.current(rel)
        if known is None:
            try:
                if abs_path.is_file() and abs_path.stat().st_size > rules.MAX_CREATE_BYTES:
                    return {**out, "status": "refused", "reason": "too_large"}
            except OSError:
                pass
        try:
            current = abs_path.read_bytes() if abs_path.is_file() else None
        except PermissionError:
            return {**out, "status": "busy"}
        except OSError:
            return {**out, "status": "busy"}
        current_sha = sha256_bytes(current) if current is not None else None
        expect_sha = item.get("expect_sha")
        if current_sha != expect_sha:
            return {**out, "status": "conflict", "current_sha": current_sha}
        target_sha = item.get("sha")
        if target_sha == current_sha:
            return {**out, "status": "ok", "current_sha": current_sha,
                    "unchanged": True}
        # Whatever is about to be replaced is captured first, so the restore
        # toast's undo can put it back even if the watcher had not seen it.
        entry = proj.store.current(rel)
        if current_sha != (entry.get("sha") if entry else None):
            proj.store.record(
                rel, current, attrib={"kind": "outside"}, ts=time.time()
            )
        source = proj.store.version_by_id(item["version"]) if item.get("version") else None
        attrib: dict[str, Any] = {"kind": "restore", "by": "user"}
        if source is not None:
            attrib["from_v"] = source.get("v")
            attrib["from_ts"] = _iso(source.get("ts"))
        turn = None
        group = None
        if session_id:
            attrib["sessions"] = [{"session_id": session_id, "agents": []}]
        if from_ts:
            attrib["from_ts"] = from_ts
        if target_sha is None:
            try:
                if abs_path.is_file():
                    abs_path.unlink()
            except PermissionError:
                return {**out, "status": "busy"}
            except OSError as exc:
                return {**out, "status": "refused", "reason": str(exc)}
            record = proj.store.record(
                rel, None, kind="delete", attrib=attrib,
                session_id=session_id, agent=None,
            )
            return {**out, "status": "ok", "current_sha": None,
                    "version": record.get("v")}
        if not isinstance(target_sha, str) or not proj.store.has_blob(target_sha):
            return {**out, "status": "refused", "reason": "unknown_version"}
        data = proj.store.get_blob(target_sha)
        if data is None:
            return {**out, "status": "refused", "reason": "unknown_version"}
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _atomic_write(abs_path, data)
            stat = abs_path.stat()
        except PermissionError:
            return {**out, "status": "busy"}
        except OSError as exc:
            return {**out, "status": "refused", "reason": str(exc)}
        record = proj.store.record(
            rel, data, kind="restore", attrib=attrib,
            session_id=session_id, agent=None,
            mtime_ns=stat.st_mtime_ns, turn=turn, group=group,
        )
        return {**out, "status": "ok",
                "current_sha": record.get("sha"),
                "version": record.get("v")}

    # ---------- misc ----------

    def set_name(self, pid: str, path: str, sha: str, name: str) -> dict[str, Any]:
        proj = self._project(pid)
        rel = rules.to_rel(path)
        proj.store.set_name(rel, sha, name)
        return {"path": rel, "sha": sha, "name": name}

    def note_user_write(self, root: Path, rel: str) -> None:
        root = root.resolve()
        proj = next(
            (item for item in self.projects.values() if item.root == root), None
        )
        if proj is None or not proj.ready:
            return
        rel = rules.to_rel(rel)
        if rules.is_denied(rel):
            return
        data = _read_file(root / rel)
        if data is None:
            return
        current = proj.store.current(rel)
        if current is not None and current.get("sha") == sha256_bytes(data):
            return
        proj.store.record(
            rel, data, attrib={"kind": "user"}, ts=time.time()
        )


try:
    from watchdog.events import FileSystemEventHandler as _FSHandler
except Exception:  # noqa: BLE001
    class _FSHandler:  # type: ignore[no-redef]
        pass


class _Doorbell(_FSHandler):
    """Watchdog handler: string tests and a hop into the service, nothing else."""

    def __init__(self, service: HistoryService, proj: _Project) -> None:
        super().__init__()
        self.service = service
        self.proj = proj

    def dispatch(self, event: Any) -> None:
        try:
            if getattr(event, "is_directory", False):
                return
            paths = [getattr(event, "src_path", None)]
            dest = getattr(event, "dest_path", None)
            if dest:
                paths.append(dest)
            now = time.time()
            for path in paths:
                if not path:
                    continue
                try:
                    rel = os.path.relpath(path, self.proj.root)
                except ValueError:
                    continue
                self.service.note_event(self.proj.pid, rel, now)
        except Exception:  # noqa: BLE001
            return
