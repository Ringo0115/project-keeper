# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""跨会话检索工具：列表、grep、分页读取与安全边界。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from keeper.session import SESSIONS_DIR, Session
from keeper.tools.sessions import ListSessionsTool, ReadSessionTool


def _make_session(
    root: Path,
    messages: Iterable[tuple[str, str]],
    *,
    agent: str = "manager",
    name: str | None = None,
    pinned_target: str | None = None,
) -> str:
    session = Session.create(
        root, "test", agent=agent, name=name, pinned_target=pinned_target)
    try:
        for role, content in messages:
            session.append({"role": role, "content": content})
    finally:
        session.close()
    return session.session_id


def _list(root: Path, current: str | None = None, **args) -> dict:
    tool = ListSessionsTool(root, current_session_id=current)
    result = tool.execute(args)
    assert result.ok, result.content
    return json.loads(result.content)


def _read(root: Path, **args) -> dict:
    result = ReadSessionTool(root).execute(args)
    assert result.ok, result.content
    return json.loads(result.content)


def test_list_excludes_current_and_shows_metadata(tmp_path: Path) -> None:
    mine = _make_session(tmp_path, [("user", "current question")])
    other = _make_session(
        tmp_path,
        [("user", "older question"), ("assistant", "older answer")],
        agent="claude",
        name="旧会话",
    )

    payload = _list(tmp_path, current=mine)

    ids = [row["session_id"] for row in payload["sessions"]]
    assert ids == [other]
    row = payload["sessions"][0]
    assert row["name"] == "旧会话"
    assert row["agent"] == "claude"
    assert row["first_message"] == "older question"
    assert payload["total_available"] == 1

    included = _list(tmp_path, current=mine, include_self=True)
    assert {row["session_id"] for row in included["sessions"]} == {mine, other}


def test_list_current_session_callable_follows_switch(tmp_path: Path) -> None:
    first = _make_session(tmp_path, [("user", "first")])
    second = _make_session(tmp_path, [("user", "second")])
    current = [first]
    tool = ListSessionsTool(tmp_path, current_session_id=lambda: current[0])

    before = json.loads(tool.execute({}).content)
    assert [row["session_id"] for row in before["sessions"]] == [second]

    current[0] = second
    after = json.loads(tool.execute({}).content)
    assert [row["session_id"] for row in after["sessions"]] == [first]


def test_list_name_falls_back_to_first_user_message(tmp_path: Path) -> None:
    session_id = _make_session(tmp_path, [("user", "帮我看看部署脚本")])

    payload = _list(tmp_path)
    row = payload["sessions"][0]
    assert row["session_id"] == session_id
    assert row["name"] == "帮我看看部署脚本"
    assert row["first_message"] == "帮我看看部署脚本"


def test_list_grep_searches_conversation_not_tool_output(tmp_path: Path) -> None:
    hit = _make_session(tmp_path, [
        ("user", "We chose SQLite for storage"),
        ("assistant", "SQLite keeps it simple"),
        ("tool", "sqlite3 --version 3.45"),
    ])
    miss = _make_session(tmp_path, [("user", "unrelated")])

    payload = _list(tmp_path, grep="sqlite")

    assert payload["matched"] == 1
    row = payload["sessions"][0]
    assert row["session_id"] == hit
    assert row["session_id"] != miss
    assert row["match_count"] == 2
    assert {snippet["by"] for snippet in row["snippets"]} == {"user", "assistant"}
    assert all("SQLite" in snippet["text"] for snippet in row["snippets"])


def test_list_grep_no_match_explains_scope(tmp_path: Path) -> None:
    _make_session(tmp_path, [("user", "hello")])

    payload = _list(tmp_path, grep="absent-term")

    assert payload["sessions"] == []
    assert payload["matched"] == 0
    assert payload["searched"] == 1
    assert "No conversation" in payload["note"]


def test_list_grep_rejects_non_string(tmp_path: Path) -> None:
    result = ListSessionsTool(tmp_path).execute({"grep": 123})  # type: ignore[dict-item]
    assert not result.ok
    assert "grep must be a non-empty string" in result.content


def test_list_since_filters_by_last_activity(tmp_path: Path) -> None:
    old = _make_session(tmp_path, [("user", "old")])
    fresh = _make_session(tmp_path, [("user", "fresh")])
    old_path = tmp_path / SESSIONS_DIR / f"{old}.jsonl"
    old_mtime = datetime.now(timezone.utc) - timedelta(days=3)
    os.utime(old_path, (old_mtime.timestamp(), old_mtime.timestamp()))
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    payload = _list(tmp_path, since=since)

    assert [row["session_id"] for row in payload["sessions"]] == [fresh]


def test_list_sorts_by_name_after_unfiltered_query(tmp_path: Path) -> None:
    _make_session(tmp_path, [("user", "b")], name="zeta")
    _make_session(tmp_path, [("user", "a")], name="alpha")

    payload = _list(tmp_path, sort="name")

    assert [row["name"] for row in payload["sessions"]] == ["alpha", "zeta"]


def test_read_pages_from_newest_end(tmp_path: Path) -> None:
    session_id = _make_session(tmp_path, [
        ("user", "m1"),
        ("assistant", "m2"),
        ("user", "m3"),
        ("assistant", "m4"),
        ("user", "m5"),
    ])

    latest = _read(tmp_path, session_id=session_id, limit=2)
    assert [message["content"] for message in latest["messages"]] == ["m4", "m5"]
    assert latest["total_matches"] == 5
    assert latest["next_offset"] == 2

    earlier = _read(tmp_path, session_id=session_id, offset=2, limit=2)
    assert [message["content"] for message in earlier["messages"]] == ["m2", "m3"]
    assert earlier["next_offset"] == 4


def test_read_grep_and_since(tmp_path: Path) -> None:
    session_id = _make_session(tmp_path, [
        ("user", "we picked SQLite"),
        ("assistant", "noted"),
        ("user", "later SQLite migrations"),
    ])

    payload = _read(tmp_path, session_id=session_id, grep="sqlite")
    assert [message["content"] for message in payload["messages"]] == [
        "we picked SQLite",
        "later SQLite migrations",
    ]

    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    empty = _read(tmp_path, session_id=session_id, since=future)
    assert empty["messages"] == []


def test_read_ignores_abandoned_branch(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test")
    try:
        session.append({"role": "user", "content": "start"})
        session.append({"role": "assistant", "content": "abandoned answer"})
        target = session._message_ids[0]
        session.branch(target)
        session.append({"role": "user", "content": "active follow-up"})
        session_id = session.session_id
    finally:
        session.close()

    payload = _read(tmp_path, session_id=session_id)
    contents = [message["content"] for message in payload["messages"]]
    assert "abandoned answer" not in contents
    assert "active follow-up" in contents

    listed = _list(tmp_path, grep="abandoned")
    assert listed["matched"] == 0


def test_read_rejects_unknown_and_unsafe_ids(tmp_path: Path) -> None:
    _make_session(tmp_path, [("user", "hello")])

    for bad in ("../outside", "a/b", "x" * 200):
        result = ReadSessionTool(tmp_path).execute({"session_id": bad})
        assert not result.ok
        assert "invalid session_id" in result.content

    missing = ReadSessionTool(tmp_path).execute({"session_id": "20260101-000000-000000-abcdef"})
    assert not missing.ok
    assert "not available" in missing.content


def test_tools_are_not_registered_without_current_session(
    tmp_path: Path,
) -> None:
    from keeper.cli import _build_registry

    plain = _build_registry(tmp_path)
    assert "list_sessions" not in plain.names()

    scoped = _build_registry(tmp_path, current_session_id="abc")
    assert "list_sessions" in scoped.names()
    assert "read_session" in scoped.names()

    callable_scoped = _build_registry(
        tmp_path, current_session_id=lambda: "abc")
    assert "list_sessions" in callable_scoped.names()
