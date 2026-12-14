# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import os
from pathlib import Path

import pytest

from keeper.permissions import (
    DEFAULT_PERMISSION_MODE,
    EXTRA_WRITABLE_ROOTS_ENV,
    PermissionMode,
    allows_outside_workspace,
    allows_writes,
    extra_writable_roots,
    parse_permission_mode,
    permission_mode_from_env,
)
from keeper.tools.edit import EditTool
from keeper.tools.fs import (
    OUTSIDE_WRITE_GRANTED,
    WriteFileTool,
    granted_outside_write,
    resolve_path,
)


def test_default_is_workspace_write() -> None:
    assert DEFAULT_PERMISSION_MODE is PermissionMode.WORKSPACE_WRITE


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("read-only", PermissionMode.READ_ONLY),
        ("readonly", PermissionMode.READ_ONLY),
        ("workspace-write", PermissionMode.WORKSPACE_WRITE),
        ("workspace_write", PermissionMode.WORKSPACE_WRITE),
        ("full-access", PermissionMode.FULL_ACCESS),
        ("danger-full-access", PermissionMode.FULL_ACCESS),
        ("yolo", PermissionMode.FULL_ACCESS),
        (None, DEFAULT_PERMISSION_MODE),
        ("", DEFAULT_PERMISSION_MODE),
        ("nonsense", DEFAULT_PERMISSION_MODE),
    ],
)
def test_parse_permission_mode(raw, expected: PermissionMode) -> None:
    assert parse_permission_mode(raw) is expected


def test_permission_mode_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEEPER_PERMISSION_MODE", "full-access")
    assert permission_mode_from_env() is PermissionMode.FULL_ACCESS


def test_mode_capabilities() -> None:
    assert allows_writes(PermissionMode.READ_ONLY) is False
    assert allows_writes(PermissionMode.WORKSPACE_WRITE) is True
    assert allows_outside_workspace(PermissionMode.WORKSPACE_WRITE) is False
    assert allows_outside_workspace(PermissionMode.FULL_ACCESS) is True


def test_extra_writable_roots_only_for_workspace_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(EXTRA_WRITABLE_ROOTS_ENV, raising=False)
    roots = extra_writable_roots(PermissionMode.WORKSPACE_WRITE)
    assert roots  # 平台临时目录
    assert extra_writable_roots(PermissionMode.READ_ONLY) == ()
    assert extra_writable_roots(PermissionMode.FULL_ACCESS) == ()


def test_extra_writable_roots_reads_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    monkeypatch.setenv(
        EXTRA_WRITABLE_ROOTS_ENV, f"{first}{os.pathsep}{second}"
    )
    roots = extra_writable_roots(PermissionMode.WORKSPACE_WRITE)
    assert first.resolve() in roots
    assert second.resolve() in roots


def test_resolve_path_default_rejects_escape(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="escapes project root"):
        resolve_path(tmp_path, "../escape.txt")


def test_resolve_path_allows_extra_root(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-extra"
    outside.mkdir()
    path = resolve_path(tmp_path, str(outside / "a.txt"), extra_roots=[outside])
    assert path == (outside / "a.txt").resolve()


def test_resolve_path_allow_outside(tmp_path: Path) -> None:
    path = resolve_path(tmp_path, "../escape.txt", allow_outside=True)
    assert path == (tmp_path.parent / "escape.txt").resolve()


def test_write_tool_workspace_rejects_outside(tmp_path: Path) -> None:
    tool = WriteFileTool(tmp_path)
    result = tool.execute({"path": "../escape.txt", "content": "hi"})
    assert not result.ok
    assert "escapes project root" in result.content


def test_write_tool_extra_roots_allows_outside(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-extra"
    outside.mkdir()
    tool = WriteFileTool(tmp_path, extra_roots=[outside])
    result = tool.execute({"path": str(outside / "a.txt"), "content": "hi"})
    assert result.ok, result.content
    assert (outside / "a.txt").read_text(encoding="utf-8") == "hi"


def test_write_tool_granted_outside_is_one_shot(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-grant.txt"
    tool = WriteFileTool(tmp_path)
    with granted_outside_write():
        result = tool.execute({"path": str(outside), "content": "hi"})
    assert result.ok, result.content
    assert outside.read_text(encoding="utf-8") == "hi"
    outside.unlink()
    assert OUTSIDE_WRITE_GRANTED.get() is False
    # 授权退出后同一条越界路径重新被拒绝。
    assert not tool.execute({"path": str(outside), "content": "again"}).ok


def test_edit_tool_granted_outside_is_one_shot(tmp_path: Path) -> None:
    # D-032 的越界写审批也覆盖 edit：批准后这一次 edit 必须真的能写。
    outside = tmp_path.parent / f"{tmp_path.name}-edit-grant.txt"
    outside.write_text("old\n", encoding="utf-8")
    tool = EditTool(tmp_path)
    with granted_outside_write():
        result = tool.execute(
            {"path": str(outside), "old_string": "old", "new_string": "new"}
        )
    assert result.ok, result.content
    assert outside.read_text(encoding="utf-8") == "new\n"
    # 授权退出后同一条越界路径重新被拒绝。
    assert not tool.execute(
        {"path": str(outside), "old_string": "new", "new_string": "again"}
    ).ok
    outside.unlink()


def test_write_tool_full_access_allows_outside(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    tool = WriteFileTool(tmp_path, allow_outside=True)
    result = tool.execute({"path": str(outside), "content": "hi\n"})
    assert result.ok, result.content
    assert outside.read_text(encoding="utf-8") == "hi\n"
    outside.unlink()


def test_write_tool_full_access_still_protects_internal_dirs(tmp_path: Path) -> None:
    # full-access 放开的是根外路径，根内的 .agent / keeper 仍受保护。
    tool = WriteFileTool(tmp_path, allow_outside=True)
    result = tool.execute({"path": ".agent/memory/x.md", "content": "x"})
    assert not result.ok
    assert "refusing to write" in result.content


def test_edit_tool_workspace_rejects_outside(tmp_path: Path) -> None:
    result = EditTool(tmp_path).execute(
        {"path": "../escape.txt", "old_string": "a", "new_string": "b"}
    )
    assert not result.ok
    assert "escapes project root" in result.content


def test_edit_tool_extra_roots_allows_outside(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-extra"
    outside.mkdir()
    (outside / "a.txt").write_text("old\n", encoding="utf-8")
    tool = EditTool(tmp_path, extra_roots=[outside])
    result = tool.execute(
        {"path": str(outside / "a.txt"), "old_string": "old", "new_string": "new"}
    )
    assert result.ok, result.content
    assert (outside / "a.txt").read_text(encoding="utf-8") == "new\n"


def test_edit_tool_full_access_still_protects_internal_dirs(tmp_path: Path) -> None:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "x.md").write_text("old\n", encoding="utf-8")
    tool = EditTool(tmp_path, allow_outside=True)
    result = tool.execute(
        {"path": ".agent/x.md", "old_string": "old", "new_string": "new"}
    )
    assert not result.ok
    assert "refusing to write" in result.content
