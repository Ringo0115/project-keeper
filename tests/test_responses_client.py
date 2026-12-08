# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""OpenAI Responses client: request shape, streaming assembly and factory."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from keeper.llm import LLMClient, ResponsesClient, create_client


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


def _response(text: str = "hello") -> SimpleNamespace:
    return SimpleNamespace(
        status="completed",
        incomplete_details=None,
        output=[
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text=text)],
            )
        ],
        usage=SimpleNamespace(
            input_tokens=9,
            output_tokens=3,
            total_tokens=12,
            input_tokens_details=SimpleNamespace(cached_tokens=0),
        ),
    )


def _client_with(fake_responses) -> ResponsesClient:
    client = ResponsesClient(base_url="http://localhost/v1", api_key="x", model="m")
    client._client = SimpleNamespace(responses=fake_responses)
    return client


def test_create_client_wires_the_responses_protocol() -> None:
    assert isinstance(
        create_client(
            provider="openai-responses",
            base_url="http://localhost/v1",
            api_key="x",
            model="m",
        ),
        ResponsesClient,
    )
    assert isinstance(
        create_client(
            provider="openai", base_url="http://localhost/v1", api_key="x", model="m"
        ),
        LLMClient,
    )


def test_non_stream_request_shape_and_response() -> None:
    seen: dict = {}

    async def create(**kwargs):
        seen.update(kwargs)
        return _response()

    client = _client_with(SimpleNamespace(create=create))
    result = asyncio.run(
        client.chat(
            [
                {"role": "system", "content": "rules"},
                {"role": "user", "content": "hi"},
            ],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            temperature=0.1,
            max_tokens=64,
        )
    )

    assert seen["model"] == "m"
    assert seen["instructions"] == "rules"
    assert seen["input"] == [{"type": "message", "role": "user", "content": "hi"}]
    assert seen["tools"][0]["name"] == "read_file"
    assert seen["temperature"] == 0.1
    assert seen["max_output_tokens"] == 64
    assert result.message == {"role": "assistant", "content": "hello"}
    assert result.usage["prompt_tokens"] == 9


def test_stream_keeps_the_completed_response_and_first_token() -> None:
    events = [
        SimpleNamespace(type="response.output_text.delta", delta="he"),
        SimpleNamespace(type="response.output_text.delta", delta="llo"),
        SimpleNamespace(type="response.completed", response=_response("hello")),
    ]

    async def create(**kwargs):
        assert kwargs["stream"] is True
        return _FakeStream(events)

    client = _client_with(SimpleNamespace(create=create))
    result = asyncio.run(client.chat([{"role": "user", "content": "hi"}], stream=True))

    assert result.message == {"role": "assistant", "content": "hello"}
    assert result.finish_reason == "stop"
    assert result.first_token_at is not None


def test_stream_reports_only_visible_text_deltas() -> None:
    events = [
        SimpleNamespace(type="response.reasoning_summary_text.delta", delta="why"),
        SimpleNamespace(type="response.output_text.delta", delta="he"),
        SimpleNamespace(type="response.output_text.delta", delta="llo"),
        SimpleNamespace(type="response.completed", response=_response("hello")),
    ]

    async def create(**kwargs):
        return _FakeStream(events)

    client = _client_with(SimpleNamespace(create=create))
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


def test_stream_without_a_terminal_event_is_an_error() -> None:
    async def create(**kwargs):
        return _FakeStream(
            [SimpleNamespace(type="response.output_text.delta", delta="he")]
        )

    client = _client_with(SimpleNamespace(create=create))
    try:
        asyncio.run(client.chat([{"role": "user", "content": "hi"}], stream=True))
    except Exception as exc:
        assert "final response" in str(exc)
    else:  # pragma: no cover - the assertion above owns this path
        raise AssertionError("expected LLMError")
