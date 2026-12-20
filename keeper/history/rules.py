# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""What file history tracks, and what it refuses to touch.

A workspace is the user's own tree, not a git repository keeper owns: the
watcher must not walk dependencies, build output or keeper's own runtime state.
The same rules gate restore, so a path denied here can never be written by a
rewind even if a stale version record names it.

Reference: Orbital spec 065 (structure only; keeper's own implementation).
"""

from __future__ import annotations

import os
from pathlib import PurePosixPath

# Directories skipped by name at any depth. Dot-paths are skipped separately.
DENIED_DIRS = frozenset({
    "node_modules",
    "__pycache__",
    "venv",
    ".venv",
    "dist",
    "build",
    "target",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".turbo",
    "coverage",
    "htmlcov",
    # Browser / Playwright profiles: caches and storage churn constantly and
    # would drown file history (one project's index reached 1.6 GB this way).
    "browser-data",
    "Cache",
    "Code Cache",
    "GPUCache",
    "ShaderCache",
    "DawnCache",
    "GrShaderCache",
    "GraphiteDawnCache",
})

# Suffixes that change too often to be useful (editor swap files, lock files,
# compiled artefacts). Versioning them would drown the real history.
DENIED_SUFFIXES = (
    ".pyc", ".pyo", ".pyd", ".so", ".dll", ".dylib", ".o", ".obj",
    ".tmp", ".temp", ".swp", ".swo", ".lock", ".log",
    ".part", ".crdownload", ".~",
)

# A file larger than this is not tracked at all: baselining it would copy the
# whole workspace, and rewinding a 500 MB blob is not what "undo a turn" means.
MAX_TRACK_BYTES = 2 * 1024 * 1024
# Reading a file that has no history yet (a restore target that was created
# outside the watcher) is bounded separately and more generously.
MAX_CREATE_BYTES = 10 * 1024 * 1024
# Per-project blob store ceiling. Prune keeps the newest versions.
STORE_CAP_BYTES = 512 * 1024 * 1024
PRUNE_TARGET_FRACTION = 0.7

# project memory files: recorded for visibility, never restored by file
# history — they carry a format header, archive/id invariants and a dedicated
# writer (keeper/memory.py). A rewind writes through that layer or not at all.
MEMORY_NAMES = frozenset({
    "PROJECT_STATE.md", "DECISIONS.md", "LESSONS.md", "INDEX.md",
    "PROJECT_STATE_ARCHIVE.md", "DECISIONS_ARCHIVE.md", "LESSONS_ARCHIVE.md",
})


def to_rel(path: str | os.PathLike[str]) -> str:
    """Workspace-relative POSIX path, no leading ``./`` or slash."""
    value = str(path).replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/")


def is_protected_memory(rel: str) -> bool:
    """True for keeper's own project-memory layer inside the workspace."""
    parts = PurePosixPath(to_rel(rel)).parts
    if len(parts) < 2 or parts[0] != "keeper":
        return False
    if parts[1] == "backups":
        return True
    return len(parts) == 2 and parts[1] in MEMORY_NAMES


def is_dot_path(rel: str) -> bool:
    return any(part.startswith(".") for part in PurePosixPath(rel).parts)


def is_denied(rel: str) -> bool:
    """Whether *rel* is outside the tracked surface."""
    rel = to_rel(rel)
    if not rel:
        return True
    if is_dot_path(rel):
        return True
    parts = PurePosixPath(rel).parts
    if any(part in DENIED_DIRS for part in parts):
        return True
    # Memory tidy backups are internal and potentially thousands of files.
    if len(parts) >= 2 and parts[0] == "keeper" and parts[1] == "backups":
        return True
    # Office/editor lock files: transient siblings of the real document.
    if parts and parts[-1].startswith("~$"):
        return True
    return rel.lower().endswith(DENIED_SUFFIXES)


def is_binary(data: bytes) -> bool:
    """A NUL in the first block, or bytes that are not UTF-8 text."""
    if b"\x00" in data[:8192]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def text_of(data: bytes | None) -> str | None:
    if data is None or is_binary(data):
        return None
    return data.decode("utf-8", "replace")


def too_large(size: int) -> bool:
    return size > MAX_TRACK_BYTES
