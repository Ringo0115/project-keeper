"""异步模型客户端：OpenAI 兼容协议与 Anthropic Messages API。"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from typing import Any

import anthropic
import openai

from keeper.anthropic_adapter import (
    translate_messages_to_anthropic,
    translate_response_to_openai,
)

SUPPORTED_PROVIDERS = {"openai", "anthropic"}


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


def _classify_error(exc: Exception) -> None:
    """按 Orbital provider 层的分类将 SDK 异常转为 LLMError。"""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        raise LLMError("Request timed out") from exc

    status_code = getattr(exc, "status_code", None)
    message = getattr(exc, "message", str(exc))
    if status_code == 400 and (
        "context_length" in str(exc).lower()
        or "context length" in str(message).lower()
    ):
        raise ContextOverflowError(str(message)) from exc
    if isinstance(exc, (ConnectionError, OSError, openai.APIConnectionError)):
        raise LLMError("Connection failed") from exc
    if status_code is not None:
        raise LLMError(str(message)) from exc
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
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._base_url = base_url
        self._cache_retention = cache_retention
        self._prompt_cache_key_mode = prompt_cache_key_mode
        self._supports_long_cache_retention = supports_long_cache_retention
        self._cache_control_format = cache_control_format
        # Official SDK retry policy (two automatic retries) follows Orbital.
        self._client = openai.AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=2,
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
    ) -> LLMResponse:
        prompt_cache_key: str | None = None
        supports_key = self._prompt_cache_key_mode == "enabled" or (
            self._prompt_cache_key_mode == "auto"
            and (
                "api.openai.com" in self._base_url
                or (
                    self._cache_retention == "long"
                    and self._supports_long_cache_retention
                )
            )
        )
        if (
            cache
            and self._cache_retention != "none"
            and supports_key
            and session_id
        ):
            prompt_cache_key = session_id[:64]
        prompt_cache_retention: str | None = None
        if (
            cache
            and self._cache_retention == "long"
            and self._supports_long_cache_retention
        ):
            prompt_cache_retention = "24h"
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
        try:
            response = await client.chat.completions.create(
                model=self._model,
                messages=messages,
                tools=tools or openai.NOT_GIVEN,
                tool_choice="auto" if tools else openai.NOT_GIVEN,
                temperature=self._temperature if temperature is None else temperature,
                max_tokens=max_tokens or openai.NOT_GIVEN,
                prompt_cache_key=prompt_cache_key or openai.NOT_GIVEN,
                prompt_cache_retention=prompt_cache_retention or openai.NOT_GIVEN,
            )
        except Exception as exc:
            _classify_error(exc)

        try:
            choice = response.choices[0]
            message = choice.message.model_dump(exclude_none=True)
        except (AttributeError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected response: {exc}") from exc
        return LLMResponse(
            message=_normalize_message(message),
            usage=_usage_dict(response.usage),
            finish_reason=choice.finish_reason,
        )


class AnthropicClient:
    """Anthropic Messages API；内部会话仍使用 OpenAI 形状消息。"""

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
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._cache_retention = cache_retention
        self._supports_long_cache_retention = supports_long_cache_retention
        self._client = anthropic.AsyncAnthropic(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=2,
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
    ) -> LLMResponse:
        # session_id 仅为与 LLMClient.chat 签名对齐（主循环统一传参）；
        # Anthropic 协议没有对应字段，收下不用。
        translated = translate_messages_to_anthropic(
            messages,
            tools,
            cache=cache,
            cache_retention=self._cache_retention,
            supports_long_cache_retention=self._supports_long_cache_retention,
        )
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": translated["messages"],
            "max_tokens": max_tokens or self._max_tokens,
        }
        if translated["system"]:
            kwargs["system"] = translated["system"]
        if translated["tools"]:
            kwargs["tools"] = translated["tools"]

        client = (
            self._client.with_options(max_retries=max_retries)
            if max_retries is not None
            else self._client
        )
        try:
            response = await client.messages.create(**kwargs)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise LLMError("Request timed out") from exc
        except anthropic.APIStatusError as exc:
            message = str(getattr(exc, "message", exc))
            if exc.status_code == 400 and (
                "context_length" in message.lower() or "context length" in message.lower()
            ):
                raise ContextOverflowError(message) from exc
            raise LLMError(message) from exc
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


ChatClient = LLMClient | AnthropicClient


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
