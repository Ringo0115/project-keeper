# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""File-version history: store, turn attribution, rewind preview, restore."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

import pytest

from keeper.history import rules
from keeper.history.service import HistoryBusy, HistoryService, _Project
from keeper.history.store import HistoryStore


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _service(root: Path) -> tuple[HistoryService, _Project]:
    service = HistoryService(watch=False)
    proj = _Project("p", root, HistoryStore(root))
    proj.ready = True
    proj.baseline = False
    proj.status = "watching"
    service.projects["p"] = proj
    service._reconcile(proj, "baseline")
    return service, proj


def _session(root: Path, session_id: str, ts: float, role: str = "user") -> str:
    sessions = root / ".agent" / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    record = {
        "type": "message",
        "ts": ts,
        "id": "m1",
        "parent_id": None,
        "message": {"role": role, "content": "go"},
    }
    (sessions / f"{session_id}.jsonl").write_text(
        json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return _iso(ts)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_baseline_is_not_a_change_and_versions_newest_first(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    service, proj = _service(tmp_path)

    assert proj.store.has_changes() is False
    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    service.note_event("p", "a.txt")
    service._flush(proj)

    versions = service.versions("p", "a.txt")["versions"]
    assert [v["kind"] for v in versions] == ["modify", "baseline"]
    assert versions[0]["current"] is True
    assert proj.store.has_changes() is True


def test_turn_attributes_changes_and_reports_before_sha(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("bye\n", encoding="utf-8")
    service, proj = _service(tmp_path)

    start = time.time()
    at = _session(tmp_path, "s1", start)
    service._active["p"] = {("s1", "manager"): start}
    (tmp_path / "a.txt").write_text("one\nTWO\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("new\n", encoding="utf-8")
    (tmp_path / "gone.txt").unlink()
    for rel in ("a.txt", "new.txt", "gone.txt"):
        service.note_event("p", rel, time.time())
    service._flush(proj)

    turn = service.turn("p", "s1", at, None)
    files = {item["path"]: item for item in turn["files"]}
    assert files["a.txt"]["kind"] == "modify"
    assert files["a.txt"]["before_sha"] is not None
    assert files["new.txt"]["kind"] == "create"
    assert files["new.txt"]["before_sha"] is None
    assert files["gone.txt"]["kind"] == "delete"
    assert files["a.txt"]["clean"] is True


def test_rewind_preview_before_a_user_message_excludes_that_turn(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    service, proj = _service(tmp_path)

    start = time.time()
    at = _session(tmp_path, "s1", start)
    service._active["p"] = {("s1", "manager"): start}
    (tmp_path / "a.txt").write_text("one\nTWO\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("new\n", encoding="utf-8")
    service.note_event("p", "a.txt", time.time())
    service.note_event("p", "new.txt", time.time())
    service._flush(proj)

    preview = service.at("p", session_id="s1", at=at, mode="before")
    files = {item["path"]: item for item in preview["files"]}
    assert files["a.txt"]["before_sha"] == proj.store.versions_for("a.txt")[-1]["sha"]
    assert files["new.txt"]["kind"] == "delete"
    assert files["new.txt"]["before_sha"] is None


def test_rewind_through_an_assistant_row_keeps_that_turn(tmp_path: Path) -> None:
    service, proj = _service(tmp_path)
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    service._reconcile(proj, "closed")

    start = time.time()
    service._active["p"] = {("s1", "manager"): start}
    (tmp_path / "a.txt").write_text("one\nTWO\n", encoding="utf-8")
    service.note_event("p", "a.txt", time.time())
    service._flush(proj)
    at = _session(tmp_path, "s1", time.time(), role="assistant")

    preview = service.at(
        "p", session_id="s1", at=at, mode="through", role="assistant"
    )
    assert all(item["path"] != "a.txt" for item in preview["files"])


def test_restore_conflict_then_ok_and_delete(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    service, proj = _service(tmp_path)
    baseline = proj.store.versions_for("a.txt")[-1]

    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    service.note_event("p", "a.txt")
    service._flush(proj)
    current_sha = _sha((tmp_path / "a.txt").read_bytes())

    conflict = service.restore(
        "p",
        [{"path": "a.txt", "sha": baseline["sha"], "expect_sha": "deadbeef"}],
    )
    assert conflict[0]["status"] == "conflict"

    ok = service.restore(
        "p",
        [{"path": "a.txt", "sha": baseline["sha"], "expect_sha": current_sha}],
    )
    assert ok[0]["status"] == "ok"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "one\n"

    (tmp_path / "new.txt").write_text("x\n", encoding="utf-8")
    service.note_event("p", "new.txt")
    service._flush(proj)
    new_sha = _sha((tmp_path / "new.txt").read_bytes())
    deleted = service.restore(
        "p", [{"path": "new.txt", "sha": None, "expect_sha": new_sha}]
    )
    assert deleted[0]["status"] == "ok"
    assert not (tmp_path / "new.txt").exists()


def test_restore_refuses_memory_files_and_running_turns(tmp_path: Path) -> None:
    (tmp_path / "keeper").mkdir()
    (tmp_path / "keeper" / "PROJECT_STATE.md").write_text("# S\n", encoding="utf-8")
    service, proj = _service(tmp_path)
    baseline = proj.store.versions_for("keeper/PROJECT_STATE.md")[-1]
    (tmp_path / "keeper" / "PROJECT_STATE.md").write_text("# S2\n", encoding="utf-8")
    service.note_event("p", "keeper/PROJECT_STATE.md")
    service._flush(proj)
    current = _sha((tmp_path / "keeper" / "PROJECT_STATE.md").read_bytes())

    refused = service.restore(
        "p",
        [{"path": "keeper/PROJECT_STATE.md", "sha": baseline["sha"],
          "expect_sha": current}],
    )
    assert refused[0]["status"] == "refused"
    assert refused[0]["reason"] == "protected_memory"

    service._active["p"] = {("s1", "manager"): time.time()}
    with pytest.raises(HistoryBusy):
        service.restore("p", [{"path": "a.txt", "sha": None, "expect_sha": None}])


def test_prune_keeps_the_baseline_and_the_newest_version(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path, cap_bytes=40)
    store.record("a.txt", b"a" * 20, kind="baseline")
    store.record("a.txt", b"b" * 20)
    store.record("a.txt", b"c" * 20)
    assert store.prune_if_needed() > 0
    kinds = [v["kind"] for v in store.versions_for("a.txt")]
    assert "baseline" in kinds
    assert kinds[0] == "modify"
    assert store.current("a.txt")["sha"] == _sha(b"c" * 20)
    assert store.has_blob(store.current("a.txt")["sha"])


def test_binary_files_are_whole_file_only(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02secret")
    service, proj = _service(tmp_path)
    versions = service.versions("p", "blob.bin")["versions"]
    assert versions[0]["whole_file_only"] is True
    view = service.view("p", "blob.bin", versions[0]["v"])
    assert view is not None and view["whole_file_only"] is True


def test_store_reloads_from_index(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    service, proj = _service(tmp_path)
    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    service.note_event("p", "a.txt")
    service._flush(proj)

    fresh = HistoryStore(tmp_path)
    fresh.load()
    assert [v["kind"] for v in fresh.versions_for("a.txt")] == ["modify", "baseline"]
    assert fresh.current("a.txt")["sha"] == proj.store.current("a.txt")["sha"]


def test_browser_profile_caches_are_not_tracked() -> None:
    for rel in (
        "get-job/browser-data/Default/Cache/Cache_Data/f_0001",
        "profile/Cache/data_0",
        "profile/Code Cache/js/index",
        "profile/GPUCache/data_1",
    ):
        assert rules.is_denied(rel), rel
    assert not rules.is_denied("get-job/script.py")


def test_load_compacts_a_duplicated_index(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path)
    store.record("a.txt", b"one\n", kind="baseline")
    store.record("a.txt", b"two\n")
    index = store.index_path
    line = index.read_text(encoding="utf-8")
    # Simulate an index whose records were appended repeatedly.
    index.write_text(line * 4, encoding="utf-8")
    fresh = HistoryStore(tmp_path)
    fresh.load()
    assert [v["kind"] for v in fresh.versions_for("a.txt")] == ["modify", "baseline"]
    assert len(index.read_text(encoding="utf-8").splitlines()) == 2
