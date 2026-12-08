# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from pathlib import Path

import pytest

from keeper.tools.base import Tool, ToolResult
from keeper.tools.edit import EditTool
from keeper.tools.fs import ReadFileTool
from keeper.tools.glob import GlobTool
from keeper.tools.registry import Registry


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "README.md").write_text("# demo\n\nhello\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    return tmp_path


def test_read_file_ok(root: Path) -> None:
    result = ReadFileTool(root).execute({"path": "README.md"})
    assert result.ok
    assert "# demo" in result.content
    assert "hello" in result.content
    assert "lines 1-3 of 3" in result.content
    assert "    1\t# demo" in result.content


def test_read_file_missing(root: Path) -> None:
    result = ReadFileTool(root).execute({"path": "nope.md"})
    assert not result.ok
    assert result.content.startswith("ERROR:")
    assert "not found" in result.content


def test_read_file_escape_root(root: Path) -> None:
    result = ReadFileTool(root).execute({"path": "../outside.txt"})
    assert not result.ok
    assert "escapes project root" in result.content


def test_read_file_directory(root: Path) -> None:
    result = ReadFileTool(root).execute({"path": "src"})
    assert not result.ok
    assert "directory" in result.content


def test_read_file_binary(root: Path) -> None:
    (root / "bin.dat").write_bytes(b"\x00\x01\x02")
    result = ReadFileTool(root).execute({"path": "bin.dat"})
    assert not result.ok
    assert "binary" in result.content


def test_read_file_truncates(root: Path) -> None:
    (root / "long.txt").write_text(
        "\n".join(f"line {i}" for i in range(1, 301)), encoding="utf-8"
    )
    result = ReadFileTool(root).execute({"path": "long.txt", "max_lines": 10})
    assert result.ok
    assert "lines 1-10 of 300" in result.content
    assert "line 10" in result.content
    assert "line 11" not in result.content
    assert "truncated" in result.content
    assert "start_line=11" in result.content


def test_read_file_start_line(root: Path) -> None:
    (root / "long.txt").write_text(
        "\n".join(f"line {i}" for i in range(1, 301)), encoding="utf-8"
    )
    result = ReadFileTool(root).execute(
        {"path": "long.txt", "start_line": 100, "max_lines": 5}
    )
    assert result.ok
    assert "lines 100-104 of 300" in result.content


def test_read_file_requires_path(root: Path) -> None:
    result = ReadFileTool(root).execute({})
    assert not result.ok
    assert "path is required" in result.content


def test_registry_unknown_tool(root: Path) -> None:
    registry = Registry([ReadFileTool(root)])
    result = registry.dispatch("nope", {})
    assert not result.ok
    assert "unknown tool" in result.content


def test_registry_rejects_non_object_args(root: Path) -> None:
    registry = Registry([ReadFileTool(root)])
    result = registry.dispatch("read_file", ["README.md"])  # type: ignore[arg-type]
    assert not result.ok
    assert "JSON object" in result.content


class BoomTool(Tool):
    name = "boom"
    description = "always crashes"
    parameters = {"type": "object", "properties": {}}

    def execute(self, args: dict) -> ToolResult:
        raise RuntimeError("kaboom")


def test_registry_wraps_tool_crash() -> None:
    registry = Registry([BoomTool()])
    result = registry.dispatch("boom", {})
    assert not result.ok
    assert result.content.startswith("ERROR:")
    assert "kaboom" in result.content


# ---------- glob ----------


def test_glob_recursive(root: Path) -> None:
    (root / "pkg").mkdir()
    (root / "pkg" / "deep").mkdir()
    (root / "pkg" / "deep" / "mod.py").write_text("x\n", encoding="utf-8")
    (root / "pkg" / "top.py").write_text("x\n", encoding="utf-8")
    (root / "notes.txt").write_text("x\n", encoding="utf-8")

    result = GlobTool(root).execute({"pattern": "**/*.py"})
    assert result.ok
    assert "src/app.py" in result.content
    assert "pkg/top.py" in result.content
    assert "pkg/deep/mod.py" in result.content
    assert "notes.txt" not in result.content


def test_glob_single_level(root: Path) -> None:
    (root / "pkg").mkdir()
    (root / "pkg" / "top.py").write_text("x\n", encoding="utf-8")
    (root / "pkg" / "deep").mkdir()
    (root / "pkg" / "deep" / "mod.py").write_text("x\n", encoding="utf-8")

    result = GlobTool(root).execute({"pattern": "*.py", "path": "pkg"})
    assert result.ok
    assert "pkg/top.py" in result.content
    assert "mod.py" not in result.content


def test_glob_skips_ignored_dirs(root: Path) -> None:
    (root / "node_modules").mkdir()
    (root / "node_modules" / "lib.py").write_text("x\n", encoding="utf-8")
    (root / "dist").mkdir()
    (root / "dist" / "out.py").write_text("x\n", encoding="utf-8")

    result = GlobTool(root).execute({"pattern": "**/*.py"})
    assert result.ok
    assert "node_modules" not in result.content
    assert "dist/out.py" not in result.content


def test_glob_respects_gitignore(root: Path) -> None:
    (root / ".gitignore").write_text("generated/\n*.tmp\n", encoding="utf-8")
    (root / "generated").mkdir()
    (root / "generated" / "a.py").write_text("x\n", encoding="utf-8")
    (root / "scratch.tmp").write_text("x\n", encoding="utf-8")

    result = GlobTool(root).execute({"pattern": "**/*"})
    assert result.ok
    assert "generated" not in result.content
    assert "scratch.tmp" not in result.content


def test_glob_limits_results(root: Path) -> None:
    for index in range(5):
        (root / f"f{index}.py").write_text("x\n", encoding="utf-8")
    result = GlobTool(root).execute({"pattern": "*.py", "max_results": 2})
    assert result.ok
    assert result.content.startswith("2 file(s)")
    assert "[truncated: stopped at 2" in result.content


def test_glob_no_match(root: Path) -> None:
    result = GlobTool(root).execute({"pattern": "*.zzz"})
    assert result.ok
    assert "no files matching" in result.content


def test_glob_missing_path(root: Path) -> None:
    result = GlobTool(root).execute({"pattern": "*", "path": "nope"})
    assert not result.ok
    assert "not found" in result.content


def test_glob_escape_root(root: Path) -> None:
    result = GlobTool(root).execute({"pattern": "*", "path": ".."})
    assert not result.ok
    assert "escapes project root" in result.content


# ---------- edit ----------


def test_edit_replaces_unique_text(root: Path) -> None:
    (root / "app.py").write_text("hello\nworld\n", encoding="utf-8")
    result = EditTool(root).execute(
        {"path": "app.py", "old_string": "world", "new_string": "there"}
    )
    assert result.ok, result.content
    assert (root / "app.py").read_text(encoding="utf-8") == "hello\nthere\n"


def test_edit_missing_old_string(root: Path) -> None:
    result = EditTool(root).execute(
        {"path": "README.md", "old_string": "absent", "new_string": "x"}
    )
    assert not result.ok
    assert "not found" in result.content


def test_edit_requires_unique_without_replace_all(root: Path) -> None:
    (root / "dup.txt").write_text("x\nx\n", encoding="utf-8")
    result = EditTool(root).execute(
        {"path": "dup.txt", "old_string": "x", "new_string": "y"}
    )
    assert not result.ok
    assert "appears 2 times" in result.content


def test_edit_replace_all(root: Path) -> None:
    (root / "dup.txt").write_text("x\nx\n", encoding="utf-8")
    result = EditTool(root).execute(
        {
            "path": "dup.txt",
            "old_string": "x",
            "new_string": "y",
            "replace_all": True,
        }
    )
    assert result.ok, result.content
    assert (root / "dup.txt").read_text(encoding="utf-8") == "y\ny\n"


def test_edit_rejects_empty_old_string(root: Path) -> None:
    result = EditTool(root).execute(
        {"path": "README.md", "old_string": "", "new_string": "x"}
    )
    assert not result.ok
    assert "must not be empty" in result.content


def test_edit_rejects_protected_dir(root: Path) -> None:
    (root / "keeper").mkdir()
    (root / "keeper" / "PROJECT_STATE.md").write_text("old\n", encoding="utf-8")
    result = EditTool(root).execute(
        {"path": "keeper/PROJECT_STATE.md", "old_string": "old", "new_string": "new"}
    )
    assert not result.ok
    assert "refusing to write" in result.content


def test_edit_rejects_binary(root: Path) -> None:
    (root / "bin.dat").write_bytes(b"\x00old")
    result = EditTool(root).execute(
        {"path": "bin.dat", "old_string": "old", "new_string": "new"}
    )
    assert not result.ok
    assert "binary" in result.content


def test_edit_rejects_non_utf8(root: Path) -> None:
    (root / "latin.txt").write_bytes(b"\xff old")
    result = EditTool(root).execute(
        {"path": "latin.txt", "old_string": "old", "new_string": "new"}
    )
    assert not result.ok
    assert "UTF-8" in result.content


def test_edit_escape_root(root: Path) -> None:
    result = EditTool(root).execute(
        {"path": "../out.txt", "old_string": "x", "new_string": "y"}
    )
    assert not result.ok
    assert "escapes project root" in result.content


def test_edit_preserves_crlf(root: Path) -> None:
    (root / "crlf.txt").write_bytes(b"hello\r\nworld\r\n")
    result = EditTool(root).execute(
        {"path": "crlf.txt", "old_string": "world", "new_string": "there"}
    )
    assert result.ok, result.content
    assert (root / "crlf.txt").read_bytes() == b"hello\r\nthere\r\n"