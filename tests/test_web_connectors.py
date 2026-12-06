"""Settings → Connectors over the web API (custom MCP servers)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from keeper import mcp_connectors as mcp
from keeper.projects import register_project
from keeper.web.app import create_app


def _client() -> TestClient:
    return TestClient(create_app())


def _tool(name: str, read_only: bool = True):
    return {
        "name": name,
        "description": "",
        "input_schema": {"type": "object", "properties": {}},
        "read_only": read_only,
    }


def test_connectors_start_empty():
    assert _client().get("/api/v2/connectors").json() == {"connectors": []}


def test_add_list_connect_disconnect_and_delete(monkeypatch):
    client = _client()
    response = client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/mcp", "auth_type": "none"},
    )
    assert response.status_code == 200
    card = response.json()
    assert card["id"] == "custom-demo"
    assert card["connected"] is False
    assert card["server_url"] == "https://example.com/mcp"
    assert card["access"] == {"mode": "all", "agents": []}

    monkeypatch.setattr(mcp, "probe_server", lambda connector: [_tool("search")])
    response = client.post("/api/v2/connectors/custom-demo/connect")
    assert response.status_code == 200
    assert response.json()["connected"] is True
    assert [t["name"] for t in mcp.get_connector("custom-demo").tools] == ["search"]

    listed = client.get("/api/v2/connectors").json()["connectors"]
    assert listed[0]["connected"] is True
    assert listed[0]["enabled_error"] is None

    response = client.post("/api/v2/connectors/custom-demo/disconnect")
    assert response.status_code == 200
    assert response.json()["connected"] is False
    assert mcp.get_connector("custom-demo").tools == []

    response = client.delete("/api/v2/connectors/custom/custom-demo")
    assert response.status_code == 200
    assert client.get("/api/v2/connectors").json() == {"connectors": []}


def test_add_rejects_a_bad_url_and_a_duplicate_name():
    client = _client()
    assert client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "not-a-url", "auth_type": "none"},
    ).status_code == 400

    client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/mcp", "auth_type": "none"},
    )
    assert client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/2", "auth_type": "none"},
    ).status_code == 400


def test_a_failed_probe_lands_on_the_card(monkeypatch):
    client = _client()
    client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/mcp", "auth_type": "none"},
    )

    def fail(connector):
        raise mcp.ConnectorError("connection refused")

    monkeypatch.setattr(mcp, "probe_server", fail)

    response = client.post("/api/v2/connectors/custom-demo/connect")
    assert response.status_code == 502
    assert "connection refused" in response.json()["detail"]

    card = client.get("/api/v2/connectors").json()["connectors"][0]
    assert card["connected"] is False
    assert "connection refused" in card["enabled_error"]


def test_oauth_servers_are_stored_but_cannot_connect():
    client = _client()
    response = client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/mcp", "auth_type": "oauth2"},
    )
    assert response.status_code == 200
    assert response.json()["auth_type"] == "oauth2"

    response = client.post("/api/v2/connectors/custom-demo/connect")
    assert response.status_code == 502
    assert "unauthenticated" in response.json()["detail"]


def test_access_round_trip_and_validation():
    client = _client()
    client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/mcp", "auth_type": "none"},
    )

    response = client.put(
        "/api/v2/connectors/custom-demo/access",
        json={"mode": "selected", "agents": ["keeper"]},
    )
    assert response.status_code == 200
    assert response.json()["access"] == {"mode": "selected", "agents": ["keeper"]}

    assert client.put(
        "/api/v2/connectors/custom-demo/access",
        json={"mode": "nobody", "agents": []},
    ).status_code == 400
    assert client.put(
        "/api/v2/connectors/missing/access",
        json={"mode": "all", "agents": []},
    ).status_code == 404


def test_the_agents_list_is_the_built_in_manager():
    body = _client().get("/api/v2/connectors/agents").json()
    assert body["agents"] == [
        {
            "id": "keeper",
            "name": "keeper",
            "kind": "manager",
            "installed": True,
            "supported": True,
            "reason": None,
        }
    ]


def test_project_enabled_connectors_round_trip_and_reach_the_registry(monkeypatch, tmp_path):
    client = _client()
    project = register_project(tmp_path, project_id="demo")
    client.post(
        "/api/v2/connectors/custom",
        json={"name": "Demo", "url": "https://example.com/mcp", "auth_type": "none"},
    )
    monkeypatch.setattr(mcp, "probe_server", lambda connector: [_tool("search")])
    client.post("/api/v2/connectors/custom-demo/connect")

    response = client.put(
        f"/api/v2/projects/{project.id}",
        json={"enabled_connectors": ["custom-demo", "custom-demo"]},
    )
    assert response.status_code == 200
    assert response.json()["enabled_connectors"] == ["custom-demo"]

    assert [tool.name for tool in mcp.tools_for_root(tmp_path)] == [
        "mcp__custom-demo__search"
    ]

    response = client.put(
        f"/api/v2/projects/{project.id}",
        json={"enabled_connectors": []},
    )
    assert response.json()["enabled_connectors"] == []
    assert mcp.tools_for_root(tmp_path) == []


def test_project_update_rejects_a_bad_connector_list(tmp_path):
    client = _client()
    project = register_project(tmp_path, project_id="demo")

    response = client.put(
        f"/api/v2/projects/{project.id}",
        json={"enabled_connectors": "custom-demo"},
    )
    assert response.status_code == 400
