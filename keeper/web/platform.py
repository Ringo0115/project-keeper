# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Folder browsing for the New Project workspace picker.

keeper has no sandbox provider, so unlike keeper's ``platform.py`` this
module serves only the three routes the picker needs: browse, folder
shortcuts and "New folder". Sandbox setup/grant/revoke stay as 501 stubs.
"""

import platform as platform_mod
import string
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request
from pydantic import BaseModel

from keeper.web.net_guard import require_local

router = APIRouter()

# ---- Folder-name validation (New Project workspace picker's "New folder") ----
#
# Enforced on ALL platforms, not just Windows: a folder created here may later
# sync to or be shared with a Windows machine, so names must stay valid there
# regardless of which OS the daemon happens to run on.

_INVALID_NAME_CHARS = '<>:"/\\|?*'
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
# ~240 leaves headroom under Windows' ~260-char MAX_PATH for the rest of a
# real filesystem path (drive letter, parent segments) built on top of this.
_MAX_FOLDER_PATH_LENGTH = 240


class MkdirRequest(BaseModel):
    parent: str
    name: str


def _validate_folder_name(name: str) -> Optional[str]:
    """Return None if `name` is a valid cross-platform folder name, else a
    user-legible reason string."""
    if not name or not name.strip():
        return "Folder name cannot be empty"
    if name != name.strip():
        return "Folder name cannot start or end with a space"
    if name.startswith('.') or name.endswith('.'):
        return "Folder name cannot start or end with a dot"
    for ch in name:
        if ch in _INVALID_NAME_CHARS or ord(ch) < 0x20:
            return f'Folder name cannot contain any of: {_INVALID_NAME_CHARS}'
    stem = name.split('.', 1)[0].upper()
    if stem in _RESERVED_NAMES:
        return f'"{name}" is a reserved name on Windows'
    return None


def _available_folders() -> list[dict]:
    """Home / Desktop / Documents / Downloads, the shortcuts the picker shows.

    Only existing directories are returned; keeper runs unsandboxed, so every
    one is accessible (``accessible`` / ``access_note`` are kept for shape
    parity with keeper's FolderInfo).
    """
    home = Path.home()
    candidates = (
        ("Home", home),
        ("Desktop", home / "Desktop"),
        ("Documents", home / "Documents"),
        ("Downloads", home / "Downloads"),
    )
    folders = []
    for display_name, path in candidates:
        try:
            if not path.is_dir():
                continue
        except OSError:
            continue
        folders.append({
            "path": str(path),
            "display_name": display_name,
            "accessible": True,
            "access_note": None,
        })
    return folders


@router.get("/api/v2/platform/folders")
async def platform_folders():
    return {"status": "ready", "folders": _available_folders()}


@router.get("/api/v2/platform/browse")
async def platform_browse(path: Optional[str] = None):
    """List subdirectories of a given path for the folder picker UI."""
    home = Path.home()
    target = Path(path) if path else home

    # On Windows, "/" is not a real directory — list available drives instead
    if platform_mod.system() == "Windows" and path == "/":
        drives = []
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                drives.append({
                    "name": f"{letter}:",
                    "path": str(drive),
                    "has_children": True,
                })
        return {
            "path": "/",
            "parent": None,
            "display_name": "This PC",
            "entries": drives,
        }

    try:
        exists = target.exists()
    except OSError:
        exists = False
    if not exists:
        raise HTTPException(status_code=404, detail="Path not found")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory")

    entries = []
    try:
        for item in sorted(target.iterdir()):
            if item.is_dir() and not item.name.startswith('.'):
                try:
                    has_children = any(
                        c.is_dir() for c in item.iterdir()
                        if not c.name.startswith('.')
                    )
                except PermissionError:
                    has_children = False
                except OSError:
                    has_children = False
                entries.append({
                    "name": item.name,
                    "path": str(item),
                    "has_children": has_children,
                })
    except PermissionError:
        pass

    resolved = target.resolve()
    parent = str(resolved.parent) if resolved.parent != resolved else None

    return {
        "path": str(target),
        "parent": parent,
        "display_name": target.name or str(target),
        "entries": entries,
    }


@router.post("/api/v2/platform/mkdir")
async def platform_mkdir(req: MkdirRequest, request: Request):
    """Create a single leaf folder inside an existing parent, for the New
    Project workspace picker's "New folder" affordance.

    Creates ONLY the leaf (`Path.mkdir()`, never `parents=True`) so a typo'd
    parent path fails loudly (400) instead of materializing a deep wrong tree.

    `parent` must be absolute. The picker always sends an absolute path (every
    value it holds comes from /browse or /folders, both absolute), so a
    relative one is a caller bug — and resolving it against the daemon's cwd
    would silently create the folder somewhere the user never chose.
    """
    require_local(request)
    invalid_reason = _validate_folder_name(req.name)
    if invalid_reason:
        raise HTTPException(status_code=400, detail=invalid_reason)

    parent = Path(req.parent)
    if not parent.is_absolute():
        raise HTTPException(status_code=400, detail="Parent path must be absolute")
    if not parent.is_dir():
        raise HTTPException(status_code=400, detail="Parent directory does not exist")

    new_path = parent / req.name
    if len(str(new_path)) > _MAX_FOLDER_PATH_LENGTH:
        raise HTTPException(status_code=400, detail="Resulting path is too long")

    if new_path.exists():
        raise HTTPException(status_code=409, detail="A folder with that name already exists")

    try:
        new_path.mkdir()
    except FileExistsError:
        raise HTTPException(status_code=409, detail="A folder with that name already exists")
    except PermissionError:
        raise HTTPException(
            status_code=403, detail="Permission denied creating this folder"
        )
    except OSError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return {"status": "ok", "path": str(new_path)}


def register_platform_routes(app: FastAPI) -> None:
    """Attach the real folder-picker routes (before the 501 stubs)."""
    app.include_router(router)
