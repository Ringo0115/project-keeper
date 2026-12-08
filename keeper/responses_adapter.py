# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Bidirectional translation between keeper's OpenAI chat shape and the
OpenAI Responses API.

Keeper stores every session as Chat Completions messages. The Responses API
takes a flat list of input items instead: ordinary messages, ``function_call``
items for an assistant's tool calls, and ``function_call_output`` items for the
results. This module converts outbound and reads the completed response back
into the same assistant message shape the rest of keeper already consumes.
"""

from __future__ import annotations

import json
from typing import Any


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") in (
            "text",
            "input_text",
            "output_text",
        ):
            parts.append(str(block.get("text") or ""))
    return "".join(parts)


def _input_content(content: Any) -> Any:
    """User content: a string stays a string, blocks become input parts."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)
    parts: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, dict):
            block_type = block.get("type")
            if block_type in ("text", "input_text"):
                parts.append({"type": "input_text", "text": block.get("text") or ""})
            elif block_type in ("image_url", "input_image"):
                image = block.get("image_url")
                url = image.get("url") if isinstance(image, dict) else image
                if not url and isinstance(block.get("image_url"), str):
                    url = block["image_url"]
                if url:
                    parts.append(
                        {"type": "input_image", "image_url": url, "detail": "auto"}
                    )
    return parts if parts else ""


def translate_messages_to_responses(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return ``instructions``, ``input`` items and ``tools`` for the API."""
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}

    for message in messages:
        role = str(message.get("role") or "user")
        if role in ("system", "developer"):
            text = _text_of(message.get("content"))
            if text:
                instructions.append(text)
            continue

        if role == "tool":
            call_id = str(
                message.get("tool_call_id") or message.get("call_id") or ""
            )
            name = str(message.get("name") or call_names.get(call_id) or "")
            item: dict[str, Any] = {
                "type": "function_call_output",
                "call_id": call_id,
                "output": _text_of(message.get("content")),
            }
            if name:
                item["name"] = name
            items.append(item)
            continue

        if role == "assistant":
            text = _text_of(message.get("content"))
            if text:
                items.append({"type": "message", "role": "assistant", "content": text})
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                call_id = str(call.get("id") or call.get("call_id") or "")
                name = str(function.get("name") or call.get("name") or "")
                arguments = function.get("arguments")
                if arguments is None:
                    arguments = call.get("arguments") or "{}"
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments, ensure_ascii=False)
                if call_id and name:
                    call_names[call_id] = name
                if name:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": call_id,
                            "name": name,
                            "arguments": arguments,
                        }
                    )
            continue

        content = _input_content(message.get("content"))
        if content == "" or content == []:
            continue
        items.append(
            {
                "type": "message",
                "role": role if role in ("user", "system", "developer") else "user",
                "content": content,
            }
        )

    converted_tools: list[dict[str, Any]] | None = None
    if tools:
        converted_tools = []
        for tool in tools:
            function = tool.get("function") if isinstance(tool, dict) else None
            if not isinstance(function, dict) or not function.get("name"):
                continue
            item = {
                "type": "function",
                "name": function["name"],
                "parameters": function.get("parameters")
                or {"type": "object", "properties": {}},
            }
            if function.get("description"):
                item["description"] = function["description"]
            converted_tools.append(item)
        converted_tools = converted_tools or None

    return {
        "instructions": "\n\n".join(instructions) or None,
        "input": items,
        "tools": converted_tools,
    }


def usage_from_response(response: Any) -> dict[str, Any]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    prompt = getattr(usage, "input_tokens", None) or 0
    completion = getattr(usage, "output_tokens", None) or 0
    total = getattr(usage, "total_tokens", None) or prompt + completion
    mapped: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }
    details = getattr(usage, "input_tokens_details", None)
    cached = getattr(details, "cached_tokens", None) if details else None
    if isinstance(cached, int) and cached > 0:
        mapped["cache_read_tokens"] = cached
    return mapped


def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _finish_reason(response: Any, has_tool_calls: bool) -> str:
    if has_tool_calls:
        return "tool_calls"
    if _field(response, "status") == "incomplete":
        details = _field(response, "incomplete_details")
        reason = _field(details, "reason") if details is not None else None
        if reason == "max_output_tokens":
            return "length"
        if reason == "content_filter":
            return "content_filter"
    return "stop"


def translate_response_to_openai(response: Any) -> dict[str, Any]:
    """Read a completed Responses object into keeper's assistant message."""
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    for item in _field(response, "output", None) or []:
        item_type = _field(item, "type")
        if item_type == "message":
            for part in _field(item, "content", None) or []:
                part_type = _field(part, "type")
                if part_type in ("output_text", "text"):
                    text_parts.append(str(_field(part, "text", "") or ""))
                elif part_type == "refusal":
                    text_parts.append(str(_field(part, "refusal", "") or ""))
        elif item_type == "function_call":
            call_id = _field(item, "call_id") or _field(item, "id") or ""
            arguments = _field(item, "arguments", "{}") or "{}"
            tool_calls.append(
                {
                    "id": str(call_id),
                    "type": "function",
                    "function": {
                        "name": str(_field(item, "name", "") or ""),
                        "arguments": arguments
                        if isinstance(arguments, str)
                        else json.dumps(arguments, ensure_ascii=False),
                    },
                }
            )

    text = "".join(text_parts)
    raw_message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if tool_calls:
        raw_message["tool_calls"] = tool_calls
    return {
        "raw_message": raw_message,
        "usage": usage_from_response(response),
        "finish_reason": _finish_reason(response, bool(tool_calls)),
    }
