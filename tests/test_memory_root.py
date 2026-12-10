# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Project-level Layer-1 directory override (``memory_root``).

A project whose workspace is itself named ``keeper/`` (the keeper repo) would
otherwise write memory into its source tree. ``projects.json`` may pin the
Layer-1 directory to an absolute folder; everything that touches Layer-1
memory — tool paths, tidy backups, project skills, worker guards — must follow.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from keeper.dispatch import _inside_memory
from keeper.memory import (
    layer1_dir,
    memory_path,
    read_memory_text,
)
from keeper.projects import (
    RegistryError,
    load_registry,
    register_project,
    set_project,
)
from keeper.skills import project_skills_dir
from keeper.tidy import _record_path, backup_memory
from keeper.tools.tidy_memory import resolve_memory_path
from keeper.web.context import _relative_memory_path


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def test_default_layer1_dir_is_inside_the_workspace(tmp_path: Path):
    root = _root(tmp_path)
    assert layer1_dir(root) == root.resolve() / "keeper"
    assert memory_path(root, "DECISIONS.md") == (
        root.resolve() / "keeper" / "DECISIONS.md"
    )
    # Internal state never follows the override.
    assert memory_path(root, "locks") == (
        root.resolve() / ".agent" / "memory" / "locks"
    )


def test_configured_memory_root_redirects_every_layer1_path(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    assert layer1_dir(root) == pinned.resolve()
    assert memory_path(root, "DECISIONS.md") == pinned.resolve() / "DECISIONS.md"
    assert memory_path(root, "DECISIONS_ARCHIVE.md") == (
        pinned.resolve() / "DECISIONS_ARCHIVE.md"
    )
    # Internal state still lives in the workspace.
    assert memory_path(root, "locks") == (
        root.resolve() / ".agent" / "memory" / "locks"
    )


def test_reads_come_from_the_configured_root(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    pinned.mkdir()
    (pinned / "DECISIONS.md").write_text(
        "- pinned decision\n", encoding="utf-8", newline="\n"
    )
    (root / ".agent" / "memory").mkdir(parents=True)
    (root / ".agent" / "memory" / "DECISIONS.md").write_text(
        "- legacy decision\n", encoding="utf-8", newline="\n"
    )
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    assert read_memory_text(root, "DECISIONS.md") == "- pinned decision\n"


def test_backup_memory_follows_the_override(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    pinned.mkdir()
    (pinned / "DECISIONS.md").write_text("- decision\n", encoding="utf-8")
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    result = backup_memory(root)

    assert result.failed is False
    assert result.copied == 1
    assert result.path is not None
    assert result.path.parent == pinned.resolve() / "backups"
    assert (result.path / "DECISIONS.md").read_text(encoding="utf-8") == "- decision\n"


def test_memory_tool_paths_follow_the_override(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    assert resolve_memory_path(root, "keeper/DECISIONS.md") == (
        pinned.resolve() / "DECISIONS.md"
    )
    assert _record_path(root, "keeper/DECISIONS.md") == (
        pinned.resolve() / "DECISIONS.md"
    )


def test_project_skills_follow_the_override(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    assert Path(project_skills_dir(root)) == pinned.resolve() / "skills"


def test_workers_are_blocked_from_the_configured_memory(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    assert _inside_memory((pinned / "DECISIONS.md").resolve(), root)
    # The workspace's own keeper/ folder is ordinary source again.
    assert not _inside_memory((root / "keeper" / "prompts.py").resolve(), root)


def test_web_memory_path_falls_back_to_absolute(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    rendered = _relative_memory_path(root, "DECISIONS.md")
    assert Path(rendered) == pinned.resolve() / "DECISIONS.md"


def test_set_project_can_pin_and_clear_memory_root(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w")

    set_project("w", memory_root=str(pinned))
    assert load_registry().projects["w"].memory_root == str(pinned)
    assert layer1_dir(root) == pinned.resolve()

    set_project("w", memory_root=None)
    assert load_registry().projects["w"].memory_root is None
    assert layer1_dir(root) == root.resolve() / "keeper"


def test_memory_root_must_be_absolute(tmp_path: Path):
    root = _root(tmp_path)
    with pytest.raises(RegistryError):
        register_project(root, project_id="w", name="w", memory_root="relative/memory")
    register_project(root, project_id="w", name="w")
    with pytest.raises(RegistryError):
        set_project("w", memory_root="relative/memory")


def test_override_survives_a_registry_round_trip(tmp_path: Path):
    root = _root(tmp_path)
    pinned = tmp_path / "memory"
    register_project(root, project_id="w", name="w", memory_root=str(pinned))

    reloaded = load_registry().projects["w"]
    assert reloaded.memory_root == str(pinned)
    assert reloaded.to_dict()["memory_root"] == str(pinned)
