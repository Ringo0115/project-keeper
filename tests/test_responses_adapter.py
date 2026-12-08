# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""OpenAI Responses: message/tool translation and response parsing."""

from __future__ import annotations

from types import SimpleNamespace

from keeper.responses_adapter import (
    translate_messages_to_responses,
    translate_response_to_openai,
)


def test_messages_become_instructions_items_and_function_calls() -> None:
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

    translated = translate_messages_to_responses(messages)

    assert translated["instructions"] == "rules"
    assert translated["input"] == [
        {"type": "message", "role": "user", "content": "read a"},
        {"type": "message", "role": "assistant", "content": "calling"},
        {
            "type": "function_call",
            "call_id": "c1",
            "name": "read_file",
            "arguments": '{"path": "a"}',
        },
        {
            "type": "function_call_output",
            "call_id": "c1",
            "output": "DATA",
            "name": "read_file",
        },
        {"type": "message", "role": "assistant", "content": "done"},
    ]


def test_tools_flatten_the_function_envelope() -> None:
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

    assert translate_messages_to_responses([], tools)["tools"] == [
        {
            "type": "function",
            "name": "read_file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            "description": "read",
        }
    ]


def test_image_blocks_become_input_image_parts() -> None:
    translated = translate_messages_to_responses(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
                ],
            }
        ]
    )

    assert translated["input"][0]["content"] == [
        {"type": "input_text", "text": "look"},
        {"type": "input_image", "image_url": "data:image/png;base64,AA", "detail": "auto"},
    ]


def test_response_reads_text_tool_calls_and_usage() -> None:
    response = SimpleNamespace(
        status="completed",
        incomplete_details=None,
        output=[
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="hello ")],
            ),
            SimpleNamespace(
                type="function_call",
                call_id="c9",
                name="read_file",
                arguments='{"path": "b"}',
            ),
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="world")],
            ),
        ],
        usage=SimpleNamespace(
            input_tokens=120,
            output_tokens=7,
            total_tokens=127,
            input_tokens_details=SimpleNamespace(cached_tokens=100),
        ),
    )

    result = translate_response_to_openai(response)

    assert result["raw_message"]["content"] == "hello world"
    assert result["raw_message"]["tool_calls"] == [
        {
            "id": "c9",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "b"}'},
        }
    ]
    assert result["finish_reason"] == "tool_calls"
    assert result["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 7,
        "total_tokens": 127,
        "cache_read_tokens": 100,
    }


def test_incomplete_max_tokens_maps_to_length() -> None:
    response = SimpleNamespace(
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        output=[],
        usage=None,
    )

    assert translate_response_to_openai(response)["finish_reason"] == "length"
