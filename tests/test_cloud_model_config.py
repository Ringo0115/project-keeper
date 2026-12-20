# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端模型配置：数据库 / 环境变量回落、API、测试接口与代理热读取。"""

from __future__ import annotations

import httpx
import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from keeper.cloud import api, db, model_config  # noqa: E402
from keeper.cloud.config import CloudConfig  # noqa: E402
from keeper.cloud.llm_proxy import create_app as create_proxy_app  # noqa: E402
from keeper.cloud.model_config import (  # noqa: E402
    EffectiveModelConfig,
    agent_env,
    effective_model_config,
    public_model_config,
    update_model_config,
)
from keeper.cloud.model_config import test_model_config as run_model_test  # noqa: E402
from keeper.cloud.service import CloudError  # noqa: E402
from keeper.llm import LLMError, LLMResponse  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}
ENV_NAMES = (
    "KEEPER_PROVIDER",
    "KEEPER_BASE_URL",
    "KEEPER_API_KEY",
    "KEEPER_MODEL",
    "KEEPER_MAX_TOKENS",
    "KEEPER_MAX_STEPS",
    "KEEPER_CONTEXT_WINDOW",
    "KEEPER_REASONING_EFFORT",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def store():
    engine = db.create_db_engine("sqlite+pysqlite:///:memory:")
    db.init_db(engine)
    factory = db.create_session_factory(engine)
    yield factory
    engine.dispose()


def _full_patch(**overrides) -> dict:
    patch = {
        "provider": "anthropic",
        "base_url": "https://opencode.ai/inference/go/anthropic/",
        "api_key": "sk-cloud-secret-a1b2",
        "model": "deepseek-v4.1-flash",
        "max_tokens": 8192,
        "max_steps": 30,
        "context_window": 65536,
        "reasoning_effort": "medium",
    }
    patch.update(overrides)
    return patch


# --------------------------------------------------------------------- service


def test_effective_config_falls_back_to_env_then_defaults(store):
    with db.session_scope(store) as session:
        cfg = effective_model_config(
            session,
            env={
                "KEEPER_PROVIDER": "anthropic",
                "KEEPER_BASE_URL": "https://up.example/api/",
                "KEEPER_API_KEY": "sk-env-key-9999",
                "KEEPER_MODEL": "env-model",
                "KEEPER_MAX_TOKENS": "4096",
                "KEEPER_REASONING_EFFORT": "high",
            },
        )
    assert cfg.source == "env"
    assert cfg.provider == "anthropic"
    assert cfg.base_url == "https://up.example/api"
    assert cfg.model == "env-model"
    assert cfg.max_tokens == 4096
    assert cfg.max_steps == 30
    assert cfg.context_window == 65536
    assert cfg.reasoning_effort == "high"
    assert cfg.configured is True

    with db.session_scope(store) as session:
        empty = effective_model_config(session, env={})
    assert empty.provider == "openai"
    assert empty.model == ""
    assert empty.configured is False
    public = public_model_config(empty)
    assert public["api_key_set"] is False
    assert public["api_key_hint"] == ""
    assert public["source"] == "env"


def test_update_persists_and_never_returns_api_key(store):
    with db.session_scope(store) as session:
        cfg = update_model_config(session, _full_patch(), env={})
        public = public_model_config(cfg)
    assert cfg.source == "saved"
    assert cfg.updated_at is not None
    assert cfg.base_url == "https://opencode.ai/inference/go/anthropic"
    assert public["api_key_set"] is True
    assert public["api_key_hint"] == "••••a1b2"
    assert "api_key" not in public
    assert "sk-cloud-secret" not in str(public)
    assert public["configured"] is True
    assert public["reasoning_effort"] == "medium"

    # 部分更新：不传 api_key / 空串都不修改已保存的 key。
    with db.session_scope(store) as session:
        cfg = update_model_config(
            session, {"model": "other-model", "api_key": ""}, env={}
        )
        assert cfg.model == "other-model"
        assert cfg.api_key == "sk-cloud-secret-a1b2"
        assert cfg.reasoning_effort == "medium"

    # 节省：后续 PUT 只改 provider 时，DB 里已有字段继续生效。
    with db.session_scope(store) as session:
        cfg = update_model_config(session, {"provider": "openai"}, env={})
        assert cfg.provider == "openai"
        assert cfg.model == "other-model"


def test_database_fields_override_env_per_field(store):
    with db.session_scope(store) as session:
        update_model_config(
            session, _full_patch(model="db-model"), env={}
        )
    with db.session_scope(store) as session:
        cfg = effective_model_config(
            session,
            env={
                "KEEPER_MODEL": "env-model",
                "KEEPER_MAX_TOKENS": "1111",
                "KEEPER_BASE_URL": "https://env.example",
            },
        )
    assert cfg.model == "db-model"
    assert cfg.max_tokens == 8192
    assert cfg.base_url == "https://opencode.ai/inference/go/anthropic"
    assert cfg.updated_at is not None


@pytest.mark.parametrize(
    "patch, fragment",
    [
        ({"provider": "unknown"}, "provider"),
        ({"base_url": "ftp://example.com"}, "base_url"),
        ({"base_url": "https://example.com/?x=1"}, "base_url"),
        ({"model": "   "}, "model"),
        ({"model": "bad model"}, "whitespace"),
        ({"max_tokens": 0}, "max_tokens"),
        ({"max_tokens": True}, "max_tokens"),
        ({"max_steps": 10000}, "max_steps"),
        ({"context_window": 10}, "context_window"),
        ({"reasoning_effort": "extreme"}, "reasoning_effort"),
        ({"api_key": 123}, "api_key"),
        ({"bogus": 1}, "unknown"),
    ],
)
def test_update_rejects_invalid_patch(store, patch, fragment):
    with db.session_scope(store) as session:
        with pytest.raises(CloudError) as exc:
            update_model_config(session, _full_patch(**patch), env={})
    assert exc.value.code == "VALIDATION_ERROR"
    assert fragment in exc.value.message


def test_update_requires_complete_config(store):
    with db.session_scope(store) as session:
        with pytest.raises(CloudError) as exc:
            update_model_config(session, {"model": "m"}, env={})
    assert any(word in exc.value.message for word in ("base_url", "provider", "api_key"))


def test_agent_env_maps_fields_and_skips_credentials_in_proxy_mode(store):
    with db.session_scope(store) as session:
        cfg = update_model_config(session, _full_patch(reasoning_effort="high"), env={})
    full = agent_env(cfg)
    assert full["KEEPER_PROVIDER"] == "anthropic"
    assert full["KEEPER_MODEL"] == "deepseek-v4.1-flash"
    assert full["KEEPER_MAX_TOKENS"] == "8192"
    assert full["KEEPER_REASONING_EFFORT"] == "high"
    assert full["KEEPER_BASE_URL"] == "https://opencode.ai/inference/go/anthropic"
    assert full["KEEPER_API_KEY"] == "sk-cloud-secret-a1b2"
    proxied = agent_env(cfg, include_credentials=False)
    assert "KEEPER_BASE_URL" not in proxied
    assert "KEEPER_API_KEY" not in proxied
    assert proxied["KEEPER_MODEL"] == "deepseek-v4.1-flash"


# ------------------------------------------------------------------- test call


class _FakeClient:
    def __init__(self, error: Exception | None = None, on_chat=None):
        self.error = error
        self.on_chat = on_chat
        self.closed = False
        self.kwargs = None
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(kwargs)
        if self.on_chat is not None:
            self.on_chat(messages, kwargs)
        if self.error is not None:
            raise self.error
        return LLMResponse(message={"role": "assistant", "content": "OK"})

    async def close(self):
        self.closed = True


def _saved_cfg(store, **overrides):
    with db.session_scope(store) as session:
        return update_model_config(session, _full_patch(**overrides), env={})


def test_test_model_config_success_passes_reasoning_effort(store, monkeypatch):
    cfg = _saved_cfg(store)
    fake = _FakeClient()
    captured = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return fake

    monkeypatch.setattr(model_config, "create_client", fake_create)
    result = pytest.importorskip("asyncio").run(run_model_test(cfg))
    assert result["ok"] is True
    assert result["code"] is None
    assert result["provider"] == "anthropic"
    assert result["model"] == "deepseek-v4.1-flash"
    assert isinstance(result["latency_ms"], int)
    assert captured["provider"] == "anthropic"
    assert captured["base_url"] == "https://opencode.ai/inference/go/anthropic"
    assert captured["api_key"] == "sk-cloud-secret-a1b2"
    assert captured["reasoning_effort"] == "medium"
    # 开启思考时留足 max_tokens 给 Anthropic budget。
    assert fake.calls[0]["max_tokens"] == 2048
    assert fake.closed is True


def test_test_model_config_maps_errors_and_redacts_key(store, monkeypatch):
    cfg = _saved_cfg(store, reasoning_effort="off")
    unauthorized = LLMError("bad key sk-cloud-secret-a1b2 (401)")
    unauthorized.status_code = 401  # type: ignore[attr-defined]
    fake = _FakeClient(error=unauthorized)
    monkeypatch.setattr(model_config, "create_client", lambda **_: fake)
    result = pytest.importorskip("asyncio").run(run_model_test(cfg))
    assert result["ok"] is False
    assert result["code"] == "UPSTREAM_UNAUTHENTICATED"
    assert "sk-cloud-secret-a1b2" not in result["message"]
    assert "***" in result["message"]
    assert fake.closed is True

    # 不完整配置直接返回 CONFIG_INCOMPLETE，不构造客户端。
    incomplete = EffectiveModelConfig(
        provider="openai",
        base_url="",
        api_key="",
        model="",
        max_tokens=8192,
        max_steps=30,
        context_window=65536,
        reasoning_effort="off",
    )
    result = pytest.importorskip("asyncio").run(run_model_test(incomplete))
    assert result["ok"] is False
    assert result["code"] == "CONFIG_INCOMPLETE"


def test_test_model_config_classifies_timeout_and_connection(store, monkeypatch):
    cfg = _saved_cfg(store)
    asyncio = pytest.importorskip("asyncio")
    for error, code in (
        (LLMError("Request timed out"), "TEST_TIMEOUT"),
        (LLMError("Connection failed"), "UPSTREAM_UNREACHABLE"),
        (LLMError("weird upstream"), "UPSTREAM_ERROR"),
    ):
        monkeypatch.setattr(
            model_config, "create_client", lambda **_: _FakeClient(error=error)
        )
        result = asyncio.run(run_model_test(cfg))
        assert result["code"] == code


# ------------------------------------------------------------------------ API


@pytest.fixture()
def api_ctx(store):
    config = CloudConfig(
        database_url="sqlite+pysqlite:///:memory:",
        broker_url="memory://",
        token="test-token",
    )
    app = api.create_app(config=config, session_factory=store)
    return TestClient(app)


def test_api_config_requires_auth(api_ctx):
    assert api_ctx.get("/api/v1/config").status_code == 401
    assert api_ctx.put("/api/v1/config", json={}).status_code == 401
    assert api_ctx.post("/api/v1/config/test").status_code == 401


def test_api_get_put_config_round_trip(api_ctx):
    initial = api_ctx.get("/api/v1/config", headers=AUTH)
    assert initial.status_code == 200
    body = initial.json()["config"]
    assert body["source"] == "env"
    assert body["api_key_set"] is False
    assert body["configured"] is False

    saved = api_ctx.put("/api/v1/config", json=_full_patch(), headers=AUTH)
    assert saved.status_code == 200, saved.text
    config = saved.json()["config"]
    assert config["provider"] == "anthropic"
    assert config["base_url"] == "https://opencode.ai/inference/go/anthropic"
    assert config["model"] == "deepseek-v4.1-flash"
    assert config["reasoning_effort"] == "medium"
    assert config["api_key_set"] is True
    assert config["api_key_hint"] == "••••a1b2"
    assert config["configured"] is True
    assert config["source"] == "saved"
    assert config["updated_at"]
    assert "sk-cloud-secret" not in saved.text

    patched = api_ctx.put(
        "/api/v1/config",
        json={"reasoning_effort": "low", "max_tokens": 2048},
        headers=AUTH,
    )
    assert patched.status_code == 200
    config = patched.json()["config"]
    assert config["reasoning_effort"] == "low"
    assert config["max_tokens"] == 2048
    assert config["api_key_set"] is True

    fetched = api_ctx.get("/api/v1/config", headers=AUTH)
    assert fetched.json()["config"]["model"] == "deepseek-v4.1-flash"
    assert "sk-cloud-secret" not in fetched.text


def test_api_put_config_validation_error_shape(api_ctx):
    response = api_ctx.put(
        "/api/v1/config",
        json=_full_patch(provider="bogus"),
        headers=AUTH,
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert "provider" in body["message"]


def test_api_post_config_test_uses_saved_config(api_ctx, monkeypatch):
    saved = api_ctx.put("/api/v1/config", json=_full_patch(), headers=AUTH)
    assert saved.status_code == 200
    fake = _FakeClient()
    monkeypatch.setattr(model_config, "create_client", lambda **_: fake)
    response = api_ctx.post("/api/v1/config/test", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["model"] == "deepseek-v4.1-flash"
    assert isinstance(body["latency_ms"], int)


# --------------------------------------------------------------------- proxy


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes):
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def test_llm_proxy_reads_database_config_and_hot_reloads(store):
    with db.session_scope(store) as session:
        update_model_config(
            session,
            _full_patch(
                base_url="https://real.example/api",
                api_key="sk-first-key-1111",
                reasoning_effort="off",
            ),
            env={},
        )
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=_Chunks(b"ok"))

    app = create_proxy_app(
        session_factory=store,
        env={},
        transport=httpx.MockTransport(upstream),
        refresh_seconds=0,
    )
    client = TestClient(app)
    first = client.post("/v1/messages", content=b"{}")
    assert first.status_code == 200
    assert str(seen[0].url) == "https://real.example/api/v1/messages"
    assert seen[0].headers["x-api-key"] == "sk-first-key-1111"

    with db.session_scope(store) as session:
        update_model_config(
            session,
            {
                "base_url": "https://other.example/gw",
                "api_key": "sk-second-key-2222",
                "reasoning_effort": "off",
            },
            env={},
        )
    second = client.post("/v1/messages", content=b"{}")
    assert second.status_code == 200
    assert str(seen[1].url) == "https://other.example/gw/v1/messages"
    assert seen[1].headers["x-api-key"] == "sk-second-key-2222"


def test_llm_proxy_falls_back_to_env_and_reports_missing_config(store):
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=_Chunks(b"ok"))

    # 库里和环境变量都没有配置 → 503，不发上游请求。
    app = create_proxy_app(
        session_factory=store,
        env={},
        transport=httpx.MockTransport(upstream),
        refresh_seconds=0,
    )
    client = TestClient(app)
    response = client.post("/v1/messages", content=b"{}")
    assert response.status_code == 503
    assert seen == []

    # 没有数据库、只有环境变量 → 仍按旧方式工作。
    env_app = create_proxy_app(
        env={
            "KEEPER_BASE_URL": "https://env.example/api",
            "KEEPER_API_KEY": "sk-env-key-3333",
            "KEEPER_PROVIDER": "anthropic",
        },
        transport=httpx.MockTransport(upstream),
        refresh_seconds=0,
    )
    env_client = TestClient(env_app)
    ok = env_client.post("/v1/messages", content=b"{}")
    assert ok.status_code == 200
    assert str(seen[0].url) == "https://env.example/api/v1/messages"
    assert seen[0].headers["x-api-key"] == "sk-env-key-3333"
