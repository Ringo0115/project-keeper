"""OpenAI 兼容的模型客户端（DeepSeek 等）。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

RETRYABLE_STATUS = {408, 409, 429}
SUPPORTED_PROVIDERS = {"openai", "anthropic"}


class LLMError(RuntimeError):
    """模型调用失败。"""


@dataclass
class LLMResponse:
    message: dict[str, Any]
    usage: dict[str, Any] = field(default_factory=dict)
    # OpenAI 兼容接口的 finish_reason；"length" 表示输出被截断。
    finish_reason: str | None = None


class LLMClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._temperature = temperature
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=15.0),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature if temperature is None else temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self._client.post(self._url, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
            else:
                if response.status_code < 400:
                    return self._parse(response)

                body = response.text[:800]
                last_error = LLMError(f"HTTP {response.status_code}: {body}")
                if (
                    response.status_code not in RETRYABLE_STATUS
                    and response.status_code < 500
                ):
                    raise last_error

            if attempt < 2:
                time.sleep(2**attempt)

        raise LLMError(f"request failed after retries: {last_error}")

    @staticmethod
    def _parse(response: httpx.Response) -> LLMResponse:
        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected response: {response.text[:500]}") from exc
        finish_reason = (
            choice.get("finish_reason") if isinstance(choice, dict) else None
        )
        return LLMResponse(
            message=_normalize_message(message),
            usage=data.get("usage") or {},
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        )


class AnthropicClient:
    """Anthropic Messages API 客户端。

    存储层仍使用 OpenAI 形状的消息（session / 压缩 / 回放都按它来），
    只在发请求前转换、收到响应后转回。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 120.0,
        max_tokens: int = 8192,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        base = base_url.rstrip("/")
        self._url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=15.0),
            transport=transport,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        system, converted = _to_anthropic_messages(messages)
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "messages": converted,
            "temperature": self._temperature if temperature is None else temperature,
        }
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = _to_anthropic_tools(tools)
            payload["tool_choice"] = {"type": "auto"}

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self._client.post(self._url, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
            else:
                if response.status_code < 400:
                    return self._parse(response)

                body = response.text[:800]
                last_error = LLMError(f"HTTP {response.status_code}: {body}")
                if (
                    response.status_code not in RETRYABLE_STATUS
                    and response.status_code < 500
                ):
                    raise last_error

            if attempt < 2:
                time.sleep(2**attempt)

        raise LLMError(f"request failed after retries: {last_error}")

    @staticmethod
    def _parse(response: httpx.Response) -> LLMResponse:
        try:
            data = response.json()
            blocks = data["content"]
            if not isinstance(blocks, list):
                raise TypeError("content is not a list")
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError(f"unexpected response: {response.text[:500]}") from exc

        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                if isinstance(text, str):
                    texts.append(text)
            elif kind == "tool_use":
                tool_calls.append(
                    {
                        "id": block.get("id") or f"call_{index}",
                        "type": "function",
                        "function": {
                            "name": block.get("name") or "",
                            "arguments": json.dumps(
                                block.get("input") or {}, ensure_ascii=False
                            ),
                        },
                    }
                )

        message: dict[str, Any] = {"role": "assistant", "content": "".join(texts)}
        if tool_calls:
            message["tool_calls"] = tool_calls

        stop_reason = data.get("stop_reason")
        if stop_reason == "max_tokens":
            finish_reason: str | None = "length"
        elif stop_reason == "tool_use" or tool_calls:
            finish_reason = "tool_calls"
        elif stop_reason is None:
            finish_reason = None
        else:
            finish_reason = "stop"

        raw_usage = data.get("usage") or {}
        usage: dict[str, Any] = {}
        if isinstance(raw_usage.get("input_tokens"), int):
            usage["prompt_tokens"] = raw_usage["input_tokens"]
        if isinstance(raw_usage.get("output_tokens"), int):
            usage["completion_tokens"] = raw_usage["output_tokens"]
        if "prompt_tokens" in usage or "completion_tokens" in usage:
            usage["total_tokens"] = usage.get("prompt_tokens", 0) + usage.get(
                "completion_tokens", 0
            )

        return LLMResponse(message=message, usage=usage, finish_reason=finish_reason)


ChatClient = LLMClient | AnthropicClient


def create_client(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    temperature: float = 0.2,
    timeout: float = 120.0,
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


def _to_anthropic_messages(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """OpenAI 形状的消息 → Anthropic 的 system + messages。"""
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    pending_results: list[dict[str, Any]] = []

    def flush_results() -> None:
        if pending_results:
            _append_message(out, "user", list(pending_results))
            pending_results.clear()

    for message in messages:
        role = message.get("role")
        if role == "system":
            text = _content_text(message.get("content"))
            if text:
                system_parts.append(text)
            continue
        if role == "tool":
            pending_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": message.get("tool_call_id") or "",
                    "content": _content_text(message.get("content")),
                }
            )
            continue

        flush_results()

        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = _content_text(message.get("content"))
            if text:
                blocks.append({"type": "text", "text": text})
            for index, call in enumerate(message.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                raw_args = function.get("arguments") or "{}"
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    arguments = {}
                if not isinstance(arguments, dict):
                    arguments = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id") or f"call_{index}",
                        "name": function.get("name") or "",
                        "input": arguments,
                    }
                )
            if blocks:
                _append_message(out, "assistant", blocks)
        else:
            content = message.get("content")
            if isinstance(content, str):
                blocks = [{"type": "text", "text": content}] if content else []
            elif isinstance(content, list):
                blocks = [block for block in content if isinstance(block, dict)]
            else:
                blocks = []
            if blocks:
                _append_message(out, "user", blocks)

    flush_results()
    return "\n\n".join(system_parts), out


def _to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for tool in tools:
        function = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(function, dict):
            continue
        converted.append(
            {
                "name": function.get("name") or "",
                "description": function.get("description") or "",
                "input_schema": function.get("parameters")
                or {"type": "object", "properties": {}},
            }
        )
    return converted


def _append_message(
    out: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]
) -> None:
    """Anthropic 要求 user / assistant 交替；连续同角色合并成一条。"""
    if out and out[-1]["role"] == role:
        out[-1]["content"].extend(blocks)
    else:
        out.append({"role": role, "content": blocks})


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text") or ""
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    if content is None:
        return ""
    return str(content)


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