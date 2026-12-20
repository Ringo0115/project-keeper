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
import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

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


def _proxy_config_from_model_config(
    model_config,
    *,
    env: Mapping[str, str] | None = None,
) -> ProxyConfig | None:
    """把生效的云端模型配置转成 ProxyConfig；不完整时返回 None。"""

    if not model_config.configured:
        return None
    source = os.environ if env is None else env
    raw_paths = source.get("KEEPER_CLOUD_LLM_PROXY_ALLOWED_PATHS", "")
    allowed = (
        tuple(part.strip() for part in raw_paths.split(",") if part.strip())
        or DEFAULT_ALLOWED_PATHS
    )
    return ProxyConfig(
        upstream=model_config.base_url.rstrip("/"),
        api_key=model_config.api_key,
        provider=(model_config.provider or "openai").strip().lower(),
        auth_header=(source.get("KEEPER_CLOUD_LLM_PROXY_AUTH_HEADER") or "").strip(),
        auth_scheme=(
            source.get("KEEPER_CLOUD_LLM_PROXY_AUTH_SCHEME")
            if "KEEPER_CLOUD_LLM_PROXY_AUTH_SCHEME" in source
            else None
        ),
        allowed_paths=allowed,
    )


class ProxyConfigResolver:
    """按请求解析生效配置：云端数据库优先（短缓存），回落环境变量。

    ``refresh_seconds`` 内复用上次结果，改配置/轮换 Key 后最多等这么久生效。
    """

    def __init__(
        self,
        session_factory=None,
        *,
        env: Mapping[str, str] | None = None,
        refresh_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._session_factory = session_factory
        self._env = None if env is None else dict(env)
        self._refresh_seconds = max(0.0, float(refresh_seconds))
        self._clock = clock
        self._cached: ProxyConfig | None = None
        self._loaded_at: float | None = None
        self._lock = threading.Lock()

    def _env_config(self) -> ProxyConfig | None:
        source = os.environ if self._env is None else self._env
        try:
            return ProxyConfig.from_env(source)
        except ValueError:
            return None

    def _load(self) -> ProxyConfig | None:
        if self._session_factory is not None:
            try:
                from keeper.cloud.model_config import effective_model_config

                session = self._session_factory()
                try:
                    model_config = effective_model_config(session, env=self._env)
                finally:
                    session.close()
                built = _proxy_config_from_model_config(model_config, env=self._env)
                if built is not None:
                    return built
            except Exception:  # noqa: BLE001 - 数据库不可用时回落到环境变量
                pass
        return self._env_config()

    def current(self) -> ProxyConfig | None:
        with self._lock:
            now = self._clock()
            if (
                self._loaded_at is not None
                and self._refresh_seconds > 0
                and now - self._loaded_at < self._refresh_seconds
            ):
                return self._cached
            self._cached = self._load()
            self._loaded_at = now
            return self._cached

    def invalidate(self) -> None:
        with self._lock:
            self._loaded_at = None
            self._cached = None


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
    session_factory=None,
    config_loader: Callable[[], ProxyConfig | None] | None = None,
    refresh_seconds: float = 5.0,
    env: Mapping[str, str] | None = None,
) -> FastAPI:
    """构造应用。

    - 传入 ``config``：固定配置（测试 / 单测）。
    - 传入 ``config_loader``：每次请求调用它取当前配置。
    - 都不传：从 ``KEEPER_CLOUD_DATABASE_URL`` 连控制面库读配置（短缓存），
      读不到时回落 ``KEEPER_BASE_URL`` / ``KEEPER_API_KEY`` 等环境变量。
    """
    resolver: ProxyConfigResolver | None = None
    if config is None and config_loader is None:
        factory = session_factory
        if factory is None:
            database_url = (os.environ.get("KEEPER_CLOUD_DATABASE_URL") or "").strip()
            if database_url:
                try:
                    from keeper.cloud.db import (
                        create_db_engine,
                        create_session_factory,
                    )

                    engine = create_db_engine(database_url)
                    factory = create_session_factory(engine)
                except Exception:  # noqa: BLE001 - 缺驱动时仍可用环境变量运行
                    factory = None
        resolver = ProxyConfigResolver(
            factory, env=env, refresh_seconds=refresh_seconds
        )

    def _current_config() -> ProxyConfig | None:
        if config is not None:
            return config
        if config_loader is not None:
            return config_loader()
        assert resolver is not None
        return resolver.current()

    timeout = httpx.Timeout(connect=15.0, read=None, write=60.0, pool=None)
    app = FastAPI(title="keeper cloud llm proxy", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config_resolver = resolver
    client_factory: Callable[[], httpx.AsyncClient] = lambda: httpx.AsyncClient(
        timeout=timeout, transport=transport
    )

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.api_route("/{path:path}", methods=["POST"])
    async def forward(path: str, request: Request):
        cfg = await run_in_threadpool(_current_config)
        if cfg is None:
            return JSONResponse(
                {
                    "error": {
                        "type": "proxy_error",
                        "message": "model configuration is incomplete",
                    }
                },
                status_code=503,
            )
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


__all__ = [
    "DEFAULT_ALLOWED_PATHS",
    "ProxyConfig",
    "ProxyConfigResolver",
    "create_app",
]
