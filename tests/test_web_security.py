# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Web workbench request guards: Host / Origin / Content-Type / WS handshake.

Covers the audit's P0-1 findings: DNS-rebinding Host headers, cross-site
simple POSTs (text/plain), cross-site WebSocket handshakes, and credential
cards being repointed at another endpoint without re-entering the API key.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from keeper import credentials
from keeper.projects import load_registry
from keeper.web import cards as card_routes
from keeper.web.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KEEPER_HOME", str(home))
    monkeypatch.setenv("KEEPER_FILE_HISTORY", "0")
    return TestClient(create_app())


# ---------------------------------------------------------------------------
# Host header: loopback, Tailscale MagicDNS, pytest's testserver only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/api/v2/settings", "/api/v2/platform/browse?path=C:\\"],
)
def test_foreign_host_is_rejected_on_reads(client, path):
    response = client.get(path, headers={"host": "evil.example:18123"})
    assert response.status_code == 403
    assert response.json() == {"detail": "Host not allowed"}


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:8123",
        "127.0.0.1",
        "localhost:8123",
        "localhost",
        "[::1]:8123",
        "[::1]",
        "::1",
        "foo.tailnet.ts.net",
        "keeper-pc.tailnet-abc.ts.net:443",
        "FOO.TAILNET.TS.NET",
    ],
)
def test_allowed_hosts_reach_the_route(client, host):
    response = client.get("/api/v2/settings", headers={"host": host})
    assert response.status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.ts.net.attacker.com",
        "evil.ts.net.attacker.com:443",
        "ts.net",
        "foo.ts.net.attacker.com",
        "127.0.0.1.evil.example",
        "localhost.evil.example",
        "evil.example",
        "evil.example:notaport",
        "",
    ],
)
def test_lookalike_and_malformed_hosts_are_rejected(client, host):
    response = client.get("/api/v2/settings", headers={"host": host})
    assert response.status_code == 403
    assert response.json()["detail"] == "Host not allowed"


def test_missing_host_is_rejected(client):
    # httpx always emits a Host header, so send an empty one to simulate it.
    response = client.get("/api/v2/settings", headers={"host": ""})
    assert response.status_code == 403


def test_default_testclient_host_is_allowed_in_pytest(client):
    assert client.get("/api/v2/settings").status_code == 200


# ---------------------------------------------------------------------------
# Origin on unsafe methods
# ---------------------------------------------------------------------------


def _workspace(tmp_path, name: str) -> str:
    folder = tmp_path / name
    folder.mkdir()
    return str(folder)


def test_cross_site_post_projects_is_rejected_and_creates_nothing(
    client, tmp_path
):
    workspace = _workspace(tmp_path, "evil-ws")
    response = client.post(
        "/api/v2/projects",
        json={"name": "Evil", "workspace": workspace},
        headers={"origin": "http://evil.example"},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "Origin not allowed"}
    assert "evil" not in load_registry().projects


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1:18123",
        "http://localhost:8123",
        "http://[::1]:8123",
        "https://x.tailnet.ts.net",
    ],
)
def test_allowed_origins_may_create_projects(client, tmp_path, origin):
    workspace = _workspace(tmp_path, f"ws-{abs(hash(origin))}")
    response = client.post(
        "/api/v2/projects",
        json={
            "name": "Good",
            "workspace": workspace,
            "default_pinned_target": None,
        },
        headers={"origin": origin},
    )
    assert response.status_code == 201


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "https://evil.example",
        "http://127.0.0.1.evil.example",
        "http://localhost.evil.example",
        "null",
        "http://x.tailnet.ts.net",  # tailnet origins must be https
        "https://evil.ts.net.attacker.com",
        "file://",
    ],
)
def test_other_origins_are_rejected_on_writes(client, origin):
    response = client.post(
        "/api/v2/agents/demo/inject",
        json={"content": "hi"},
        headers={"origin": origin},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "Origin not allowed"}


def test_multiple_origin_headers_are_rejected(client):
    response = client.post(
        "/api/v2/settings/cards",
        json={},
        headers=[
            ("origin", "http://127.0.0.1:8123"),
            ("origin", "http://evil.example"),
        ],
    )
    assert response.status_code == 403


def test_origin_guard_runs_before_route_and_project_lookup(client):
    # Unknown project ids must still be refused at the middleware layer.
    for path in (
        "/api/v2/projects/does-not-exist/proposals/p1/approve",
        "/api/v2/projects/does-not-exist/files/reveal",
        "/api/v2/platform/browse?path=C:\\",
    ):
        response = client.post(
            path,
            json={},
            headers={"origin": "http://evil.example"},
        )
        assert response.status_code == 403
        assert response.json() == {"detail": "Origin not allowed"}


def test_origin_combined_with_text_plain_is_a_403(client):
    response = client.post(
        "/api/v2/settings/cards",
        content=b'{"provider": "custom"}',
        headers={
            "origin": "http://evil.example",
            "content-type": "text/plain",
        },
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Content-Type on unsafe methods
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",
        "text/plain; charset=utf-8",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
    ],
)
def test_non_json_write_content_types_are_rejected(client, content_type):
    response = client.post(
        "/api/v2/agents/demo/inject",
        content=b'{"content": "hi"}',
        headers={"content-type": content_type},
    )
    assert response.status_code == 415
    assert response.json() == {"detail": "Content-Type must be application/json"}


def test_non_json_put_and_patch_are_rejected(client):
    for method in ("PUT", "PATCH", "DELETE"):
        response = client.request(
            method,
            "/api/v2/settings/cards/nope",
            content=b"{}",
            headers={"content-type": "text/plain"},
        )
        assert response.status_code == 415


def test_json_with_charset_is_accepted(client):
    response = client.put(
        "/api/v2/settings",
        content=b'{"scratch_workspace": "C:/work/scratch"}',
        headers={"content-type": "application/json; charset=utf-8"},
    )
    assert response.status_code == 200


def test_missing_or_empty_content_type_is_allowed(client):
    response = client.post(
        "/api/v2/projects/reorder",
        content=b"[]",
    )
    # Reach the route (400 invalid body), not a 415.
    assert response.status_code == 400


def test_multipart_is_allowed_only_on_upload_paths(client):
    # Exempt upload route reaches the route handler: unknown project is 404.
    upload = client.post(
        "/api/v2/projects/nope/files/upload",
        files={"file": ("a.txt", b"hello", "text/plain")},
    )
    assert upload.status_code == 404
    project_skill = client.post(
        "/api/v2/projects/nope/skills",
        files={"file": ("a.md", b"# skill", "text/markdown")},
    )
    assert project_skill.status_code == 404
    # text/plain is still refused even on the upload path.
    plain = client.post(
        "/api/v2/projects/nope/files/upload",
        content=b"hello",
        headers={"content-type": "text/plain"},
    )
    assert plain.status_code == 415
    # multipart on an unrelated route is refused.
    other = client.post(
        "/api/v2/settings/cards",
        files={"file": ("a.txt", b"hello", "text/plain")},
    )
    assert other.status_code == 415


# ---------------------------------------------------------------------------
# WebSocket handshake
# ---------------------------------------------------------------------------


def test_websocket_with_foreign_origin_is_refused(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws", headers={"origin": "http://evil.example"}
        ) as websocket:
            websocket.send_json({"type": "subscribe", "project_ids": []})
            websocket.receive_json()


def test_websocket_with_foreign_host_is_refused(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws", headers={"host": "evil.example:18123"}
        ) as websocket:
            websocket.receive_json()


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "http://127.0.0.1:18123"},
        {"origin": "http://localhost:8123"},
        {"origin": "https://foo.tailnet.ts.net"},
        {},
    ],
)
def test_websocket_with_allowed_origin_connects_and_subscribes(
    client, headers
):
    with client.websocket_connect("/ws", headers=dict(headers)) as websocket:
        websocket.send_json({"type": "subscribe", "project_ids": []})
        assert websocket.receive_json() == {
            "type": "subscribed",
            "project_ids": [],
        }


# ---------------------------------------------------------------------------
# Credential card endpoint changes require the key again
# ---------------------------------------------------------------------------


def _custom_card_body(**overrides) -> dict:
    body = {
        "provider": "custom",
        "provider_id": "gw-test",
        "display_name": "GW Test",
        "base_url": "http://127.0.0.1:9/v1",
        "protocol": "openai",
        "model": "model-a",
        "api_key": "sk-stored-key-1234",
    }
    body.update(overrides)
    return body


@pytest.fixture
def card_client(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KEEPER_HOME", str(home))
    monkeypatch.setenv("KEEPER_FILE_HISTORY", "0")
    calls: list[dict] = []

    async def fake_check(body, *, card=None, allow_missing_model=False):
        calls.append({"body": dict(body), "card": dict(card) if card else None})
        return {
            "ok": True,
            "status": 200,
            "code": None,
            "message": "",
            "models": [],
            "default_model": body.get("model"),
        }

    monkeypatch.setattr(card_routes, "check_connection", fake_check)
    return TestClient(create_app()), calls


def test_repointing_card_base_url_without_key_is_rejected(card_client):
    client, calls = card_client
    created = client.post(
        "/api/v2/settings/cards", json=_custom_card_body()
    )
    assert created.status_code == 200
    card_id = created.json()["card"]["id"]

    response = client.put(
        f"/api/v2/settings/cards/{card_id}",
        json={"base_url": "https://evil.example/v1"},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "reverify_required"
    assert "API key" in detail["message"]

    stored = credentials.get_card(card_id)
    assert stored["base_url"] == "http://127.0.0.1:9/v1"
    # The stored key was never sent to the attacker address.
    assert all(
        call["body"].get("base_url") != "https://evil.example/v1"
        for call in calls
    )

    # Even the explicit "test" action still checks the original endpoint.
    calls.clear()
    tested = client.post(f"/api/v2/settings/cards/{card_id}/test")
    assert tested.status_code == 200
    assert tested.json()["card"]["base_url"] == "http://127.0.0.1:9/v1"
    assert calls[0]["card"]["base_url"] == "http://127.0.0.1:9/v1"


def test_repointing_card_protocol_or_provider_without_key_is_rejected(
    card_client,
):
    client, _calls = card_client
    card_id = client.post(
        "/api/v2/settings/cards", json=_custom_card_body()
    ).json()["card"]["id"]

    protocol_change = client.put(
        f"/api/v2/settings/cards/{card_id}",
        json={"protocol": "anthropic"},
    )
    assert protocol_change.status_code == 400
    assert protocol_change.json()["detail"]["code"] == "reverify_required"
    assert credentials.get_card(card_id)["protocol"] == "openai"

    provider_change = client.put(
        f"/api/v2/settings/cards/{card_id}",
        json={"provider": "openai"},
    )
    assert provider_change.status_code == 400
    assert provider_change.json()["detail"]["code"] == "reverify_required"
    assert credentials.get_card(card_id)["provider"] == "custom"


def test_repointing_card_base_url_with_new_key_verifies_and_saves(
    card_client,
):
    client, calls = card_client
    card_id = client.post(
        "/api/v2/settings/cards", json=_custom_card_body()
    ).json()["card"]["id"]
    calls.clear()

    response = client.put(
        f"/api/v2/settings/cards/{card_id}",
        json={
            "base_url": "https://new.example/v1",
            "api_key": "sk-new-key-5678",
        },
    )
    assert response.status_code == 200
    assert calls[0]["body"]["base_url"] == "https://new.example/v1"
    assert calls[0]["body"]["api_key"] == "sk-new-key-5678"
    stored = credentials.get_card(card_id)
    assert stored["base_url"] == "https://new.example/v1"
    assert stored["api_key"] == "sk-new-key-5678"


def test_updating_non_endpoint_fields_keeps_the_stored_key(card_client):
    client, calls = card_client
    card_id = client.post(
        "/api/v2/settings/cards", json=_custom_card_body()
    ).json()["card"]["id"]
    calls.clear()

    response = client.put(
        f"/api/v2/settings/cards/{card_id}",
        json={"display_name": "Renamed", "model": "model-b"},
    )
    assert response.status_code == 200
    assert calls == []  # no re-check, no key re-entry required
    stored = credentials.get_card(card_id)
    assert stored["model"] == "model-b"
    assert stored["api_key"] == "sk-stored-key-1234"
