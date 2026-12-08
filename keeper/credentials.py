# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Credential cards: saved, test-verified LLM setups for the web Settings page.

A card is provider + endpoint + key + model. Cards live in
``keeper_home() / "credential_cards.json"``. The raw key exists only in that
file and in the process; every wire payload masks it.

The settings page is the configuration surface (D-030): a saved card is what
``load_config()`` uses. ``KEEPER_API_KEY`` / ``DEEPSEEK_API_KEY`` only supply
the starting setup while no card exists; the synthetic ``env`` card is shown
read-only in that state.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from keeper import provider_catalog
from keeper.atomic_write import atomic_write_text, read_bytes
from keeper.projects import keeper_home

logger = logging.getLogger(__name__)

CARD_FILE = "credential_cards.json"
ENV_CARD_ID = "env"

_lock = threading.Lock()


def cards_path():
    return keeper_home() / CARD_FILE


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def mask_key(key: str | None) -> str:
    """First four and last four, like upstream (types.ts:83)."""
    raw = key or ""
    if not raw:
        return ""
    if len(raw) <= 8:
        return "****"
    return f"{raw[:4]}...{raw[-4:]}"


def _positive_int(value: Any) -> int | None:
    """Card context window: a positive token count, or None when unset."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            parsed = int(text)
            return parsed if parsed > 0 else None
    return None


def _normalize_card(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    card_id = str(raw.get("id") or "").strip()
    if not card_id:
        return None
    provider = str(raw.get("provider") or provider_catalog.CUSTOM).strip().lower()
    # "protocol" is the current name; "sdk" is accepted from older stores.
    protocol = str(raw.get("protocol") or raw.get("sdk") or "openai").strip().lower()
    if protocol not in provider_catalog.SUPPORTED_PROTOCOLS:
        protocol = "openai"
    region = raw.get("region")
    if region not in ("global", "china"):
        region = "global"
    last_error = raw.get("last_error")
    if not isinstance(last_error, dict):
        last_error = None
    return {
        "id": card_id,
        "name": str(raw.get("name") or provider_catalog.display_name(provider)),
        "provider": provider,
        # Custom providers carry the user's own identity: a lowercase id and a
        # display name. Presets leave both empty and read them from the
        # catalog instead.
        "provider_id": (
            str(raw.get("provider_id") or "").strip().lower() or None
            if provider == provider_catalog.CUSTOM
            else None
        ),
        "display_name": (
            str(raw.get("display_name") or "").strip() or None
            if provider == provider_catalog.CUSTOM
            else None
        ),
        "region": region,
        "base_url": (str(raw.get("base_url") or "").strip() or None),
        "protocol": protocol,
        "model": str(raw.get("model") or "").strip(),
        "context_window": _positive_int(raw.get("context_window")),
        "api_key": str(raw.get("api_key") or ""),
        "created_at": str(raw.get("created_at") or _now_iso()),
        "verified_at": raw.get("verified_at"),
        "last_used_at": raw.get("last_used_at"),
        "last_error": last_error,
        "auth": "api_key",
    }


def _read_unlocked() -> dict:
    path = cards_path()
    try:
        raw = read_bytes(str(path))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("cannot read %s: %s", path, exc)
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        # Same posture as the other keeper stores: an unreadable file reads as
        # empty, and the next save writes a clean one.
        logger.warning("ignoring unreadable %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _sanitize(data: dict) -> dict:
    cards: list[dict] = []
    seen: set[str] = set()
    for raw in data.get("cards") or []:
        card = _normalize_card(raw)
        if card is None or card["id"] == ENV_CARD_ID or card["id"] in seen:
            continue
        seen.add(card["id"])
        cards.append(card)
    default_id = data.get("default_card_id")
    if default_id not in seen:
        default_id = cards[0]["id"] if cards else None
    return {"version": 1, "default_card_id": default_id, "cards": cards}


def load_store() -> dict:
    with _lock:
        return _sanitize(_read_unlocked())


def _write_unlocked(store: dict) -> None:
    path = cards_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        str(path),
        json.dumps(store, ensure_ascii=False, indent=2) + "\n",
    )
    # The file holds raw keys: keep it owner-only. On Windows chmod only
    # toggles the read-only bit, but this still documents intent and works on
    # POSIX.
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def stored_cards() -> list[dict]:
    return load_store()["cards"]


def get_card(card_id: str) -> dict | None:
    for card in load_store()["cards"]:
        if card["id"] == card_id:
            return card
    return None


def default_card_id() -> str | None:
    return load_store()["default_card_id"]


def _find(store: dict, card_id: str) -> dict | None:
    for card in store["cards"]:
        if card["id"] == card_id:
            return card
    return None


def _write_store(store: dict) -> dict:
    clean = _sanitize(store)
    with _lock:
        _write_unlocked(clean)
    return clean


def add_card(card: dict, *, make_default: bool = False) -> dict:
    store = load_store()
    clean = _normalize_card(card)
    if clean is None:
        raise ValueError("invalid card")
    store["cards"].append(clean)
    if make_default or not store["default_card_id"]:
        store["default_card_id"] = clean["id"]
    _write_store(store)
    return clean


def update_card(card_id: str, changes: dict) -> dict | None:
    store = load_store()
    card = _find(store, card_id)
    if card is None:
        return None
    merged = {**card, **changes, "id": card_id}
    clean = _normalize_card(merged)
    if clean is None:
        return None
    for index, current in enumerate(store["cards"]):
        if current["id"] == card_id:
            store["cards"][index] = clean
            break
    _write_store(store)
    return clean


def delete_card(card_id: str) -> dict | None:
    """Delete a stored card; returns the new store, or None when missing."""
    store = load_store()
    card = _find(store, card_id)
    if card is None:
        return None
    store["cards"] = [c for c in store["cards"] if c["id"] != card_id]
    if store["default_card_id"] == card_id:
        store["default_card_id"] = (
            store["cards"][0]["id"] if store["cards"] else None
        )
    return _write_store(store)


def set_default(card_id: str) -> dict | None:
    store = load_store()
    if _find(store, card_id) is None:
        return None
    store["default_card_id"] = card_id
    return _write_store(store)


def new_card_id() -> str:
    return "card_" + uuid.uuid4().hex[:10]


def _overrides_for(card: dict | None) -> dict | None:
    if card is None:
        return None
    base_url = card["base_url"]
    if not base_url:
        provider = provider_catalog.provider_for(card["provider"])
        base_url = provider.base_url if provider else None
    if not base_url or not card["model"]:
        return None
    return {
        "id": card["id"],
        "provider": card["provider"],
        "protocol": card["protocol"],
        "base_url": base_url,
        "api_key": card["api_key"],
        "model": card["model"],
        "context_window": card.get("context_window"),
    }


def default_overrides() -> dict | None:
    """The stored default card as runtime values, or None.

    Called by ``load_config()`` only when no environment key is present.
    """
    store = load_store()
    return _overrides_for(_find(store, store["default_card_id"] or ""))


def card_overrides(card_id: str | None) -> dict | None:
    """A specific stored card's runtime values (a project's choice)."""
    if not card_id:
        return None
    return _overrides_for(get_card(card_id))


def _wire(card: dict, default_id: str | None, *, read_only: bool = False) -> dict:
    key = card.get("api_key") or ""
    return {
        "id": card["id"],
        "name": card["name"],
        "provider": card["provider"],
        "provider_id": card.get("provider_id"),
        "display_name": card.get("display_name"),
        "region": card.get("region") or "global",
        "base_url": card.get("base_url"),
        "protocol": card.get("protocol") or "openai",
        "model": card.get("model") or "",
        "context_window": card.get("context_window"),
        "created_at": card.get("created_at") or _now_iso(),
        "verified_at": card.get("verified_at"),
        "last_used_at": card.get("last_used_at"),
        "last_error": card.get("last_error"),
        "key_set": bool(key),
        "key_masked": mask_key(key),
        "key_source": "keychain" if key else "none",
        "is_default": card["id"] == default_id,
        "read_only": read_only,
        "auth": "api_key",
        "account": None,
        "needs_signin": False,
    }


def wire_card(card: dict, default_id: str | None) -> dict:
    return _wire(card, default_id)


def env_wire_card(config) -> dict:
    """The synthetic read-only card for an environment key."""
    provider_id = getattr(config, "provider_id", "") or getattr(config, "provider", "")
    model = getattr(config, "model", "") or ""
    return {
        "id": ENV_CARD_ID,
        "name": f"{provider_catalog.display_name(provider_id)} · {model}".strip(" ·"),
        "provider": provider_id,
        "provider_id": None,
        "display_name": None,
        "region": "global",
        "base_url": getattr(config, "base_url", "") or None,
        "protocol": getattr(config, "provider", "openai"),
        "model": model,
        "context_window": getattr(config, "context_window", None),
        "created_at": _now_iso(),
        "verified_at": None,
        "last_used_at": None,
        "last_error": None,
        "key_set": True,
        "key_masked": mask_key(getattr(config, "api_key", "")),
        "key_source": "environment",
        "is_default": True,
        "read_only": True,
        "auth": "api_key",
        "account": None,
        "needs_signin": False,
    }


def settings_cards(config) -> tuple[list[dict], str | None]:
    """The list + effective default id served by ``GET /settings``.

    Saved cards are the user's configuration. The synthetic env card only
    appears while there is no saved card at all — it is the starting value,
    not an override.
    """
    store = load_store()
    if store["cards"]:
        default_id = store["default_card_id"]
        return [_wire(card, default_id) for card in store["cards"]], default_id
    if (
        getattr(config, "api_key_source", "none") == "environment"
        and bool(getattr(config, "api_key", ""))
    ):
        return [env_wire_card(config)], ENV_CARD_ID
    return [], None


def _env_internal(config) -> dict:
    provider_id = getattr(config, "provider_id", "") or getattr(config, "provider", "")
    return {
        "id": ENV_CARD_ID,
        "name": f"{provider_catalog.display_name(provider_id)} · {config.model}",
        "provider": provider_id,
        "region": "global",
        "base_url": config.base_url,
        "protocol": getattr(config, "provider", "openai"),
        "model": config.model,
        "api_key": getattr(config, "api_key", ""),
        "created_at": _now_iso(),
        "verified_at": None,
        "last_used_at": None,
        "last_error": None,
        "auth": "api_key",
    }


def raw_card(card_id: str, config=None) -> dict | None:
    """An internal card for checks; the env card is synthesised from config."""
    if card_id == ENV_CARD_ID and config is not None:
        return _env_internal(config)
    return get_card(card_id)
