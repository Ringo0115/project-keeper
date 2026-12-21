# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Loopback-only guard for keeper's write endpoints.

The daemon binds ``127.0.0.1``. Remote phones arrive through Tailscale
(``tailscale serve`` proxies to loopback), so their requests look local and
keep full write access; nothing on the LAN can reach the port directly.

The same module also hosts the browser-facing request guards: DNS-rebinding
protection via ``Host``, cross-site write protection via ``Origin`` and
simple-request rejection via ``Content-Type``. The HTTP middleware is pure
ASGI (no body buffering, no streaming changes) and the WebSocket handshake
checks reuse the same validators.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

# Tailscale MagicDNS names look like ``machine.tailnet-name.ts.net``. Require
# at least one label before ``ts.net`` and nothing after it; the bare apex
# ``ts.net`` and lookalikes such as ``evil.ts.net.attacker.com`` are rejected.
_TS_NET_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net$"
)
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_MULTIPART_PATHS = (
    re.compile(r"^/api/v2/projects/[^/]+/files/upload/?$"),
    re.compile(r"^/api/v2/projects/[^/]+/skills/?$"),
    re.compile(r"^/api/v2/skills/?$"),
    re.compile(r"^/api/v2/skills/from-project/?$"),
)


def require_local(request: Request) -> None:
    """Raise 403 unless the request came from this machine."""
    host = request.client.host if request.client else ""
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="Local access only")


def _testing_mode() -> bool:
    """pytest's ``TestClient`` uses ``Host: testserver``; never allow it in prod."""
    return "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules


def _parse_port(raw: str) -> int | None:
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    port = int(raw)
    if not (1 <= port <= 65535):
        return None
    return port


def _parse_host_header(value: str) -> tuple[str, int | None] | None:
    """``(host, port)`` from a ``Host`` header, or ``None`` if malformed."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or any(ch.isspace() for ch in value):
        return None
    if any(ch in value for ch in "/\\@?#"):
        return None
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return None
        inner = value[1:end]
        rest = value[end + 1:]
        if rest:
            if not rest.startswith(":"):
                return None
            port = _parse_port(rest[1:])
            if port is None:
                return None
        else:
            port = None
        try:
            addr = ipaddress.ip_address(inner)
        except ValueError:
            return None
        if not isinstance(addr, ipaddress.IPv6Address):
            return None
        return str(addr), port
    if value.count(":") > 1:
        # Unbracketed IPv6 literal; only a loopback address is acceptable and
        # a port cannot be attached without brackets.
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return None
        if not isinstance(addr, ipaddress.IPv6Address):
            return None
        return str(addr), None
    if ":" in value:
        host, raw_port = value.split(":", 1)
        port = _parse_port(raw_port)
        if port is None:
            return None
    else:
        host, port = value, None
    if not host or not host.isascii():
        return None
    return host.lower(), port


def _is_ip_loopback(value: str) -> bool:
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def is_allowed_host(value: str, *, testing: bool | None = None) -> bool:
    """Whether a ``Host`` header names loopback, a Tailscale host or testserver."""
    parsed = _parse_host_header(value)
    if parsed is None:
        return False
    host = parsed[0].rstrip(".")
    if not host:
        return False
    if host == "localhost" or _is_ip_loopback(host):
        return True
    if testing is None:
        testing = _testing_mode()
    if testing and host == "testserver":
        return True
    return bool(_TS_NET_RE.match(host))


def is_allowed_origin(value: str) -> bool:
    """Whether an ``Origin`` header is keeper's own loopback or Tailscale UI."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if (
        not text
        or text.lower() == "null"
        or "," in text
        or any(ch.isspace() for ch in text)
    ):
        return False
    try:
        parts = urlsplit(text)
        _ = parts.port  # raises ValueError on a malformed port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return False
    host = parts.hostname
    if not host:
        return False
    host = host.lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or _is_ip_loopback(host):
        return True
    return parts.scheme == "https" and bool(_TS_NET_RE.match(host))


def content_type_allowed(path: str, value: str) -> bool:
    """Only JSON bodies are accepted for writes; multipart only for uploads."""
    media = (value or "").split(";", 1)[0].strip().lower()
    if not media:
        return True
    if media == "application/json":
        return True
    if media == "multipart/form-data":
        path = path or ""
        return any(pattern.match(path) for pattern in _MULTIPART_PATHS)
    return False


def websocket_rejection(headers: Headers) -> str | None:
    """Why a WebSocket handshake must be refused, or ``None`` when allowed."""
    hosts = headers.getlist("host")
    if len(hosts) != 1 or not is_allowed_host(hosts[0]):
        return "Host not allowed"
    origins = headers.getlist("origin")
    if origins and (len(origins) != 1 or not is_allowed_origin(origins[0])):
        return "Origin not allowed"
    return None


def _http_rejection(scope: dict, headers: Headers) -> tuple[int, str] | None:
    hosts = headers.getlist("host")
    if len(hosts) != 1 or not is_allowed_host(hosts[0]):
        return 403, "Host not allowed"
    method = str(scope.get("method") or "").upper()
    if method not in _UNSAFE_METHODS:
        return None
    origins = headers.getlist("origin")
    if origins and (len(origins) != 1 or not is_allowed_origin(origins[0])):
        return 403, "Origin not allowed"
    content_types = headers.getlist("content-type")
    if content_types:
        if len(content_types) != 1 or not content_type_allowed(
            str(scope.get("path") or ""), content_types[0]
        ):
            return 415, "Content-Type must be application/json"
    return None


class WebSecurityMiddleware:
    """ASGI guard: Host on every request, Origin/Content-Type on writes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            headers = Headers(scope=scope)
            rejection = _http_rejection(scope, headers)
            if rejection is not None:
                status, detail = rejection
                response = JSONResponse({"detail": detail}, status_code=status)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
