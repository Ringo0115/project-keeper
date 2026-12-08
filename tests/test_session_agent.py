# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""会话归属与 pin 元数据（D-046 / D-047）的持久化测试。"""

from __future__ import annotations

import json
from pathlib import Path

from keeper.session import Session


def _meta(path: Path) -> dict:
    first = path.read_text(encoding="utf-8").splitlines()[0]
    record = json.loads(first)
    assert record["type"] == "meta"
    return record


def test_create_defaults_to_manager_session(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test-model")
    try:
        assert session.agent == "manager"
        assert session.pinned_target is None
        meta = _meta(session.path)
        assert meta["agent"] == "manager"
        assert meta["pinned_target"] is None
    finally:
        session.close()


def test_create_records_worker_agent_and_pin(tmp_path: Path) -> None:
    session = Session.create(
        tmp_path, "m", agent="claude-code", pinned_target="claude-code"
    )
    path = session.path
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.agent == "claude-code"
        assert loaded.pinned_target == "claude-code"
    finally:
        loaded.close()


def test_agent_and_pin_are_normalised(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m", agent="  ", pinned_target="  ")
    path = session.path
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.agent == "manager"
        assert loaded.pinned_target is None
    finally:
        loaded.close()


def test_set_pinned_target_appends_meta_update_and_reloads(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m")
    path = session.path
    session.set_pinned_target("codex")
    assert session.pinned_target == "codex"
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.pinned_target == "codex"
        assert loaded.agent == "manager"
    finally:
        loaded.close()

    records = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert any(
        record["type"] == "meta_update" and record["pinned_target"] == "codex"
        for record in records
    )


def test_clearing_a_pin_persists_as_null(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m", pinned_target="codex")
    path = session.path
    session.set_pinned_target(None)
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.pinned_target is None
    finally:
        loaded.close()

    records = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    updates = [record for record in records if record["type"] == "meta_update"]
    assert updates[-1]["pinned_target"] is None


def test_setting_the_same_pin_does_not_write_again(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m", pinned_target="codex")
    path = session.path
    session.set_pinned_target("codex")
    session.close()

    records = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert not [record for record in records if record["type"] == "meta_update"]


def test_native_session_and_seen_uuids_roundtrip(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m", agent="claude-code")
    path = session.path
    session.set_native_session("native-1", frozenset({"u1", "u2"}))
    assert session.native_session_id == "native-1"
    assert session.seen_native_uuids == frozenset({"u1", "u2"})
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.native_session_id == "native-1"
        assert loaded.seen_native_uuids == frozenset({"u1", "u2"})
    finally:
        loaded.close()


def test_set_native_session_is_noop_when_unchanged(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m", agent="claude-code")
    path = session.path
    session.set_native_session("native-1", frozenset({"u1"}))
    session.set_native_session("native-1", frozenset({"u1"}))
    session.close()

    updates = [
        json.loads(line) for line in path.read_text("utf-8").splitlines()
        if json.loads(line)["type"] == "meta_update"
        and "native_session_id" in json.loads(line)
    ]
    assert len(updates) == 1


def test_legacy_session_without_agent_reads_as_manager(tmp_path: Path) -> None:
    path = tmp_path / ".agent" / "sessions" / "legacy-manager.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({
            "type": "meta",
            "version": 1,
            "session_id": "legacy-manager",
            "created_at": "2026-01-01T00:00:00",
            "cwd": str(tmp_path),
            "model": "test-model",
        }) + "\n",
        encoding="utf-8",
    )

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.agent == "manager"
        assert loaded.pinned_target is None
    finally:
        loaded.close()


def test_legacy_worker_session_is_recognised_by_its_model(tmp_path: Path) -> None:
    path = tmp_path / ".agent" / "sessions" / "legacy-worker.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({
            "type": "meta",
            "version": 1,
            "session_id": "legacy-worker",
            "created_at": "2026-01-01T00:00:00",
            "cwd": str(tmp_path),
            "model": "worker",
        }) + "\n",
        encoding="utf-8",
    )

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.agent == "built-in"
    finally:
        loaded.close()
