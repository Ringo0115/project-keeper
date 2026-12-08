# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""keeper's MCP connector store, tool reflection, and result rendering."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.request
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from keeper import mcp_connectors as mcp
from keeper.projects import register_project, set_project
from keeper.tools.base import ToolResult


# ---------------------------------------------------------------------------
# Fakes: a tiny MCP session that never leaves the process
# ---------------------------------------------------------------------------


class FakeSession:
    def __init__(self, tools, result):
        self._tools = tools
        self._result = result
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self):
        return SimpleNamespace(tools=self._tools)

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self._result


def _tool(name: str, read_only: bool | None = None, description: str = ""):
    annotations = None
    if read_only is not None:
        annotations = SimpleNamespace(read_only_hint=read_only)
    return SimpleNamespace(
        name=name,
        description=description,
        input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
        annotations=annotations,
    )


def _patch_session(monkeypatch, tools, result=None):
    session = FakeSession(tools, result or _text_result("ok"))

    @asynccontextmanager
    async def fake_open(connector, loopback=None):
        yield session

    monkeypatch.setattr(mcp, "_open_session", fake_open)
    return session


def _text_result(text: str, is_error: bool = False):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        structured_content=None,
        is_error=is_error,
    )


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def test_add_custom_persists_and_survives_a_reload():
    connector = mcp.add_custom("Demo Server", "https://mcp.example/demo", "none")

    assert connector.id == "custom-demo-server"
    assert connector.connected is False
    assert [c.id for c in mcp.load_connectors()] == ["custom-demo-server"]


def test_add_custom_rejects_bad_url_and_duplicate_names():
    with pytest.raises(mcp.ConnectorError):
        mcp.add_custom("Demo", "ftp://example.com", "none")

    mcp.add_custom("Demo", "https://example.com/mcp")
    with pytest.raises(mcp.ConnectorError, match="already exists"):
        mcp.add_custom("Demo", "https://example.com/other")


def test_a_damaged_file_reads_as_empty_and_the_next_save_recovers():
    path = mcp.keeper_home() / mcp.FILE_NAME
    path.write_text("{not json", encoding="utf-8")

    assert mcp.load_connectors() == []

    mcp.add_custom("Demo", "https://example.com/mcp")
    assert [c.id for c in mcp.load_connectors()] == ["custom-demo"]


def test_remove_and_access_round_trip():
    mcp.add_custom("Demo", "https://example.com/mcp")

    updated = mcp.set_access("custom-demo", "selected", ["keeper", "keeper", ""])
    assert updated.access == {"mode": "selected", "agents": ["keeper"]}
    assert mcp.allows(updated, "keeper") is True
    assert mcp.allows(updated, "someone-else") is False

    assert mcp.remove_connector("custom-demo") is True
    assert mcp.remove_connector("custom-demo") is False


# ---------------------------------------------------------------------------
# Probe + call
# ---------------------------------------------------------------------------


def test_probe_records_tools_and_connected(monkeypatch):
    mcp.add_custom("Demo", "https://example.com/mcp")
    _patch_session(monkeypatch, [_tool("search", read_only=True), _tool("write")])

    connector = mcp.probe_and_record("custom-demo")

    assert connector.connected is True
    assert connector.last_error is None
    assert [t["name"] for t in connector.tools] == ["search", "write"]
    assert connector.tools[0]["read_only"] is True
    assert connector.tools[1]["read_only"] is False


def test_probe_failure_disconnects_and_keeps_a_card_error(monkeypatch):
    mcp.add_custom("Demo", "https://example.com/mcp")

    @asynccontextmanager
    async def broken(connector, loopback=None):
        raise RuntimeError("connection refused")
        yield  # pragma: no cover

    monkeypatch.setattr(mcp, "_open_session", broken)

    with pytest.raises(mcp.ConnectorError, match="connection refused"):
        mcp.probe_and_record("custom-demo")

    connector = mcp.get_connector("custom-demo")
    assert connector is not None
    assert connector.connected is False
    assert "connection refused" in connector.last_error


def test_probe_with_oauth_opens_the_loopback_and_closes_it(monkeypatch):
    mcp.add_custom("Demo", "https://example.com/mcp", "oauth2")
    connector = mcp.get_connector("custom-demo")
    seen: dict = {}

    @asynccontextmanager
    async def fake_open(conn, loopback=None):
        seen["loopback"] = loopback
        yield FakeSession([_tool("search")], _text_result("ok"))

    monkeypatch.setattr(mcp, "_open_session", fake_open)

    tools = mcp.probe_server(connector)

    assert [tool["name"] for tool in tools] == ["search"]
    loopback = seen["loopback"]
    assert loopback is not None
    assert loopback.redirect_uri.startswith("http://127.0.0.1:")
    assert loopback._server is None  # closed after the probe


def test_oauth_tokens_round_trip_and_disconnect_clears_them():
    from mcp.shared.auth import OAuthToken

    mcp.add_custom("Demo", "https://example.com/mcp", "oauth2")
    store = mcp._TokenStore("custom-demo")

    asyncio.run(store.set_tokens(OAuthToken(
        access_token="access", token_type="Bearer", refresh_token="refresh")))
    assert asyncio.run(store.get_tokens()).access_token == "access"
    assert json.loads((mcp.keeper_home() / mcp.OAUTH_FILE_NAME).read_text(
        encoding="utf-8"))["servers"]["custom-demo"]["tokens"]["access_token"] == "access"

    mcp.disconnect("custom-demo")
    assert asyncio.run(store.get_tokens()) is None


def test_the_loopback_listener_accepts_a_browser_callback():
    async def run():
        loopback = mcp._OAuthLoopback()
        loopback.open()

        def hit():
            urllib.request.urlopen(
                loopback.redirect_uri + "?code=abc&state=s1", timeout=5).read()

        threading.Thread(target=hit, daemon=True).start()
        try:
            return await loopback.wait()
        finally:
            loopback.close()

    result = asyncio.run(run())
    assert result.code == "abc"
    assert result.state == "s1"


# ---------------------------------------------------------------------------
# Transports and static headers
# ---------------------------------------------------------------------------


def test_stdio_round_trips_command_args_env_and_cwd():
    connector = mcp.add_custom(
        "Local Tools",
        transport="stdio",
        command="npx",
        args=["-y", "@modelcontextprotocol/server-demo"],
        env={"DEMO_TOKEN": "secret"},
        cwd="C:/work",
    )

    assert connector.transport == "stdio"
    assert connector.url == ""
    assert connector.auth_type == "none"

    loaded = mcp.get_connector("custom-local-tools")
    assert loaded is not None
    assert loaded.transport == "stdio"
    assert loaded.command == "npx"
    assert loaded.args == ["-y", "@modelcontextprotocol/server-demo"]
    assert loaded.env == {"DEMO_TOKEN": "secret"}
    assert loaded.cwd == "C:/work"


def test_stdio_needs_a_command_and_refuses_the_oauth_flow():
    with pytest.raises(mcp.ConnectorError, match="need a command"):
        mcp.add_custom("Local", transport="stdio")

    with pytest.raises(mcp.ConnectorError, match="environment"):
        mcp.add_custom(
            "Local", transport="stdio", command="npx", auth_type="oauth2")


def test_sse_and_static_headers_round_trip():
    connector = mcp.add_custom(
        "Old Remote",
        "https://example.com/sse",
        transport="sse",
        headers={"Authorization": "Bearer token", "X-Tenant": "acme"},
    )

    assert connector.transport == "sse"
    loaded = mcp.get_connector("custom-old-remote")
    assert loaded.transport == "sse"
    assert loaded.headers == {
        "Authorization": "Bearer token", "X-Tenant": "acme"}


def test_remote_transports_still_require_an_http_url():
    with pytest.raises(mcp.ConnectorError):
        mcp.add_custom("No Url", transport="sse")
    with pytest.raises(mcp.ConnectorError):
        mcp.add_custom("No Url", "ftp://example.com", transport="streamable-http")


def test_a_file_from_before_transports_reads_as_streamable_http():
    path = mcp.keeper_home() / mcp.FILE_NAME
    path.write_text(json.dumps({"version": 1, "servers": [{
        "id": "custom-legacy",
        "name": "Legacy",
        "url": "https://example.com/mcp",
        "auth_type": "none",
    }]}), encoding="utf-8")

    loaded = mcp.get_connector("custom-legacy")
    assert loaded is not None
    assert loaded.transport == "streamable-http"
    assert loaded.command == ""


# ---------------------------------------------------------------------------
# Reflection: naming, risk, execution
# ---------------------------------------------------------------------------


def test_exposed_names_are_valid_and_bounded():
    assert mcp.exposed_tool_name("custom-demo", "list_things") == (
        "mcp__custom-demo__list_things"
    )
    name = mcp.exposed_tool_name("custom-demo", "a tool/with spaces")
    assert " " not in name and "/" not in name

    long = mcp.exposed_tool_name("custom-" + "x" * 80, "y" * 80)
    assert len(long) <= mcp.MAX_TOOL_NAME


def test_only_an_explicit_read_hint_or_override_is_read():
    connector = mcp.MCPConnector(id="custom-demo", name="Demo", url="https://x")

    assert mcp.classify_danger(connector, {"name": "a", "read_only": True}) == "read"
    assert mcp.classify_danger(connector, {"name": "a", "read_only": False}) == "external"
    assert mcp.classify_danger(connector, {"name": "a"}) == "external"

    connector.tool_overrides = {"a": "read", "b": "write"}
    assert mcp.classify_danger(connector, {"name": "a", "read_only": False}) == "read"
    assert mcp.classify_danger(connector, {"name": "b", "read_only": True}) == "external"


def test_mcp_tool_forwards_and_renders_text():
    connector = mcp.MCPConnector(id="custom-demo", name="Demo", url="https://x")
    seen: list[tuple] = []

    def fake_call(c, tool, args):
        seen.append((c.id, tool, args))
        return _text_result("two results")

    tool = mcp.MCPTool(connector, {"name": "search", "read_only": True}, caller=fake_call)

    result = tool.execute({"q": "hello"})

    assert result == ToolResult(True, "two results")
    assert seen == [("custom-demo", "search", {"q": "hello"})]
    assert tool.danger == "read"


def test_mcp_tool_turns_an_error_result_and_a_crash_into_tool_errors():
    connector = mcp.MCPConnector(id="custom-demo", name="Demo", url="https://x")

    error_tool = mcp.MCPTool(
        connector,
        {"name": "boom"},
        caller=lambda c, t, a: _text_result("bad input", is_error=True),
    )
    assert error_tool.execute({}).content.startswith("ERROR:")

    def crash(c, t, a):
        raise RuntimeError("remote gone")

    crashing = mcp.MCPTool(connector, {"name": "boom"}, caller=crash)
    result = crashing.execute({})
    assert result.ok is False
    assert "remote gone" in result.content


def test_the_existing_approval_layer_asks_for_mcp_writes(tmp_path):
    from keeper.approval import Decision, review
    from keeper.permissions import PermissionMode

    connector = mcp.MCPConnector(id="custom-demo", name="Demo", url="https://x")
    read_tool = mcp.MCPTool(connector, {"name": "read", "read_only": True})
    write_tool = mcp.MCPTool(connector, {"name": "write", "read_only": False})

    def verdict(tool, mode):
        return review(
            tool_name=tool.name,
            danger=tool.danger,
            args={"text": "hi"},
            root=tmp_path,
            mode=mode,
        ).decision

    # Workspace-write: reads pass, writes ask; read-only mode denies writes.
    assert verdict(read_tool, PermissionMode.WORKSPACE_WRITE) is Decision.ALLOW
    assert verdict(write_tool, PermissionMode.WORKSPACE_WRITE) is Decision.ASK
    assert verdict(write_tool, PermissionMode.READ_ONLY) is Decision.DENY

    # A remote tool is not scoped by keeper's workspace, so an argument that
    # happens to be named "path" must not turn it into a silent in-root write.
    assert review(
        tool_name=write_tool.name,
        danger=write_tool.danger,
        args={"path": "inside-the-workspace.txt"},
        root=tmp_path,
        mode=PermissionMode.WORKSPACE_WRITE,
    ).decision is Decision.ASK


# ---------------------------------------------------------------------------
# Per-project enablement
# ---------------------------------------------------------------------------


def test_tools_follow_connected_and_project_enablement(monkeypatch, tmp_path):
    mcp.add_custom("Demo", "https://example.com/mcp")
    _patch_session(monkeypatch, [_tool("search", read_only=True)])
    mcp.probe_and_record("custom-demo")

    project = register_project(tmp_path, project_id="demo")
    assert mcp.tools_for_root(tmp_path) == []

    set_project(project.id, enabled_connectors=("custom-demo",))
    tools = mcp.tools_for_root(tmp_path)
    assert [tool.name for tool in tools] == ["mcp__custom-demo__search"]

    # Access "selected" without keeper revokes the tool without disconnecting.
    mcp.set_access("custom-demo", "selected", [])
    assert mcp.tools_for_root(tmp_path) == []


def test_disconnected_connectors_contribute_no_tools(monkeypatch, tmp_path):
    mcp.add_custom("Demo", "https://example.com/mcp")
    connector = mcp.record_success(
        "custom-demo",
        [{"name": "search", "input_schema": {}, "read_only": True}],
    )
    assert connector.connected is True
    register_project(tmp_path, project_id="demo")
    set_project("demo", enabled_connectors=("custom-demo",))
    assert len(mcp.tools_for_root(tmp_path)) == 1

    mcp.disconnect("custom-demo")
    assert mcp.tools_for_root(tmp_path) == []


def test_build_registry_injects_the_projects_mcp_tools(tmp_path):
    from keeper.cli import _build_registry

    mcp.add_custom("Demo", "https://example.com/mcp")
    mcp.record_success(
        "custom-demo",
        [{"name": "search", "input_schema": {}, "read_only": True}],
    )
    register_project(tmp_path, project_id="demo")

    # Not enabled → the registry is exactly keeper's built-ins.
    before = _build_registry(tmp_path).names()
    assert "mcp__custom-demo__search" not in before

    set_project("demo", enabled_connectors=("custom-demo",))
    after = _build_registry(tmp_path)
    assert "mcp__custom-demo__search" in after.names()
    assert after.get("mcp__custom-demo__search").danger == "read"
