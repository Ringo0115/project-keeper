# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Agent-held MCP connectors: reports, filtering, and persistence."""

from __future__ import annotations

import json

from keeper import agent_connectors


def test_record_filters_builtins_and_disabled_and_persists(tmp_path):
    agent_connectors.configure(tmp_path)

    changed = agent_connectors.record("claude-code", [
        {"name": "claude.ai Gmail", "status": "connected"},
        {"name": "plugin:figma:figma", "status": "connected"},
        {"name": "codex_app", "status": "connected"},
        {"name": "switched-off", "status": "disabled"},
        {"name": "claude.ai Gmail", "status": "pending"},  # duplicate raw name
    ])

    assert changed is True
    assert agent_connectors.known_agents() == ["claude-code"]
    assert agent_connectors.held("claude-code") == [
        {"name": "figma", "raw_name": "plugin:figma:figma", "status": "connected"},
        {"name": "Gmail", "raw_name": "claude.ai Gmail", "status": "connected"},
    ]
    assert agent_connectors.roster("claude-code")["id"] == "claude-code"

    # A second configure (a new process) reads the same report back.
    agent_connectors.configure(tmp_path)
    assert agent_connectors.roster("claude-code")["connectors"][1]["name"] == "Gmail"


def test_an_unchanged_report_is_not_rewritten(tmp_path):
    agent_connectors.configure(tmp_path)
    servers = [{"name": "Playwright", "status": "connected"}]

    assert agent_connectors.record("codex", servers) is True
    # Same list, but not the first report of this process: no write.
    assert agent_connectors.record("codex", servers) is False


def test_a_damaged_file_reads_empty_and_the_next_report_recovers(tmp_path):
    (tmp_path / agent_connectors.FILE_NAME).write_text("{not json", encoding="utf-8")

    agent_connectors.configure(tmp_path)
    assert agent_connectors.known_agents() == []

    agent_connectors.record("codex", [{"name": "fs", "status": "connected"}])
    data = json.loads((tmp_path / agent_connectors.FILE_NAME).read_text(
        encoding="utf-8"))
    assert data["agents"]["codex"]["servers"] == [
        {"name": "fs", "status": "connected"}]


def test_claude_and_codex_report_shapes_are_normalised():
    assert agent_connectors.claude_servers([
        {"name": "claude.ai Gmail", "status": "pending"},
        {"name": "no-status"},
        "not-a-server",
    ]) == [
        {"name": "claude.ai Gmail", "status": "pending"},
        {"name": "no-status", "status": "unknown"},
    ]
    assert agent_connectors.claude_servers("nope") is None

    assert agent_connectors.codex_servers({"data": [
        {"name": "with-tools", "tools": {"a": {}}},
        {"name": "needs-auth", "authStatus": "notLoggedIn"},
        {"name": "errored", "toolsError": "boom"},
        {"name": "idle"},
    ]}) == [
        {"name": "with-tools", "status": "connected"},
        {"name": "needs-auth", "status": "needs-auth"},
        {"name": "errored", "status": "failed"},
        {"name": "idle", "status": "idle"},
    ]
    assert agent_connectors.codex_servers({"data": "nope"}) is None


def test_the_sink_writes_without_a_running_event_loop(tmp_path):
    agent_connectors.configure(tmp_path)
    sink = agent_connectors.make_sink("codex")

    sink([{"name": "Playwright", "status": "connected"}])

    assert [c["name"] for c in agent_connectors.held("codex")] == ["Playwright"]
