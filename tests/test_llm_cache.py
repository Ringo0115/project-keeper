# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Prompt-cache markers and session-affinity headers (pi/dsh parity)."""

from __future__ import annotations

from keeper.anthropic_adapter import translate_messages_to_anthropic
from keeper.llm import (
    ResponsesClient,
    _apply_anthropic_cache_control,
    _chat_cache_fields,
    _request_headers,
    _responses_cache_fields,
    _session_affinity_headers,
    create_client,
)


def test_openai_protocol_anthropic_cache_marks_three_places() -> None:
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "hi"},
    ]
    tools = [
        {"type": "function", "function": {"name": "a", "parameters": {}}},
        {"type": "function", "function": {"name": "b", "parameters": {}}},
    ]

    marked_messages, marked_tools = _apply_anthropic_cache_control(
        messages, tools, {"type": "ephemeral"}
    )

    assert marked_messages[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert marked_messages[1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in marked_tools[0]
    assert marked_tools[1]["cache_control"] == {"type": "ephemeral"}
    # Input objects are not mutated.
    assert messages[0]["content"] == "rules"
    assert "cache_control" not in tools[1]


def test_anthropic_native_marks_system_tool_and_last_message() -> None:
    messages = [
        {"role": "system", "content": "global"},
        {"role": "system", "content": "project context"},
        {"role": "user", "content": "hi"},
    ]
    tools = [
        {"type": "function", "function": {"name": "a", "parameters": {}}},
        {"type": "function", "function": {"name": "b", "parameters": {}}},
    ]

    translated = translate_messages_to_anthropic(
        messages, tools, cache=True, cache_retention="short"
    )

    assert translated["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert translated["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert translated["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert translated["messages"][-1]["content"][0]["cache_control"] == {
        "type": "ephemeral"
    }


def test_anthropic_native_can_skip_tool_marker() -> None:
    translated = translate_messages_to_anthropic(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "a", "parameters": {}}}],
        cache=True,
        supports_cache_control_on_tools=False,
    )

    assert "cache_control" not in translated["tools"][0]


def test_anthropic_native_long_retention_uses_one_hour_ttl() -> None:
    translated = translate_messages_to_anthropic(
        [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "a", "parameters": {}}}],
        cache=True,
        cache_retention="long",
    )

    expected = {"type": "ephemeral", "ttl": "1h"}
    assert translated["system"][0]["cache_control"] == expected
    assert translated["tools"][-1]["cache_control"] == expected
    assert translated["messages"][-1]["content"][0]["cache_control"] == expected


def test_anthropic_native_none_keeps_plain_strings() -> None:
    translated = translate_messages_to_anthropic(
        [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "a", "parameters": {}}}],
        cache=True,
        cache_retention="none",
    )

    assert translated["system"] == "rules"
    assert "cache_control" not in translated["tools"][0]
    assert translated["messages"][-1]["content"] == "hi"


def test_session_affinity_formats() -> None:
    assert _session_affinity_headers(
        "https://api.openai.com/v1", "s1", "auto"
    ) == {}
    assert _session_affinity_headers(
        "https://openrouter.ai/api/v1", "s1", "auto"
    ) == {"x-session-id": "s1"}
    assert _session_affinity_headers(
        "https://gateway.example/v1", "s1", "openai"
    ) == {
        "session_id": "s1",
        "x-client-request-id": "s1",
        "x-session-affinity": "s1",
    }
    assert _session_affinity_headers(
        "https://gateway.example/v1", "s1", "openrouter"
    ) == {"x-session-id": "s1"}
    assert _session_affinity_headers(
        "https://openrouter.ai/api/v1", "s1", "off"
    ) == {}
    assert _session_affinity_headers("https://openrouter.ai/api/v1", None, "auto") == {}


def test_affinity_is_dropped_when_cache_retention_is_none() -> None:
    assert _request_headers(
        "https://openrouter.ai/api/v1",
        "s1",
        "fallback",
        "auto",
        cache_retention="none",
    ) == {}
    assert _request_headers(
        "https://openrouter.ai/api/v1",
        "s1",
        "fallback",
        "auto",
        cache_retention="short",
    ) == {"x-session-id": "s1"}


def test_chat_cache_fields_follow_pi_modes() -> None:
    common = dict(
        cache=True,
        session_id="session-1",
        prompt_cache_key_mode="auto",
        supports_long_cache_retention=True,
    )
    assert _chat_cache_fields(
        base_url="https://api.openai.com/v1", cache_retention="short", **common
    ) == ("session-1", None)
    assert _chat_cache_fields(
        base_url="https://api.deepseek.com/v1", cache_retention="short", **common
    ) == (None, None)
    assert _chat_cache_fields(
        base_url="https://api.deepseek.com/v1", cache_retention="long", **common
    ) == ("session-1", "24h")
    assert _chat_cache_fields(
        base_url="https://api.deepseek.com/v1",
        cache_retention="long",
        **{**common, "prompt_cache_key_mode": "disabled"},
    ) == (None, "24h")
    assert _chat_cache_fields(
        base_url="https://api.deepseek.com/v1",
        cache_retention="none",
        **common,
    ) == (None, None)
    assert _chat_cache_fields(
        cache=False,
        session_id="session-1",
        cache_retention="long",
        prompt_cache_key_mode="enabled",
        supports_long_cache_retention=True,
        base_url="https://gateway.example/v1",
    ) == (None, None)


def test_chat_cache_key_is_clamped_to_64_chars() -> None:
    key, _ = _chat_cache_fields(
        cache=True,
        session_id="x" * 80,
        cache_retention="short",
        prompt_cache_key_mode="enabled",
        supports_long_cache_retention=True,
        base_url="https://gateway.example/v1",
    )
    assert key == "x" * 64


def test_responses_cache_fields() -> None:
    common = dict(
        cache=True,
        session_id="session-1",
        prompt_cache_key_mode="auto",
        supports_long_cache_retention=True,
        supports_explicit_prompt_cache_mode=False,
    )
    assert _responses_cache_fields(cache_retention="short", **common) == {
        "prompt_cache_key": "session-1"
    }
    assert _responses_cache_fields(cache_retention="none", **common) == {}
    assert _responses_cache_fields(cache_retention="long", **common) == {
        "prompt_cache_key": "session-1",
        "prompt_cache_retention": "24h",
    }
    assert _responses_cache_fields(
        cache_retention="long",
        **{**common, "prompt_cache_key_mode": "disabled"},
    ) == {"prompt_cache_retention": "24h"}


def test_responses_explicit_prompt_cache_mode() -> None:
    common = dict(
        cache=True,
        session_id="session-1",
        prompt_cache_key_mode="auto",
        supports_long_cache_retention=True,
        supports_explicit_prompt_cache_mode=True,
    )
    assert _responses_cache_fields(cache_retention="none", **common) == {
        "prompt_cache_options": {"mode": "explicit"}
    }
    assert _responses_cache_fields(cache_retention="long", **common) == {
        "prompt_cache_key": "session-1",
        "prompt_cache_options": {"ttl": "30m"},
    }
    assert _responses_cache_fields(cache_retention="short", **common) == {
        "prompt_cache_key": "session-1"
    }


def test_create_client_wires_cache_and_affinity_options() -> None:
    client = create_client(
        provider="openai-responses",
        base_url="https://openrouter.ai/api/v1",
        api_key="k",
        model="m",
        cache_retention="long",
        supports_explicit_prompt_cache_mode=True,
        session_affinity_format="openrouter",
    )

    assert isinstance(client, ResponsesClient)
    assert client._cache_retention == "long"
    assert client._supports_explicit_prompt_cache_mode is True
    assert client._session_affinity_format == "openrouter"
