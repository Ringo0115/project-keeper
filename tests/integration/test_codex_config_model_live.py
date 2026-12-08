# keeper — project-level persistent agent
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Codex model resolution against the real ``codex app-server`` — ported from
Orbital's ``tests/integration/test_codex_config_model_live_172.py``
(GPL-3.0-or-later, Copyright (C) 2026 Orbital Contributors) and adapted to
keeper's transport API.

Which model the transport puts in ``thread/start``, for a scratch
``$CODEX_HOME`` per case. No login and no turn: ``config/read``,
``model/list`` and ``thread/start`` are answered locally, so this never
touches the owner's ``~/.codex`` and bills nothing. The thread/start params
are captured by wrapping ``_request``.

Opt-in (spawns codex):

    KEEPER_LIVE_DAEMON_TESTS=1 pytest -m live_daemon
"""

from __future__ import annotations

import asyncio
import shutil

import pytest

from keeper.claude_sdk import Autonomy
from keeper.transports.codex_app_server import (
    CodexAppServerTransport,
    CodexRpcError,
)

pytestmark = pytest.mark.live_daemon

CODEX = shutil.which("codex")
requires_codex = pytest.mark.skipif(
    CODEX is None, reason="codex binary not on PATH")

_CUSTOM_PROVIDER = """\
model = "gpt-6-luna"
model_provider = "go"

[model_providers.go]
name = "Go"
base_url = "http://127.0.0.1:9/v1"
wire_api = "responses"
"""


async def _thread_start_params(tmp_path, monkeypatch, config_toml,
                               args=None):
    home = tmp_path / "codex-home"
    home.mkdir()
    if config_toml is not None:
        (home / "config.toml").write_text(config_toml)
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    t = CodexAppServerTransport(
        approval_mode="interactive", autonomy=Autonomy.CHECK_IN)
    sent: list[tuple[str, dict]] = []
    real = t._request

    async def spy(method, params=None, timeout=30.0):
        sent.append((method, dict(params or {})))
        return await real(method, params, timeout)

    t._request = spy
    try:
        await t.start(CODEX, args or [], str(ws))
        [params] = [p for m, p in sent if m == "thread/start"]
        return params, [m for m, _ in sent], t
    finally:
        await t.stop()


@requires_codex
def test_config_model_on_a_custom_provider_is_left_to_codex(
        tmp_path, monkeypatch):
    async def scenario():
        params, methods, t = await _thread_start_params(
            tmp_path, monkeypatch, _CUSTOM_PROVIDER)
        assert "config/read" in methods and "model/list" not in methods
        assert "model" not in params
        assert t._effective_model == "gpt-6-luna"

    asyncio.run(scenario())


@requires_codex
def test_no_config_model_keeps_the_auto_pick(tmp_path, monkeypatch):
    async def scenario():
        params, methods, _ = await _thread_start_params(
            tmp_path, monkeypatch, "")
        assert methods.index("config/read") < methods.index("model/list")
        assert params.get("model")

    asyncio.run(scenario())


@requires_codex
def test_a_broken_config_toml_fails_only_where_it_failed_before(
        tmp_path, monkeypatch):
    async def scenario():
        with pytest.raises(CodexRpcError) as err:
            await _thread_start_params(
                tmp_path, monkeypatch, 'model = "broken\n[[[\n')
        assert err.value.method == "thread/start"
        assert "configuration" in str(err.value)

    asyncio.run(scenario())


@requires_codex
def test_an_explicit_override_wins_over_the_config(tmp_path, monkeypatch):
    async def scenario():
        params, methods, _ = await _thread_start_params(
            tmp_path, monkeypatch, _CUSTOM_PROVIDER,
            args=["-m", "gpt-6-sol"])
        assert "config/read" not in methods
        assert params["model"] == "gpt-6-sol"

    asyncio.run(scenario())
