# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""P0-11: vendored project page MANIFEST matches the current tree."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = ROOT / "web" / "src" / "vendor" / "project-page"
MANIFEST_PATH = VENDOR_DIR / "MANIFEST.json"


def _load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_manifest_about_is_accurate() -> None:
    about = _load_manifest()["about"].lower()
    assert "sync_project_page.py" not in about
    assert "byte-identical" not in about
    assert "locally modified" in about


def test_manifest_covers_every_vendored_file_without_extras() -> None:
    manifest = _load_manifest()
    listed = [entry["path"] for entry in manifest["files"]]
    assert len(listed) == len(set(listed))
    actual = sorted(
        path.relative_to(VENDOR_DIR).as_posix()
        for path in VENDOR_DIR.rglob("*")
        if path.is_file() and path != MANIFEST_PATH
    )
    assert sorted(listed) == actual


def test_manifest_hashes_and_sizes_match_current_files() -> None:
    manifest = _load_manifest()
    for entry in manifest["files"]:
        path = VENDOR_DIR / entry["path"]
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry["path"]
        assert len(data) == entry["bytes"], entry["path"]
