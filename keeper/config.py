# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""配置加载：环境变量 + .env。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from keeper import credentials, provider_catalog
from keeper.model_windows import infer_context_window
from keeper.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
    parse_permission_mode,
    permission_mode_from_env,
)

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_PROVIDER = "openai"
DEFAULT_MAX_TOKENS = 8192
DEFAULT_MAX_STEPS = 30
DEFAULT_APPROVAL_TIMEOUT = 60.0
DEFAULT_CONTEXT_WINDOW = 65536
DEFAULT_RESERVE_TOKENS = 16384
DEFAULT_KEEP_TOKENS = 20000
DEFAULT_REASONING_EFFORT = "off"
REASONING_EFFORTS = {"off", "low", "medium", "high"}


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
    reasoning_effort: str = DEFAULT_REASONING_EFFORT
    memory_auto: bool = True
    cache_retention: str = "short"
    prompt_cache_key_mode: str = "auto"
    supports_long_cache_retention: bool = True
    cache_control_format: str = ""
    supports_cache_control_on_tools: bool = True
    supports_explicit_prompt_cache_mode: bool = False
    session_affinity_format: str = "auto"
    cache_warming: str = "idle"
    # Catalog id and where the credentials came from (D-030). ``provider`` is
    # the wire protocol; ``provider_id`` is the provider the user picked.
    provider_id: str = ""
    api_key_source: str = "none"
    card_id: str = ""
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE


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


def load_config(
    *,
    model: str | None = None,
    max_steps: int | None = None,
    card_id: str | None = None,
    permission_mode: str | None = None,
    root: Path | str | None = None,
) -> Config:
    """显式参数 > 用户在设置页配的卡片 > 环境变量 > 默认值（D-030）。

    The settings page is the configuration surface: when the user has saved a
    card, that card is what runs. ``.env`` is only the starting value, used
    while no card exists. ``card_id`` is a project's chosen card; a
    missing/deleted one falls back to the global default.

    With ``root`` the project's own ``<root>/.env`` is loaded (when present);
    without it the current working directory's ``.env`` is used. Real
    environment variables still win over ``.env`` (``override=False``). The
    package source directory is never searched, so a developer checkout's
    ``.env`` cannot leak into unrelated projects.
    """
    if root is not None:
        env_path = Path(root).expanduser() / ".env"
    else:
        env_path = Path.cwd() / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)
    api_key = os.getenv("KEEPER_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or ""
    base_url = (os.getenv("KEEPER_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    model_name = model or os.getenv("KEEPER_MODEL") or DEFAULT_MODEL
    provider = (os.getenv("KEEPER_PROVIDER") or DEFAULT_PROVIDER).strip().lower()

    # D-030: what the user saved in the settings page is the configuration.
    # With no card at all, ``.env`` supplies the starting setup.
    provider_id = ""
    api_key_source = "none"
    resolved_card_id = ""
    card_context_window: int | None = None
    overrides = credentials.card_overrides(card_id)
    if overrides is None:
        overrides = credentials.default_overrides()
    if overrides is not None:
        base_url = str(overrides["base_url"]).rstrip("/")
        api_key = overrides["api_key"]
        provider = overrides["protocol"]
        model_name = model or overrides["model"]
        provider_id = overrides["provider"]
        api_key_source = "card"
        resolved_card_id = overrides["id"]
        candidate = overrides.get("context_window")
        if isinstance(candidate, int) and candidate > 0:
            card_context_window = candidate
    elif api_key:
        provider_id = provider_catalog.provider_id_for_base_url(base_url)
        api_key_source = "environment"
        resolved_card_id = credentials.ENV_CARD_ID
    max_tokens = _int_env("KEEPER_MAX_TOKENS", DEFAULT_MAX_TOKENS)
    steps = max_steps if max_steps is not None else _int_env("KEEPER_MAX_STEPS", DEFAULT_MAX_STEPS)
    approval_timeout = _float_env(
        "KEEPER_APPROVAL_TIMEOUT", DEFAULT_APPROVAL_TIMEOUT
    )
    # 上下文窗口按 D-037 / D-076 的优先级：卡片上的真实窗口 > 显式环境变量
    # > 模型目录推断（例如 deepseek-v4.1-flash 是 1M） > 默认 65536。
    env_context_window = _int_env("KEEPER_CONTEXT_WINDOW", 0)
    context_window = (
        card_context_window
        or (env_context_window if env_context_window > 0 else None)
        or infer_context_window(model_name)
        or DEFAULT_CONTEXT_WINDOW
    )
    reserve_tokens = _int_env("KEEPER_RESERVE_TOKENS", DEFAULT_RESERVE_TOKENS)
    keep_tokens = _int_env("KEEPER_KEEP_TOKENS", DEFAULT_KEEP_TOKENS)
    reasoning_effort = _choice_env(
        "KEEPER_REASONING_EFFORT", REASONING_EFFORTS, DEFAULT_REASONING_EFFORT
    )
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
    supports_cache_control_on_tools = _bool_env(
        "KEEPER_SUPPORTS_CACHE_CONTROL_ON_TOOLS", True
    )
    supports_explicit_prompt_cache_mode = _bool_env(
        "KEEPER_SUPPORTS_EXPLICIT_PROMPT_CACHE_MODE", False
    )
    session_affinity_format = _choice_env(
        "KEEPER_SESSION_AFFINITY_FORMAT",
        {"auto", "off", "openai", "openrouter"},
        "auto",
    )
    cache_warming = _choice_env(
        "KEEPER_CACHE_WARMING", {"off", "idle"}, "idle"
    )
    # 显式参数 > KEEPER_PERMISSION_MODE > 默认 workspace-write。
    resolved_permission_mode = (
        permission_mode_from_env()
        if permission_mode is None
        else parse_permission_mode(permission_mode)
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
        reasoning_effort=reasoning_effort,
        memory_auto=memory_auto,
        cache_retention=cache_retention,
        prompt_cache_key_mode=prompt_cache_key_mode,
        supports_long_cache_retention=supports_long_cache_retention,
        cache_control_format=cache_control_format,
        supports_cache_control_on_tools=supports_cache_control_on_tools,
        supports_explicit_prompt_cache_mode=supports_explicit_prompt_cache_mode,
        session_affinity_format=session_affinity_format,
        cache_warming=cache_warming,
        provider_id=provider_id or provider,
        api_key_source=api_key_source,
        card_id=resolved_card_id,
        permission_mode=resolved_permission_mode,
    )
