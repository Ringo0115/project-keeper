# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端模型出口代理：真 API Key 留在这里，任务容器只拿到假 Key 和代理地址。

启动::

    uvicorn keeper.cloud.llm_proxy:create_app --factory --host 0.0.0.0 --port 8787

环境变量：
- ``KEEPER_BASE_URL``：真实模型服务地址（上游）
- ``KEEPER_API_KEY``：真实 Key
- ``KEEPER_PROVIDER``：``openai`` / ``anthropic`` / ``openai-responses`` / ``gemini``，
  决定鉴权头（可用下面的变量覆盖）
- ``KEEPER_CLOUD_LLM_PROXY_AUTH_HEADER`` / ``..._AUTH_SCHEME``：覆盖鉴权头和前缀
- ``KEEPER_CLOUD_LLM_PROXY_ALLOWED_PATHS``：逗号分隔的允许路径前缀
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import Callable, Mapping
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

DEFAULT_ALLOWED_PATHS = (
    "/v1/messages",
    "/v1/chat/completions",
    "/v1/responses",
    "/responses",
    "/v1beta/",
)

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
_AUTH_HEADERS = frozenset({"authorization", "x-api-key", "x-goog-api-key", "api-key"})


@dataclass(frozen=True)
class ProxyConfig:
    upstream: str
    api_key: str
    provider: str = "openai"
    auth_header: str = ""
    auth_scheme: str | None = None
    allowed_paths: tuple[str, ...] = DEFAULT_ALLOWED_PATHS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ProxyConfig":
        source = os.environ if env is None else env
        upstream = (source.get("KEEPER_BASE_URL") or "").strip().rstrip("/")
        api_key = (source.get("KEEPER_API_KEY") or "").strip()
        if not upstream:
            raise ValueError("KEEPER_BASE_URL is required for the LLM proxy")
        if not api_key:
            raise ValueError("KEEPER_API_KEY is required for the LLM proxy")
        raw_paths = source.get("KEEPER_CLOUD_LLM_PROXY_ALLOWED_PATHS", "")
        allowed = tuple(
            part.strip() for part in raw_paths.split(",") if part.strip()
        ) or DEFAULT_ALLOWED_PATHS
        return cls(
            upstream=upstream,
            api_key=api_key,
            provider=(source.get("KEEPER_PROVIDER") or "openai").strip().lower(),
            auth_header=(source.get("KEEPER_CLOUD_LLM_PROXY_AUTH_HEADER") or "").strip(),
            auth_scheme=(
                source.get("KEEPER_CLOUD_LLM_PROXY_AUTH_SCHEME")
                if "KEEPER_CLOUD_LLM_PROXY_AUTH_SCHEME" in source
                else None
            ),
            allowed_paths=allowed,
        )

    def auth(self) -> tuple[str, str]:
        if self.auth_header:
            header = self.auth_header
            if self.auth_scheme is not None:
                scheme = self.auth_scheme
            elif header.lower() == "authorization":
                scheme = "Bearer"
            else:
                scheme = ""
        elif self.provider == "anthropic":
            header, scheme = "x-api-key", ""
        elif self.provider == "gemini":
            header, scheme = "x-goog-api-key", ""
        else:
            header, scheme = "authorization", "Bearer"
        if self.auth_scheme is not None and not self.auth_header:
            scheme = self.auth_scheme
        value = f"{scheme} {self.api_key}".strip() if scheme else self.api_key
        return header, value

    def upstream_origin_and_path(self) -> tuple[str, str]:
        parts = urlsplit(self.upstream)
        origin = f"{parts.scheme}://{parts.netloc}"
        return origin, parts.path.rstrip("/")


def _request_headers(request: Request, config: ProxyConfig) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lowered = name.lower()
        if lowered in _HOP_BY_HOP or lowered in _AUTH_HEADERS or lowered in {"host", "content-length"}:
            continue
        headers[name] = value
    # OpenCode Go requires a stable per-conversation session header. When the
    # client talks to the proxy its base_url no longer contains opencode.ai,
    # so the client omits it; derive a stable id from the task container's
    # network address (one task container = one conversation).
    if (
        "opencode.ai" in config.upstream.lower()
        and not any(name.lower() == "x-opencode-session" for name in headers)
    ):
        client_host = request.client.host if request.client else "cloud"
        headers["x-opencode-session"] = hashlib.sha1(
            f"keeper-cloud:{client_host}".encode("utf-8")
        ).hexdigest()[:32]
    header, value = config.auth()
    headers[header] = value
    return headers


def _response_headers(response: httpx.Response) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in response.headers.items():
        lowered = name.lower()
        if lowered in _HOP_BY_HOP or lowered in {"content-length"}:
            continue
        headers[name] = value
    return headers


def _path_allowed(path: str, config: ProxyConfig) -> bool:
    # The upstream base path may itself contain a prefix (e.g. a gateway
    # path); match the allowed model endpoints as suffixes inside it.
    for prefix in config.allowed_paths:
        marker = prefix.rstrip("/")
        if path == marker or path.endswith(marker) or marker + "/" in path:
            return True
    return False


def create_app(
    config: ProxyConfig | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = config or ProxyConfig.from_env()
    timeout = httpx.Timeout(connect=15.0, read=None, write=60.0, pool=None)
    app = FastAPI(title="keeper cloud llm proxy", docs_url=None, redoc_url=None, openapi_url=None)
    client_factory: Callable[[], httpx.AsyncClient] = lambda: httpx.AsyncClient(
        timeout=timeout, transport=transport
    )

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.api_route("/{path:path}", methods=["POST"])
    async def forward(path: str, request: Request):
        origin, base_path = cfg.upstream_origin_and_path()
        # keeper's clients append their API path to KEEPER_BASE_URL. The task
        # container sees the proxy root, so the proxy re-adds the real base
        # path (e.g. /v1 or a gateway prefix) before forwarding.
        final_path = base_path + "/" + path.lstrip("/")
        if not _path_allowed(final_path, cfg):
            return JSONResponse(
                {"error": {"type": "proxy_error", "message": "path not allowed"}},
                status_code=403,
            )
        target = origin + final_path
        if request.url.query:
            target += "?" + request.url.query
        body = await request.body()
        headers = _request_headers(request, cfg)
        client = client_factory()
        try:
            upstream_request = client.build_request(
                "POST", target, headers=headers, content=body
            )
            upstream = await client.send(upstream_request, stream=True)
        except httpx.HTTPError:
            await client.aclose()
            return JSONResponse(
                {"error": {"type": "proxy_error", "message": "upstream unavailable"}},
                status_code=502,
            )

        async def chunks():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(
            chunks(),
            status_code=upstream.status_code,
            headers=_response_headers(upstream),
        )

    return app


__all__ = ["DEFAULT_ALLOWED_PATHS", "ProxyConfig", "create_app"]
