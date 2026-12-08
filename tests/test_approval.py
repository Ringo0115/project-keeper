# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import asyncio
from pathlib import Path

import pytest

from keeper.approval import (
    Decision,
    Review,
    StdioApprover,
    dangerous_command,
    review,
)
from keeper.events import ApprovalRequest
from keeper.permissions import PermissionMode


def _review(
    root: Path,
    tool_name: str,
    danger: str,
    args: dict,
    mode: PermissionMode = PermissionMode.WORKSPACE_WRITE,
    extra_roots: tuple[Path, ...] = (),
) -> Review:
    return review(
        tool_name=tool_name,
        danger=danger,
        args=args,
        root=root,
        mode=mode,
        extra_roots=extra_roots,
    )


def test_read_is_allowed(tmp_path: Path) -> None:
    result = _review(tmp_path, "read_file", "read", {"path": "a.txt"})
    assert result.decision is Decision.ALLOW


def test_workspace_write_allows_in_root_write(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old line\n", encoding="utf-8")
    result = _review(
        tmp_path,
        "write_file",
        "write",
        {"path": "a.txt", "content": "new line\n"},
    )
    assert result.decision is Decision.ALLOW


def test_workspace_write_asks_outside_write(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "write_file",
        "write",
        {"path": "../escape.txt", "content": "x"},
    )
    assert result.decision is Decision.ASK
    assert result.allow_outside_on_approve is True
    assert "outside the workspace" in result.reason


def test_workspace_write_allows_configured_extra_root(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-extra"
    outside.mkdir()
    result = _review(
        tmp_path,
        "write_file",
        "write",
        {"path": str(outside / "a.txt"), "content": "x"},
        extra_roots=(outside,),
    )
    assert result.decision is Decision.ALLOW


def test_full_access_allows_outside_write(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "write_file",
        "write",
        {"path": "../escape.txt", "content": "x"},
        mode=PermissionMode.FULL_ACCESS,
    )
    assert result.decision is Decision.ALLOW


def test_read_only_denies_write(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "write_file",
        "write",
        {"path": "a.txt", "content": "x"},
        mode=PermissionMode.READ_ONLY,
    )
    assert result.decision is Decision.DENY
    assert "read-only" in result.reason


def test_read_only_denies_shell(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "status"]},
        mode=PermissionMode.READ_ONLY,
    )
    assert result.decision is Decision.DENY


def test_workspace_write_allows_whitelisted_shell(tmp_path: Path) -> None:
    result = _review(tmp_path, "shell", "exec", {"argv": ["git", "status"]})
    assert result.decision is Decision.ALLOW


def test_delete_is_denied(tmp_path: Path) -> None:
    result = _review(tmp_path, "delete_file", "delete", {"path": "a.txt"})
    assert result.decision is Decision.DENY
    assert "delete" in result.reason


def test_unknown_danger_is_denied(tmp_path: Path) -> None:
    result = _review(tmp_path, "mystery", "admin", {})
    assert result.decision is Decision.DENY
    assert "fail-closed" in result.reason


@pytest.mark.parametrize(
    "argv",
    [
        ["rm", "-rf", "/"],
        ["rm", "file.txt"],
        ["del", "/s", "build"],
        ["rd", "/s", "/q", "build"],
        ["format", "C:"],
        ["shutdown", "/s"],
        ["git", "reset", "--hard"],
        ["git", "push", "--force", "origin", "main"],
        ["git", "push", "-f"],
        ["git", "clean", "-fdx"],
    ],
)
@pytest.mark.parametrize(
    "mode", [PermissionMode.WORKSPACE_WRITE, PermissionMode.FULL_ACCESS]
)
def test_dangerous_shell_is_denied_in_every_write_mode(
    tmp_path: Path, argv: list[str], mode: PermissionMode
) -> None:
    result = _review(tmp_path, "shell", "exec", {"argv": argv}, mode=mode)
    assert result.decision is Decision.DENY
    assert result.reason


@pytest.mark.parametrize(
    "argv",
    [
        ["git", "status"],
        ["git", "push", "origin", "main"],
        ["git", "reset", "HEAD~1"],
        ["pytest", "-q"],
        ["python", "-c", "print(1)"],
    ],
)
def test_safe_commands_are_not_flagged(argv: list[str]) -> None:
    assert dangerous_command(argv) is None


def test_dangerous_command_ignores_bad_input() -> None:
    assert dangerous_command(None) is None
    assert dangerous_command("rm -rf /") is None
    assert dangerous_command([]) is None


def _fake_read_line(answer):
    async def fake(timeout, stream, *, keyboard_lock=None):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return fake


def test_stdio_approver_accepts_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("keeper.approval._read_line_async", _fake_read_line("YES"))
    approver = StdioApprover()
    decision = asyncio.run(
        approver.confirm(ApprovalRequest(summary="write_file: a.txt"))
    )
    assert decision.approved is True


@pytest.mark.parametrize("answer", ["", "n", "no", "yess", "1"])
def test_stdio_approver_rejects_everything_else(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr("keeper.approval._read_line_async", _fake_read_line(answer))
    approver = StdioApprover()
    decision = asyncio.run(approver.confirm(ApprovalRequest(summary="x")))
    assert decision.approved is False


def test_stdio_approver_timeout_denies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("keeper.approval._read_line_async", _fake_read_line(None))
    approver = StdioApprover(timeout=0.01)
    decision = asyncio.run(approver.confirm(ApprovalRequest(summary="x")))
    assert decision.approved is False


def test_stdio_approver_eof_denies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "keeper.approval._read_line_async", _fake_read_line(EOFError())
    )
    approver = StdioApprover()
    decision = asyncio.run(approver.confirm(ApprovalRequest(summary="x")))
    assert decision.approved is False


def test_edit_outside_preview_shows_diff(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-edit.txt"
    outside.write_text("old line\n", encoding="utf-8")
    result = _review(
        tmp_path,
        "edit",
        "write",
        {"path": str(outside), "old_string": "old line", "new_string": "new line"},
    )
    assert result.decision is Decision.ASK
    assert "-old line" in result.detail
    assert "+new line" in result.detail
    outside.unlink()


def test_edit_preview_reports_ambiguous_old_string(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-edit2.txt"
    outside.write_text("x\nx\n", encoding="utf-8")
    result = _review(
        tmp_path,
        "edit",
        "write",
        {"path": str(outside), "old_string": "x", "new_string": "y"},
    )
    assert result.decision is Decision.ASK
    assert "appears 2 times" in result.detail
    outside.unlink()
