# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import time
from pathlib import Path

from keeper.session import SESSION_TITLE_MAX_CHARS, Session, session_title


def test_create_append_reload(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test-model")
    session.append({"role": "user", "content": "hi"})
    session.append({"role": "assistant", "content": "hello"})
    path = session.path
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.session_id == path.stem
        assert loaded.messages == [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]

        lines = path.read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[0])["type"] == "meta"
        assert json.loads(lines[0])["model"] == "test-model"
        assert json.loads(lines[1])["type"] == "message"
    finally:
        loaded.close()


def test_repair_dangling_tool_call(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m")
    try:
        session.append({"role": "user", "content": "read it"})
        session.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            }
        )

        assert session.repair_dangling_tool_calls() == 1
        last = session.messages[-1]
        assert last["role"] == "tool"
        assert last["tool_call_id"] == "call_1"
        assert last["content"].startswith("[interrupted]")

        # 已经补过，不会再补一次
        assert session.repair_dangling_tool_calls() == 0
    finally:
        session.close()


def test_latest_returns_most_recent(tmp_path: Path) -> None:
    first = Session.create(tmp_path, "m")
    first.close()
    time.sleep(0.01)
    second = Session.create(tmp_path, "m")
    second.close()

    assert Session.latest(tmp_path) == second.path


def test_latest_without_sessions(tmp_path: Path) -> None:
    assert Session.latest(tmp_path) is None


def test_session_title_uses_first_user_message(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m")
    session.append({"role": "assistant", "content": "hello"})
    session.append({"role": "user", "content": "first   line\nsecond line"})
    session.append({"role": "user", "content": "later message"})
    path = session.path
    session.close()

    assert session_title(path) == "first line second line"


def test_session_title_truncates_long_message(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m")
    session.append({"role": "user", "content": "x" * (SESSION_TITLE_MAX_CHARS + 10)})
    path = session.path
    session.close()

    title = session_title(path)
    assert title == "x" * SESSION_TITLE_MAX_CHARS + "…"


def test_session_title_cuts_back_to_a_word_boundary(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m")
    session.append(
        {
            "role": "user",
            "content": "alpha beta gamma delta epsilon zeta eta theta iota kappa",
        }
    )
    path = session.path
    session.close()

    title = session_title(path)
    assert title == "alpha beta gamma delta epsilon zeta eta theta…"


def test_session_title_without_user_message(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "m")
    session.append({"role": "assistant", "content": "hello"})
    path = session.path
    session.close()

    assert session_title(path) is None
    assert session_title(tmp_path / "missing.jsonl") is None


def test_sessions_endpoint_returns_derived_names(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from keeper.projects import register_project
    from keeper.web.app import create_app

    root = tmp_path / "proj"
    root.mkdir()
    register_project(root, project_id="p1", name="p1")
    session = Session.create(root, "test")
    session.append({"role": "user", "content": "看看项目里有哪些文件"})
    session_id = session.session_id
    session.close()

    response = TestClient(create_app()).get("/api/v2/projects/p1/sessions")
    assert response.status_code == 200
    rows = response.json()["sessions"]
    row = next(item for item in rows if item["session_id"] == session_id)
    assert row["name"] == "看看项目里有哪些文件"