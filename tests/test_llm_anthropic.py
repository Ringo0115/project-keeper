"""Anthropic 协议客户端：消息转换、响应解析与 provider 工厂。"""

from __future__ import annotations

import json

import httpx
import pytest

from keeper.llm import (
    AnthropicClient,
    LLMClient,
    LLMError,
    _to_anthropic_messages,
    _to_anthropic_tools,
    create_client,
)


def _message_response(blocks: list[dict], stop_reason: str = "end_turn") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "content": blocks,
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 11, "output_tokens": 7},
        },
    )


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

    system, converted = _to_anthropic_messages(messages)

    assert system == "rules"
    assert converted[0] == {"role": "user", "content": [{"type": "text", "text": "read a"}]}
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

    _, converted = _to_anthropic_messages(messages)

    assert converted[1]["role"] == "assistant"
    assert len(converted[1]["content"]) == 2
    assert converted[2]["role"] == "user"
    assert [block["tool_use_id"] for block in converted[2]["content"]] == ["c1", "c2"]


def test_consecutive_same_role_messages_merge() -> None:
    _, converted = _to_anthropic_messages(
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    )

    assert converted == [
        {
            "role": "user",
            "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}],
        }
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

    assert _to_anthropic_tools(tools) == [
        {
            "name": "read_file",
            "description": "read",
            "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
        }
    ]


def test_parse_text_and_tool_use() -> None:
    parsed = AnthropicClient._parse(
        _message_response(
            [
                {"type": "thinking", "thinking": "hmm", "signature": ""},
                {"type": "text", "text": "working"},
                {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a"}},
            ],
            stop_reason="tool_use",
        )
    )

    assert parsed.message["role"] == "assistant"
    assert parsed.message["content"] == "working"
    calls = parsed.message["tool_calls"]
    assert calls[0]["id"] == "t1"
    assert calls[0]["function"]["name"] == "read_file"
    assert json.loads(calls[0]["function"]["arguments"]) == {"path": "a"}
    assert parsed.finish_reason == "tool_calls"
    assert parsed.usage == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


def test_parse_max_tokens_maps_to_length() -> None:
    parsed = AnthropicClient._parse(
        _message_response([{"type": "text", "text": "partial"}], stop_reason="max_tokens")
    )

    assert parsed.finish_reason == "length"
    assert parsed.message.get("tool_calls") is None


def test_parse_unexpected_response_raises() -> None:
    with pytest.raises(LLMError):
        AnthropicClient._parse(httpx.Response(200, json={"detail": "nope"}))


def test_client_sends_anthropic_payload() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content)
        return _message_response([{"type": "text", "text": "ok"}])

    client = AnthropicClient(
        base_url="https://example.test/apps/anthropic",
        api_key="sk-test",
        model="deepseek-v4.1-flash",
        max_tokens=1234,
        transport=httpx.MockTransport(handler),
    )
    try:
        response = client.chat(
            [{"role": "system", "content": "S"}, {"role": "user", "content": "hi"}],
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
        client.close()

    assert captured["url"] == "https://example.test/apps/anthropic/v1/messages"
    assert captured["headers"]["x-api-key"] == "sk-test"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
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

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _message_response([{"type": "text", "text": "ok"}])

    client = AnthropicClient(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        transport=httpx.MockTransport(handler),
    )
    try:
        client.chat([{"role": "user", "content": "hi"}])
    finally:
        client.close()

    assert captured["url"] == "https://example.test/v1/messages"


def test_create_client_dispatch() -> None:
    base = dict(base_url="https://x/v1", api_key="k", model="m")

    assert isinstance(create_client(provider="openai", **base), LLMClient)
    assert isinstance(create_client(provider="anthropic", **base), AnthropicClient)
    with pytest.raises(ValueError):
        create_client(provider="unknown", **base)