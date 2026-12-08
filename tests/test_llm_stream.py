# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Streaming paths assemble the same LLMResponse and record the first token.

The loop only asks for streaming when the client advertises
``supports_streaming``; these tests drive the two private stream consumers
directly so the OpenAI-compatible and Anthropic shapes are both covered.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from keeper.llm import AnthropicClient, LLMClient


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)
        self._index = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._index >= len(self._chunks):
            raise StopAsyncIteration
        chunk = self._chunks[self._index]
        self._index += 1
        return chunk


def _openai_chunk(
    *,
    content: str | None = None,
    reasoning: str | None = None,
    tool_calls=None,
    finish: str | None = None,
    usage=None,
):
    delta = SimpleNamespace(
        content=content,
        reasoning_content=reasoning,
        tool_calls=tool_calls or [],
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish)
    return SimpleNamespace(choices=[choice], usage=usage)


def _openai_client(chunks):
    class Completions:
        async def create(self, **kwargs):
            self.kwargs = kwargs
            return _FakeStream(chunks)

    completions = Completions()
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def test_openai_stream_assembles_text_usage_and_first_token() -> None:
    chunks = [
        _openai_chunk(content="he"),
        _openai_chunk(reasoning="thinking"),
        _openai_chunk(content="llo", finish="stop"),
        _openai_chunk(usage={
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "cache_read_tokens": 100,
            "cache_write_tokens": 0,
        }),
    ]
    client = LLMClient(base_url="http://localhost", api_key="x", model="m")
    fake, completions = _openai_client(chunks)

    result = asyncio.run(client._chat_stream(fake, {"model": "m"}))
    assert result.message == {"role": "assistant", "content": "hello"}
    assert result.finish_reason == "stop"
    assert result.first_token_at is not None
    assert result.usage["prompt_tokens"] == 120
    assert completions.kwargs["stream"] is True
    assert completions.kwargs["stream_options"] == {"include_usage": True}


def test_openai_stream_reports_only_visible_text_deltas() -> None:
    chunks = [
        _openai_chunk(reasoning="thinking"),
        _openai_chunk(content="he"),
        _openai_chunk(content="llo", finish="stop"),
    ]
    client = LLMClient(base_url="http://localhost", api_key="x", model="m")
    fake, _ = _openai_client(chunks)

    seen: list[str] = []
    result = asyncio.run(client._chat_stream(fake, {"model": "m"}, seen.append))
    # Reasoning content stays internal; only answer text reaches the UI.
    assert seen == ["he", "llo"]
    assert result.message == {"role": "assistant", "content": "hello"}


def test_openai_stream_assembles_tool_call_deltas() -> None:
    first = SimpleNamespace(
        index=0,
        id="call_1",
        function=SimpleNamespace(name="read_file", arguments='{"path":'),
    )
    second = SimpleNamespace(
        index=0,
        id=None,
        function=SimpleNamespace(name=None, arguments='"README.md"}'),
    )
    chunks = [
        _openai_chunk(content="", tool_calls=[first]),
        _openai_chunk(content="", tool_calls=[second], finish="tool_calls"),
    ]
    client = LLMClient(base_url="http://localhost", api_key="x", model="m")
    fake, _ = _openai_client(chunks)

    result = asyncio.run(client._chat_stream(fake, {"model": "m"}))
    assert result.message["content"] == ""
    assert result.message["tool_calls"] == [{
        "id": "call_1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"README.md"}'},
    }]
    assert result.finish_reason == "tool_calls"
    # A tool-only response has no text block, so speed is hidden.
    assert result.first_token_at is None


def test_openai_stream_retries_without_stream_options() -> None:
    class Rejected(Exception):
        status_code = 400

    class Completions:
        def __init__(self):
            self.calls = 0

        async def create(self, **kwargs):
            self.calls += 1
            if "stream_options" in kwargs:
                raise Rejected("unknown parameter: stream_options")
            return _FakeStream([_openai_chunk(content="ok", finish="stop")])

    completions = Completions()
    fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    client = LLMClient(base_url="http://localhost", api_key="x", model="m")

    result = asyncio.run(client._chat_stream(fake, {"model": "m"}))
    assert completions.calls == 2
    assert result.message["content"] == "ok"


class _FakeAnthropicStream:
    def __init__(self, events, final):
        self._events = list(events)
        self._index = 0
        self._final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._index >= len(self._events):
            raise StopAsyncIteration
        event = self._events[self._index]
        self._index += 1
        return event

    async def get_final_message(self):
        return self._final


def test_anthropic_stream_reports_only_visible_text_deltas() -> None:
    events = [
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(thinking="hmm"),
        ),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(text="he"),
        ),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(text="llo"),
        ),
    ]
    final = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="hello")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=1, output_tokens=2),
    )

    class Messages:
        def stream(self, **kwargs):
            return _FakeAnthropicStream(events, final)

    client = AnthropicClient(base_url="http://localhost", api_key="x", model="m")
    seen: list[str] = []
    result = asyncio.run(
        client._chat_stream(SimpleNamespace(messages=Messages()), {"model": "m"}, seen.append)
    )
    assert seen == ["he", "llo"]
    assert result.message == {"role": "assistant", "content": "hello"}


def test_anthropic_stream_uses_first_text_or_thinking_delta() -> None:
    events = [
        SimpleNamespace(type="message_start"),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(thinking="hmm"),
        ),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(text="he"),
        ),
        SimpleNamespace(
            type="content_block_delta",
            delta=SimpleNamespace(text="llo"),
        ),
    ]
    final = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="hello")],
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=7,
            cache_creation_input_tokens=0,
        ),
    )

    class Messages:
        def stream(self, **kwargs):
            self.kwargs = kwargs
            return _FakeAnthropicStream(events, final)

    messages = Messages()
    fake = SimpleNamespace(messages=messages)
    client = AnthropicClient(base_url="http://localhost", api_key="x", model="m")

    result = asyncio.run(client._chat_stream(fake, {"model": "m"}))
    assert result.message == {"role": "assistant", "content": "hello"}
    assert result.finish_reason == "stop"
    assert result.first_token_at is not None
    assert result.usage["prompt_tokens"] == 17
    assert result.usage["cache_read_tokens"] == 7
    assert result.usage["completion_tokens"] == 5
