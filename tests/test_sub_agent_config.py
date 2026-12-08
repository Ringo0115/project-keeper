# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""per-agent 配置存储与 ``keeper agent`` 命令行。

契约测试照搬 E:\\study\\keeper\\tests\\unit\\test_cursor_sub_agent_config.py
与 test_spec149_conversation_model_params.py 中不依赖 keeper 基础设施的部分。
"""

from __future__ import annotations

import json

import pytest

from keeper.cli import main
from keeper.projects import keeper_home
from keeper.sub_agent_config import (
    SubAgentConfigError,
    SubAgentConfigStore,
    resolve_params,
    validate_session_params,
)


@pytest.fixture
def store(tmp_path):
    return SubAgentConfigStore(str(tmp_path / "sub_agent_config.json"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "keeper-home"
    monkeypatch.setenv("KEEPER_HOME", str(path))
    return path


# ---------------------------------------------------------------------------
# Store 契约（照搬 keeper）
# ---------------------------------------------------------------------------


def test_cursor_config_defaults_to_auto_without_persisting_override(store):
    assert store.get("cursor") == {}
    assert store.schema_for("cursor")["permission-mode"] == {
        "allowed": ["auto", "ask"],
        "default": "auto",
    }
    assert store.build_extra_args("cursor") == [
        "--keeper-permission-mode",
        "auto",
    ]


def test_cursor_model_and_ask_policy_are_forwarded_as_transport_config(store):
    store.set(
        "cursor",
        {
            "model": "cursor-grok-4.5-low",
            "permission-mode": "ask",
        },
    )

    assert store.build_extra_args("cursor") == [
        "--keeper-permission-mode",
        "ask",
        "--model",
        "cursor-grok-4.5-low",
    ]


def test_cursor_rejects_unknown_permission_policy(store):
    with pytest.raises(SubAgentConfigError):
        store.set("cursor", {"permission-mode": "allow-always"})


def test_override_replaces_the_settings_value_with_one_flag(store):
    store.set("claude-code", {"model": "sonnet", "effort": "low"})
    args = store.build_extra_args(
        "claude-code", overrides={"model": "opus", "effort": "high"}
    )
    assert args == ["--model", "opus", "--effort", "high"]


def test_no_override_keeps_settings(store):
    store.set("claude-code", {"model": "sonnet"})
    assert store.build_extra_args("claude-code") == ["--model", "sonnet"]
    assert store.build_extra_args("claude-code", overrides={}) == ["--model", "sonnet"]


def test_partial_override_keeps_the_other_settings_param(store):
    store.set("claude-code", {"model": "sonnet", "effort": "low"})
    assert resolve_params("claude-code", store, {"effort": "max"}) == {
        "model": "sonnet",
        "effort": "max",
    }


def test_session_override_only_allows_session_params(store):
    with pytest.raises(SubAgentConfigError):
        validate_session_params("claude-code", {"permission-mode": "plan"})
    assert validate_session_params("claude-code", {"model": "opus"}) == {
        "model": "opus"
    }


def test_validate_rejects_unknown_param_and_slug(store):
    with pytest.raises(SubAgentConfigError):
        store.set("claude-code", {"nope": "x"})
    with pytest.raises(SubAgentConfigError):
        store.set("unknown", {"model": "x"})
    # 空参数对未知 slug 是 no-op；空值清除参数。
    assert store.set("unknown", {}) == {}
    store.set("claude-code", {"model": "opus"})
    assert store.set("claude-code", {"model": ""}) == {}
    assert store.get("claude-code") == {}


def test_location_override_round_trip(store, tmp_path):
    binary = tmp_path / "claude.exe"
    binary.write_text("", encoding="utf-8")
    env = {"HTTPS_PROXY": "http://127.0.0.1:7890"}
    assert store.get_override("claude-code") is None
    cleaned = store.set_override("claude-code", binary=str(binary), env=env)
    assert cleaned == {"binary": str(binary), "path_prepend": [], "env": env}
    assert store.get_override("claude-code") == {
        "binary": str(binary),
        "path_prepend": [],
        "env": env,
    }
    store.set("claude-code", {"model": "opus"})
    # 参数与位置覆盖互不影响。
    assert store.get("claude-code") == {"model": "opus"}
    assert store.get_override("claude-code")["binary"] == str(binary)
    store.clear_override("claude-code")
    assert store.get_override("claude-code") is None
    assert store.get("claude-code") == {"model": "opus"}


def test_location_override_rejects_relative_binary(store):
    with pytest.raises(SubAgentConfigError, match="absolute path"):
        store.set_override("claude-code", binary="claude.exe")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _config_file() -> dict:
    return json.loads(
        (keeper_home() / "sub_agent_config.json").read_text(encoding="utf-8")
    )


def test_cli_agent_config_persists_params(home, capsys):
    rc = main([
        "agent", "config", "claude-code",
        "--model", "opus", "--effort", "high",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"slug": "claude-code", "config": {"model": "opus", "effort": "high"}}
    assert _config_file()["claude-code"] == {"model": "opus", "effort": "high"}


def test_cli_agent_invalid_value_errors_like_the_store(home, capsys):
    assert main(["agent", "config", "claude-code", "--model", "nope"]) == 2
    err = capsys.readouterr().err
    assert "invalid value for claude-code.model" in err
    assert "Allowed:" in err
    assert not (keeper_home() / "sub_agent_config.json").exists()


def test_cli_agent_set_override_persists_location(home, tmp_path, capsys):
    binary = tmp_path / "agent.exe"
    binary.write_text("", encoding="utf-8")
    assert main([
        "agent", "set-override", "claude-code",
        "--answer", f"command: {binary}\n",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "slug": "claude-code",
        "override": {"binary": str(binary), "path_prepend": [], "env": {}},
    }
    assert _config_file()["claude-code"]["binary"] == str(binary)


def test_cli_agent_set_override_saves_env_names_and_path(home, tmp_path, capsys):
    binary = tmp_path / "agent"
    binary.write_text("", encoding="utf-8")
    node_dir = tmp_path / "node"
    node_dir.mkdir()
    answer = (
        f"command: {binary}\n"
        f"path: [{node_dir}]\n"
        "env: {PROXY_URL: '', ANTHROPIC_BASE_URL: ''}\n"
    )
    assert main([
        "agent", "set-override", "claude-code", "--answer", answer,
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["override"]["path_prepend"] == [str(node_dir)]
    assert payload["override"]["env"] == {"PROXY_URL": "", "ANTHROPIC_BASE_URL": ""}


def test_cli_agent_set_override_rejects_bad_answer(home, capsys):
    assert main(["agent", "set-override", "codex", "--answer", "not a path"]) == 2
    assert "command:" in capsys.readouterr().err
    assert not (keeper_home() / "sub_agent_config.json").exists()


def test_cli_agent_clear_override_keeps_params(home, tmp_path, capsys):
    binary = tmp_path / "agent.exe"
    binary.write_text("", encoding="utf-8")
    assert main(["agent", "config", "codex", "--model", "gpt-5"]) == 0
    capsys.readouterr()
    assert main([
        "agent", "set-override", "codex", "--answer", f"command: {binary}",
    ]) == 0
    capsys.readouterr()

    assert main(["agent", "clear-override", "codex"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"slug": "codex", "override": None}
    assert _config_file()["codex"] == {"model": "gpt-5"}


def test_cli_agent_config_and_list(home, capsys):
    assert main(["agent", "config", "codex", "--effort", "high"]) == 0
    capsys.readouterr()

    assert main(["agent", "config", "codex"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["config"] == {"effort": "high"}
    assert payload["schema"]["effort"]["allowed"] == ["low", "medium", "high"]

    assert main(["agent", "list"]) == 0
    assert json.loads(capsys.readouterr().out) == {"codex": {"effort": "high"}}


def test_cli_agent_unknown_slug_rejects_params(home, capsys):
    assert main(["agent", "config", "nope", "--model", "x"]) == 2
    assert "no configurable parameters" in capsys.readouterr().err