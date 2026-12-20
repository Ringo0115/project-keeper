# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""File browsing / editing inside a keeper project workspace.

Ported from upstream's ``agent_os/api/routes/files_v2.py`` with keeper's own
project registry as the workspace source. Listing, content read/write, recent,
resolve, upload, reveal and open-in-browser are real; file-history and download
remain stubs. Path containment — including symlink-out and sibling-prefix
escapes — is the reference implementation.
"""

import asyncio
import base64
import ipaddress
import mimetypes
import ntpath
import os
import stat as stat_mod
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request, UploadFile
from pydantic import BaseModel

from keeper.projects import load_registry
from keeper.subprocess_flags import hidden_window_kwargs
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


class RevealRequest(BaseModel):
    path: str


def _note_user_write(workspace, rel: str) -> None:
    """Tell file history a human saved this path, so it is not misattributed
    to an agent turn that happens to be running. Best-effort: history is
    optional (disabled in tests, absent before the service starts)."""
    try:
        from keeper.history import active as history_active

        service = history_active()
        if service is not None:
            service.note_user_write(Path(workspace), rel)
    except Exception:  # noqa: BLE001
        pass


def _is_network_or_device_path(path: str) -> bool:
    """True for ``\\\\host\\share``, ``//host/share``, ``\\\\?\\…`` and ``\\\\.\\…``.

    Windows only (elsewhere ``//x`` is an ordinary absolute path and a
    backslash an ordinary character). Either slash counts in either position.
    """
    if sys.platform != "win32":
        return False
    return path.replace("/", "\\").startswith("\\\\")


def _workspace(project_id: str, session_id: str | None = None):
    """The folder a session's files live in: its worktree when it has one
    that still exists, else the project folder."""
    project = load_registry().projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if session_id:
        from keeper.session import (
            SESSIONS_DIR,
            _normalise_session_id,
            read_session_meta,
        )

        normalised = _normalise_session_id(session_id)
        if normalised:
            path = Path(project.root).resolve() / SESSIONS_DIR / f"{normalised}.jsonl"
            worktree = read_session_meta(path).get("worktree")
            candidate = (
                worktree.get("path") if isinstance(worktree, dict) else None
            )
            if isinstance(candidate, str) and os.path.isdir(candidate):
                return Path(candidate)
    return project.root


def _resolve_path(project_id: str, path: str, session_id: str | None = None):
    """Resolve a relative path within the session's workspace.

    Returns (workspace, target) or raises HTTPException on error.
    """
    workspace = _workspace(project_id, session_id)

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


def _list_files_sync(
    project_id: str, path: str, session_id: str | None = None
):
    _workspace_root, target = _resolve_path(project_id, path, session_id)

    if not os.path.isdir(target):
        raise HTTPException(status_code=404, detail="Directory not found")

    entries = []
    for name in sorted(os.listdir(target)):
        # The Windows sandbox's TEMP folder: internal, never a user file.
        if name == ".keeper-tmp":
            continue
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


def _recent_files_sync(project_id: str, session_id: str | None = None):
    """The workspace's most recently modified files, newest first.

    keeper uses ripgrep with gitignore semantics; keeper has no rg, so this
    is a bounded walk that skips dot-paths, dependency/build directories and
    the memory tidy backups. Membership differs from a gitignore-aware scan,
    but the response shape and the "newest first" contract are the same.
    """
    workspace, _root = _resolve_path(project_id, "", session_id)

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


def _resolve_file_sync(
    project_id: str, path: str, session_id: str | None = None
):
    workspace, target = _resolve_path(project_id, path, session_id)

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
    project_id: str,
    path: str,
    document_preview: bool,
    if_revision: str | None,
    session_id: str | None = None,
):
    _workspace_root, target = _resolve_path(project_id, path, session_id)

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


# ---- Upload (the phone's way in; also chat-composer attachments) ----


def _upload_destination(
    project_id: str,
    path: str,
    filename: str | None,
    session_id: str | None = None,
):
    """Resolve the upload directory and a safe destination filename."""
    workspace, target_dir = _resolve_path(
        project_id, path.strip("/"), session_id)
    safe_name = os.path.basename(filename or "upload") or "upload"
    dest = os.path.join(target_dir, safe_name)
    # A pre-planted symlink at the destination must not redirect the write
    # outside the workspace (same escape class as the editable-file write).
    real_ws = os.path.realpath(workspace)
    real_dest = os.path.realpath(dest)
    if real_dest != real_ws and not real_dest.startswith(real_ws + os.sep):
        raise HTTPException(status_code=400, detail="Path outside workspace")
    return target_dir, dest, safe_name


@router.post("/api/v2/projects/{project_id}/files/upload")
async def upload_file(
    project_id: str,
    file: UploadFile,
    path: str = "/uploads/",
    session_id: str | None = None,
):
    """Write one uploaded file into the workspace (10 MB cap).

    ``notify`` (the composer's ``?notify=false``) is accepted and ignored:
    keeper has no upload-driven queue notification, and attaching a file to a
    message delivers it inline anyway.
    """
    target_dir, dest, safe_name = await asyncio.to_thread(
        _upload_destination, project_id, path, file.filename, session_id,
    )
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 10MB)")

    def _write() -> None:
        os.makedirs(target_dir, exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(data)

    try:
        await asyncio.to_thread(_write)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Cannot write file: {exc}")

    rel_dir = path.strip("/")
    rel_path = f"{rel_dir}/{safe_name}" if rel_dir else safe_name
    _note_user_write(_workspace(project_id, session_id), rel_path)
    return {"path": rel_path, "size": len(data)}


# ---- Reveal in Finder / Show in File Explorer (spec 093) ----

_REVEAL_PLATFORMS = ("darwin", "win32")


def _reveal_argv(target: str, is_root: bool, platform: str) -> list[str] | str | None:
    """The command that shows ``target`` in the OS file manager.

    A file or directory is revealed SELECTED in its parent folder; the
    workspace root is opened itself. ``None`` means the Windows root, which
    goes through ``os.startfile``. ``target`` is absolute, so it can never be
    mistaken for an option.
    """
    if platform == "darwin":
        return ["open", target] if is_root else ["open", "-R", target]
    if platform == "win32":
        # `/select,` splits its argument on commas; a raw command line keeps
        # Explorer from quoting the whole `/select,<path>` when it has spaces.
        return None if is_root else f'explorer /select,"{target}"'
    raise ValueError(f"reveal is not supported on {platform}")


def _spawn_reveal(target: str, is_root: bool, platform: str) -> None:
    """Hand ``target`` to the file manager. Blocking; run it off the loop."""
    argv = _reveal_argv(target, is_root, platform)
    if argv is None:
        startfile = getattr(os, "startfile", None)  # Windows-only attribute
        if startfile is None:
            raise OSError("os.startfile is unavailable")
        startfile(target)
        return
    result = subprocess.run(
        argv,
        check=False,
        timeout=10,
        capture_output=True,
        **hidden_window_kwargs(),
    )
    # explorer.exe exits 1 even when the window opened, so its code means
    # nothing. `open` does report failures; the reveal is best-effort.
    if platform == "darwin" and result.returncode != 0:
        raise OSError(
            f"open exited {result.returncode}: "
            + (result.stderr or b"").decode("utf-8", "replace").strip()
        )


def _via_relay(request: Request) -> bool:
    """A relayed request, whatever the header's case, padding or repetition."""
    return any(
        part.strip().lower() == "true"
        for value in request.headers.getlist("x-via-relay")
        for part in value.split(",")
    )


def _is_loopback_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _origin_is_local(request: Request) -> bool:
    """Whether the page that sent this request is this machine's UI.

    keeper answers CORS with ``*``, so a foreign page the user merely visits
    could POST here. Only no ``Origin``, a loopback origin, or the request's
    own Host is accepted. (Tailscale-served phones are a foreign origin and
    are refused for open-in-browser — the browser would open on the desktop.)
    """
    origins = request.headers.getlist("origin")
    if not origins:
        return True
    own_host = request.headers.get("host", "").strip().lower()
    for origin in origins:
        try:
            parts = urlsplit(origin.strip())
            host, port = parts.hostname, parts.port
        except ValueError:
            return False
        if parts.scheme not in ("http", "https") or not host:
            return False
        if _is_loopback_host(host):
            continue
        default = 443 if parts.scheme == "https" else 80
        if own_host and own_host in (
            parts.netloc.lower(), f"{host}:{port or default}",
        ):
            continue
        return False
    return True


@router.post("/api/v2/projects/{project_id}/files/reveal")
async def reveal_path(
    project_id: str,
    req: RevealRequest,
    request: Request,
    session_id: str | None = None,
):
    """Show a workspace file or folder in Finder / File Explorer."""
    if _via_relay(request):
        raise HTTPException(
            status_code=403,
            detail="Reveal is only available on the computer running keeper",
        )
    workspace, target = _resolve_path(project_id, req.path, session_id)
    if not os.path.exists(target):
        raise HTTPException(status_code=404, detail="Path not found")
    platform = sys.platform
    if platform not in _REVEAL_PLATFORMS:
        raise HTTPException(status_code=501, detail="Reveal not supported on this platform")
    is_root = os.path.realpath(target) == os.path.realpath(workspace)
    try:
        await asyncio.to_thread(_spawn_reveal, target, is_root, platform)
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(status_code=500, detail="Could not open the file manager")
    return {"revealed": True, "path": req.path}


# ---- Open an HTML file in the browser (next to Reveal) ----


def _is_html_name(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in HTML_EXTENSIONS


def _open_in_browser_argv(target: str, platform: str) -> list[str] | None:
    """The command that opens an HTML ``target`` in the default browser."""
    if platform == "darwin":
        return ["open", target]
    if platform == "win32":
        return None
    raise ValueError(f"open in browser is not supported on {platform}")


def _spawn_open_in_browser(target: str, platform: str) -> None:
    """Open ``target`` in the browser. Blocking; run it off the loop."""
    argv = _open_in_browser_argv(target, platform)
    if argv is None:
        startfile = getattr(os, "startfile", None)  # Windows-only attribute
        if startfile is None:
            raise OSError("os.startfile is unavailable")
        startfile(target)
        return
    result = subprocess.run(
        argv,
        check=False,
        timeout=10,
        capture_output=True,
        **hidden_window_kwargs(),
    )
    if result.returncode != 0:
        raise OSError(
            f"open exited {result.returncode}: "
            + (result.stderr or b"").decode("utf-8", "replace").strip()
        )


def _html_target_or_refuse(
    project_id: str, path: str, session_id: str | None = None
) -> str:
    """The absolute path of the workspace HTML file to open, or a 4xx."""
    _workspace, target = _resolve_path(project_id, path, session_id)
    # An NTFS alternate data stream (``run.bat:.html``) is a regular file
    # whose name ends in ``.html`` as far as the checks below can tell.
    if sys.platform == "win32" and ":" in ntpath.splitdrive(path)[1]:
        raise HTTPException(status_code=400, detail="Only HTML files open in the browser")
    if not os.path.exists(target):
        raise HTTPException(status_code=404, detail="Path not found")
    if not (
        os.path.isfile(target)
        and _is_html_name(target)
        and _is_html_name(os.path.realpath(target))
    ):
        raise HTTPException(status_code=400, detail="Only HTML files open in the browser")
    return target


@router.post("/api/v2/projects/{project_id}/files/open-in-browser")
async def open_in_browser(
    project_id: str,
    req: RevealRequest,
    request: Request,
    session_id: str | None = None,
):
    """Open a workspace ``.html`` / ``.htm`` file in the browser."""
    if _via_relay(request):
        raise HTTPException(
            status_code=403,
            detail="Open in browser is only available on the computer running keeper",
        )
    if not _origin_is_local(request):
        raise HTTPException(
            status_code=403,
            detail="Open in browser is only available from the keeper window",
        )
    try:
        target = await asyncio.to_thread(
            _html_target_or_refuse, project_id, req.path, session_id)
    except (OSError, ValueError):
        raise HTTPException(status_code=400, detail="Path cannot be opened")
    platform = sys.platform
    if platform not in _REVEAL_PLATFORMS:
        raise HTTPException(
            status_code=501, detail="Open in browser not supported on this platform",
        )
    try:
        await asyncio.to_thread(_spawn_open_in_browser, target, platform)
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(status_code=500, detail="Could not open the browser")
    return {"opened": True, "path": req.path}


@router.get("/api/v2/projects/{project_id}/files")
async def list_files(
    project_id: str, path: str = "", session_id: str | None = None
):
    # listdir + a stat per entry off the event loop, which is also streaming
    # the running agent's output.
    return await asyncio.to_thread(
        _list_files_sync, project_id, path, session_id)


@router.get("/api/v2/projects/{project_id}/files/recent")
async def recent_files(project_id: str, session_id: str | None = None):
    return await asyncio.to_thread(_recent_files_sync, project_id, session_id)


@router.get("/api/v2/projects/{project_id}/files/resolve")
async def resolve_file(
    project_id: str, path: str, session_id: str | None = None
):
    """Resolve an abbreviated workspace path to full workspace-relative paths.

    Agents abbreviate paths in chat replies, so a click on such a chip 404s.
    This endpoint returns every workspace file whose relative path ends with
    the requested path on a whole-segment boundary.
    """
    return await asyncio.to_thread(
        _resolve_file_sync, project_id, path, session_id)


@router.get("/api/v2/projects/{project_id}/files/content")
async def get_file_content(
    project_id: str,
    path: str,
    document_preview: bool = False,
    if_revision: str | None = None,
    session_id: str | None = None,
):
    return await asyncio.to_thread(
        _get_file_content_sync,
        project_id, path, document_preview, if_revision, session_id,
    )


@router.put("/api/v2/projects/{project_id}/files/content")
async def write_file_content(
    project_id: str,
    req: WriteFileRequest,
    request: Request,
    session_id: str | None = None,
):
    """Overwrite an EXISTING text file with new UTF-8 content (last-write-wins).

    Edit-only — a missing target is a 404, never a create. Image extensions are
    refused (415). Content is capped at ``MAX_UPLOAD_BYTES`` (413). Containment
    (incl. symlink-out and sibling-prefix escapes) is enforced by
    ``_resolve_path`` via realpath.
    """
    require_local(request)
    _workspace_root, target = _resolve_path(project_id, req.path, session_id)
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
    _note_user_write(_workspace_root, req.path)
    return {"path": req.path, "size": len(data)}


def register_file_routes(app: FastAPI) -> None:
    """Attach the real file routes (before the remaining 501 stubs)."""
    app.include_router(router)
