# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Content-addressed file versions inside ``<workspace>/.agent/file-history``.

Layout::

    .agent/file-history/
        blobs/<sha256>      one file per distinct content (never rewritten)
        index.jsonl         append-only version records, one JSON object a line

The store is deliberately plain: load() rebuilds every in-memory index from the
JSONL, so a crashed write costs at most the last line, and there is no second
state file to fall out of sync. Threads share one store (the watcher thread and
an HTTP route may record at the same time); every mutation takes the lock.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import rules

HISTORY_DIR = Path(".agent") / "file-history"
INDEX_NAME = "index.jsonl"
BLOBS_DIR = "blobs"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _text_stats(old: bytes | None, new: bytes | None) -> tuple[int | None, int | None, int | None]:
    """(added, removed, lines) for two text blobs; all None for binaries."""
    old_text = rules.text_of(old)
    new_text = rules.text_of(new)
    if old is not None and old_text is None:
        return None, None, None
    if new is not None and new_text is None:
        return None, None, None
    old_lines = old_text.splitlines() if old_text is not None else []
    new_lines = new_text.splitlines() if new_text is not None else []
    added = removed = 0
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed, len(new_lines) if new is not None else None


class HistoryStore:
    def __init__(self, root: Path | str, *, cap_bytes: int | None = None) -> None:
        self.root = Path(root).resolve()
        self.home = self.root / HISTORY_DIR
        self.index_path = self.home / INDEX_NAME
        self.blobs = self.home / BLOBS_DIR
        self.lock = threading.RLock()
        self.cap_bytes = cap_bytes or rules.STORE_CAP_BYTES
        self.records: list[dict[str, Any]] = []
        self.by_path: dict[str, list[dict[str, Any]]] = {}
        self._current: dict[str, dict[str, Any]] = {}
        self._by_id: dict[int, dict[str, Any]] = {}
        self._total_bytes = 0
        self._next_v = 1

    # ---------- load / index ----------

    def exists(self) -> bool:
        return self.index_path.is_file()

    def load(self) -> None:
        with self.lock:
            self.records.clear()
            self.by_path.clear()
            self._current.clear()
            self._by_id.clear()
            self._next_v = 1
            duplicates = False
            if self.index_path.is_file():
                with self.index_path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            record = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(record, dict):
                            v = record.get("v")
                            if isinstance(v, int) and v in self._by_id:
                                duplicates = True
                            self._ingest(record)
            self._measure()
            # A corrupted/duplicated append-only log must not stay bloated on
            # disk: compact it back to the deduplicated record set once.
            if duplicates:
                self._rewrite_index()

    def _ingest(self, record: dict[str, Any]) -> None:
        v = record.get("v")
        path = record.get("path")
        if not isinstance(v, int) or not isinstance(path, str) or not path:
            return
        if v in self._by_id:
            return
        record.setdefault("attrib", {"kind": "outside"})
        self._by_id[v] = record
        self.records.append(record)
        self.by_path.setdefault(path, []).append(record)
        self._current[path] = record
        self._next_v = max(self._next_v, v + 1)

    def _measure(self) -> None:
        sizes: dict[str, int] = {}
        for record in self.records:
            sha = record.get("sha")
            if not isinstance(sha, str) or sha in sizes:
                continue
            try:
                sizes[sha] = (self.blobs / sha).stat().st_size
            except OSError:
                sizes[sha] = 0
        self._total_bytes = sum(sizes.values())

    # ---------- blobs ----------

    def blob_path(self, sha: str) -> Path:
        return self.blobs / sha

    def has_blob(self, sha: str) -> bool:
        return self.blob_path(sha).is_file()

    def put_blob(self, data: bytes, sha: str | None = None) -> str:
        digest = sha or sha256_bytes(data)
        target = self.blob_path(digest)
        if not target.is_file():
            _atomic_write(target, data)
            self._total_bytes += len(data)
        return digest

    def get_blob(self, sha: str) -> bytes | None:
        with self.lock:
            try:
                return self.blob_path(sha).read_bytes()
            except OSError:
                return None

    # ---------- queries ----------

    def current(self, rel: str) -> dict[str, Any] | None:
        with self.lock:
            return self._current.get(rules.to_rel(rel))

    def versions_for(self, rel: str) -> list[dict[str, Any]]:
        """Newest first, as the history column expects."""
        with self.lock:
            return list(reversed(self.by_path.get(rules.to_rel(rel), [])))

    def version_by_id(self, v: int) -> dict[str, Any] | None:
        with self.lock:
            return self._by_id.get(v)

    def has_changes(self) -> bool:
        with self.lock:
            return any(rec.get("kind") != "baseline" for rec in self.records)

    @property
    def total_bytes(self) -> int:
        return self._total_bytes

    @property
    def tracked_files(self) -> int:
        with self.lock:
            return sum(1 for rec in self._current.values() if rec.get("sha"))

    # ---------- writes ----------

    def record(
        self,
        rel: str,
        data: bytes | None,
        *,
        kind: str | None = None,
        attrib: dict[str, Any] | None = None,
        ts: float | None = None,
        mtime_ns: int | None = None,
        session_id: str | None = None,
        agent: str | None = None,
        turn: dict[str, Any] | None = None,
        group: str | None = None,
    ) -> dict[str, Any]:
        """Append one version. ``data=None`` records a deletion."""
        rel = rules.to_rel(rel)
        with self.lock:
            previous = self._current.get(rel)
            prev_sha = previous.get("sha") if previous else None
            prev_size = previous.get("size") if previous else None
            prev_data = self.get_blob(prev_sha) if isinstance(prev_sha, str) else None
            sha = self.put_blob(data) if data is not None else None
            if kind is None:
                if data is None:
                    kind = "delete"
                elif previous is None or prev_sha is None:
                    kind = "create"
                else:
                    kind = "modify"
            added, removed, lines = _text_stats(prev_data, data)
            v = self._next_v
            self._next_v += 1
            stamp = time.time() if ts is None else float(ts)
            record: dict[str, Any] = {
                "v": v,
                "ts": stamp,
                "path": rel,
                "kind": kind,
                "sha": sha,
                "prev_sha": prev_sha,
                "size": len(data) if data is not None else None,
                "prev_size": prev_size,
                "attrib": attrib or {"kind": "outside"},
                "session_id": session_id,
                "agent": agent,
                "turn": turn,
                "group": group or f"v{v}",
                "added": added,
                "removed": removed,
                "lines": lines,
                "whole_file_only": data is not None and rules.is_binary(data),
                "name": None,
                "mtime_ns": mtime_ns,
            }
            self._append(record)
            self._ingest(record)
            return record

    def _append(self, record: dict[str, Any]) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        with self.index_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()

    def set_name(self, rel: str, sha: str, name: str | None) -> list[dict[str, Any]]:
        """Name every version of *rel* with *sha*; returns updated records."""
        with self.lock:
            changed = []
            for record in self.by_path.get(rules.to_rel(rel), []):
                if record.get("sha") == sha:
                    record["name"] = name
                    changed.append(record)
            if changed:
                self._rewrite_index()
            return changed

    def _rewrite_index(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        body = "".join(
            json.dumps(record, ensure_ascii=False) + "\n" for record in self.records
        ).encode("utf-8")
        _atomic_write(self.index_path, body)

    def prune_if_needed(self) -> int:
        """Drop the oldest versions until the blob store fits the cap.

        Baseline and each file's newest version are kept: pruning them would
        make the current file unrestorable. A path whose *target* version was
        pruned shows up as ``refused: unknown_version`` rather than silently
        restoring wrong contents.
        """
        with self.lock:
            if self._total_bytes <= self.cap_bytes:
                return 0
            target = int(self.cap_bytes * rules.PRUNE_TARGET_FRACTION)
            keep: set[int] = {
                records[-1]["v"]
                for records in self.by_path.values() if records
            }
            keep.update(
                rec["v"] for rec in self.records if rec.get("kind") == "baseline"
            )
            sizes: dict[str, int] = {}
            refs: dict[str, int] = {}
            for record in self.records:
                sha = record.get("sha")
                if isinstance(sha, str):
                    refs[sha] = refs.get(sha, 0) + 1
                    if sha not in sizes:
                        try:
                            sizes[sha] = (self.blobs / sha).stat().st_size
                        except OSError:
                            sizes[sha] = 0
            size = self._total_bytes
            dropped: list[dict[str, Any]] = []
            for record in sorted(self.records, key=lambda rec: rec["v"]):
                if size <= target:
                    break
                if record["v"] in keep:
                    continue
                dropped.append(record)
                sha = record.get("sha")
                if isinstance(sha, str):
                    refs[sha] -= 1
                    if refs[sha] == 0:
                        size -= sizes.get(sha, 0)
            if not dropped:
                return 0
            dropped_ids = {rec["v"] for rec in dropped}
            self.records = [
                rec for rec in self.records if rec["v"] not in dropped_ids
            ]
            referenced = {
                rec["sha"] for rec in self.records if isinstance(rec.get("sha"), str)
            }
            for sha in set(sizes) - referenced:
                try:
                    (self.blobs / sha).unlink()
                except OSError:
                    pass
            self.by_path.clear()
            self._current.clear()
            self._by_id.clear()
            for record in self.records:
                self._ingest(record)
            self._rewrite_index()
            self._measure()
            return len(dropped)
