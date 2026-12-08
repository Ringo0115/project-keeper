# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Trajectory projection: turn grouping, row timing/tokens and edge cases.

The projection is pure over the records ``keeper/session.py`` already writes,
so these tests drive synthetic JSONL rows rather than a live loop.
"""

from __future__ import annotations

import json
from pathlib import Path

from keeper.session import SESSIONS_DIR, Session
from keeper.web.trajectory import project_trajectory, read_trajectory


def _msg(ts: float, role: str, content: str, **extra) -> dict:
    return {"type": "message", "ts": ts, "message": {"role": role, "content": content, **extra}}


def _stat(seq: int, ts: float, event: dict) -> dict:
    return {"type": "stat_event", "seq": seq, "ts": ts, "event": event}


def test_turn_groups_messages_and_measures_rows() -> None:
    records = [
        _msg(1.0, "user", "[keeper-context]\nproject: keeper"),
        _msg(1.1, "user", "看看文件"),
        _stat(1, 1.2, {"type": "turn_start", "turn": 1}),
        _stat(2, 1.2, {"type": "step_start", "turn": 1, "step": 1}),
        _stat(3, 3.2, {
            "type": "usage",
            "turn": 1,
            "step": 1,
            "uncachedInputTokens": 100,
            "cacheReadTokens": 900,
            "cacheWriteTokens": 0,
            "outputTokens": 50,
        }),
        _msg(
            3.3,
            "assistant",
            "我来看看",
            tool_calls=[{
                "id": "call-1",
                "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'},
            }],
        ),
        _stat(4, 3.4, {"type": "tool_call", "callId": "call-1"}),
        _stat(5, 4.4, {"type": "tool_result", "callId": "call-1"}),
        _msg(4.5, "tool", "hello", tool_call_id="call-1"),
        _stat(6, 4.6, {"type": "step_end", "turn": 1, "step": 1, "status": "ok", "llmMs": 2100, "ttftMs": 300}),
        _stat(7, 4.7, {"type": "step_start", "turn": 1, "step": 2}),
        _stat(8, 5.7, {"type": "usage", "turn": 1, "step": 2, "uncachedInputTokens": 20, "outputTokens": 10}),
        _msg(5.8, "assistant", "完成了"),
        _stat(9, 5.9, {"type": "step_end", "turn": 1, "step": 2, "status": "ok", "llmMs": 1100}),
        _stat(10, 6.0, {"type": "turn_end", "turn": 1}),
    ]

    payload = project_trajectory(records)

    assert payload["revision"] == 10
    assert payload["open_turn"] is False
    assert len(payload["sections"]) == 1

    turn = payload["sections"][0]
    assert turn["kind"] == "turn"
    assert turn["turn"] == 1
    assert turn["step_count"] == 2
    # Turn start is pulled back to the first user row for the overview.
    assert turn["started_at"] == 1.0
    assert turn["ended_at"] == 6.0
    assert turn["model_ms"] == 3200
    assert turn["tool_ms"] == 1000
    assert turn["wall_ms"] == 5000
    assert turn["input_ms"] == 800

    kinds = [row["kind"] for row in turn["rows"]]
    assert kinds == ["user", "user", "assistant", "tool", "assistant"]

    assistant, tool, final = turn["rows"][2], turn["rows"][3], turn["rows"][4]
    assert assistant["tokens"]["input"] == 1000
    assert assistant["tokens"]["output"] == 50
    assert assistant["duration_ms"] == 2100
    assert assistant["ttft_ms"] == 300
    assert tool["name"] == "read_file"
    assert tool["args"] == {"path": "a.txt"}
    assert tool["ok"] is True
    assert tool["result"] == "hello"
    assert tool["duration_ms"] == 1000
    assert tool["status"] == "done"
    assert final["tokens"] == {
        "input": 20,
        "output": 10,
        "cache_read": 0,
        "cache_write": 0,
        "uncached": 20,
    }


def test_steering_belongs_to_the_open_turn() -> None:
    records = [
        _msg(0.9, "user", "先做这个"),
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _msg(2.0, "user", "顺便看下日志"),
        _stat(3, 2.1, {"type": "turn_end", "turn": 1}),
    ]

    section = project_trajectory(records)["sections"][0]
    assert [row["text"] for row in section["rows"]] == ["先做这个", "顺便看下日志"]
    assert [row["steering"] for row in section["rows"]] == [False, True]


def test_rows_outside_turns_get_their_own_section() -> None:
    records = [
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _msg(1.1, "user", "hi"),
        _stat(2, 2.0, {"type": "turn_end", "turn": 1}),
        {
            "type": "compaction",
            "ts": 3.0,
            "summary": "之前的摘要",
            "cut_index": 1,
            "tokens_before": 9000,
            "tokens_after": 400,
        },
        {"type": "note", "ts": 3.5, "text": "stopped: max_steps"},
    ]

    sections = project_trajectory(records)["sections"]
    assert [section["kind"] for section in sections] == ["turn", "loose"]
    loose = sections[1]
    assert [row["kind"] for row in loose["rows"]] == ["compaction", "note"]
    assert loose["rows"][0]["summary"] == "之前的摘要"
    assert loose["rows"][0]["tokens_before"] == 9000


def test_truncated_tool_call_still_becomes_a_row() -> None:
    records = [
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _stat(2, 1.0, {"type": "step_start", "turn": 1, "step": 1}),
        _msg(
            1.1,
            "assistant",
            "写文件",
            tool_calls=[{
                "id": "call-cut",
                "function": {"name": "write_file", "arguments": '{"path": "a.txt", "content": "'},
            }],
        ),
        _msg(1.2, "tool", "ERROR: arguments were truncated", tool_call_id="call-cut"),
        _stat(3, 1.3, {"type": "step_end", "turn": 1, "step": 1, "status": "truncated", "llmMs": 200}),
        _stat(4, 1.4, {"type": "turn_end", "turn": 1}),
    ]

    rows = project_trajectory(records)["sections"][0]["rows"]
    tool = next(row for row in rows if row["kind"] == "tool")
    assert tool["name"] == "write_file"
    assert tool["ok"] is False
    assert tool["status"] == "done"
    assert tool["duration_ms"] is None


def test_open_turn_is_marked_running() -> None:
    records = [
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _stat(2, 1.0, {"type": "step_start", "turn": 1, "step": 1}),
        _msg(1.1, "user", "还在跑"),
    ]

    payload = project_trajectory(records)
    assert payload["open_turn"] is True
    assert payload["sections"][0]["open"] is True
    assert payload["domain"]["end"] >= payload["now"]

    # The in-flight request gets a running row instead of vanishing until the
    # response lands.
    running = [row for row in payload["sections"][0]["rows"] if row["kind"] == "assistant"]
    assert len(running) == 1
    assert running[0]["status"] == "running"
    assert running[0]["duration_ms"] is None


def test_system_prompt_and_context_rows() -> None:
    records = [
        {"type": "system_prompt", "ts": 0.5, "text": "You are keeper."},
        {"type": "context", "ts": 0.6, "text": "[keeper-context]\nproject: keeper", "update": False},
        _msg(1.0, "user", "hi"),
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        {"type": "context", "ts": 1.5, "text": "[keeper-context-update]\nnew", "update": True},
        _stat(2, 2.0, {"type": "turn_end", "turn": 1}),
    ]

    sections = project_trajectory(records)["sections"]
    assert [section["kind"] for section in sections] == ["loose", "turn"]
    assert [row["kind"] for row in sections[0]["rows"]] == ["system", "context"]
    assert sections[0]["rows"][0]["text"] == "You are keeper."
    assert sections[0]["rows"][1]["update"] is False
    # An update written during the turn belongs to that turn, in log order.
    assert sections[1]["rows"][1]["kind"] == "context"
    assert sections[1]["rows"][1]["update"] is True


def test_system_prompt_snapshot_diff() -> None:
    records = [
        {"type": "system_prompt", "ts": 1.0, "text": "A\nB", "tools": ["x", "y"]},
        {"type": "system_prompt", "ts": 2.0, "text": "A\nC", "tools": ["x", "z"]},
    ]

    rows = project_trajectory(records)["sections"][0]["rows"]
    assert rows[0]["tools"] == ["x", "y"]
    assert rows[0]["diff"] is None
    assert rows[1]["tools"] == ["x", "z"]
    assert rows[1]["diff"] == {
        "added": ["C"],
        "removed": ["B"],
        "added_tools": ["z"],
        "removed_tools": ["y"],
    }


def test_session_prompt_snapshots_dedupe_and_reload(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "test-model")
    assert session.note_system_prompt("prompt v1") is True
    assert session.note_system_prompt("prompt v1") is False
    assert session.note_system_prompt("prompt v1", ["read_file"]) is True
    assert session.note_system_prompt("prompt v2", ["read_file"]) is True
    assert session.note_context("[keeper-context]\na", update=False) is True
    assert session.note_context("[keeper-context]\na", update=False) is False
    assert session.note_context("[keeper-context]\na", update=True) is True
    path = session.path
    session.close()

    loaded = Session.load(path, tmp_path)
    assert loaded.last_system_prompt == "prompt v2"
    assert loaded.last_system_tools == ["read_file"]
    assert loaded.last_context_text == "[keeper-context]\na"
    assert loaded.last_context_update is True
    # Snapshots never become chat messages.
    assert loaded.messages == []


def test_user_message_attachments_are_chips() -> None:
    records = [
        _msg(
            1.0,
            "user",
            "<attached_files>\n"
            "- uploads/a.png (image/png, 12.3 KB)\n"
            "- C:\\tmp\\b.pdf (application/pdf, 1.0 MB, the user's local file, not copied)\n"
            "</attached_files>\n\n看图",
        ),
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _stat(2, 2.0, {"type": "turn_end", "turn": 1}),
    ]

    row = project_trajectory(records)["sections"][0]["rows"][0]
    assert row["kind"] == "user"
    assert row["text"] == "看图"
    assert row["attachments"] == [
        {"path": "uploads/a.png", "mime": "image/png", "size_label": "12.3 KB"},
        {
            "path": "C:\\tmp\\b.pdf",
            "mime": "application/pdf",
            "size_label": "1.0 MB",
            "local": True,
        },
    ]


def test_user_message_without_attachments_has_an_empty_list() -> None:
    records = [
        _msg(1.0, "user", "没有附件"),
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _stat(2, 2.0, {"type": "turn_end", "turn": 1}),
    ]
    row = project_trajectory(records)["sections"][0]["rows"][0]
    assert row["attachments"] == []


def test_read_trajectory_limits_to_a_tail_page(tmp_path: Path) -> None:
    sessions = tmp_path / SESSIONS_DIR
    sessions.mkdir(parents=True, exist_ok=True)
    path = sessions / "20261206-120000-000000-page01.jsonl"
    rows: list[dict] = [{"type": "meta", "session_id": path.stem}]
    for turn in range(1, 5):
        t = float(turn)
        rows.extend([
            _msg(t - 0.5, "user", f"u{turn}"),
            _stat(turn * 3 - 2, t, {"type": "turn_start", "turn": turn}),
            _stat(turn * 3 - 1, t + 0.5, {"type": "turn_end", "turn": turn}),
        ])
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    page = read_trajectory(tmp_path, path.stem, limit=2)
    assert page is not None
    assert page["total_sections"] == 4
    assert page["has_more"] is True
    assert [section["turn"] for section in page["sections"]] == [3, 4]
    # The overview domain follows the loaded window, not the hidden prefix.
    assert page["domain"] == {"start": 2.5, "end": 4.5}

    full = read_trajectory(tmp_path, path.stem, limit=0)
    assert full is not None
    assert full["total_sections"] == 4
    assert full["has_more"] is False
    assert len(full["sections"]) == 4
    assert full["domain"] == {"start": 0.5, "end": 4.5}


def test_read_trajectory_resolves_the_session_file(tmp_path: Path) -> None:
    sessions = tmp_path / SESSIONS_DIR
    sessions.mkdir(parents=True, exist_ok=True)
    path = sessions / "20261206-120000-000000-abcdef.jsonl"
    rows = [
        _msg(1.0, "user", "hi"),
        _stat(1, 1.0, {"type": "turn_start", "turn": 1}),
        _stat(2, 2.0, {"type": "turn_end", "turn": 1}),
    ]
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    payload = read_trajectory(tmp_path, path.stem)
    assert payload is not None
    assert payload["session_id"] == path.stem
    assert payload["sections"][0]["turn"] == 1

    assert read_trajectory(tmp_path, "missing") is None
