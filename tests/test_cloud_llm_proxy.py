# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from keeper.cloud.llm_proxy import ProxyConfig, create_app


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes):
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def _config(**overrides) -> ProxyConfig:
    data = {
        "upstream": "https://real.example/api",
        "api_key": "real-secret-key",
        "provider": "anthropic",
    }
    data.update(overrides)
    return ProxyConfig(**data)


def _client(transport: httpx.AsyncBaseTransport, config: ProxyConfig | None = None) -> TestClient:
    app = create_app(config or _config(), transport=transport)
    return TestClient(app)


def test_proxy_config_from_env_requires_upstream_and_key():
    with pytest.raises(ValueError):
        ProxyConfig.from_env({"KEEPER_API_KEY": "k"})
    with pytest.raises(ValueError):
        ProxyConfig.from_env({"KEEPER_BASE_URL": "https://up"})
    cfg = ProxyConfig.from_env(
        {
            "KEEPER_BASE_URL": "https://up/",
            "KEEPER_API_KEY": "k",
            "KEEPER_PROVIDER": "openai",
        }
    )
    assert cfg.upstream == "https://up"
    assert cfg.auth() == ("authorization", "Bearer k")
    assert _config(provider="anthropic").auth() == ("x-api-key", "real-secret-key")


def test_proxy_forwards_model_call_with_real_key_not_client_key():
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_Chunks(b"data: ", b"hello\n\n"),
        )

    client = _client(httpx.MockTransport(upstream))
    response = client.post(
        "/v1/messages?beta=1",
        content=b'{"model":"m"}',
        headers={
            "content-type": "application/json",
            "x-api-key": "dummy-key",
            "authorization": "Bearer dummy",
            "anthropic-version": "2023-06-01",
        },
    )
    assert response.status_code == 200
    assert response.content == b"data: hello\n\n"
    assert len(seen) == 1
    sent = seen[0]
    assert str(sent.url) == "https://real.example/api/v1/messages?beta=1"
    assert sent.headers["x-api-key"] == "real-secret-key"
    assert "authorization" not in sent.headers
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert sent.content == b'{"model":"m"}'


def test_proxy_readds_upstream_base_path_for_openai_chat():
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=_Chunks(b"ok"))

    cfg = _config(upstream="https://openai.example/v1", provider="openai")
    client = _client(httpx.MockTransport(upstream), cfg)
    response = client.post(
        "/chat/completions",
        content=b"{}",
        headers={"authorization": "Bearer keeper-proxy-placeholder"},
    )
    assert response.status_code == 200
    assert str(seen[0].url) == "https://openai.example/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer real-secret-key"


def test_proxy_adds_stable_opencode_session_header_when_missing():
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=_Chunks(b"ok"))

    cfg = _config(upstream="https://opencode.ai/inference/go/anthropic", provider="anthropic")
    client = _client(httpx.MockTransport(upstream), cfg)
    assert client.post("/v1/messages", content=b"{}").status_code == 200
    assert client.post("/v1/messages", content=b"{}").status_code == 200
    first = seen[0].headers["x-opencode-session"]
    second = seen[1].headers["x-opencode-session"]
    assert first and first == second
    assert len(first) == 32


def test_proxy_rejects_paths_outside_model_api():
    called = []

    def upstream(request: httpx.Request) -> httpx.Response:
        called.append(request)
        return httpx.Response(200)

    client = _client(httpx.MockTransport(upstream))
    response = client.post("/admin/keys", content=b"{}")
    assert response.status_code == 403
    assert called == []


def test_proxy_reports_upstream_failure_without_leaking_key():
    def upstream(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client = _client(httpx.MockTransport(upstream))
    response = client.post("/v1/messages", content=b"{}")
    assert response.status_code == 502
    assert "real-secret-key" not in response.text
