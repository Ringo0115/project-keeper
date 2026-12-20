# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Workspace file listing: internal sandbox folders never show up."""

from __future__ import annotations

from pathlib import Path

from keeper.projects import register_project
from keeper.web.files import _list_files_sync


def test_keeper_tmp_is_hidden_from_the_file_listing(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / ".keeper-tmp").mkdir()
    (root / "notes.txt").write_text("hello\n", encoding="utf-8")
    register_project(root, project_id="p1")

    payload = _list_files_sync("p1", "")

    names = {entry["name"] for entry in payload["entries"]}
    assert "notes.txt" in names
    assert ".keeper-tmp" not in names
