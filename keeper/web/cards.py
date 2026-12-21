# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Credential-card routes for Settings → model service.

Wire shapes follow ``web/src/types.ts`` (CredentialCard, CardMutationResponse,
CardDeleteResponse). A raw key never leaves the process: every response is
built by ``credentials.wire_card``, which masks it.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request

from keeper import credentials, provider_catalog
from keeper.config import load_config
from keeper.projects import RegistryError, load_registry, set_project
from keeper.web.provider_routes import check_connection

_ALLOWED_UPDATE_FIELDS = (
    "provider",
    "provider_id",
    "display_name",
    "region",
    "model",
    "api_key",
    "base_url",
    "protocol",
    "context_window",
)


def _context_window(value) -> int | None:
    """Positive token count from the card form; ``None``/empty means unset."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise _coded(400, "invalid_context_window", "context window must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise _coded(400, "invalid_context_window", "context window must be a positive integer") from exc
    if parsed <= 0:
        raise _coded(400, "invalid_context_window", "context window must be a positive integer")
    return parsed


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be an object")
    return body


def _coded(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _display(provider_id: str) -> str:
    return provider_catalog.display_name(provider_id)


def _card_name(provider_id: str, model: str, display_name: str | None = None) -> str:
    return f"{display_name or _display(provider_id)} · {model}".strip(" ·")


def _identity(body: dict, provider_id: str) -> tuple[str | None, str | None]:
    """``(provider_id, display_name)`` for a Custom card; presets get Nones.

    A Custom provider owns the identity the user typed: the id is the stable
    key (validated here), the display name is what the list shows. Presets
    take both from keeper's catalog instead.
    """
    if provider_id != provider_catalog.CUSTOM:
        return None, None
    try:
        identity = provider_catalog.validate_custom_provider_id(
            body.get("provider_id")
        )
    except ValueError as exc:
        raise _coded(400, "invalid_provider_id", str(exc)) from exc
    display = str(body.get("display_name") or "").strip() or identity
    return identity, display


def _test_result(result: dict) -> dict:
    return {
        "ok": bool(result.get("ok")),
        "status": result.get("status"),
        "code": result.get("code"),
        "message": result.get("message") or "",
    }


def _wire(card: dict) -> dict:
    return credentials.wire_card(card, credentials.default_card_id())


def _reload(runtimes, queue_runners=None) -> None:
    if runtimes is not None:
        runtimes.reload_llm()
    if queue_runners is not None:
        queue_runners.reload_configs()


def _reassign_projects(card_id: str) -> list[dict]:
    """Clear a deleted card from projects; report who fell back to default."""
    reassigned: list[dict] = []
    try:
        projects = load_registry().projects
    except Exception:
        return reassigned
    for project_id, project in projects.items():
        if project.card_id != card_id:
            continue
        try:
            set_project(project_id, card_id=None)
        except RegistryError:
            continue
        reassigned.append({"project_id": project_id, "name": project.name})
    return reassigned


def register_card_routes(
    app: FastAPI, runtimes=None, queue_runners=None
) -> None:
    @app.post("/api/v2/settings/cards")
    async def create_card(request: Request):
        body = await _json_body(request)
        provider_id = str(body.get("provider") or provider_catalog.CUSTOM).strip().lower()
        provider = provider_catalog.provider_for(provider_id)
        if provider is None:
            raise _coded(400, "invalid_provider", f"unknown provider: {provider_id}")
        region = body.get("region") if body.get("region") in ("global", "china") else "global"
        model = str(body.get("model") or "").strip()
        if not model and provider.suggested_models:
            model = provider.suggested_models[0]
        if not model:
            raise _coded(400, "model_required", "a model is required")
        api_key = body.get("api_key")
        api_key = api_key if isinstance(api_key, str) else ""
        try:
            base_url, protocol = provider_catalog.resolve_endpoint(
                provider_id,
                base_url=body.get("base_url"),
                protocol=body.get("protocol") or body.get("sdk"),
            )
        except ValueError as exc:
            raise _coded(400, "invalid_request", str(exc)) from exc
        if not api_key and provider_id != provider_catalog.CUSTOM:
            raise _coded(400, "missing_api_key", "an API key is required")
        custom_id, display_name = _identity(body, provider_id)

        result = await check_connection(
            {
                "provider": provider_id,
                "model": model,
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
            }
        )
        if not result.get("ok"):
            raise _coded(400, result.get("code") or "provider_error", result.get("message") or "")

        card = credentials.add_card(
            {
                "id": credentials.new_card_id(),
                "name": _card_name(provider_id, model, display_name),
                "provider": provider_id,
                "provider_id": custom_id,
                "display_name": display_name,
                "region": region,
                "base_url": base_url,
                "protocol": protocol,
                "model": model,
                "api_key": api_key,
                "context_window": _context_window(body.get("context_window")),
                "created_at": _now_iso(),
                "verified_at": _now_iso(),
                "last_used_at": None,
                "last_error": None,
            },
            make_default=credentials.default_card_id() is None,
        )
        _reload(runtimes, queue_runners)
        return {"card": _wire(card), "test": _test_result(result)}

    @app.put("/api/v2/settings/cards/{card_id}")
    async def update_card(card_id: str, request: Request):
        existing = credentials.get_card(card_id)
        if existing is None:
            raise _coded(404, "card_not_found", "This provider no longer exists.")
        body = await _json_body(request)
        changes = {
            key: body[key] for key in _ALLOWED_UPDATE_FIELDS if key in body
        }
        if not changes:
            return {"card": _wire(existing), "test": None}

        merged = {**existing, **changes}
        provider_id = str(merged.get("provider") or provider_catalog.CUSTOM).strip().lower()
        provider = provider_catalog.provider_for(provider_id)
        if provider is None:
            raise _coded(400, "invalid_provider", f"unknown provider: {provider_id}")
        try:
            base_url, protocol = provider_catalog.resolve_endpoint(
                provider_id,
                base_url=merged.get("base_url"),
                protocol=merged.get("protocol") or merged.get("sdk"),
            )
        except ValueError as exc:
            raise _coded(400, "invalid_request", str(exc)) from exc
        merged["base_url"] = base_url
        merged["protocol"] = protocol
        merged["provider"] = provider_id
        # Moving a card to another endpoint/protocol/provider must never
        # replay the stored key to that address: require the key again.
        existing_provider_id = str(
            existing.get("provider") or provider_catalog.CUSTOM
        ).strip().lower()
        try:
            existing_base_url, existing_protocol = provider_catalog.resolve_endpoint(
                existing_provider_id,
                base_url=existing.get("base_url"),
                protocol=existing.get("protocol") or existing.get("sdk"),
            )
        except ValueError:
            existing_base_url = existing.get("base_url")
            existing_protocol = str(
                existing.get("protocol") or existing.get("sdk") or ""
            ).strip().lower()
        endpoint_changed = (
            base_url != existing_base_url
            or protocol != existing_protocol
            or provider_id != existing_provider_id
        )
        supplied_key = changes.get("api_key")
        if endpoint_changed and not (
            isinstance(supplied_key, str) and supplied_key.strip()
        ):
            raise _coded(
                400,
                "reverify_required",
                "Changing the endpoint requires re-entering the API key.",
            )
        model = str(merged.get("model") or "").strip()
        if not model and provider.suggested_models:
            model = provider.suggested_models[0]
        if not model:
            raise _coded(400, "model_required", "a model is required")
        merged["model"] = model
        if not merged.get("api_key") and provider_id != provider_catalog.CUSTOM:
            raise _coded(400, "missing_api_key", "an API key is required")
        custom_id, display_name = _identity(merged, provider_id)
        merged["provider_id"] = custom_id
        merged["display_name"] = display_name
        merged["name"] = _card_name(provider_id, model, display_name)
        if "context_window" in changes:
            merged["context_window"] = _context_window(merged.get("context_window"))

        test = None
        if "api_key" in changes:
            result = await check_connection(
                {
                    "provider": provider_id,
                    "model": model,
                    "api_key": merged.get("api_key") or "",
                    "base_url": base_url,
                    "protocol": protocol,
                }
            )
            if not result.get("ok"):
                raise _coded(
                    400, result.get("code") or "provider_error", result.get("message") or ""
                )
            merged["verified_at"] = _now_iso()
            merged["last_error"] = None
            test = _test_result(result)

        updated = credentials.update_card(card_id, merged)
        if updated is None:
            raise _coded(404, "card_not_found", "This provider no longer exists.")
        _reload(runtimes, queue_runners)
        return {"card": _wire(updated), "test": test}

    @app.delete("/api/v2/settings/cards/{card_id}")
    async def delete_card(card_id: str):
        store = credentials.load_store()
        if credentials.get_card(card_id) is None:
            raise _coded(404, "card_not_found", "This provider no longer exists.")
        if store["default_card_id"] == card_id and len(store["cards"]) > 1:
            raise _coded(
                400,
                "card_is_default",
                "This is the default provider. Make another provider the default first.",
            )
        reassigned = _reassign_projects(card_id)
        credentials.delete_card(card_id)
        _reload(runtimes, queue_runners)
        return {
            "id": card_id,
            "deleted": True,
            "reassigned_projects": reassigned,
        }

    @app.put("/api/v2/settings/cards/{card_id}/default")
    async def set_default_card(card_id: str):
        if card_id == credentials.ENV_CARD_ID:
            config = load_config()
            store = credentials.load_store()
            if (
                store["cards"]
                or config.api_key_source != "environment"
                or not config.api_key
            ):
                raise _coded(
                    404, "card_not_found", "This provider no longer exists."
                )
            return {"default_card_id": credentials.ENV_CARD_ID, "applied": True}
        if credentials.get_card(card_id) is None:
            raise _coded(404, "card_not_found", "This provider no longer exists.")
        credentials.set_default(card_id)
        _reload(runtimes, queue_runners)
        return {"default_card_id": card_id, "applied": True}

    @app.post("/api/v2/settings/cards/{card_id}/test")
    async def test_card(card_id: str):
        config = load_config()
        card = credentials.raw_card(card_id, config)
        if card is None:
            raise _coded(404, "card_not_found", "This provider no longer exists.")
        result = await check_connection({}, card=card)
        test = _test_result(result)
        if card_id != credentials.ENV_CARD_ID:
            changes = (
                {"verified_at": _now_iso(), "last_error": None}
                if result.get("ok")
                else {
                    "last_error": {
                        "status": result.get("status"),
                        "code": result.get("code"),
                        "message": result.get("message") or "",
                        "at": _now_iso(),
                    }
                }
            )
            updated = credentials.update_card(card_id, changes)
            if updated is not None:
                card = updated
        return {"card": _wire(card), "test": test}
