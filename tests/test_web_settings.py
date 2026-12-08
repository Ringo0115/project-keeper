# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Global settings persistence over the web API."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from keeper.projects import keeper_home
from keeper.prompts import system_prompt
from keeper.web.app import create_app


def _client() -> TestClient:
    return TestClient(create_app())


def _settings_file():
    return keeper_home() / "ui_settings.json"


def test_get_settings_serves_defaults():
    data = _client().get("/api/v2/settings").json()
    assert data["user_preferences_content"] == ""
    assert data["scratch_workspace"] == ""


def test_performance_usage_defaults_to_detailed_and_roundtrips():
    client = _client()
    assert client.get("/api/v2/settings").json()["performance_usage"] == "detailed"
    assert client.put(
        "/api/v2/settings",
        json={"performance_usage": "compact"},
    ).status_code == 200
    assert client.get("/api/v2/settings").json()["performance_usage"] == "compact"
    assert client.put(
        "/api/v2/settings",
        json={"performance_usage": "verbose"},
    ).status_code == 400


def test_put_patches_only_the_fields_it_carries():
    client = _client()
    assert client.put(
        "/api/v2/settings",
        json={"user_preferences_content": "I work in Python"},
    ).status_code == 200
    assert client.put(
        "/api/v2/settings",
        json={"scratch_workspace": "C:/work/scratch"},
    ).status_code == 200

    data = client.get("/api/v2/settings").json()
    assert data["user_preferences_content"] == "I work in Python"
    assert data["scratch_workspace"] == "C:/work/scratch"


def test_about_you_writes_the_prompt_preferences_file_not_a_second_copy():
    client = _client()
    client.put(
        "/api/v2/settings",
        json={"user_preferences_content": "Reply in Chinese"},
    )

    # The manager prompt already reads this file (prompts._global_preferences),
    # so the setting takes effect without a second consumer.
    assert (keeper_home() / "user_preferences.md").read_text(encoding="utf-8") == (
        "Reply in Chinese"
    )
    assert client.get("/api/v2/settings").json()["user_preferences_content"] == (
        "Reply in Chinese"
    )

    stored = json.loads(_settings_file().read_text(encoding="utf-8"))
    assert "user_preferences_content" not in stored


def test_about_you_reaches_the_loop_prompt(tmp_path):
    _client().put(
        "/api/v2/settings",
        json={"user_preferences_content": "Call me Ada"},
    )
    prompt = system_prompt(tmp_path)
    assert "## Global User Preferences" in prompt
    assert "Call me Ada" in prompt


def test_workspace_round_trip():
    client = _client()
    client.put(
        "/api/v2/settings",
        json={"scratch_workspace": "C:/work/scratch"},
    )
    data = client.get("/api/v2/settings").json()
    assert data["scratch_workspace"] == "C:/work/scratch"


def test_invalid_values_answer_400_and_do_not_write():
    client = _client()
    assert client.put(
        "/api/v2/settings", json={"user_preferences_content": 3}
    ).status_code == 400

    assert _settings_file().exists() is False
    assert client.get("/api/v2/settings").json()["scratch_workspace"] == ""


def test_the_file_is_json_and_survives_a_new_app():
    client = _client()
    client.put("/api/v2/settings", json={"scratch_workspace": "C:/tmp"})

    stored = json.loads(_settings_file().read_text(encoding="utf-8"))
    assert stored["scratch_workspace"] == "C:/tmp"

    # A fresh app instance reads the same file.
    assert _client().get("/api/v2/settings").json()["scratch_workspace"] == "C:/tmp"


def test_an_unreadable_file_reads_as_defaults_and_the_next_save_recovers():
    _settings_file().write_text("{not json", encoding="utf-8")
    client = _client()
    assert client.get("/api/v2/settings").json()["scratch_workspace"] == ""

    client.put("/api/v2/settings", json={"scratch_workspace": "C:/new"})
    assert client.get("/api/v2/settings").json()["scratch_workspace"] == "C:/new"
