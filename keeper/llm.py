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
        if isinstance(result.get("input_tokens"), int):
            mapped["prompt_tokens"] = result["input_tokens"]
        if isinstance(result.get("output_tokens"), int):
            mapped["completion_tokens"] = result["output_tokens"]
        mapped["total_tokens"] = mapped.get("prompt_tokens", 0) + mapped.get(
            "completion_tokens", 0
        )
        return mapped
    return dict(result)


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
    ) -> None:
        self._model = model
        self._temperature = temperature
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
    ) -> LLMResponse:
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                tools=tools or openai.NOT_GIVEN,
                tool_choice="auto" if tools else openai.NOT_GIVEN,
                temperature=self._temperature if temperature is None else temperature,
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
    ) -> None:
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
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
    ) -> LLMResponse:
        translated = translate_messages_to_anthropic(messages, tools)
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": translated["messages"],
            "max_tokens": self._max_tokens,
        }
        if translated["system"]:
            kwargs["system"] = translated["system"]
        if translated["tools"]:
            kwargs["tools"] = translated["tools"]

        try:
            response = await self._client.messages.create(**kwargs)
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
        )
    if name == "anthropic":
        return AnthropicClient(
            base_url=base_url,
            api_key=api_key,
            model=model,
            temperature=temperature,
            timeout=timeout,
            max_tokens=max_tokens,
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
