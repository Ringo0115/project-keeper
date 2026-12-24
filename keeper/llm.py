# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""异步模型客户端：OpenAI Chat Completions / Responses、Anthropic Messages 与 Gemini API。"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Callable

import httpx

from keeper import __version__

if TYPE_CHECKING:
    from google.genai import types as genai_types
from keeper.anthropic_adapter import (
    translate_messages_to_anthropic,
    translate_response_to_openai,
)
from keeper.gemini_adapter import (
    GeminiStreamState,
    http_options as gemini_http_options,
    translate_messages_to_gemini,
)
from keeper.responses_adapter import (
    translate_messages_to_responses,
    translate_response_to_openai as translate_responses_response,
)

SUPPORTED_PROVIDERS = {"openai", "openai-responses", "anthropic", "gemini"}

# 思考强度：off 不发任何推理参数（保持旧行为）；其余按协议映射。
REASONING_EFFORTS = ("off", "low", "medium", "high")
_ANTHROPIC_THINKING_BUDGETS = {"low": 2048, "medium": 8192, "high": 16384}
_GEMINI_THINKING_BUDGETS = {"low": 1024, "medium": 4096, "high": 16384}


def _normalize_reasoning_effort(value: str | None) -> str:
    effort = (value or "off").strip().lower() or "off"
    if effort not in REASONING_EFFORTS:
        raise ValueError(
            f"unknown reasoning effort: {value!r}（可选：{', '.join(REASONING_EFFORTS)}）"
        )
    return effort


def _llm_error(message: str, *, status_code: int | None = None) -> LLMError:
    error = LLMError(message)
    if status_code is not None:
        error.status_code = status_code  # type: ignore[attr-defined]
    return error

# OpenCode Go rejects generic SDK User-Agents (Cloudflare 1010) and needs a
# stable per-conversation session header. Keeper identifies itself and derives
# the session id from the call's session_id (or a per-client fallback).
_USER_AGENT = f"keeper/{__version__}"


def _opencode_headers(
    base_url: str, session_id: str | None, fallback: str
) -> dict[str, str]:
    if "opencode.ai" not in (base_url or "").lower():
        return {}
    if session_id:
        session = hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:32]
    else:
        session = fallback
    return {"x-opencode-session": session}


def _session_affinity_headers(
    base_url: str,
    session_id: str | None,
    session_affinity_format: str,
) -> dict[str, str]:
    """Pin a conversation to one gateway replica (pi/dsh compat semantics).

    ``auto`` mirrors pi's default: only OpenRouter receives affinity headers.
    A gateway that needs the compatible headers on another endpoint opts in
    with ``openai``; ``off`` disables them. The OpenAI shape sends the union
    pi uses across its two OpenAI protocols, so one switch covers both.
    """
    if not session_id or session_affinity_format == "off":
        return {}
    fmt = session_affinity_format
    if fmt == "auto":
        if "openrouter.ai" in (base_url or "").lower():
            fmt = "openrouter"
        else:
            return {}
    if fmt == "openrouter":
        return {"x-session-id": session_id}
    if fmt == "openai":
        return {
            "session_id": session_id,
            "x-client-request-id": session_id,
            "x-session-affinity": session_id,
        }
    return {}


def _request_headers(
    base_url: str,
    session_id: str | None,
    fallback: str,
    session_affinity_format: str,
    *,
    cache_retention: str,
) -> dict[str, str]:
    headers = _opencode_headers(base_url, session_id, fallback)
    # pi clears the cache session id when retention is none, and the affinity
    # headers go with it; keep that coupling here.
    if cache_retention != "none":
        headers.update(
            _session_affinity_headers(
                base_url, session_id, session_affinity_format
            )
        )
    return headers


def _should_send_prompt_cache_key(
    *,
    prompt_cache_key_mode: str,
    base_url: str,
    cache_retention: str,
    supports_long_cache_retention: bool,
) -> bool:
    if prompt_cache_key_mode == "enabled":
        return True
    if prompt_cache_key_mode != "auto":
        return False
    return (
        "api.openai.com" in (base_url or "").lower()
        or (
            cache_retention == "long"
            and supports_long_cache_retention
        )
    )


def _chat_cache_fields(
    *,
    cache: bool,
    session_id: str | None,
    cache_retention: str,
    prompt_cache_key_mode: str,
    supports_long_cache_retention: bool,
    base_url: str,
) -> tuple[str | None, str | None]:
    """``(prompt_cache_key, prompt_cache_retention)`` for Chat Completions."""
    if not cache or cache_retention == "none":
        return None, None
    key = None
    if session_id and _should_send_prompt_cache_key(
        prompt_cache_key_mode=prompt_cache_key_mode,
        base_url=base_url,
        cache_retention=cache_retention,
        supports_long_cache_retention=supports_long_cache_retention,
    ):
        key = session_id[:64]
    retention = (
        "24h"
        if cache_retention == "long" and supports_long_cache_retention
        else None
    )
    return key, retention


def _responses_cache_fields(
    *,
    cache: bool,
    session_id: str | None,
    cache_retention: str,
    prompt_cache_key_mode: str,
    supports_long_cache_retention: bool,
    supports_explicit_prompt_cache_mode: bool,
) -> dict[str, Any]:
    """Prompt-cache fields for OpenAI Responses (pi ``openai-responses``).

    pi sends the key whenever caching is on, honouring only its ``disabled``
    switch; ``auto`` therefore behaves like ``enabled`` here, unlike Chat
    Completions where ``auto`` is endpoint-gated. Models on the explicit cache
    mode take ``prompt_cache_options`` instead of ``prompt_cache_retention``.
    """
    if not cache:
        return {}
    fields: dict[str, Any] = {}
    if cache_retention != "none" and session_id and prompt_cache_key_mode != "disabled":
        fields["prompt_cache_key"] = session_id[:64]
    if supports_explicit_prompt_cache_mode:
        if cache_retention == "none":
            fields["prompt_cache_options"] = {"mode": "explicit"}
        elif cache_retention == "long" and supports_long_cache_retention:
            fields["prompt_cache_options"] = {"ttl": "30m"}
    elif cache_retention == "long" and supports_long_cache_retention:
        fields["prompt_cache_retention"] = "24h"
    return fields


class LLMError(RuntimeError):
    """模型调用失败。"""


class ContextOverflowError(LLMError):
    """服务端拒绝请求，原因是上下文长度超限。"""


@dataclass
class LLMResponse:
    message: dict[str, Any]
    usage: dict[str, Any] = field(default_factory=dict)
    # OpenAI 兼容接口的 finish_reason；"length" 表示输出被截断。
    finish_reason: str | None = None
    # 首个非空输出块的 time.perf_counter()；只有流式路径会填。decode 速度
    # 用它到消息组装完成的时间差，等待首字的延迟不计入。
    first_token_at: float | None = None
    # Provider-reported identity, never inferred from the requested model.
    response_model: str | None = None


def _classify_error(exc: Exception) -> None:
    """按 keeper provider 层的分类将 SDK 异常转为 LLMError。"""
    import openai

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        raise LLMError("Request timed out") from exc

    status_code = getattr(exc, "status_code", None)
    message = getattr(exc, "message", str(exc))
    if status_code == 400 and (
        "context_length" in str(exc).lower()
        or "context length" in str(message).lower()
    ):
        overflow = ContextOverflowError(str(message))
        overflow.status_code = status_code  # type: ignore[attr-defined]
        raise overflow from exc
    if isinstance(exc, (ConnectionError, OSError, openai.APIConnectionError)):
        raise LLMError("Connection failed") from exc
    if status_code is not None:
        raise _llm_error(str(message), status_code=status_code) from exc
    raise LLMError(str(exc)) from exc


def _usage_dict(usage: Any) -> dict[str, Any]:
    if usage is None:
        return {}
    if hasattr(usage, "model_dump"):
        result = usage.model_dump(exclude_none=True)
    elif hasattr(usage, "__dataclass_fields__"):
        result = asdict(usage)
    elif isinstance(usage, dict):
        result = usage
    else:
        return {}

    # Keep the OpenAI usage vocabulary consumed by the existing loop.
    if "input_tokens" in result or "output_tokens" in result:
        mapped: dict[str, Any] = {}
        input_tokens = result.get("input_tokens")
        # Raw Anthropic usage uses *_input_tokens; keeper's TokenUsage keeps
        # the same values as cache_read_tokens / cache_write_tokens.
        cache_read = result.get(
            "cache_read_input_tokens", result.get("cache_read_tokens")
        )
        cache_creation = result.get(
            "cache_creation_input_tokens", result.get("cache_write_tokens")
        )
        if isinstance(input_tokens, int):
            # Anthropic reports uncached input separately from cache reads and
            # writes; pi sizes the prompt with all three
            # (coding-agent/src/core/compaction/compaction.ts:141).
            prompt_tokens = input_tokens
            if isinstance(cache_read, int):
                prompt_tokens += cache_read
                mapped["cache_read_tokens"] = cache_read
            if isinstance(cache_creation, int):
                prompt_tokens += cache_creation
                mapped["cache_write_tokens"] = cache_creation
            mapped["prompt_tokens"] = prompt_tokens
        if isinstance(result.get("output_tokens"), int):
            mapped["completion_tokens"] = result["output_tokens"]
        mapped["total_tokens"] = mapped.get("prompt_tokens", 0) + mapped.get(
            "completion_tokens", 0
        )
        return mapped
    return dict(result)


def _parse_chat_response(response: Any) -> LLMResponse:
    """Turn an OpenAI Chat Completions response into keeper's LLMResponse."""
    try:
        choice = response.choices[0]
        message = choice.message.model_dump(exclude_none=True)
    except (AttributeError, IndexError, TypeError) as exc:
        raise LLMError(f"unexpected response: {exc}") from exc
    return LLMResponse(
        message=_normalize_message(message),
        usage=_usage_dict(response.usage),
        finish_reason=choice.finish_reason,
        response_model=getattr(response, "model", None),
    )


def _add_cache_control_to_text_content(
    message: dict[str, Any], cache_control: dict[str, Any]
) -> dict[str, Any] | None:
    """给消息文本内容加 cache_control 标记；打不上返回 None，不原地改动。"""
    content = message.get("content")
    if isinstance(content, str):
        if not content:
            return None
        updated = dict(message)
        updated["content"] = [
            {"type": "text", "text": content, "cache_control": cache_control}
        ]
        return updated
    if not isinstance(content, list):
        return None
    for index in range(len(content) - 1, -1, -1):
        part = content[index]
        if isinstance(part, dict) and part.get("type") == "text":
            updated = dict(message)
            parts = list(content)
            parts[index] = {**part, "cache_control": cache_control}
            updated["content"] = parts
            return updated
    return None


def _apply_anthropic_cache_control(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    cache_control: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
    """照 pi applyAnthropicCacheControl：system、最后一个 tool、最后一条消息打标记。

    返回新的 (messages, tools)，不原地修改传入对象。
    """
    new_messages = [dict(message) for message in messages]

    for index, message in enumerate(new_messages):
        if message.get("role") in ("system", "developer"):
            updated = _add_cache_control_to_text_content(message, cache_control)
            if updated is not None:
                new_messages[index] = updated
            break

    # pi's addCacheControlToLastTool returns early on an empty list and leaves
    # it as-is (openai-completions.ts:1116-1126); keep the empty list instead
    # of collapsing it to None.
    new_tools: list[dict[str, Any]] | None = None
    if tools is not None:
        new_tools = [dict(tool) for tool in tools]
        if new_tools:
            new_tools[-1]["cache_control"] = cache_control

    for index in range(len(new_messages) - 1, -1, -1):
        message = new_messages[index]
        if message.get("role") not in ("user", "assistant", "tool"):
            continue
        updated = _add_cache_control_to_text_content(message, cache_control)
        if updated is not None:
            new_messages[index] = updated
            break

    return new_messages, new_tools


class LLMClient:
    """OpenAI Chat Completions 客户端。"""

    # loop 只在客户端声明支持时才传 stream=True，测试里的假 LLM 不用改签名。
    supports_streaming = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 600.0,
        cache_retention: str = "short",
        prompt_cache_key_mode: str = "auto",
        supports_long_cache_retention: bool = True,
        cache_control_format: str = "",
        session_affinity_format: str = "auto",
        reasoning_effort: str = "off",
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._base_url = base_url
        self._opencode_session = "keeper-" + uuid.uuid4().hex
        self._cache_retention = cache_retention
        self._prompt_cache_key_mode = prompt_cache_key_mode
        self._supports_long_cache_retention = supports_long_cache_retention
        self._cache_control_format = cache_control_format
        self._session_affinity_format = session_affinity_format
        self._reasoning_effort = _normalize_reasoning_effort(reasoning_effort)
        # Official SDK retry policy (two automatic retries) follows keeper.
        import openai

        self._client = openai.AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=2,
            default_headers={"User-Agent": _USER_AGENT},
        )

    async def close(self) -> None:
        await self._client.close()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        *,
        cache: bool = False,
        session_id: str | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
        stream: bool = False,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        import openai

        prompt_cache_key, prompt_cache_retention = _chat_cache_fields(
            cache=cache,
            session_id=session_id,
            cache_retention=self._cache_retention,
            prompt_cache_key_mode=self._prompt_cache_key_mode,
            supports_long_cache_retention=self._supports_long_cache_retention,
            base_url=self._base_url,
        )
        if (
            cache
            and self._cache_control_format == "anthropic"
            and self._cache_retention != "none"
        ):
            cache_control: dict[str, Any] = {"type": "ephemeral"}
            if (
                self._cache_retention == "long"
                and self._supports_long_cache_retention
            ):
                cache_control["ttl"] = "1h"
            messages, tools = _apply_anthropic_cache_control(
                messages, tools, cache_control
            )
        client = (
            self._client.with_options(max_retries=max_retries)
            if max_retries is not None
            else self._client
        )
        extra_headers = _request_headers(
            self._base_url,
            session_id,
            self._opencode_session,
            self._session_affinity_format,
            cache_retention=self._cache_retention,
        )
        request: dict[str, Any] = dict(
            model=self._model,
            messages=messages,
            tools=tools or openai.NOT_GIVEN,
            tool_choice="auto" if tools else openai.NOT_GIVEN,
            temperature=self._temperature if temperature is None else temperature,
            max_tokens=max_tokens or openai.NOT_GIVEN,
            prompt_cache_key=prompt_cache_key or openai.NOT_GIVEN,
            prompt_cache_retention=prompt_cache_retention or openai.NOT_GIVEN,
        )
        if extra_headers:
            request["extra_headers"] = extra_headers
        if self._reasoning_effort != "off":
            request["extra_body"] = {"reasoning_effort": self._reasoning_effort}
        if stream:
            return await self._chat_stream(client, request, on_text_delta)
        try:
            response = await client.chat.completions.create(**request)
        except Exception as exc:
            _classify_error(exc)

        return _parse_chat_response(response)

    async def _chat_stream(
        self,
        client: Any,
        request: dict[str, Any],
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """流式调用：拼回非流式的 LLMResponse，同时记下首字时间。

        ``stream_options.include_usage`` 让最后一个 chunk 带 usage；部分
        OpenAI 兼容服务不认这个参数，退化为不带 usage 的流（只是该步的速度/
        token 读数缺失，不影响回复本身）。
        """
        try:
            response = await client.chat.completions.create(
                **request,
                stream=True,
                stream_options={"include_usage": True},
            )
        except Exception as exc:
            if getattr(exc, "status_code", None) == 400 and "stream_options" in str(exc).lower():
                try:
                    response = await client.chat.completions.create(
                        **request, stream=True
                    )
                except Exception as retry_exc:
                    _classify_error(retry_exc)
            else:
                _classify_error(exc)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        first_token_at: float | None = None
        finish_reason: str | None = None
        try:
            async for chunk in response:
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    usage = _usage_dict(chunk_usage)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                delta = getattr(choice, "delta", None)
                if delta is not None:
                    text = getattr(delta, "content", None) or ""
                    reasoning = getattr(delta, "reasoning_content", None) or ""
                    if (text or reasoning) and first_token_at is None:
                        first_token_at = time.perf_counter()
                    if text:
                        content_parts.append(text)
                        if on_text_delta is not None:
                            on_text_delta(text)
                    if reasoning:
                        reasoning_parts.append(reasoning)
                    for tool_delta in getattr(delta, "tool_calls", None) or []:
                        index = getattr(tool_delta, "index", 0)
                        entry = tool_calls.setdefault(index, {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        })
                        if getattr(tool_delta, "id", None):
                            entry["id"] = tool_delta.id
                        function = getattr(tool_delta, "function", None)
                        if function is not None:
                            if getattr(function, "name", None):
                                entry["function"]["name"] += function.name
                            if getattr(function, "arguments", None):
                                entry["function"]["arguments"] += function.arguments
                if getattr(choice, "finish_reason", None):
                    finish_reason = choice.finish_reason
        except Exception as exc:
            _classify_error(exc)

        message: dict[str, Any] = {
            "role": "assistant",
            "content": "".join(content_parts),
        }
        if reasoning_parts:
            message["reasoning_content"] = "".join(reasoning_parts)
        if tool_calls:
            message["tool_calls"] = [tool_calls[index] for index in sorted(tool_calls)]
        return LLMResponse(
            message=_normalize_message(message),
            usage=usage,
            finish_reason=finish_reason,
            first_token_at=first_token_at,
        )


def _anthropic_base_url(base_url: str) -> str:
    """Drop a trailing ``/v1``: the Anthropic SDK appends ``/v1/messages``."""
    base = (base_url or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base


class AnthropicClient:
    """Anthropic Messages API；内部会话仍使用 OpenAI 形状消息。"""

    supports_streaming = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 600.0,
        max_tokens: int = 8192,
        cache_retention: str = "short",
        supports_long_cache_retention: bool = True,
        supports_cache_control_on_tools: bool = True,
        session_affinity_format: str = "auto",
        reasoning_effort: str = "off",
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._base_url = base_url
        self._opencode_session = "keeper-" + uuid.uuid4().hex
        self._max_tokens = max_tokens
        self._cache_retention = cache_retention
        self._supports_long_cache_retention = supports_long_cache_retention
        self._supports_cache_control_on_tools = supports_cache_control_on_tools
        self._session_affinity_format = session_affinity_format
        self._reasoning_effort = _normalize_reasoning_effort(reasoning_effort)
        import anthropic

        self._client = anthropic.AsyncAnthropic(
            base_url=_anthropic_base_url(base_url),
            api_key=api_key,
            timeout=timeout,
            max_retries=2,
            default_headers={"User-Agent": _USER_AGENT},
        )

    async def close(self) -> None:
        await self._client.close()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        *,
        cache: bool = False,
        session_id: str | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
        stream: bool = False,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        import anthropic

        # Anthropic 协议没有 prompt_cache_key 一类的字段；session_id 通过
        # 兼容网关的亲和头使用（见 _session_affinity_headers）。
        translated = translate_messages_to_anthropic(
            messages,
            tools,
            cache=cache,
            cache_retention=self._cache_retention,
            supports_long_cache_retention=self._supports_long_cache_retention,
            supports_cache_control_on_tools=self._supports_cache_control_on_tools,
        )
        max_out = max_tokens or self._max_tokens
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": translated["messages"],
            "max_tokens": max_out,
        }
        if self._reasoning_effort != "off":
            budget = min(
                _ANTHROPIC_THINKING_BUDGETS[self._reasoning_effort], max_out - 1024
            )
            if budget < 1024:
                raise LLMError(
                    "max_tokens must be at least 2048 when reasoning effort is enabled"
                )
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
        if translated["system"]:
            kwargs["system"] = translated["system"]
        if translated["tools"]:
            kwargs["tools"] = translated["tools"]
            kwargs["tool_choice"] = {"type": "auto"}
        extra_headers = _request_headers(
            self._base_url,
            session_id,
            self._opencode_session,
            self._session_affinity_format,
            cache_retention=self._cache_retention,
        )
        if extra_headers:
            kwargs["extra_headers"] = extra_headers

        client = (
            self._client.with_options(max_retries=max_retries)
            if max_retries is not None
            else self._client
        )
        if stream:
            return await self._chat_stream(client, kwargs, on_text_delta)
        try:
            response = await client.messages.create(**kwargs)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise LLMError("Request timed out") from exc
        except anthropic.APIStatusError as exc:
            message = str(getattr(exc, "message", exc))
            if exc.status_code == 400 and (
                "context_length" in message.lower() or "context length" in message.lower()
            ):
                overflow = ContextOverflowError(message)
                overflow.status_code = exc.status_code  # type: ignore[attr-defined]
                raise overflow from exc
            raise _llm_error(message, status_code=exc.status_code) from exc
        except anthropic.APIError as exc:
            _classify_error(exc)
        except Exception as exc:
            _classify_error(exc)

        result = translate_response_to_openai(response)
        return LLMResponse(
            message=_normalize_message(result["raw_message"]),
            usage=_usage_dict(result["usage"]),
            finish_reason=result["finish_reason"],
        )

    async def _chat_stream(
        self,
        client: Any,
        kwargs: dict[str, Any],
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """流式收尾仍用 SDK 组装好的 Message，首字时间单独记。

        首个 ``content_block_delta`` 的 text/thinking 就是 decode 的起点；
        tool-only 的响应没有文本块，速度读数按口径隐藏。
        """
        import anthropic

        first_token_at: float | None = None
        try:
            async with client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if getattr(event, "type", None) != "content_block_delta":
                        continue
                    delta = getattr(event, "delta", None)
                    visible = getattr(delta, "text", None) or ""
                    text = (
                        visible
                        or getattr(delta, "thinking", None)
                        or ""
                    )
                    if text and first_token_at is None:
                        first_token_at = time.perf_counter()
                    # Only visible text reaches the UI; thinking stays internal.
                    if visible and on_text_delta is not None:
                        on_text_delta(visible)
                final = await stream.get_final_message()
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise LLMError("Request timed out") from exc
        except anthropic.APIStatusError as exc:
            message = str(getattr(exc, "message", exc))
            if exc.status_code == 400 and (
                "context_length" in message.lower() or "context length" in message.lower()
            ):
                overflow = ContextOverflowError(message)
                overflow.status_code = exc.status_code  # type: ignore[attr-defined]
                raise overflow from exc
            raise _llm_error(message, status_code=exc.status_code) from exc
        except anthropic.APIError as exc:
            _classify_error(exc)
        except Exception as exc:
            _classify_error(exc)

        result = translate_response_to_openai(final)
        return LLMResponse(
            message=_normalize_message(result["raw_message"]),
            usage=_usage_dict(result["usage"]),
            finish_reason=result["finish_reason"],
            first_token_at=first_token_at,
        )


class ResponsesClient:
    """OpenAI Responses API；内部会话仍使用 OpenAI 形状消息。"""

    supports_streaming = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 600.0,
        max_tokens: int = 8192,
        cache_retention: str = "short",
        prompt_cache_key_mode: str = "auto",
        supports_long_cache_retention: bool = True,
        supports_explicit_prompt_cache_mode: bool = False,
        session_affinity_format: str = "auto",
        reasoning_effort: str = "off",
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._base_url = base_url
        self._max_tokens = max_tokens
        self._opencode_session = "keeper-" + uuid.uuid4().hex
        self._cache_retention = cache_retention
        self._prompt_cache_key_mode = prompt_cache_key_mode
        self._supports_long_cache_retention = supports_long_cache_retention
        self._supports_explicit_prompt_cache_mode = supports_explicit_prompt_cache_mode
        self._session_affinity_format = session_affinity_format
        self._reasoning_effort = _normalize_reasoning_effort(reasoning_effort)
        import openai

        self._client = openai.AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=2,
            default_headers={"User-Agent": _USER_AGENT},
        )

    async def close(self) -> None:
        await self._client.close()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        *,
        cache: bool = False,
        session_id: str | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
        stream: bool = False,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        import openai

        translated = translate_messages_to_responses(messages, tools)
        kwargs: dict[str, Any] = {
            "model": self._model,
            "input": translated["input"],
            "max_output_tokens": max_tokens or self._max_tokens,
        }
        if translated["instructions"]:
            kwargs["instructions"] = translated["instructions"]
        if translated["tools"]:
            kwargs["tools"] = translated["tools"]
        if temperature is not None or self._temperature is not None:
            kwargs["temperature"] = (
                self._temperature if temperature is None else temperature
            )
        kwargs.update(
            _responses_cache_fields(
                cache=cache,
                session_id=session_id,
                cache_retention=self._cache_retention,
                prompt_cache_key_mode=self._prompt_cache_key_mode,
                supports_long_cache_retention=self._supports_long_cache_retention,
                supports_explicit_prompt_cache_mode=(
                    self._supports_explicit_prompt_cache_mode
                ),
            )
        )
        extra_headers = _request_headers(
            self._base_url,
            session_id,
            self._opencode_session,
            self._session_affinity_format,
            cache_retention=self._cache_retention,
        )
        if extra_headers:
            kwargs["extra_headers"] = extra_headers
        if self._reasoning_effort != "off":
            kwargs["reasoning"] = {"effort": self._reasoning_effort}

        client = (
            self._client.with_options(max_retries=max_retries)
            if max_retries is not None
            else self._client
        )
        if stream:
            return await self._chat_stream(client, kwargs, on_text_delta)

        try:
            response = await client.responses.create(**kwargs)
        except openai.APIStatusError as exc:
            # Reasoning models reject a caller-set temperature. Retry without
            # it once rather than making every Responses card fail.
            if (
                exc.status_code == 400
                and "temperature" in str(getattr(exc, "message", exc)).lower()
                and "temperature" in kwargs
            ):
                kwargs.pop("temperature", None)
                try:
                    response = await client.responses.create(**kwargs)
                except Exception as retry_exc:
                    _classify_error(retry_exc)
            else:
                _classify_error(exc)
        except Exception as exc:
            _classify_error(exc)

        result = translate_responses_response(response)
        return LLMResponse(
            message=_normalize_message(result["raw_message"]),
            usage=result["usage"],
            finish_reason=result["finish_reason"],
        )

    async def _chat_stream(
        self,
        client: Any,
        kwargs: dict[str, Any],
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """Consume the event stream, keeping the completed response object."""
        import openai

        first_token_at: float | None = None
        final: Any = None
        try:
            try:
                stream = await client.responses.create(**kwargs, stream=True)
            except openai.APIStatusError as exc:
                if (
                    exc.status_code == 400
                    and "temperature" in str(getattr(exc, "message", exc)).lower()
                    and "temperature" in kwargs
                ):
                    kwargs.pop("temperature", None)
                    stream = await client.responses.create(**kwargs, stream=True)
                else:
                    raise
            async for event in stream:
                event_type = getattr(event, "type", "")
                delta = getattr(event, "delta", None)
                if isinstance(delta, str) and delta and event_type.endswith(".delta"):
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    # Only assistant-visible text streams to the UI; reasoning
                    # summaries and function-argument deltas stay internal.
                    if event_type == "response.output_text.delta" and on_text_delta is not None:
                        on_text_delta(delta)
                if event_type in ("response.completed", "response.incomplete"):
                    final = getattr(event, "response", None)
                elif event_type == "response.failed":
                    response = getattr(event, "response", None)
                    error = getattr(response, "error", None)
                    message = getattr(error, "message", None) or "request failed"
                    raise LLMError(message)
        except LLMError:
            raise
        except Exception as exc:
            _classify_error(exc)

        if final is None:
            raise LLMError("responses stream ended without a final response")
        result = translate_responses_response(final)
        return LLMResponse(
            message=_normalize_message(result["raw_message"]),
            usage=result["usage"],
            finish_reason=result["finish_reason"],
            first_token_at=first_token_at,
        )


def _classify_gemini_error(exc: Exception) -> None:
    from google.genai import errors as genai_errors

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        raise LLMError("Request timed out") from exc
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        message = getattr(exc, "message", None) or str(exc)
        lowered = message.lower()
        if code == 400 and "context" in lowered and (
            "length" in lowered or "token" in lowered
        ):
            overflow = ContextOverflowError(message)
            overflow.status_code = code  # type: ignore[attr-defined]
            raise overflow from exc
        raise _llm_error(message, status_code=code) from exc
    if isinstance(exc, (httpx.HTTPError, ConnectionError, OSError)):
        raise LLMError("Connection failed") from exc
    raise LLMError(str(exc)) from exc


class GeminiClient:
    """Gemini API (``google-genai``)；内部会话仍使用 OpenAI 形状消息。"""

    supports_streaming = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 600.0,
        max_tokens: int = 8192,
        reasoning_effort: str = "off",
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._reasoning_effort = _normalize_reasoning_effort(reasoning_effort)
        from google import genai

        self._client = genai.Client(
            api_key=api_key or "not-needed",
            http_options=gemini_http_options(base_url, timeout_seconds=timeout),
        )

    async def close(self) -> None:
        await self._client.aio.aclose()

    def _config(
        self,
        translated: dict[str, Any],
        temperature: float | None,
        max_tokens: int | None,
    ) -> genai_types.GenerateContentConfig:
        from google.genai import types as genai_types

        kwargs: dict[str, Any] = {
            "max_output_tokens": max_tokens or self._max_tokens,
            # keeper owns the tool loop; the SDK must not execute calls itself.
            "automatic_function_calling": genai_types.AutomaticFunctionCallingConfig(
                disable=True
            ),
        }
        if temperature is not None or self._temperature is not None:
            kwargs["temperature"] = (
                self._temperature if temperature is None else temperature
            )
        if self._reasoning_effort != "off":
            kwargs["thinking_config"] = genai_types.ThinkingConfig(
                thinking_budget=_GEMINI_THINKING_BUDGETS[self._reasoning_effort]
            )
        if translated["system_instruction"]:
            kwargs["system_instruction"] = translated["system_instruction"]
        if translated["tools"]:
            kwargs["tools"] = translated["tools"]
        return genai_types.GenerateContentConfig(**kwargs)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        *,
        cache: bool = False,
        session_id: str | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
        stream: bool = False,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        # Gemini has no keeper-side cache-control hook; the API reports cached
        # tokens in usage when the endpoint caches automatically.
        translated = translate_messages_to_gemini(messages, tools)
        config = self._config(translated, temperature, max_tokens)
        try:
            if stream:
                return await self._chat_stream(
                    translated["contents"], config, on_text_delta
                )
            response = await self._client.aio.models.generate_content(
                model=self._model,
                contents=translated["contents"],
                config=config,
            )
        except Exception as exc:
            _classify_gemini_error(exc)

        state = GeminiStreamState()
        state.consume(response)
        result = state.finalize()
        return LLMResponse(
            message=_normalize_message(result["raw_message"]),
            usage=result["usage"],
            finish_reason=result["finish_reason"],
        )

    async def _chat_stream(
        self,
        contents: list[Any],
        config: genai_types.GenerateContentConfig,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        state = GeminiStreamState()
        try:
            stream = await self._client.aio.models.generate_content_stream(
                model=self._model,
                contents=contents,
                config=config,
            )
            async for chunk in stream:
                state.consume(chunk, on_text_delta=on_text_delta)
        except Exception as exc:
            _classify_gemini_error(exc)
        result = state.finalize()
        return LLMResponse(
            message=_normalize_message(result["raw_message"]),
            usage=result["usage"],
            finish_reason=result["finish_reason"],
            first_token_at=result["first_token_at"],
        )


ChatClient = LLMClient | AnthropicClient | ResponsesClient | GeminiClient


def create_client(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    temperature: float = 0.2,
    timeout: float = 600.0,
    max_tokens: int = 8192,
    cache_retention: str = "short",
    prompt_cache_key_mode: str = "auto",
    supports_long_cache_retention: bool = True,
    cache_control_format: str = "",
    supports_cache_control_on_tools: bool = True,
    supports_explicit_prompt_cache_mode: bool = False,
    session_affinity_format: str = "auto",
    reasoning_effort: str = "off",
) -> ChatClient:
    """按 provider 构造客户端；未知取值直接报错，避免静默走错协议。"""
    name = (provider or "openai").strip().lower()
    if name == "openai":
        return LLMClient(
            base_url=base_url,
            api_key=api_key,
            model=model,
            temperature=temperature,
            timeout=timeout,
            cache_retention=cache_retention,
            prompt_cache_key_mode=prompt_cache_key_mode,
            supports_long_cache_retention=supports_long_cache_retention,
            cache_control_format=cache_control_format,
            session_affinity_format=session_affinity_format,
            reasoning_effort=reasoning_effort,
        )
    if name == "anthropic":
        return AnthropicClient(
            base_url=base_url,
            api_key=api_key,
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_tokens=max_tokens,
            cache_retention=cache_retention,
            supports_long_cache_retention=supports_long_cache_retention,
            supports_cache_control_on_tools=supports_cache_control_on_tools,
            session_affinity_format=session_affinity_format,
            reasoning_effort=reasoning_effort,
        )
    if name == "openai-responses":
        return ResponsesClient(
            base_url=base_url,
            api_key=api_key,
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_tokens=max_tokens,
            cache_retention=cache_retention,
            prompt_cache_key_mode=prompt_cache_key_mode,
            supports_long_cache_retention=supports_long_cache_retention,
            supports_explicit_prompt_cache_mode=(
                supports_explicit_prompt_cache_mode
            ),
            session_affinity_format=session_affinity_format,
            reasoning_effort=reasoning_effort,
        )
    if name == "gemini":
        return GeminiClient(
            base_url=base_url,
            api_key=api_key,
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
    raise ValueError(
        f"unknown KEEPER_PROVIDER: {provider!r}（可选：{', '.join(sorted(SUPPORTED_PROVIDERS))}）"
    )


def _normalize_message(message: dict[str, Any]) -> dict[str, Any]:
    """只保留 OpenAI 标准字段，丢掉 reasoning_content 之类的扩展。"""
    content = message.get("content") or ""
    tool_calls = message.get("tool_calls") or []
    normalized: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        normalized["tool_calls"] = [
            {
                "id": call.get("id") or f"call_{index}",
                "type": "function",
                "function": {
                    "name": (call.get("function") or {}).get("name", ""),
                    "arguments": (call.get("function") or {}).get("arguments") or "{}",
                },
            }
            for index, call in enumerate(tool_calls)
        ]
    return normalized
