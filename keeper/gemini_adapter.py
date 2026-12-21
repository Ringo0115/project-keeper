# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Bidirectional translation between keeper's OpenAI chat shape and the
Gemini API (``google-genai``).

Keeper stores Chat Completions messages. Gemini takes ``contents``: each turn
is a ``Content`` with a role (``user`` / ``model``) and a list of ``Part``s.
Tool calls travel as function-call parts and tool results as function-response
parts. Responses come back as candidates whose parts are accumulated into the
same assistant message the rest of keeper consumes.
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

if TYPE_CHECKING:
    from google.genai import types

_IMAGE_OMITTED = "[image omitted: Gemini needs a data URL or file URI]"

# A base URL that already ends in an API version (…/v1beta, …/v1) must be used
# verbatim; otherwise google-genai appends its own version a second time.
_VERSIONED_BASE = re.compile(r"/v\d+(?:alpha|beta)?\d*$")


def http_options(base_url: str | None, *, timeout_seconds: float = 600.0):
    """SDK HTTP options that keep a custom versioned base URL intact."""
    from google.genai import types

    options: dict[str, Any] = {
        "base_url": base_url or None,
        "timeout": int(timeout_seconds * 1000),
    }
    if base_url and _VERSIONED_BASE.search(urlparse(base_url).path):
        options["base_url_resource_scope"] = types.ResourceScope.COLLECTION
    return types.HttpOptions(**options)

_STOP_REASONS = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter",
    "PROHIBITED_CONTENT": "content_filter",
    "SPII": "content_filter",
    "IMAGE_SAFETY": "content_filter",
    "IMAGE_PROHIBITED_CONTENT": "content_filter",
    "MALFORMED_FUNCTION_CALL": "stop",
    "OTHER": "stop",
    "FINISH_REASON_UNSPECIFIED": "stop",
}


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


def _image_part(url: str) -> types.Part | None:
    from google.genai import types

    if url.startswith("data:"):
        header, _, data = url.partition(",")
        mime = header[5:].split(";", 1)[0] or "image/png"
        try:
            raw = base64.b64decode(data)
        except (ValueError, TypeError):
            return None
        return types.Part(inline_data=types.Blob(mime_type=mime, data=raw))
    if url.startswith(("http://", "https://", "gs://")):
        return types.Part(file_data=types.FileData(file_uri=url))
    return None


def _user_parts(content: Any) -> list[types.Part]:
    from google.genai import types

    if isinstance(content, str):
        return [types.Part(text=content)]
    if not isinstance(content, list):
        text = "" if content is None else str(content)
        return [types.Part(text=text)] if text else []
    parts: list[types.Part] = []
    for block in content:
        if isinstance(block, str):
            parts.append(types.Part(text=block))
            continue
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type in ("text", "input_text", "output_text"):
            text = block.get("text") or ""
            if text:
                parts.append(types.Part(text=text))
        elif block_type in ("image_url", "input_image"):
            image = block.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            if not isinstance(url, str):
                url = block.get("image_url") if isinstance(block.get("image_url"), str) else ""
            part = _image_part(url) if url else None
            parts.append(part or types.Part(text=_IMAGE_OMITTED))
    return parts


def _function_args(call: dict[str, Any]) -> dict[str, Any]:
    function = call.get("function") or {}
    raw = function.get("arguments")
    if raw is None:
        raw = call.get("arguments") or {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except (ValueError, TypeError):
            return {"_raw": raw}
    return {"value": raw}


def translate_messages_to_gemini(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return ``system_instruction``, ``contents`` and ``tools`` for Gemini."""
    from google.genai import types

    system_parts: list[str] = []
    contents: list[types.Content] = []
    call_names: dict[str, str] = {}

    for message in messages:
        role = str(message.get("role") or "user")
        if role in ("system", "developer"):
            text = _text_of(message.get("content"))
            if text:
                system_parts.append(text)
            continue

        if role == "tool":
            call_id = str(
                message.get("tool_call_id") or message.get("call_id") or ""
            )
            name = str(message.get("name") or call_names.get(call_id) or "tool")
            contents.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            function_response=types.FunctionResponse(
                                name=name,
                                response={"result": _text_of(message.get("content"))},
                            )
                        )
                    ],
                )
            )
            continue

        if role == "assistant":
            parts: list[types.Part] = []
            text = _text_of(message.get("content"))
            if text:
                parts.append(types.Part(text=text))
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                name = str(function.get("name") or call.get("name") or "")
                call_id = str(call.get("id") or call.get("call_id") or "")
                if not name:
                    continue
                if call_id:
                    call_names[call_id] = name
                parts.append(
                    types.Part(
                        function_call=types.FunctionCall(
                            name=name, args=_function_args(call)
                        )
                    )
                )
            if parts:
                contents.append(types.Content(role="model", parts=parts))
            continue

        parts = _user_parts(message.get("content"))
        if parts:
            contents.append(types.Content(role="user", parts=parts))

    converted_tools: list[types.Tool] | None = None
    if tools:
        declarations: list[types.FunctionDeclaration] = []
        for tool in tools:
            function = tool.get("function") if isinstance(tool, dict) else None
            if not isinstance(function, dict) or not function.get("name"):
                continue
            declaration = types.FunctionDeclaration(
                name=function["name"],
                description=function.get("description") or "",
                parameters_json_schema=function.get("parameters")
                or {"type": "object", "properties": {}},
            )
            declarations.append(declaration)
        converted_tools = [types.Tool(function_declarations=declarations)] if declarations else None

    return {
        "system_instruction": "\n\n".join(system_parts) or None,
        "contents": contents,
        "tools": converted_tools,
    }


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def finish_reason_of(candidate: Any) -> str | None:
    reason = _field(candidate, "finish_reason")
    if reason is None:
        return None
    name = getattr(reason, "name", None) or str(reason).rsplit(".", 1)[-1]
    return _STOP_REASONS.get(name, "stop")


def usage_from_metadata(metadata: Any) -> dict[str, Any]:
    if metadata is None:
        return {}
    prompt = _field(metadata, "prompt_token_count", 0) or 0
    candidates = _field(metadata, "candidates_token_count", 0) or 0
    thoughts = _field(metadata, "thoughts_token_count", 0) or 0
    total = _field(metadata, "total_token_count", None)
    if total is None:
        total = prompt + candidates + thoughts
    completion = max(total - prompt, 0) if total else candidates + thoughts
    mapped: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }
    cached = _field(metadata, "cached_content_token_count", 0) or 0
    if cached:
        mapped["cache_read_tokens"] = cached
    return mapped


def _new_call_id() -> str:
    return "call_" + uuid.uuid4().hex[:24]


class GeminiStreamState:
    """Accumulates Gemini stream chunks into one assistant message."""

    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.tool_calls: list[dict[str, Any]] = []
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] = {}
        self.first_token_at: float | None = None

    def consume(
        self,
        chunk: Any,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> None:
        candidates = _field(chunk, "candidates", None) or []
        if candidates:
            candidate = candidates[0]
            content = _field(candidate, "content")
            for part in _field(content, "parts", None) or []:
                function_call = _field(part, "function_call")
                if function_call is not None:
                    if self.first_token_at is None:
                        self.first_token_at = time.perf_counter()
                    name = str(_field(function_call, "name", "") or "")
                    args = _field(function_call, "args", None) or {}
                    arguments = (
                        args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                    )
                    call_id = str(_field(function_call, "id", "") or "") or _new_call_id()
                    existing = next(
                        (call for call in self.tool_calls if call["id"] == call_id),
                        None,
                    )
                    if existing is not None:
                        # A streamed call can arrive in more than one chunk under
                        # the same id; keep one entry with the latest arguments.
                        existing["function"]["arguments"] = arguments
                    else:
                        self.tool_calls.append(
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            }
                        )
                    continue
                text = _field(part, "text", None)
                if not text:
                    continue
                if self.first_token_at is None:
                    self.first_token_at = time.perf_counter()
                if _field(part, "thought", False):
                    self.reasoning_parts.append(str(text))
                else:
                    self.text_parts.append(str(text))
                    if on_text_delta is not None:
                        on_text_delta(str(text))
            reason = finish_reason_of(candidate)
            if reason:
                self.finish_reason = reason
        usage = usage_from_metadata(_field(chunk, "usage_metadata"))
        if usage:
            self.usage = usage

    def finalize(self) -> dict[str, Any]:
        raw_message: dict[str, Any] = {
            "role": "assistant",
            "content": "".join(self.text_parts) or None,
        }
        reasoning = "".join(self.reasoning_parts)
        if reasoning:
            raw_message["reasoning_content"] = reasoning
        if self.tool_calls:
            raw_message["tool_calls"] = self.tool_calls
        finish = "tool_calls" if self.tool_calls else (self.finish_reason or "stop")
        return {
            "raw_message": raw_message,
            "usage": self.usage,
            "finish_reason": finish,
            "first_token_at": self.first_token_at,
        }


def translate_response_to_openai(response: Any) -> dict[str, Any]:
    """Read a completed Gemini response into keeper's assistant message."""
    state = GeminiStreamState()
    state.consume(response)
    return state.finalize()
