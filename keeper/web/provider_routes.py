# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Real provider routes for the Settings → model service page.

``GET /providers`` and ``/providers/catalog`` serve keeper's four presets;
``check`` / ``models`` / ``test`` make one small real request so the page can
verify a key before it is saved. Sign-in (OAuth) is deliberately absent: the
catalog exposes no sign-in provider, and the routes keep answering 501.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from keeper import credentials, provider_catalog
from keeper.config import load_config
from keeper.model_windows import infer_context_window

logger = logging.getLogger(__name__)

_NOT_SUPPORTED = {"detail": "not supported in keeper"}


def _unsupported() -> JSONResponse:
    return JSONResponse(status_code=501, content=_NOT_SUPPORTED)


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be an object")
    return body


def _classify(exc: Exception) -> tuple[int | None, str, str]:
    """Map a provider failure to keeper's CredentialCardError codes."""
    import anthropic
    import openai

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return None, "provider_unreachable", "Request timed out"
    status = getattr(exc, "status_code", None)
    if status is None:
        # google-genai's APIError carries ``code`` rather than ``status_code``.
        code = getattr(exc, "code", None)
        if isinstance(code, int):
            status = code
    message = getattr(exc, "message", None) or str(exc) or "request failed"
    if status is None and isinstance(
        exc,
        (
            openai.APIConnectionError,
            anthropic.APIConnectionError,
            ConnectionError,
            OSError,
        ),
    ):
        return None, "provider_unreachable", "Connection failed"
    if status is None and message.strip() == "Connection failed":
        return None, "provider_unreachable", message
    if status is None and "timed out" in message.lower():
        return None, "provider_unreachable", "Request timed out"
    if status is None:
        # keeper's LLM client wraps SDK failures in LLMError, which keeps the
        # sentence but not the status attribute.
        match = re.search(r"(?:error code|status code)\D+(\d{3})", message, re.I)
        if match:
            status = int(match.group(1))
    lowered = message.lower()
    if status in (401, 403) or (
        status == 400 and ("api key not valid" in lowered or "api_key_invalid" in lowered)
    ):
        return status or 401, "invalid_api_key", message
    if status == 402:
        return 402, "insufficient_credits", message
    if status == 404:
        return 404, "model_not_found", message
    if status == 429:
        return 429, "rate_limited", message
    return status, "provider_error", message


def resolve_request(
    body: dict,
    *,
    card: dict | None = None,
    allow_missing_model: bool = False,
) -> dict:
    """Turn a check/test body (plus an optional stored card) into one setup.

    ``allow_missing_model`` lets a Custom endpoint list its models before the
    user has named one; ``check_connection`` then picks the first listed model
    or asks the client to type one.
    """
    provider_id = str(
        body.get("provider") or (card or {}).get("provider") or provider_catalog.CUSTOM
    ).strip().lower()
    provider = provider_catalog.provider_for(provider_id)
    if provider is None:
        raise ValueError(f"unknown provider: {provider_id}")

    if provider.id == provider_catalog.CUSTOM:
        base_url = str(
            body.get("base_url") or (card or {}).get("base_url") or ""
        ).strip()
        protocol = str(
            body.get("protocol")
            or body.get("sdk")
            or (card or {}).get("protocol")
            or (card or {}).get("sdk")
            or "openai"
        ).strip().lower()
        base_url, protocol = provider_catalog.resolve_endpoint(
            provider_id, base_url=base_url, protocol=protocol
        )
    else:
        # A saved card's endpoint wins: it is the setup that was verified.
        # The preset endpoint is only the default for a brand-new card.
        stored_url = str((card or {}).get("base_url") or "").strip()
        base_url = (stored_url or provider.base_url or "").rstrip("/")
        protocol = provider.protocol

    api_key = body.get("api_key")
    if not isinstance(api_key, str):
        api_key = str((card or {}).get("api_key") or "")
    model = str(
        body.get("model") or (card or {}).get("model") or ""
    ).strip()
    if not model and provider.suggested_models:
        model = provider.suggested_models[0]

    if not model and not allow_missing_model:
        raise ValueError("a model is required")
    if not base_url:
        raise ValueError("an endpoint is required")
    return {
        "provider": provider.id,
        "protocol": protocol,
        "base_url": base_url.rstrip("/"),
        "api_key": api_key,
        "model": model,
        "supports_model_list": provider.supports_model_list,
        "suggested_models": list(provider.suggested_models),
    }


async def _live_models(setup: dict) -> list[str]:
    from keeper.llm import _USER_AGENT, _opencode_headers

    headers = {
        "User-Agent": _USER_AGENT,
        **_opencode_headers(
            setup["base_url"], None, "keeper-models-" + uuid.uuid4().hex
        ),
    }
    if setup["protocol"] in ("openai", "openai-responses"):
        import openai

        client = openai.AsyncOpenAI(
            base_url=setup["base_url"],
            api_key=setup["api_key"] or "not-needed",
            timeout=15,
            max_retries=0,
            default_headers=headers,
        )
        try:
            page = await client.models.list()
            return [str(model.id) for model in (getattr(page, "data", None) or [])]
        finally:
            await client.close()

    if setup["protocol"] == "gemini":
        from google import genai

        from keeper.gemini_adapter import http_options as gemini_http_options

        client = genai.Client(
            api_key=setup["api_key"] or "not-needed",
            http_options=gemini_http_options(
                setup["base_url"], timeout_seconds=15
            ),
        )
        try:
            page = await client.aio.models.list(config={"page_size": 100})
            names: list[str] = []
            async for model in page:
                name = str(getattr(model, "name", "") or "")
                names.append(name.removeprefix("models/"))
            return [name for name in names if name]
        finally:
            await client.aio.aclose()

    import anthropic

    client = anthropic.AsyncAnthropic(
        base_url=setup["base_url"],
        api_key=setup["api_key"] or "not-needed",
        timeout=15,
        max_retries=0,
        default_headers=headers,
    )
    try:
        page = await client.models.list()
        return [str(model.id) for model in (getattr(page, "data", None) or [])]
    finally:
        await client.close()


async def _minimal_completion(setup: dict) -> None:
    from keeper.llm import create_client

    client = create_client(
        provider=setup["protocol"],
        base_url=setup["base_url"],
        api_key=setup["api_key"] or "not-needed",
        model=setup["model"],
        max_tokens=8,
        timeout=30,
    )
    try:
        await client.chat(
            [{"role": "user", "content": "Reply with OK."}],
            max_tokens=8,
            max_retries=0,
        )
    finally:
        await client.close()


def _redact(message: str, api_key: str) -> str:
    """Never echo a full key back, even if the provider's sentence contains it."""
    if api_key and len(api_key) >= 8:
        return message.replace(api_key, credentials.mask_key(api_key))
    return message


def _model_details(models: list[str]) -> list[dict]:
    """Per-model display info; the picker uses ``context_window`` to fill the
    card's window when the user selects a known model."""
    return [
        {
            "id": model,
            "display_name": None,
            "context_window": infer_context_window(model),
        }
        for model in models
    ]


async def check_connection(body: dict, *, card: dict | None = None) -> dict:
    """The ProviderCheckResult shape (types.ts:116); a failure is 200 too."""
    try:
        setup = resolve_request(body, card=card, allow_missing_model=True)
    except ValueError as exc:
        return {
            "ok": False,
            "status": None,
            "code": "invalid_request",
            "message": str(exc),
            "models": [],
            "model_details": [],
            "default_model": None,
            "models_source": None,
        }

    models: list[str] = []
    models_source: str | None = None
    if setup["supports_model_list"]:
        try:
            models = await _live_models(setup)
            models_source = "live" if models else None
        except Exception as exc:  # listing is best-effort
            logger.debug("model listing failed: %s", exc)
    if not models:
        models = list(setup["suggested_models"])
        models_source = "suggested" if models else None

    # A Custom endpoint may list its models before one is named. Use the first
    # listed model; if it lists none, ask the client to type one.
    if not setup["model"]:
        if models:
            setup["model"] = models[0]
        else:
            return {
                "ok": False,
                "status": None,
                "code": "missing_model",
                "message": "This provider lists no models. Enter a model name.",
                "models": [],
                "model_details": [],
                "default_model": None,
                "models_source": models_source,
            }

    try:
        await _minimal_completion(setup)
    except Exception as exc:
        status, code, message = _classify(exc)
        return {
            "ok": False,
            "status": status,
            "code": code,
            "message": _redact(message, setup["api_key"]),
            "models": models,
            "model_details": _model_details(models),
            "default_model": setup["model"],
            "models_source": models_source,
        }
    return {
        "ok": True,
        "status": 200,
        "code": None,
        "message": "",
        "models": models,
        "model_details": _model_details(models),
        "default_model": setup["model"],
        "models_source": models_source,
    }


def register_provider_routes(app: FastAPI) -> None:
    @app.get("/api/v2/providers")
    async def providers_list():
        return provider_catalog.registry_payload()

    @app.get("/api/v2/providers/catalog")
    async def providers_catalog():
        return {"providers": provider_catalog.catalog_payload()}

    @app.post("/api/v2/providers/check")
    async def providers_check(request: Request):
        body = await _json_body(request)
        card = None
        card_id = body.get("card_id")
        if isinstance(card_id, str) and card_id:
            card = credentials.raw_card(card_id, load_config())
        return await check_connection(body, card=card)

    @app.post("/api/v2/providers/models")
    async def providers_models(request: Request):
        body = await _json_body(request)
        card = None
        card_id = body.get("card_id")
        if isinstance(card_id, str) and card_id:
            card = credentials.raw_card(card_id, load_config())
        try:
            setup = resolve_request(body, card=card, allow_missing_model=True)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_request", "message": str(exc)},
            ) from exc
        try:
            models = await _live_models(setup)
        except Exception:
            models = []
        if not models:
            models = list(setup["suggested_models"])
        return {"models": models, "details": _model_details(models)}

    @app.post("/api/v2/providers/test")
    async def providers_test(request: Request):
        body = await _json_body(request)
        card = None
        card_id = body.get("card_id")
        if isinstance(card_id, str) and card_id:
            card = credentials.raw_card(card_id, load_config())
        setup: dict | None = None
        try:
            setup = resolve_request(body, card=card)
            await _minimal_completion(setup)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_request", "message": str(exc)},
            ) from exc
        except Exception as exc:
            _, code, message = _classify(exc)
            api_key = str(setup.get("api_key") or "") if setup is not None else ""
            if not api_key:
                raw_key = body.get("api_key")
                if not isinstance(raw_key, str):
                    raw_key = str((card or {}).get("api_key") or "")
                api_key = raw_key
            raise HTTPException(
                status_code=400,
                detail={"code": code, "message": _redact(message, api_key)},
            ) from exc
        return {"ok": True}

    # Sign-in providers are not in keeper's catalog; keep the old answers.
    @app.post("/api/v2/providers/{slug}/signin")
    async def providers_signin(slug: str):
        return _unsupported()

    @app.post("/api/v2/providers/{slug}/signin/cancel")
    async def providers_signin_cancel(slug: str):
        return _unsupported()

    @app.post("/api/v2/providers/{slug}/signin/reopen")
    async def providers_signin_reopen(slug: str):
        return _unsupported()
