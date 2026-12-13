# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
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


def _spa_looks_like_asset(full_path: str) -> bool:
    """Whether a missing path names a file rather than an SPA route.

    keeper's SPA has no URL router (routes live in React state), so a
    route-shaped path never carries an extension. Content-hashed bundles
    (``index-44kdx3-J.js``), stylesheets, fonts, icons and pdf.js workers
    all do — and ``/assets/`` is the bundler's own directory. Serving
    ``index.html`` for one of those makes the browser parse HTML as a
    module script and the page goes blank, which is exactly what a rebuild
    used to do to a running daemon: the new build deletes the old hashed
    file while the browser still asks for it.
    """
    segments = full_path.split("/")
    if segments[0] == "assets":
        return True
    last = segments[-1]
    return "." in last


def attach_spa(app: FastAPI, spa_dir: str) -> None:
    """Register the SPA catch-all on ``app``.

    Must be called after every API route is registered — this is a catch-all.
    """
    # (mtime_ns, size, injected html). Keyed on the file's identity rather
    # than cached forever: rebuilding the SPA while the daemon is running
    # replaces index.html, and the browser must get the new asset names.
    _index_cache: tuple[tuple[int, int], str] | None = None
    if os.path.isdir(spa_dir):
        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str):
            nonlocal _index_cache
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
            # A missing bundle/asset is a 404, never index.html: the module
            # MIME check would reject HTML and blank the whole page.
            if _spa_looks_like_asset(full_path):
                return PlainTextResponse("Not Found", status_code=404)
            # Serve index.html with injected __AGENT_OS_LOCAL__ flag, re-read
            # whenever the file changed (a fresh build has new hashed assets).
            index_path = os.path.join(spa_dir, "index.html")
            try:
                stat = os.stat(index_path)
            except OSError:
                return PlainTextResponse("Not Found", status_code=404)
            key = (stat.st_mtime_ns, stat.st_size)
            if _index_cache is None or _index_cache[0] != key:
                with open(index_path, "r", encoding="utf-8") as f:
                    raw = f.read()
                html = raw.replace(
                    "<head>",
                    "<head><script>window.__AGENT_OS_LOCAL__=true;</script>",
                    1,
                )
                _index_cache = (key, html)
            return HTMLResponse(_index_cache[1])