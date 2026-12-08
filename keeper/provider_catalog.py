# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Static provider catalog for the web Settings → model service page.

keeper's protocol layer supports four wire protocols — OpenAI Chat
Completions, OpenAI Responses, Anthropic Messages and Gemini API (D-036). A
"provider" here is therefore only a convenience preset: a display name, an
endpoint, a protocol, and the models worth suggesting first. Any compatible
service works through ``custom``; adding a brand here buys pre-filled fields,
nothing more.

GPL-3.0 note: keeper's catalog is a reference for shape only. These entries
and their copy are keeper's own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CUSTOM = "custom"
SUPPORTED_PROTOCOLS = {"openai", "openai-responses", "anthropic", "gemini"}

# A user-declared provider id: lowercase, starts with a letter, words joined by
# "-" or "_". It is an identity, not a display label, so it never holds spaces.
PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")


@dataclass(frozen=True)
class Provider:
    id: str
    display_name: str
    base_url: str | None
    protocol: str
    suggested_models: tuple[str, ...] = ()
    console_url: str | None = None
    supports_model_list: bool = True
    notes: str = ""


PROVIDERS: dict[str, Provider] = {
    "deepseek": Provider(
        id="deepseek",
        display_name="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        protocol="openai",
        suggested_models=("deepseek-chat", "deepseek-reasoner"),
        console_url="https://platform.deepseek.com/api_keys",
    ),
    "openai": Provider(
        id="openai",
        display_name="OpenAI",
        base_url="https://api.openai.com/v1",
        protocol="openai",
        suggested_models=("gpt-4o", "gpt-4o-mini"),
        console_url="https://platform.openai.com/api-keys",
    ),
    "anthropic": Provider(
        id="anthropic",
        display_name="Anthropic",
        base_url="https://api.anthropic.com",
        protocol="anthropic",
        suggested_models=("claude-sonnet-5-5", "claude-haiku-5-5"),
        console_url="https://console.anthropic.com/settings/keys",
    ),
    CUSTOM: Provider(
        id=CUSTOM,
        display_name="Custom / Self-Hosted",
        base_url=None,
        protocol="openai",
        suggested_models=(),
        notes="Fill in an OpenAI-compatible or Anthropic-compatible endpoint.",
    ),
}


def provider_for(provider_id: str) -> Provider | None:
    return PROVIDERS.get((provider_id or "").strip().lower())


def display_name(provider_id: str) -> str:
    provider = provider_for(provider_id)
    return provider.display_name if provider else (provider_id or CUSTOM)


def suggested_models(provider_id: str) -> list[str]:
    provider = provider_for(provider_id)
    return list(provider.suggested_models) if provider else []


def provider_id_for_base_url(base_url: str | None) -> str:
    """Best-effort catalog id for an endpoint read from the environment.

    Used only for display (settings' ``llm.provider`` and the sub-agent key
    check); an unrecognised endpoint simply reports its protocol instead.
    """
    normalized = (base_url or "").strip().rstrip("/").lower()
    if not normalized:
        return ""
    for provider in PROVIDERS.values():
        if provider.base_url and provider.base_url.rstrip("/").lower() == normalized:
            return provider.id
    if "api.openai.com" in normalized:
        return "openai"
    if "anthropic.com" in normalized:
        return "anthropic"
    return ""


def validate_custom_provider_id(raw: str | None) -> str:
    """Normalize and check a user-chosen id for a Custom provider.

    Presets own their ids: a custom provider may not shadow ``deepseek`` or
    ``openai``, because a card's ``provider`` is how the catalog is looked up.
    """
    value = (raw or "").strip().lower()
    if not value:
        raise ValueError("a provider ID is required")
    if not PROVIDER_ID_RE.match(value):
        raise ValueError(
            "provider ID must be lowercase letters, digits, '-' or '_', "
            "and start with a letter"
        )
    if value in PROVIDERS:
        raise ValueError(f"provider ID '{value}' is reserved by a built-in provider")
    return value


def resolve_endpoint(
    provider_id: str,
    *,
    base_url: str | None = None,
    protocol: str | None = None,
) -> tuple[str, str]:
    """Return ``(base_url, protocol)`` for a card, validating what cannot work.

    A known provider ignores a caller-supplied endpoint and protocol: its
    preset is the setup. Custom requires both, and rejects the Responses API
    because keeper's client cannot speak it.
    """
    provider = provider_for(provider_id)
    if provider is None:
        raise ValueError(f"unknown provider: {provider_id}")
    if provider.id == CUSTOM:
        url = (base_url or "").strip().rstrip("/")
        chosen = (protocol or provider.protocol).strip().lower()
        if not url:
            raise ValueError("custom provider requires base_url")
        if chosen not in SUPPORTED_PROTOCOLS:
            supported = ", ".join(sorted(SUPPORTED_PROTOCOLS))
            raise ValueError(f"unsupported protocol '{chosen}' (supported: {supported})")
        return url, chosen
    assert provider.base_url is not None
    return provider.base_url, provider.protocol


def registry_payload() -> dict:
    """``GET /api/v2/providers`` — ProviderRegistry (web/src/types.ts:32)."""
    payload: dict[str, dict] = {}
    for provider in PROVIDERS.values():
        payload[provider.id] = {
            "display_name": provider.display_name,
            "base_url": provider.base_url,
            "console_url": provider.console_url,
            "supports_model_list": provider.supports_model_list,
            "protocol": provider.protocol,
            "suggested_models": list(provider.suggested_models),
            "notes": provider.notes,
        }
    return payload


def catalog_payload() -> list[dict]:
    """``GET /api/v2/providers/catalog`` — CatalogProvider (types.ts:96)."""
    payload: list[dict] = []
    for provider in PROVIDERS.values():
        payload.append(
            {
                "id": provider.id,
                "display_name": provider.display_name,
                "auth": "none" if provider.id == CUSTOM else "api_key",
                "signin": None,
                "key_entry": True,
                "regions": [],
                "default_region": "global",
                "console_url": provider.console_url,
                "supports_model_list": provider.supports_model_list,
                "default_model": (
                    provider.suggested_models[0] if provider.suggested_models else None
                ),
                "china_only": False,
                "custom_endpoint": provider.id == CUSTOM,
                "protocol": provider.protocol,
            }
        )
    return payload
