# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""回归：`POST /api/v2/providers/test` 的错误信息不能泄露明文 API key。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from keeper import credentials
from keeper.web import provider_routes


def _client() -> TestClient:
    app = FastAPI()
    provider_routes.register_provider_routes(app)
    return TestClient(app)


def test_providers_test_redacts_api_key_from_error(monkeypatch):
    key = "sk-LiveSecret1234567890cdef"

    async def failing(_setup: dict) -> None:
        raise RuntimeError(f"401 Bearer {key}")

    monkeypatch.setattr(provider_routes, "_minimal_completion", failing)

    response = _client().post(
        "/api/v2/providers/test",
        json={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "api_key": key,
        },
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "provider_error"
    message = detail["message"]
    assert key not in message
    mask = credentials.mask_key(key)
    assert mask == "sk-L...cdef"
    assert mask in message
