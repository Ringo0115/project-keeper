# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The Quick Tasks project: a project-like home for sessions with no project.

The web UI treats it exactly like any other project — same project page,
session list, New session, chat and settings — except that no project memory
is injected into its runs. Its workspace comes from the global setting
``scratch_workspace`` (Settings → 无项目工作目录); when that is empty it uses
``keeper_home() / "scratch"``.

It is registered in ``projects.json`` like every other project so every
project-scoped route (sessions, chat, queue, files, settings) works without
special cases. The registry entry carries ``is_scratch: true``, which is also
what the UI uses to keep it out of the Project workspace list.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from keeper.projects import (
    DEFAULT_WORKER,
    Project,
    RegistryError,
    load_registry,
    save_registry,
)
from keeper.web.settings_store import load_ui_settings

logger = logging.getLogger(__name__)

# A project id that the registry's PROJECT_ID_RE accepts but a folder-derived
# id is extremely unlikely to become. The id is cosmetic: the UI renders the
# localized name from ``is_scratch``.
SCRATCH_PROJECT_ID = "quick-tasks"
SCRATCH_PROJECT_NAME = "Quick Tasks"

_lock = threading.Lock()


def default_scratch_workspace() -> Path:
    """The workspace used when the global setting is empty: ``~/.keeper/scratch``."""
    from keeper.projects import keeper_home

    return keeper_home() / "scratch"


def configured_scratch_workspace() -> Path:
    """The effective no-project workspace, expanded and resolved."""
    stored = load_ui_settings().get("scratch_workspace") or ""
    raw = stored.strip() if isinstance(stored, str) else ""
    root = Path(raw).expanduser() if raw else default_scratch_workspace()
    return root.expanduser().resolve()


def _scratch_project(root: Path, project_id: str) -> Project:
    return Project(
        id=project_id,
        name=SCRATCH_PROJECT_NAME,
        root=root,
        workers=(DEFAULT_WORKER,),
        default_worker=DEFAULT_WORKER,
        instructions="",
        card_id=None,
        is_scratch=True,
    )


def ensure_scratch_project() -> Project:
    """Create or refresh the registered Quick Tasks project and return it.

    Repairs the workspace root when the global setting changed and picks a
    free project id if ``quick-tasks`` is already taken by a real project. A
    broken registry raises ``RegistryError`` — callers must not overwrite it.
    """
    root = configured_scratch_workspace()
    root.mkdir(parents=True, exist_ok=True)
    with _lock:
        registry = load_registry()
        existing = next(
            (project for project in registry.projects.values() if project.is_scratch),
            None,
        )
        if existing is not None:
            if existing.root.resolve() == root:
                return existing
            updated = Project(
                id=existing.id,
                name=existing.name,
                root=root,
                workers=existing.workers,
                default_worker=existing.default_worker,
                instructions=existing.instructions,
                card_id=existing.card_id,
                is_scratch=True,
                enabled_connectors=existing.enabled_connectors,
            )
            registry.projects[updated.id] = updated
            save_registry(registry)
            return updated

        project_id = SCRATCH_PROJECT_ID
        suffix = 2
        while project_id in registry.projects:
            project_id = f"{SCRATCH_PROJECT_ID}-{suffix}"
            suffix += 1
        project = _scratch_project(root, project_id)
        registry.projects[project.id] = project
        save_registry(registry)
        return project


def scratch_project_or_none() -> Project | None:
    """The registered Quick Tasks project, if it exists (no create, no write)."""
    try:
        registry = load_registry()
    except RegistryError:
        return None
    return next(
        (project for project in registry.projects.values() if project.is_scratch),
        None,
    )
