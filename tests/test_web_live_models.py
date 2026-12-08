# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Settings-page live model augmentation and save-time validation."""

from __future__ import annotations

import asyncio
import copy
import json
import time

import pytest
from fastapi.testclient import TestClient

from keeper.projects import keeper_home
from keeper.web import live_models, worker_settings
from keeper.web.app import create_app


class FakeWS:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def broadcast_global(self, payload: dict) -> None:
        self.events.append(payload)


def _entry(slug: str, *, binary: str | None, config=None, schema=None) -> dict:
    return {
        "slug": slug,
        "installed": binary is not None,
        "binary_path": binary,
        "config": dict(config or {}),
        "param_schema": copy.deepcopy(schema or {}),
    }


def _claude_entry(**kwargs) -> dict:
    kwargs.setdefault("binary", "/fake/claude")
    return _entry(
        "claude-code",
        schema={"model": {"allowed": ["opus"], "default": None,
                          "labels": {"opus": "Opus"}}},
        **kwargs,
    )


def _codex_entry(**kwargs) -> dict:
    kwargs.setdefault("binary", "/fake/codex")
    return _entry(
        "codex",
        schema={"model": {"allowed": None, "default": None}},
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _clear_live_state():
    live_models._last_live_schemas.clear()
    live_models._late_digests.clear()
    for task in list(live_models._late_tasks):
        task.cancel()
    live_models._late_tasks.clear()
    yield
    for task in list(live_models._late_tasks):
        task.cancel()
    live_models._late_tasks.clear()
    live_models._last_live_schemas.clear()
    live_models._late_digests.clear()


def _fake_probes(monkeypatch, claude, codex):
    async def fake_claude(binary, *, env=None):
        return claude

    async def fake_codex(binary, *, env=None):
        return codex

    monkeypatch.setattr(live_models, "get_claude_models_cached", fake_claude)
    monkeypatch.setattr(live_models, "get_codex_models_cached", fake_codex)
    monkeypatch.setattr(live_models, "launch_env", lambda slug: {})


# ---------------------------------------------------------------------------
# Augmentation
# ---------------------------------------------------------------------------


def test_live_lists_replace_allowed_and_claude_keeps_labels(monkeypatch):
    _fake_probes(
        monkeypatch,
        [{"value": "opus", "label": "Opus 5.5"},
         {"value": "claude-fable-5-1", "label": "Fable 5.1"}],
        ["gpt-5.6-sol", "openai/gpt-6.2-sol"],
    )
    entries = [_claude_entry(), _codex_entry()]

    asyncio.run(live_models.augment_sub_agents(entries))

    claude = entries[0]["param_schema"]["model"]
    assert claude["allowed"] == ["opus", "claude-fable-5-1"]
    assert claude["labels"] == {"opus": "Opus 5.5",
                                "claude-fable-5-1": "Fable 5.1"}
    assert entries[1]["param_schema"]["model"]["allowed"] == [
        "gpt-5.6-sol", "openai/gpt-6.2-sol"]


def test_saved_value_missing_from_live_list_stays_visible(monkeypatch):
    _fake_probes(
        monkeypatch,
        [{"value": "opus", "label": "Opus 5.5"}],
        ["gpt-5.6-sol"],
    )
    entries = [
        _claude_entry(config={"model": "claude-legacy"}),
        _codex_entry(config={"model": "gpt-legacy"}),
    ]

    asyncio.run(live_models.augment_sub_agents(entries))

    claude = entries[0]["param_schema"]["model"]
    assert claude["allowed"] == ["opus", "claude-legacy"]
    assert "claude-legacy" in claude["labels"]
    assert entries[1]["param_schema"]["model"]["allowed"] == [
        "gpt-5.6-sol", "gpt-legacy"]


def test_probe_failure_leaves_the_static_schema_untouched(monkeypatch):
    _fake_probes(monkeypatch, None, None)
    entries = [_claude_entry(), _codex_entry()]
    before = copy.deepcopy(entries)

    asyncio.run(live_models.augment_sub_agents(entries))

    assert entries == before


def test_no_binary_skips_the_probe(monkeypatch):
    calls = []

    async def fake_claude(binary, *, env=None):
        calls.append(binary)
        return []

    monkeypatch.setattr(live_models, "get_claude_models_cached", fake_claude)
    entries = [_claude_entry(binary=None)]

    asyncio.run(live_models.augment_sub_agents(entries))

    assert calls == []


def test_slow_probe_returns_static_then_broadcasts_when_it_lands(monkeypatch):
    monkeypatch.setattr(live_models, "LIVE_MODEL_WAIT_S", 0.01)

    async def slow_claude(binary, *, env=None):
        await asyncio.sleep(0.05)
        return [{"value": "opus", "label": "Opus 5.5"}]

    async def slow_codex(binary, *, env=None):
        await asyncio.sleep(0.05)
        return ["gpt-5.6-sol"]

    monkeypatch.setattr(live_models, "get_claude_models_cached", slow_claude)
    monkeypatch.setattr(live_models, "get_codex_models_cached", slow_codex)
    monkeypatch.setattr(live_models, "launch_env", lambda slug: {})

    entries = [_claude_entry(), _codex_entry()]
    # A previous live answer is served while the new probe runs.
    live_models._last_live_schemas[
        ("claude-code", "/fake/claude")] = {
            "model": {"allowed": ["opus"], "default": None,
                      "labels": {"opus": "Opus 5.5"}}}
    ws = FakeWS()

    async def run():
        started = time.monotonic()
        await live_models.augment_sub_agents(entries, ws)
        elapsed = time.monotonic() - started
        assert elapsed < 0.04
        # Static/remembered schema, not the slow answer.
        assert entries[0]["param_schema"]["model"]["allowed"] == ["opus"]
        assert entries[1]["param_schema"]["model"]["allowed"] is None
        assert live_models._late_tasks
        await asyncio.gather(*list(live_models._late_tasks))
        await asyncio.sleep(0)
        return elapsed

    asyncio.run(run())
    assert any(e["type"] == "sub_agents.updated" for e in ws.events)
    assert live_models._last_live_schemas[
        ("codex", "/fake/codex")]["model"]["allowed"] == ["gpt-5.6-sol"]


# ---------------------------------------------------------------------------
# Route wiring
# ---------------------------------------------------------------------------


def test_settings_route_serves_the_live_schema(monkeypatch):
    _fake_probes(
        monkeypatch,
        [{"value": "opus", "label": "Opus 5.5"}],
        ["gpt-5.6-sol"],
    )
    entries = [_claude_entry(), _codex_entry()]
    monkeypatch.setattr("keeper.web.app.sub_agents_payload",
                        lambda **kwargs: entries)

    data = TestClient(create_app()).get(
        "/api/v2/settings/sub-agents").json()

    assert data[0]["param_schema"]["model"]["allowed"] == ["opus"]
    assert data[0]["param_schema"]["model"]["labels"] == {"opus": "Opus 5.5"}
    assert data[1]["param_schema"]["model"]["allowed"] == ["gpt-5.6-sol"]


def test_refresh_clears_the_model_caches(monkeypatch):
    calls = []
    monkeypatch.setattr(worker_settings, "clear_model_caches",
                        lambda: calls.append("cleared"))
    monkeypatch.setattr(worker_settings, "sub_agents_payload",
                        lambda **kwargs: [])

    response = TestClient(create_app()).post(
        "/api/v2/settings/sub-agents/refresh")

    assert response.status_code == 200
    assert calls == ["cleared"]


# ---------------------------------------------------------------------------
# Save-time validation
# ---------------------------------------------------------------------------


def _save(client, slug: str, body: dict):
    return client.put(f"/api/v2/settings/sub-agents/{slug}/config", json=body)


def _stored() -> dict:
    path = keeper_home() / "sub_agent_config.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def save_env(monkeypatch):
    monkeypatch.setattr(worker_settings, "detected_binary",
                        lambda slug: f"/fake/{slug}")
    monkeypatch.setattr(worker_settings, "launch_env", lambda slug: {})


def test_permission_mode_snake_case_is_normalized(monkeypatch, save_env):
    response = _save(TestClient(create_app()), "claude-code",
                     {"permission_mode": "plan"})

    assert response.status_code == 200
    assert _stored()["claude-code"]["permission-mode"] == "plan"


def test_codex_rejects_a_model_the_account_cannot_use(monkeypatch, save_env):
    async def live(binary, *, env=None):
        return ["gpt-5.6-sol"]

    monkeypatch.setattr(worker_settings, "get_codex_models_cached", live)
    response = _save(TestClient(create_app()), "codex", {"model": "gpt-nope"})

    assert response.status_code == 400
    assert "gpt-nope" in response.json()["detail"]
    assert "gpt-5.6-sol" in response.json()["detail"]
    assert _stored() == {}


def test_codex_accepts_a_live_model(monkeypatch, save_env):
    async def live(binary, *, env=None):
        return ["gpt-5.6-sol"]

    monkeypatch.setattr(worker_settings, "get_codex_models_cached", live)
    response = _save(TestClient(create_app()), "codex",
                     {"model": "gpt-5.6-sol"})

    assert response.status_code == 200
    assert _stored()["codex"]["model"] == "gpt-5.6-sol"


def test_codex_probe_unavailable_falls_back_to_free_text(monkeypatch, save_env):
    async def live(binary, *, env=None):
        return None

    monkeypatch.setattr(worker_settings, "get_codex_models_cached", live)
    response = _save(TestClient(create_app()), "codex",
                     {"model": "gpt-anything"})

    assert response.status_code == 200
    assert _stored()["codex"]["model"] == "gpt-anything"


def test_claude_live_list_widens_the_static_whitelist(monkeypatch, save_env):
    async def live(binary, *, env=None):
        return [{"value": "claude-new-generation", "label": "New"}]

    monkeypatch.setattr(worker_settings, "get_claude_models_cached", live)
    response = _save(TestClient(create_app()), "claude-code",
                     {"model": "claude-new-generation"})

    assert response.status_code == 200
    assert _stored()["claude-code"]["model"] == "claude-new-generation"


def test_clearing_a_model_does_not_probe(monkeypatch, save_env):
    calls = []

    async def live(binary, *, env=None):
        calls.append(binary)
        return ["gpt-5.6-sol"]

    monkeypatch.setattr(worker_settings, "get_codex_models_cached", live)
    response = _save(TestClient(create_app()), "codex", {"model": ""})

    assert response.status_code == 200
    assert calls == []
    assert _stored() == {}
