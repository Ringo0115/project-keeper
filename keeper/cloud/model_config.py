# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端模型配置：服务商 / 上游地址 / API Key / 模型 / 思考强度 / 上限参数。

配置保存在控制面数据库 ``cloud_model_config``（单行）。某个字段在库里
没有值时回落到环境变量（``KEEPER_PROVIDER`` 等），所以已有虚拟机部署
无需改动；在设置页保存后即以数据库为准。

API Key 只写不读：对外只返回 ``api_key_set`` 与末尾提示。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from keeper.cloud.models import CloudModelConfig, utcnow
from keeper.cloud.service import CloudError
from keeper.llm import LLMError, create_client
from keeper.model_windows import infer_context_window

PROVIDERS = ("openai", "openai-responses", "anthropic", "gemini")
REASONING_EFFORTS = ("off", "low", "medium", "high")

MODEL_FIELDS = (
    "provider",
    "base_url",
    "api_key",
    "model",
    "max_tokens",
    "max_steps",
    "context_window",
    "reasoning_effort",
)

ENV_KEYS = {
    "provider": "KEEPER_PROVIDER",
    "base_url": "KEEPER_BASE_URL",
    "api_key": "KEEPER_API_KEY",
    "model": "KEEPER_MODEL",
    "max_tokens": "KEEPER_MAX_TOKENS",
    "max_steps": "KEEPER_MAX_STEPS",
    "context_window": "KEEPER_CONTEXT_WINDOW",
    "reasoning_effort": "KEEPER_REASONING_EFFORT",
}

DEFAULTS: dict[str, Any] = {
    "provider": "openai",
    "base_url": "",
    "api_key": "",
    "model": "",
    "max_tokens": 8192,
    "max_steps": 30,
    "context_window": 65536,
    "reasoning_effort": "off",
}

MAX_TOKENS_RANGE = (1, 1_000_000)
MAX_STEPS_RANGE = (1, 500)
CONTEXT_WINDOW_RANGE = (1024, 10_000_000)
MAX_API_KEY_LENGTH = 4096
MAX_MODEL_LENGTH = 200
MAX_BASE_URL_LENGTH = 2048


@dataclass(frozen=True)
class EffectiveModelConfig:
    provider: str
    base_url: str
    api_key: str
    model: str
    max_tokens: int
    max_steps: int
    context_window: int
    reasoning_effort: str
    source: str = "env"
    updated_at: datetime | None = None

    @property
    def configured(self) -> bool:
        return bool(
            self.provider in PROVIDERS
            and self.base_url
            and self.model
            and self.api_key
            and self.reasoning_effort in REASONING_EFFORTS
        )


def _parse_int(raw: Any, default: int) -> int:
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return default
        try:
            return int(text)
        except ValueError:
            return default
    return default


def _parse_str(raw: Any, default: str) -> str:
    if raw is None:
        return default
    return str(raw).strip()


def effective_model_config(
    session: Session,
    *,
    env: Mapping[str, str] | None = None,
) -> EffectiveModelConfig:
    """数据库字段优先，缺省回落环境变量，再缺省回落默认值。"""

    source_env = os.environ if env is None else env
    row = session.get(CloudModelConfig, 1)

    def pick(name: str) -> Any:
        if row is not None:
            stored = getattr(row, name)
            if stored is not None and stored != "":
                return stored
        raw = source_env.get(ENV_KEYS[name])
        if raw is not None and str(raw).strip() != "":
            return raw
        return DEFAULTS[name]

    def stored_or_env(name: str) -> Any:
        """The explicit value from DB/env, or ``None`` when unset."""
        if row is not None:
            stored = getattr(row, name)
            if stored is not None and stored != "":
                return stored
        raw = source_env.get(ENV_KEYS[name])
        if raw is not None and str(raw).strip() != "":
            return raw
        return None

    provider = _parse_str(pick("provider"), DEFAULTS["provider"]).lower()
    base_url = _parse_str(pick("base_url"), DEFAULTS["base_url"]).rstrip("/")
    api_key = _parse_str(pick("api_key"), DEFAULTS["api_key"])
    model = _parse_str(pick("model"), DEFAULTS["model"])
    max_tokens = _parse_int(pick("max_tokens"), DEFAULTS["max_tokens"])
    max_steps = _parse_int(pick("max_steps"), DEFAULTS["max_steps"])
    explicit_window = _parse_int(stored_or_env("context_window"), 0)
    context_window = (
        explicit_window
        if explicit_window > 0
        else (infer_context_window(model) or DEFAULTS["context_window"])
    )
    reasoning_effort = _parse_str(
        pick("reasoning_effort"), DEFAULTS["reasoning_effort"]
    ).lower()
    if reasoning_effort not in REASONING_EFFORTS:
        reasoning_effort = DEFAULTS["reasoning_effort"]
    return EffectiveModelConfig(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        max_tokens=max_tokens,
        max_steps=max_steps,
        context_window=context_window,
        reasoning_effort=reasoning_effort,
        source="saved" if row is not None else "env",
        updated_at=row.updated_at if row is not None else None,
    )


def mask_api_key(api_key: str | None) -> str:
    raw = api_key or ""
    if not raw:
        return ""
    if len(raw) <= 4:
        return "••••"
    return f"••••{raw[-4:]}"


def public_model_config(config: EffectiveModelConfig) -> dict[str, Any]:
    return {
        "provider": config.provider,
        "base_url": config.base_url,
        "model": config.model,
        "max_tokens": config.max_tokens,
        "max_steps": config.max_steps,
        "context_window": config.context_window,
        "reasoning_effort": config.reasoning_effort,
        "api_key_set": bool(config.api_key),
        "api_key_hint": mask_api_key(config.api_key),
        "configured": config.configured,
        "source": config.source,
        "updated_at": (
            config.updated_at.isoformat() if config.updated_at is not None else None
        ),
    }


def _validate_base_url(value: Any) -> str:
    if not isinstance(value, str):
        raise CloudError("base_url must be a string")
    raw = value.strip()
    if not raw:
        raise CloudError("base_url is required")
    if len(raw) > MAX_BASE_URL_LENGTH:
        raise CloudError("base_url is too long")
    if any(char.isspace() for char in raw):
        raise CloudError("base_url must not contain whitespace")
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise CloudError("base_url must be an http(s) URL")
    if parts.query or parts.fragment:
        raise CloudError("base_url must not contain query or fragment")
    return raw.rstrip("/")


def _validate_int(value: Any, name: str, bounds: tuple[int, int]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CloudError(f"{name} must be an integer")
    low, high = bounds
    if not low <= value <= high:
        raise CloudError(f"{name} must be between {low} and {high}")
    return value


def _validate_patch(patch: Any) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise CloudError("body must be an object")
    unknown = sorted(set(patch) - set(MODEL_FIELDS))
    if unknown:
        raise CloudError(f"unknown field(s): {', '.join(unknown)}")

    cleaned: dict[str, Any] = {}
    if "provider" in patch:
        value = patch["provider"]
        if not isinstance(value, str):
            raise CloudError("provider must be a string")
        provider = value.strip().lower()
        if provider not in PROVIDERS:
            raise CloudError(
                f"provider must be one of: {', '.join(PROVIDERS)}"
            )
        cleaned["provider"] = provider
    if "base_url" in patch:
        cleaned["base_url"] = _validate_base_url(patch["base_url"])
    if "api_key" in patch:
        value = patch["api_key"]
        if not isinstance(value, str):
            raise CloudError("api_key must be a string")
        api_key = value.strip()
        if len(api_key) > MAX_API_KEY_LENGTH:
            raise CloudError("api_key is too long")
        # 空串表示不修改（GET 从不回显明文，页面只能留空）。
        if api_key:
            cleaned["api_key"] = api_key
    if "model" in patch:
        value = patch["model"]
        if not isinstance(value, str):
            raise CloudError("model must be a string")
        model = value.strip()
        if not model:
            raise CloudError("model is required")
        if len(model) > MAX_MODEL_LENGTH:
            raise CloudError("model is too long")
        if any(char.isspace() for char in model):
            raise CloudError("model must not contain whitespace")
        cleaned["model"] = model
    if "max_tokens" in patch:
        cleaned["max_tokens"] = _validate_int(
            patch["max_tokens"], "max_tokens", MAX_TOKENS_RANGE
        )
    if "max_steps" in patch:
        cleaned["max_steps"] = _validate_int(
            patch["max_steps"], "max_steps", MAX_STEPS_RANGE
        )
    if "context_window" in patch:
        cleaned["context_window"] = _validate_int(
            patch["context_window"], "context_window", CONTEXT_WINDOW_RANGE
        )
    if "reasoning_effort" in patch:
        value = patch["reasoning_effort"]
        if not isinstance(value, str):
            raise CloudError("reasoning_effort must be a string")
        effort = value.strip().lower()
        if effort not in REASONING_EFFORTS:
            raise CloudError(
                f"reasoning_effort must be one of: {', '.join(REASONING_EFFORTS)}"
            )
        cleaned["reasoning_effort"] = effort
    return cleaned


def update_model_config(
    session: Session,
    patch: Any,
    *,
    env: Mapping[str, str] | None = None,
) -> EffectiveModelConfig:
    """部分更新并保存；校验合并后的生效配置必须是完整的。"""

    cleaned = _validate_patch(patch)
    current = effective_model_config(session, env=env)
    merged = {
        "provider": cleaned.get("provider", current.provider),
        "base_url": cleaned.get("base_url", current.base_url),
        "api_key": cleaned.get("api_key", current.api_key),
        "model": cleaned.get("model", current.model),
        "reasoning_effort": cleaned.get(
            "reasoning_effort", current.reasoning_effort
        ),
    }
    if merged["provider"] not in PROVIDERS:
        raise CloudError(
            f"provider must be one of: {', '.join(PROVIDERS)}"
        )
    if not merged["base_url"]:
        raise CloudError("base_url is required")
    if not merged["model"]:
        raise CloudError("model is required")
    if not merged["api_key"]:
        raise CloudError("api_key is required")
    if merged["reasoning_effort"] not in REASONING_EFFORTS:
        raise CloudError(
            f"reasoning_effort must be one of: {', '.join(REASONING_EFFORTS)}"
        )

    row = session.get(CloudModelConfig, 1)
    if row is None:
        row = CloudModelConfig(id=1)
        session.add(row)
    for name, value in cleaned.items():
        setattr(row, name, value)
    row.updated_at = utcnow()
    session.commit()
    session.refresh(row)
    return effective_model_config(session, env=env)


def agent_env(
    config: EffectiveModelConfig, *, include_credentials: bool = True
) -> dict[str, str]:
    """任务 Agent 需要的模型环境变量（不含空值）。"""

    values = {
        "KEEPER_PROVIDER": config.provider,
        "KEEPER_MODEL": config.model,
        "KEEPER_MAX_TOKENS": str(config.max_tokens),
        "KEEPER_MAX_STEPS": str(config.max_steps),
        "KEEPER_CONTEXT_WINDOW": str(config.context_window),
        "KEEPER_REASONING_EFFORT": config.reasoning_effort,
    }
    if include_credentials:
        values["KEEPER_BASE_URL"] = config.base_url
        values["KEEPER_API_KEY"] = config.api_key
    return {name: value for name, value in values.items() if value}


def _redact(message: str, api_key: str) -> str:
    if api_key and len(api_key) >= 8:
        return message.replace(api_key, "***")
    return message


def _classify_test_error(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status in (401, 403):
        return "UPSTREAM_UNAUTHENTICATED"
    if status == 404:
        return "UPSTREAM_MODEL_NOT_FOUND"
    if "timed out" in text or "timeout" in text:
        return "TEST_TIMEOUT"
    if "connection failed" in text:
        return "UPSTREAM_UNREACHABLE"
    if status == 400 and "model" in text and any(
        token in text
        for token in ("not found", "not exist", "does not exist", "unknown", "invalid")
    ):
        return "UPSTREAM_MODEL_NOT_FOUND"
    if status is not None:
        return "UPSTREAM_ERROR"
    if any(
        token in text
        for token in ("connect", "dns", "resolve", "unreachable", "network")
    ):
        return "UPSTREAM_UNREACHABLE"
    return "UPSTREAM_ERROR"


async def test_model_config(config: EffectiveModelConfig) -> dict[str, Any]:
    """用生效配置发一条最小模型请求；不抛异常，返回可展示结果。"""

    base = {
        "provider": config.provider,
        "model": config.model,
        "latency_ms": None,
    }
    if not config.configured:
        return {
            **base,
            "ok": False,
            "code": "CONFIG_INCOMPLETE",
            "message": "model configuration is incomplete",
        }
    # Anthropic 开启思考时要求 max_tokens > budget_tokens，测试也留够空间。
    max_tokens = 2048 if config.reasoning_effort != "off" else 64
    started = time.perf_counter()
    client = None
    try:
        client = create_client(
            provider=config.provider,
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            max_tokens=max_tokens,
            timeout=20.0,
            reasoning_effort=config.reasoning_effort,
        )
        await client.chat(
            [{"role": "user", "content": "Reply with OK."}],
            max_tokens=max_tokens,
            max_retries=0,
        )
    except LLMError as exc:
        return {
            **base,
            "ok": False,
            "code": _classify_test_error(exc),
            "message": _redact(str(exc), config.api_key),
        }
    except ValueError as exc:
        return {
            **base,
            "ok": False,
            "code": "CONFIG_INCOMPLETE",
            "message": _redact(str(exc), config.api_key),
        }
    except Exception as exc:  # noqa: BLE001 - 测试接口不能把异常抛给页面
        return {
            **base,
            "ok": False,
            "code": "UPSTREAM_ERROR",
            "message": _redact(str(exc), config.api_key),
        }
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass
    latency_ms = max(0, int((time.perf_counter() - started) * 1000))
    return {
        **base,
        "ok": True,
        "code": None,
        "message": "model call succeeded",
        "latency_ms": latency_ms,
    }


__all__ = [
    "DEFAULTS",
    "ENV_KEYS",
    "EffectiveModelConfig",
    "MAX_API_KEY_LENGTH",
    "MODEL_FIELDS",
    "PROVIDERS",
    "REASONING_EFFORTS",
    "agent_env",
    "effective_model_config",
    "mask_api_key",
    "public_model_config",
    "test_model_config",
    "update_model_config",
]
