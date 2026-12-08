# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Gemini client: request config, streaming assembly and factory."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from keeper.llm import GeminiClient, create_client


class _FakeStream:
    def __init__(self, items):
        self._items = list(items)
        self._index = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._index >= len(self._items):
            raise StopAsyncIteration
        item = self._items[self._index]
        self._index += 1
        return item


def _chunk(text: str | None = None, finish: str | None = None):
    parts = [SimpleNamespace(text=text)] if text is not None else []
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=parts),
                finish_reason=SimpleNamespace(name=finish) if finish else None,
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=4,
            candidates_token_count=2,
            thoughts_token_count=0,
            total_token_count=6,
            cached_content_token_count=0,
        ),
    )


def _client_with(models) -> GeminiClient:
    client = GeminiClient(base_url="https://example.test/v1beta", api_key="x", model="m")
    client._client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return client


def test_create_client_wires_the_gemini_protocol() -> None:
    assert isinstance(
        create_client(
            provider="gemini",
            base_url="https://example.test/v1beta",
            api_key="x",
            model="m",
        ),
        GeminiClient,
    )


def test_non_stream_request_config_and_response() -> None:
    seen: dict = {}

    async def generate_content(**kwargs):
        seen.update(kwargs)
        return _chunk("hello", finish="STOP")

    client = _client_with(SimpleNamespace(generate_content=generate_content))
    result = asyncio.run(
        client.chat(
            [
                {"role": "system", "content": "rules"},
                {"role": "user", "content": "hi"},
            ],
            temperature=0.1,
            max_tokens=64,
        )
    )

    assert seen["model"] == "m"
    config = seen["config"]
    assert config.system_instruction == "rules"
    assert config.temperature == 0.1
    assert config.max_output_tokens == 64
    assert config.automatic_function_calling.disable is True
    assert result.message == {"role": "assistant", "content": "hello"}
    assert result.finish_reason == "stop"
    assert result.usage["total_tokens"] == 6


def test_stream_accumulates_chunks_and_first_token() -> None:
    async def generate_content_stream(**kwargs):
        return _FakeStream([_chunk("he"), _chunk("llo", finish="STOP")])

    client = _client_with(
        SimpleNamespace(generate_content_stream=generate_content_stream)
    )
    seen: list[str] = []
    result = asyncio.run(
        client.chat(
            [{"role": "user", "content": "hi"}],
            stream=True,
            on_text_delta=seen.append,
        )
    )

    assert seen == ["he", "llo"]
    assert result.message == {"role": "assistant", "content": "hello"}
    assert result.finish_reason == "stop"
    assert result.first_token_at is not None
