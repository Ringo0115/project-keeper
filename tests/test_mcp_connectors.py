"""keeper's MCP connector store, tool reflection, and result rendering."""

from __future__ import annotations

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
    async def fake_open(connector):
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
    async def broken(connector):
        raise RuntimeError("connection refused")
        yield  # pragma: no cover

    monkeypatch.setattr(mcp, "_open_session", broken)

    with pytest.raises(mcp.ConnectorError, match="connection refused"):
        mcp.probe_and_record("custom-demo")

    connector = mcp.get_connector("custom-demo")
    assert connector is not None
    assert connector.connected is False
    assert "connection refused" in connector.last_error


def test_probe_rejects_oauth_servers_with_a_plain_message(monkeypatch):
    mcp.add_custom("Demo", "https://example.com/mcp", "oauth2")

    connector = mcp.get_connector("custom-demo")
    with pytest.raises(mcp.ConnectorError, match="unauthenticated"):
        mcp.probe_server(connector)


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
