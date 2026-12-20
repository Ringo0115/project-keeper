# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Custom provider identity on the model-service card routes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from keeper.web import cards as card_routes
from keeper.web.app import create_app
from keeper.config import load_config


async def _ok(body, *, card=None, allow_missing_model=False):
    return {
        "ok": True,
        "status": 200,
        "code": None,
        "message": "",
        "models": [],
        "default_model": body.get("model"),
    }


@pytest.fixture
def client(monkeypatch) -> TestClient:
    monkeypatch.setattr(card_routes, "check_connection", _ok)
    return TestClient(create_app())


def _custom(**overrides) -> dict:
    body = {
        "provider": "custom",
        "provider_id": "my-gateway",
        "display_name": "My Gateway",
        "base_url": "http://127.0.0.1:9/v1",
        "protocol": "anthropic",
        "model": "model-a",
        "api_key": "sk-test-12345678",
    }
    body.update(overrides)
    return body


@pytest.mark.parametrize(
    "protocol", ["openai", "openai-responses", "anthropic", "gemini"]
)
def test_custom_card_accepts_every_supported_protocol(client, protocol):
    res = client.post(
        "/api/v2/settings/cards",
        json=_custom(protocol=protocol, provider_id=f"gw-{protocol}"),
    )
    assert res.status_code == 200
    assert res.json()["card"]["protocol"] == protocol


def test_custom_card_keeps_its_provider_identity(client):
    res = client.post("/api/v2/settings/cards", json=_custom())
    assert res.status_code == 200
    card = res.json()["card"]
    assert card["provider"] == "custom"
    assert card["provider_id"] == "my-gateway"
    assert card["display_name"] == "My Gateway"
    assert card["name"] == "My Gateway · model-a"
    # The raw key never reaches the wire.
    assert "sk-test-12345678" not in res.text
    assert card["key_set"] is True


def test_one_provider_id_may_span_several_models_on_the_same_endpoint(client):
    assert client.post(
        "/api/v2/settings/cards", json=_custom(model="model-a")
    ).status_code == 200
    second = client.post("/api/v2/settings/cards", json=_custom(model="model-b"))
    assert second.status_code == 200
    assert second.json()["card"]["provider_id"] == "my-gateway"


def test_a_provider_id_is_a_label_not_a_cross_card_constraint(client):
    # Two different gateways may share the same label; names, endpoints,
    # protocols and models are each card's own business.
    first = client.post("/api/v2/settings/cards", json=_custom())
    second = client.post(
        "/api/v2/settings/cards",
        json=_custom(
            base_url="http://127.0.0.1:10/v1",
            protocol="gemini",
            display_name="Another Name",
            model="model-b",
        ),
    )
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["card"]["provider_id"] == "my-gateway"
    assert second.json()["card"]["display_name"] == "Another Name"


def test_provider_id_must_be_a_lowercase_slug_and_may_not_shadow_a_preset(client):
    for bad in ("My Gateway", "1gateway", "openai", ""):
        res = client.post("/api/v2/settings/cards", json=_custom(provider_id=bad))
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "invalid_provider_id"


def test_display_name_defaults_to_the_provider_id(client):
    body = _custom()
    body.pop("display_name")
    card = client.post("/api/v2/settings/cards", json=body).json()["card"]
    assert card["display_name"] == "my-gateway"
    assert card["name"] == "my-gateway · model-a"


def test_editing_a_custom_card_keeps_and_renames_its_identity(client):
    card = client.post("/api/v2/settings/cards", json=_custom()).json()["card"]
    res = client.put(
        f"/api/v2/settings/cards/{card['id']}",
        json={"display_name": "Renamed Gateway"},
    )
    assert res.status_code == 200
    updated = res.json()["card"]
    assert updated["provider_id"] == "my-gateway"
    assert updated["display_name"] == "Renamed Gateway"
    assert updated["name"] == "Renamed Gateway · model-a"


def test_a_preset_card_has_no_custom_identity(client):
    res = client.post(
        "/api/v2/settings/cards",
        json={
            "provider": "openai",
            "model": "gpt-4o",
            "api_key": "sk-test-12345678",
        },
    )
    assert res.status_code == 200
    card = res.json()["card"]
    assert card["provider_id"] is None
    assert card["display_name"] is None
    assert card["name"] == "OpenAI · gpt-4o"


def test_settings_serves_the_identity_fields(client):
    client.post("/api/v2/settings/cards", json=_custom())
    data = client.get("/api/v2/settings").json()
    card = next(c for c in data["credential_cards"] if c["id"] != "env")
    assert card["provider_id"] == "my-gateway"
    assert card["display_name"] == "My Gateway"


def test_card_context_window_round_trips(client):
    res = client.post("/api/v2/settings/cards", json=_custom(context_window=1_000_000))
    assert res.status_code == 200
    card = res.json()["card"]
    assert card["context_window"] == 1_000_000

    res = client.put(
        f"/api/v2/settings/cards/{card['id']}",
        json={"context_window": 262_144},
    )
    assert res.status_code == 200
    assert res.json()["card"]["context_window"] == 262_144


def test_card_context_window_must_be_positive(client):
    for bad in (0, -1, True, "many"):
        res = client.post("/api/v2/settings/cards", json=_custom(context_window=bad))
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "invalid_context_window"


def test_card_context_window_beats_the_env_fallback(client, monkeypatch):
    monkeypatch.setenv("KEEPER_CONTEXT_WINDOW", "65536")
    client.post("/api/v2/settings/cards", json=_custom(context_window=1_000_000))
    assert load_config().context_window == 1_000_000


def test_env_context_window_applies_when_the_card_has_none(client, monkeypatch):
    monkeypatch.setenv("KEEPER_CONTEXT_WINDOW", "131072")
    client.post("/api/v2/settings/cards", json=_custom())
    assert load_config().context_window == 131072


def test_known_model_window_is_inferred_when_the_card_has_none(client):
    client.post(
        "/api/v2/settings/cards",
        json=_custom(model="deepseek-v4.1-flash"),
    )
    assert load_config().context_window == 1_000_000
