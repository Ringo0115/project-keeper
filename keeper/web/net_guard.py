# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Loopback-only guard for keeper's write endpoints.

The daemon binds ``0.0.0.0`` so a phone on the same LAN can reach the SPA,
and keeper has no pairing/auth layer yet. Read endpoints are already exposed
by that choice; the routes that write to the user's disk (file saves, folder
creation) are kept to the desktop machine until pairing exists.
"""

from fastapi import HTTPException, Request

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def require_local(request: Request) -> None:
    """Raise 403 unless the request came from this machine."""
    host = request.client.host if request.client else ""
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="Local access only")
