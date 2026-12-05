# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""File browsing / editing inside a keeper project workspace.

Ported from upstream's ``agent_os/api/routes/files_v2.py`` with keeper's own
project registry as the workspace source and no file-history, upload,
reveal or download routes (those remain stubs). Path containment — including
symlink-out and sibling-prefix escapes — is the reference implementation.
"""

import asyncio
import base64
import mimetypes
import os
import stat as stat_mod
import sys

from fastapi import APIRouter, FastAPI, HTTPException, Request
from pydantic import BaseModel

from keeper.projects import load_registry
from keeper.web.net_guard import require_local

router = APIRouter()

MAX_PREVIEW_BYTES = 512_000  # 500KB
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10MB
# Ceiling for handing a whole file to the client: the binary card's base64
# payload.
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50MB

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}

# HTML files are read as UTF-8 text but tagged ``type: "html"`` so the frontend
# can render them in a sandboxed iframe. ``.svg`` deliberately stays on the
# image branch above — it renders via a ``data:`` image URL, not the HTML path.
HTML_EXTENSIONS = {".html", ".htm"}

# Directories never worth walking for "recent files" / path resolution.
_SKIP_DIRS = {"node_modules", "__pycache__", "venv", "dist", "build"}

# A recent-files scan is a panel refresh, not a search engine. Cap the walk so
# a pathological workspace (a huge vendored tree outside the skip list) cannot
# hang the request.
RECENT_FILES_MAX = 50
RECENT_SCAN_MAX = 20_000
MAX_RESOLVE_MATCHES = 20
MAX_RESOLVE_SCAN = 50_000


class WriteFileRequest(BaseModel):
    path: str
    content: str


def _is_network_or_device_path(path: str) -> bool:
    """True for ``\\\\host\\share``, ``//host/share``, ``\\\\?\\…`` and ``\\\\.\\…``.

    Windows only (elsewhere ``//x`` is an ordinary absolute path and a
    backslash an ordinary character). Either slash counts in either position.
    """
    if sys.platform != "win32":
        return False
    return path.replace("/", "\\").startswith("\\\\")


def _workspace(project_id: str):
    project = load_registry().projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project.root


def _resolve_path(project_id: str, path: str):
    """Resolve a relative path within the project workspace.

    Returns (workspace, target) or raises HTTPException on error.
    """
    workspace = _workspace(project_id)

    # A UNC or device path is refused on its spelling, before any filesystem
    # call. On Windows ``realpath`` below opens the path, and for
    # ``\\host\share\x`` that is an SMB connection to `host` (a stall of tens
    # of seconds, and the user's credentials offered to that host). It could
    # never be inside the workspace anyway: joining an absolute path discards
    # the workspace.
    if _is_network_or_device_path(path):
        raise HTTPException(status_code=400, detail="Path outside workspace")
    target = os.path.normpath(os.path.join(str(workspace), path))

    # Path containment. Compare REALPATHS (symlinks fully resolved) so that
    # neither (a) a symlink planted inside the workspace that points OUT of it
    # nor (b) a sibling directory that merely shares the workspace's name
    # prefix (/a/proj vs /a/proj-evil) can slip past. The trailing os.sep
    # enforces a real path boundary; realpath is applied to BOTH sides so a
    # symlinked ancestor of the workspace itself stays consistent.
    real_ws = os.path.realpath(workspace)
    real_target = os.path.realpath(target)
    if real_target != real_ws and not real_target.startswith(real_ws + os.sep):
        raise HTTPException(status_code=400, detail="Path outside workspace")

    return workspace, target


def _list_files_sync(project_id: str, path: str):
    _workspace_root, target = _resolve_path(project_id, path)

    if not os.path.isdir(target):
        raise HTTPException(status_code=404, detail="Directory not found")

    entries = []
    for name in sorted(os.listdir(target)):
        full = os.path.join(target, name)
        if os.path.isdir(full):
            entries.append({"name": name, "type": "directory"})
        else:
            try:
                stat = os.stat(full)
                entries.append({
                    "name": name,
                    "type": "file",
                    "size": stat.st_size,
                    "modified_at": stat.st_mtime,
                })
            except OSError:
                entries.append({"name": name, "type": "file", "size": 0})
    return {"path": path, "entries": entries}


def _recent_files_sync(project_id: str):
    """The workspace's most recently modified files, newest first.

    keeper uses ripgrep with gitignore semantics; keeper has no rg, so this
    is a bounded walk that skips dot-paths, dependency/build directories and
    the memory tidy backups. Membership differs from a gitignore-aware scan,
    but the response shape and the "newest first" contract are the same.
    """
    workspace, _root = _resolve_path(project_id, "")

    found: list[tuple[float, str]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and d not in _SKIP_DIRS
        ]
        rel_dir = os.path.relpath(dirpath, workspace).replace(os.sep, "/")
        if rel_dir == "keeper":
            # Memory tidy backups are internal, potentially thousands of files.
            dirnames[:] = [d for d in dirnames if d != "backups"]

        for name in filenames:
            scanned += 1
            if scanned > RECENT_SCAN_MAX:
                break
            if name.startswith("."):
                continue
            full = os.path.join(dirpath, name)
            try:
                stat = os.lstat(full)
            except OSError:  # deleted or renamed since the listing
                continue
            if not stat_mod.S_ISREG(stat.st_mode):
                continue
            rel = os.path.relpath(full, workspace).replace(os.sep, "/")
            found.append((stat.st_mtime, rel))
        if scanned > RECENT_SCAN_MAX:
            break

    newest = sorted(found, key=lambda item: (-item[0], item[1]))[:RECENT_FILES_MAX]
    return {"files": [{"path": rel, "modified_at": mtime} for mtime, rel in newest]}


def _resolve_file_sync(project_id: str, path: str):
    workspace, target = _resolve_path(project_id, path)

    rel = path.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]

    # Exact hit — no walk needed; answer is the (normalized) path itself.
    if os.path.isfile(target):
        rel_exact = os.path.relpath(target, workspace).replace(os.sep, "/")
        return {"path": path, "matches": [rel_exact]}

    suffix_parts = [p for p in rel.split("/") if p]
    if not suffix_parts:
        return {"path": path, "matches": []}
    basename = suffix_parts[-1]

    matches: list[str] = []
    scanned = 0
    capped = False
    for dirpath, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and d not in _SKIP_DIRS
        ]
        for name in filenames:
            scanned += 1
            if scanned > MAX_RESOLVE_SCAN or len(matches) >= MAX_RESOLVE_MATCHES:
                capped = True
                break
            if name != basename:
                continue
            rel_file = os.path.relpath(
                os.path.join(dirpath, name), workspace
            ).replace(os.sep, "/")
            if rel_file.split("/")[-len(suffix_parts):] == suffix_parts:
                matches.append(rel_file)
        if capped:
            break

    return {"path": path, "matches": sorted(matches)}


def _read_text_capped(target: str) -> str:
    """The text / HTML preview body: at most ``MAX_PREVIEW_BYTES`` *bytes*.

    Reading in text mode counted characters, so a CJK-heavy file sent up to
    three times the cap. Read bytes instead and decode after the cut. When the
    cap lands inside a multibyte sequence, drop that partial tail (at most 3
    bytes); a decode error anywhere else is the caller's binary branch. Newlines
    fold like the old text-mode read did (``\r\n`` and ``\r`` → ``\n``).
    """
    with open(target, "rb") as f:
        data = f.read(MAX_PREVIEW_BYTES)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        cut_by_cap = len(data) == MAX_PREVIEW_BYTES
        incomplete_tail = (
            e.end == len(data)
            and len(data) - e.start <= 3
            and e.reason == "unexpected end of data"
        )
        if not (cut_by_cap and incomplete_tail):
            raise
        text = data[: e.start].decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _get_file_content_sync(
    project_id: str, path: str, document_preview: bool, if_revision: str | None
):
    _workspace_root, target = _resolve_path(project_id, path)

    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="File not found")

    stat = os.stat(target)
    size = stat.st_size
    revision = f"{stat.st_mtime_ns:x}-{stat.st_size:x}"

    # Conditional re-read: an unchanged file answers ~100 bytes without
    # opening the body, so the panel's silent refresh does not re-send it.
    if if_revision is not None and if_revision == revision:
        return {"path": path, "revision": revision, "unchanged": True}

    ext = os.path.splitext(target)[1].lower()
    mime_type = mimetypes.guess_type(target)[0] or "application/octet-stream"

    # Image files: return base64 encoded
    if ext in IMAGE_EXTENSIONS:
        try:
            with open(target, "rb") as f:
                data = f.read()
            content_b64 = base64.b64encode(data).decode("ascii")
        except OSError as e:
            raise HTTPException(status_code=400, detail=f"Cannot read file: {e}")
        return {
            "path": path,
            "content": content_b64,
            "type": "image",
            "mime": mime_type,
            "size": size,
            "revision": revision,
        }

    # HTML files: same UTF-8 read + preview cap as text, but tagged "html" so
    # the client renders them in a sandboxed iframe rather than as a <pre>.
    if ext in HTML_EXTENSIONS:
        try:
            content = _read_text_capped(target)
        except (UnicodeDecodeError, ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=f"Cannot read file: {e}")
        return {
            "path": path,
            "content": content,
            "type": "html",
            "mime": "text/html",
            "size": size,
            "revision": revision,
            "truncated": size > MAX_PREVIEW_BYTES,
        }

    # Try reading as text. ``document_preview`` is accepted for wire parity
    # with keeper, but keeper does not serve the document envelope yet: PDF /
    # Office files fall through to the binary branch below.
    try:
        content = _read_text_capped(target)
        truncated = size > MAX_PREVIEW_BYTES
        return {
            "path": path,
            "content": content,
            "type": "text",
            "size": size,
            "revision": revision,
            "truncated": truncated,
        }
    except (UnicodeDecodeError, ValueError):
        # Binary file (not text, not image) — include base64 when small enough.
        content_b64 = ""
        if size <= MAX_DOWNLOAD_BYTES:
            try:
                with open(target, "rb") as f:
                    content_b64 = base64.b64encode(f.read()).decode("ascii")
            except OSError:
                pass
        return {
            "path": path,
            "type": "binary",
            "mime": mime_type,
            "size": size,
            "revision": revision,
            "content": content_b64,
        }
    except OSError as e:
        raise HTTPException(status_code=400, detail=f"Cannot read file: {e}")


@router.get("/api/v2/projects/{project_id}/files")
async def list_files(project_id: str, path: str = ""):
    # listdir + a stat per entry off the event loop, which is also streaming
    # the running agent's output.
    return await asyncio.to_thread(_list_files_sync, project_id, path)


@router.get("/api/v2/projects/{project_id}/files/recent")
async def recent_files(project_id: str):
    return await asyncio.to_thread(_recent_files_sync, project_id)


@router.get("/api/v2/projects/{project_id}/files/resolve")
async def resolve_file(project_id: str, path: str):
    """Resolve an abbreviated workspace path to full workspace-relative paths.

    Agents abbreviate paths in chat replies, so a click on such a chip 404s.
    This endpoint returns every workspace file whose relative path ends with
    the requested path on a whole-segment boundary.
    """
    return await asyncio.to_thread(_resolve_file_sync, project_id, path)


@router.get("/api/v2/projects/{project_id}/files/content")
async def get_file_content(
    project_id: str,
    path: str,
    document_preview: bool = False,
    if_revision: str | None = None,
):
    return await asyncio.to_thread(
        _get_file_content_sync, project_id, path, document_preview, if_revision
    )


@router.put("/api/v2/projects/{project_id}/files/content")
async def write_file_content(project_id: str, req: WriteFileRequest, request: Request):
    """Overwrite an EXISTING text file with new UTF-8 content (last-write-wins).

    Edit-only — a missing target is a 404, never a create. Image extensions are
    refused (415). Content is capped at ``MAX_UPLOAD_BYTES`` (413). Containment
    (incl. symlink-out and sibling-prefix escapes) is enforced by
    ``_resolve_path`` via realpath.
    """
    require_local(request)
    _workspace_root, target = _resolve_path(project_id, req.path)
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(target)[1].lower()
    if ext in IMAGE_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Not an editable text file")
    data = req.content.encode("utf-8")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Content too large")
    try:
        with open(target, "w", encoding="utf-8", newline="") as f:
            f.write(req.content)
    except OSError as e:
        raise HTTPException(status_code=400, detail=f"Cannot write file: {e}")
    return {"path": req.path, "size": len(data)}


def register_file_routes(app: FastAPI) -> None:
    """Attach the real file routes (before the remaining 501 stubs)."""
    app.include_router(router)
