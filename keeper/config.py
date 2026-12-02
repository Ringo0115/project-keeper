"""配置加载：环境变量 + .env。"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_PROVIDER = "openai"
DEFAULT_MAX_TOKENS = 8192
DEFAULT_MAX_STEPS = 30
DEFAULT_APPROVAL_TIMEOUT = 60.0
DEFAULT_CONTEXT_WINDOW = 65536
DEFAULT_RESERVE_TOKENS = 16384
DEFAULT_KEEP_TOKENS = 20000


@dataclass(frozen=True)
class Config:
    base_url: str
    api_key: str
    model: str
    provider: str = DEFAULT_PROVIDER
    max_tokens: int = DEFAULT_MAX_TOKENS
    max_steps: int = DEFAULT_MAX_STEPS
    temperature: float = 0.2
    approval_timeout: float = DEFAULT_APPROVAL_TIMEOUT
    context_window: int = DEFAULT_CONTEXT_WINDOW
    reserve_tokens: int = DEFAULT_RESERVE_TOKENS
    keep_tokens: int = DEFAULT_KEEP_TOKENS
    memory_auto: bool = True
    cache_retention: str = "short"
    prompt_cache_key_mode: str = "auto"
    supports_long_cache_retention: bool = True
    cache_control_format: str = ""


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"0", "false", "off", "no"}:
        return False
    if value in {"1", "true", "on", "yes"}:
        return True
    return default


def _choice_env(name: str, allowed: set[str], default: str) -> str:
    raw = os.getenv(name)
    if not raw:
        return default
    value = raw.strip().lower()
    return value if value in allowed else default


def load_config(*, model: str | None = None, max_steps: int | None = None) -> Config:
    """优先级：显式参数 > 环境变量 > 默认值。"""
    load_dotenv()
    api_key = os.getenv("KEEPER_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or ""
    base_url = (os.getenv("KEEPER_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    model_name = model or os.getenv("KEEPER_MODEL") or DEFAULT_MODEL
    provider = (os.getenv("KEEPER_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    max_tokens = _int_env("KEEPER_MAX_TOKENS", DEFAULT_MAX_TOKENS)
    steps = max_steps if max_steps is not None else _int_env("KEEPER_MAX_STEPS", DEFAULT_MAX_STEPS)
    approval_timeout = _float_env(
        "KEEPER_APPROVAL_TIMEOUT", DEFAULT_APPROVAL_TIMEOUT
    )
    context_window = _int_env("KEEPER_CONTEXT_WINDOW", DEFAULT_CONTEXT_WINDOW)
    reserve_tokens = _int_env("KEEPER_RESERVE_TOKENS", DEFAULT_RESERVE_TOKENS)
    keep_tokens = _int_env("KEEPER_KEEP_TOKENS", DEFAULT_KEEP_TOKENS)
    memory_auto = _bool_env("KEEPER_MEMORY_AUTO", True)
    cache_retention = _choice_env(
        "KEEPER_CACHE_RETENTION", {"none", "short", "long"}, "short"
    )
    prompt_cache_key_mode = _choice_env(
        "KEEPER_PROMPT_CACHE_KEY_MODE", {"auto", "enabled", "disabled"}, "auto"
    )
    supports_long_cache_retention = _bool_env(
        "KEEPER_SUPPORTS_LONG_CACHE_RETENTION", True
    )
    cache_control_format = _choice_env(
        "KEEPER_CACHE_CONTROL_FORMAT", {"anthropic"}, ""
    )
    return Config(
        base_url=base_url,
        api_key=api_key,
        model=model_name,
        provider=provider,
        max_tokens=max(max_tokens, 1),
        max_steps=max(steps, 1),
        approval_timeout=max(approval_timeout, 0.0),
        context_window=max(context_window, 1),
        reserve_tokens=max(reserve_tokens, 0),
        keep_tokens=max(keep_tokens, 1),
        memory_auto=memory_auto,
        cache_retention=cache_retention,
        prompt_cache_key_mode=prompt_cache_key_mode,
        supports_long_cache_retention=supports_long_cache_retention,
        cache_control_format=cache_control_format,
    )
