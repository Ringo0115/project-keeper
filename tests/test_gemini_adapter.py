# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Gemini API: message/tool translation, response parsing and streaming."""

from __future__ import annotations

import json
from types import SimpleNamespace

from google.genai import types

from keeper.gemini_adapter import (
    GeminiStreamState,
    http_options,
    translate_messages_to_gemini,
    translate_response_to_openai,
)


def test_a_versioned_base_url_is_not_versioned_twice() -> None:
    versioned = http_options("https://gateway.test/v1beta")
    assert versioned.base_url_resource_scope == types.ResourceScope.COLLECTION

    bare = http_options("https://gateway.test")
    assert bare.base_url_resource_scope is None


def test_messages_become_gemini_contents_with_tool_roundtrip() -> None:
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

    translated = translate_messages_to_gemini(messages)

    assert translated["system_instruction"] == "rules"
    contents = translated["contents"]
    assert [content.role for content in contents] == ["user", "model", "user", "model"]
    assert contents[0].parts[0].text == "read a"
    assert contents[1].parts[0].text == "calling"
    call = contents[1].parts[1].function_call
    assert call.name == "read_file"
    assert call.args == {"path": "a"}
    response = contents[2].parts[0].function_response
    assert response.name == "read_file"
    assert response.response == {"result": "DATA"}
    assert contents[3].parts[0].text == "done"


def test_tools_use_the_json_schema_directly() -> None:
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

    converted = translate_messages_to_gemini([], tools)["tools"]
    declaration = converted[0].function_declarations[0]
    assert declaration.name == "read_file"
    assert declaration.description == "read"
    assert declaration.parameters_json_schema == {
        "type": "object",
        "properties": {"path": {"type": "string"}},
    }


def test_data_url_images_become_inline_data() -> None:
    translated = translate_messages_to_gemini(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AA=="},
                    },
                ],
            }
        ]
    )

    parts = translated["contents"][0].parts
    assert parts[0].text == "look"
    assert parts[1].inline_data.mime_type == "image/png"
    assert parts[1].inline_data.data == b"\x00"


def test_response_reads_text_thoughts_tool_calls_and_usage() -> None:
    response = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(text="thinking", thought=True),
                        SimpleNamespace(text="hello"),
                        SimpleNamespace(
                            function_call=SimpleNamespace(
                                id="c9", name="read_file", args={"path": "b"}
                            )
                        ),
                    ]
                ),
                finish_reason=SimpleNamespace(name="STOP"),
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=120,
            candidates_token_count=7,
            thoughts_token_count=3,
            total_token_count=130,
            cached_content_token_count=100,
        ),
    )

    result = translate_response_to_openai(response)

    assert result["raw_message"]["content"] == "hello"
    assert result["raw_message"]["reasoning_content"] == "thinking"
    assert result["raw_message"]["tool_calls"] == [
        {
            "id": "c9",
            "type": "function",
            "function": {
                "name": "read_file",
                "arguments": json.dumps({"path": "b"}),
            },
        }
    ]
    assert result["finish_reason"] == "tool_calls"
    assert result["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 10,
        "total_tokens": 130,
        "cache_read_tokens": 100,
    }


def test_stream_state_accumulates_text_and_finish_reason() -> None:
    state = GeminiStreamState()
    state.consume(
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(parts=[SimpleNamespace(text="he")]),
                    finish_reason=None,
                )
            ],
            usage_metadata=None,
        )
    )
    state.consume(
        SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(parts=[SimpleNamespace(text="llo")]),
                    finish_reason=SimpleNamespace(name="MAX_TOKENS"),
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
    )

    result = state.finalize()

    assert result["raw_message"] == {"role": "assistant", "content": "hello"}
    assert result["finish_reason"] == "length"
    assert result["usage"]["total_tokens"] == 6
    assert result["first_token_at"] is not None
