# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""思考强度（KEEPER_REASONING_EFFORT）在四种协议上的请求映射。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from keeper.config import load_config
from keeper.llm import (
    LLMClient,
    LLMError,
    AnthropicClient,
    GeminiClient,
    ResponsesClient,
    create_client,
)


class _Boom(RuntimeError):
    pass


def _capture_async(store: dict):
    async def call(**kwargs):
        store.update(kwargs)
        raise _Boom("stop here")

    return call


def test_openai_chat_sends_reasoning_effort_only_when_enabled():
    store: dict = {}
    client = LLMClient(
        base_url="https://api.example/v1",
        api_key="k",
        model="m",
        reasoning_effort="high",
    )
    client._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_capture_async(store)))
    )
    with pytest.raises(LLMError):
        asyncio.run(client.chat([{"role": "user", "content": "hi"}]))
    assert store["extra_body"] == {"reasoning_effort": "high"}

    store_off: dict = {}
    default = LLMClient(base_url="https://api.example/v1", api_key="k", model="m")
    default._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_capture_async(store_off)))
    )
    with pytest.raises(LLMError):
        asyncio.run(default.chat([{"role": "user", "content": "hi"}]))
    assert "extra_body" not in store_off


def test_responses_client_maps_reasoning_effort():
    store: dict = {}
    client = ResponsesClient(
        base_url="https://api.example/v1",
        api_key="k",
        model="m",
        reasoning_effort="medium",
    )
    client._client = SimpleNamespace(responses=SimpleNamespace(create=_capture_async(store)))
    with pytest.raises(LLMError):
        asyncio.run(client.chat([{"role": "user", "content": "hi"}]))
    assert store["reasoning"] == {"effort": "medium"}


def test_anthropic_client_enables_thinking_with_budget_and_rejects_tiny_max_tokens():
    store: dict = {}
    client = AnthropicClient(
        base_url="https://api.example",
        api_key="k",
        model="m",
        max_tokens=8192,
        reasoning_effort="high",
    )
    client._client = SimpleNamespace(messages=SimpleNamespace(create=_capture_async(store)))
    with pytest.raises(LLMError):
        asyncio.run(client.chat([{"role": "user", "content": "hi"}]))
    # high=16384 被 max_tokens(8192)-1024 压到 7168。
    assert store["thinking"] == {"type": "enabled", "budget_tokens": 7168}

    store_low: dict = {}
    low = AnthropicClient(
        base_url="https://api.example",
        api_key="k",
        model="m",
        max_tokens=8192,
        reasoning_effort="low",
    )
    low._client = SimpleNamespace(messages=SimpleNamespace(create=_capture_async(store_low)))
    with pytest.raises(LLMError):
        asyncio.run(low.chat([{"role": "user", "content": "hi"}]))
    assert store_low["thinking"] == {"type": "enabled", "budget_tokens": 2048}

    tiny = AnthropicClient(
        base_url="https://api.example",
        api_key="k",
        model="m",
        max_tokens=1500,
        reasoning_effort="medium",
    )
    tiny._client = SimpleNamespace(messages=SimpleNamespace(create=_capture_async({})))
    with pytest.raises(LLMError) as exc:
        asyncio.run(tiny.chat([{"role": "user", "content": "hi"}]))
    assert "max_tokens" in str(exc.value)

    off_store: dict = {}
    off = AnthropicClient(
        base_url="https://api.example", api_key="k", model="m", reasoning_effort="off"
    )
    off._client = SimpleNamespace(messages=SimpleNamespace(create=_capture_async(off_store)))
    with pytest.raises(LLMError):
        asyncio.run(off.chat([{"role": "user", "content": "hi"}]))
    assert "thinking" not in off_store


def test_gemini_client_sets_thinking_budget():
    store: dict = {}

    async def generate_content(**kwargs):
        store.update(kwargs)
        raise _Boom("stop here")

    client = GeminiClient(
        base_url="https://example.test/v1beta",
        api_key="x",
        model="m",
        reasoning_effort="medium",
    )
    client._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    )
    with pytest.raises(LLMError):
        asyncio.run(client.chat([{"role": "user", "content": "hi"}]))
    thinking = store["config"].thinking_config
    assert thinking is not None
    assert thinking.thinking_budget == 4096


def test_create_client_rejects_unknown_effort_and_config_parses_env(monkeypatch):
    with pytest.raises(ValueError):
        create_client(
            provider="openai",
            base_url="https://x",
            api_key="k",
            model="m",
            reasoning_effort="extreme",
        )
    monkeypatch.setenv("KEEPER_REASONING_EFFORT", "high")
    assert load_config().reasoning_effort == "high"
    monkeypatch.setenv("KEEPER_REASONING_EFFORT", "nonsense")
    assert load_config().reasoning_effort == "off"
