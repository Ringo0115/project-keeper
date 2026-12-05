# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""SPA static file serving, ported from upstream's ``agent_os/api/app.py``."""

import os

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse


def _spa_request_path_is_plain(full_path: str) -> bool:
    """Pure string check of an SPA request path, run before any filesystem call.

    ``full_path`` is the percent-decoded path after the route's leading
    ``/``. Refuses absolute paths (a request ``//etc/passwd`` arrives as
    ``/etc/passwd``), UNC (``//host/share``, ``\\\\host``), any backslash,
    a drive letter or any colon in the first segment (``C:/Windows``,
    ``C:foo``), NUL, and any ``..`` segment. A segment made only of dots
    and spaces (``...``, ``.. ``) is refused too, because Windows strips
    trailing dots and spaces and would read it as ``..``. Deliberately
    independent of ``os.path`` so the Windows forms are refused (and
    testable) on every OS.
    """
    if "\x00" in full_path or "\\" in full_path:
        return False
    if full_path.startswith("/"):
        return False
    segments = full_path.split("/")
    if ":" in segments[0]:
        return False
    for seg in segments:
        if seg not in ("", ".") and not seg.strip(". "):
            return False
    return True


def _spa_contained_path(spa_dir: str, full_path: str) -> str | None:
    """Real path of ``full_path`` under ``spa_dir``, or ``None`` if it escapes.

    Mirrors the house containment rule in ``files_v2._resolve_path``:
    realpath BOTH sides (a symlink inside the folder pointing out, or a
    symlinked ancestor of the folder itself, stays consistent) and require
    the candidate to equal the root or start with root + separator (so a
    sibling sharing the name prefix, ``web`` vs ``web-evil``, is outside).
    """
    real_root = os.path.realpath(spa_dir)
    real_target = os.path.realpath(os.path.join(spa_dir, full_path))
    if real_target != real_root and not real_target.startswith(real_root + os.sep):
        return None
    return real_target


def attach_spa(app: FastAPI, spa_dir: str) -> None:
    """Register the SPA catch-all on ``app``.

    Must be called after every API route is registered — this is a catch-all.
    """
    _cached_index_html: str | None = None
    if os.path.isdir(spa_dir):
        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str):
            nonlocal _cached_index_html
            # Any-file-read guard: the packaged app listens on every
            # interface without auth. Text check first, so no filesystem
            # call (on Windows, a UNC probe leaks the user's credential
            # hash) ever sees a hostile path; then realpath containment.
            if not _spa_request_path_is_plain(full_path):
                return PlainTextResponse("Not Found", status_code=404)
            file_path = _spa_contained_path(spa_dir, full_path)
            if file_path is None:
                return PlainTextResponse("Not Found", status_code=404)
            if os.path.isfile(file_path):
                return FileResponse(file_path)
            # Serve index.html with injected __AGENT_OS_LOCAL__ flag
            if _cached_index_html is None:
                index_path = os.path.join(spa_dir, "index.html")
                with open(index_path, "r", encoding="utf-8") as f:
                    raw = f.read()
                _cached_index_html = raw.replace(
                    "<head>",
                    "<head><script>window.__AGENT_OS_LOCAL__=true;</script>",
                    1,
                )
            return HTMLResponse(_cached_index_html)