# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Anthropic 协议客户端：消息转换、响应解析与 provider 工厂。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from keeper.anthropic_adapter import (
    translate_messages_to_anthropic,
    translate_response_to_openai,
)
from keeper.llm import (
    AnthropicClient,
    LLMClient,
    create_client,
)


def _message_response(blocks: list[dict], stop_reason: str = "end_turn") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "content": blocks,
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 11, "output_tokens": 7},
        },
    )


def _native_response(
    blocks: list[dict], stop_reason: str = "end_turn"
) -> SimpleNamespace:
    content = [SimpleNamespace(**block) for block in blocks]
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
    )


def _mock_client(handler, *, base_url: str = "https://example.test", **kwargs) -> AnthropicClient:
    """AnthropicClient with the SDK pointed at an in-process mock transport."""
    client = AnthropicClient(
        base_url=base_url,
        api_key="k",
        model="m",
        **kwargs,
    )
    client._client = anthropic.AsyncAnthropic(
        base_url=str(client._client.base_url),
        api_key="k",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return client


def test_tool_roundtrip_conversion() -> None:
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "read a"},
        {
            "role": "assistant",
            "content": "calling",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "a"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "DATA"},
        {"role": "assistant", "content": "done"},
    ]

    translated = translate_messages_to_anthropic(messages)
    converted = translated["messages"]

    assert translated["system"] == "rules"
    assert converted[0] == {"role": "user", "content": "read a"}
    assert converted[1]["role"] == "assistant"
    assert converted[1]["content"] == [
        {"type": "text", "text": "calling"},
        {"type": "tool_use", "id": "c1", "name": "read_file", "input": {"path": "a"}},
    ]
    assert converted[2] == {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "DATA"}],
    }
    assert converted[3] == {"role": "assistant", "content": [{"type": "text", "text": "done"}]}


def test_consecutive_tool_results_merge_into_one_user_message() -> None:
    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "function": {"name": "a", "arguments": "{}"}},
                {"id": "c2", "function": {"name": "b", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "A"},
        {"role": "tool", "tool_call_id": "c2", "content": "B"},
    ]

    converted = translate_messages_to_anthropic(messages)["messages"]

    assert converted[1]["role"] == "assistant"
    assert len(converted[1]["content"]) == 2
    assert converted[2]["role"] == "user"
    assert [block["tool_use_id"] for block in converted[2]["content"]] == ["c1", "c2"]


def test_same_role_messages_are_left_as_written() -> None:
    converted = translate_messages_to_anthropic(
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    )["messages"]

    assert converted == [
        {"role": "user", "content": "a"},
        {"role": "user", "content": "b"},
    ]


def test_tools_conversion() -> None:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "read",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }
    ]

    assert translate_messages_to_anthropic([], tools)["tools"] == [
        {
            "name": "read_file",
            "description": "read",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
        }
    ]


def test_parse_text_and_tool_use() -> None:
    parsed = translate_response_to_openai(
        _native_response(
            [
                {"type": "thinking", "thinking": "hmm", "signature": ""},
                {"type": "text", "text": "working"},
                {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a"}},
            ],
            stop_reason="tool_use",
        )
    )

    assert parsed["raw_message"]["role"] == "assistant"
    assert parsed["raw_message"]["content"] == "working"
    calls = parsed["raw_message"]["tool_calls"]
    assert calls[0]["id"] == "t1"
    assert calls[0]["function"]["name"] == "read_file"
    assert json.loads(calls[0]["function"]["arguments"]) == {"path": "a"}
    assert parsed["finish_reason"] == "tool_calls"
    assert parsed["usage"].input_tokens == 11
    assert parsed["usage"].output_tokens == 7


def test_parse_max_tokens_maps_to_length() -> None:
    parsed = translate_response_to_openai(
        _native_response([{"type": "text", "text": "partial"}], stop_reason="max_tokens")
    )

    assert parsed["finish_reason"] == "length"
    assert "tool_calls" not in parsed["raw_message"]


def test_client_sends_anthropic_payload() -> None:
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content)
        return _message_response([{"type": "text", "text": "ok"}])

    client = _mock_client(handler, base_url="https://example.test/apps/anthropic", max_tokens=1234)

    async def call() -> object:
        try:
            return await client.chat(
                [
                    {"role": "system", "content": "S"},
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
            )
        finally:
            await client.close()

    response = asyncio.run(call())

    assert captured["url"] == "https://example.test/apps/anthropic/v1/messages"
    assert captured["headers"]["authorization"] == "Bearer k"
    assert captured["headers"]["anthropic-version"]
    assert captured["json"]["system"] == "S"
    assert captured["json"]["max_tokens"] == 1234
    assert captured["json"]["tool_choice"] == {"type": "auto"}
    assert captured["json"]["tools"][0]["input_schema"] == {
        "type": "object",
        "properties": {},
    }
    assert response.message["content"] == "ok"


def test_base_url_with_v1_is_not_doubled() -> None:
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["url"] = str(request.url)
        return _message_response([{"type": "text", "text": "ok"}])

    client = _mock_client(handler, base_url="https://example.test/v1")

    async def call() -> None:
        try:
            await client.chat([{"role": "user", "content": "hi"}])
        finally:
            await client.close()

    asyncio.run(call())

    assert captured["url"] == "https://example.test/v1/messages"


def test_create_client_dispatch() -> None:
    base = dict(base_url="https://x/v1", api_key="k", model="m")

    assert isinstance(create_client(provider="openai", **base), LLMClient)
    assert isinstance(create_client(provider="anthropic", **base), AnthropicClient)
    with pytest.raises(ValueError):
        create_client(provider="unknown", **base)
