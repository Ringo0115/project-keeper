# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Loopback-only guard for keeper's write endpoints.

The daemon binds ``127.0.0.1``. Remote phones arrive through Tailscale
(``tailscale serve`` proxies to loopback), so their requests look local and
keep full write access; nothing on the LAN can reach the port directly.
"""

from fastapi import HTTPException, Request

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def require_local(request: Request) -> None:
    """Raise 403 unless the request came from this machine."""
    host = request.client.host if request.client else ""
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="Local access only")
