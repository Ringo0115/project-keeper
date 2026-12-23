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
    isolated: bool = False,
) -> Review:
    return review(
        tool_name=tool_name,
        danger=danger,
        args=args,
        root=root,
        mode=mode,
        extra_roots=extra_roots,
        isolated=isolated,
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


def test_isolated_session_denies_outside_write(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-isolated-outside"
    outside.mkdir()
    outside_write = {"path": str(outside / "a.txt"), "content": "x"}

    denied = _review(tmp_path, "write_file", "write", outside_write, isolated=True)
    assert denied.decision is Decision.DENY
    assert "isolated" in denied.reason

    # 根内写仍直接放行；越界在非隔离会话仍是逐次审批。
    inside = _review(
        tmp_path, "write_file", "write",
        {"path": "a.txt", "content": "x"}, isolated=True,
    )
    assert inside.decision is Decision.ALLOW
    ask = _review(tmp_path, "write_file", "write", outside_write)
    assert ask.decision is Decision.ASK

    # full-access 仍然全盘放行。
    full = _review(
        tmp_path, "write_file", "write", outside_write,
        mode=PermissionMode.FULL_ACCESS, isolated=True,
    )
    assert full.decision is Decision.ALLOW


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


def test_workspace_write_asks_for_whitelisted_shell(tmp_path: Path) -> None:
    # 白名单只保证命令能执行，不保证它不越界（python -c 可以读写任意
    # 路径），所以默认模式下每条 shell 都要问一次。
    result = _review(tmp_path, "shell", "exec", {"argv": ["git", "status"]})
    assert result.decision is Decision.ASK
    assert "once" in result.reason
    assert "git status" in result.detail
    assert result.allow_outside_on_approve is False


def test_full_access_allows_whitelisted_shell(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "status"]},
        mode=PermissionMode.FULL_ACCESS,
    )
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
        # 持久化 / 借配置执行任意程序
        ["git", "config", "core.hooksPath", "C:/evil"],
        ["git", "config", "--global", "user.email", "x@y.z"],
        ["git", "-c", "core.pager=calc", "log"],
        ["git", "-ccore.pager=calc", "log"],
        ["git", "--config-env=core.pager=EVIL", "log"],
        ["git", "--exec-path=C:/evil", "status"],
        ["git", "--exec-p=C:/evil", "status"],
        ["git", "--config-e=core.pager=EVIL", "log"],
        ["git", "clone", "--template=C:/evil", "https://example.com/r.git", "dest"],
        ["git", "clone", "--tem=C:/evil", "https://example.com/r.git", "dest"],
        [
            "git",
            "clone",
            "-c",
            "core.hooksPath=C:/evil",
            "https://example.com/r.git",
            "dest",
        ],
        [
            "git",
            "clone",
            "--co",
            "core.hooksPath=C:/evil",
            "https://example.com/r.git",
            "dest",
        ],
        ["git", "lfs", "install"],
        ["git", "maintenance", "start"],
        ["git", "maintenance", "register"],
        ["git", "credential", "approve"],
        ["git", "credential-store", "store"],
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
        ["git", "log", "--oneline"],
        ["git", "commit", "-c", "HEAD"],
        ["git", "clone", "https://example.com/r.git", "dest"],
        ["git", "log", "--", "--template"],
        ["git", "diff", "--textconv"],
        # -C / -c 出现在子命令之后是子命令自己的选项，不是全局重定向/配置。
        ["git", "log", "-C", "--oneline"],
        ["git", "diff", "-c"],
    ],
)
def test_ordinary_git_commands_are_not_blocked(argv: list[str]) -> None:
    # 别把 git commit -c / -- 之后的路径参数 / diff --textconv 误伤。
    assert dangerous_command(argv) is None


def test_git_cross_repo_redirects_are_denied(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-other-repo"
    outside.mkdir()
    relative_escape = f"../{outside.name}"
    cases = [
        ["git", "-C", str(outside), "status"],
        ["git", f"-C{outside}", "status"],
        ["git", "-C", relative_escape, "status"],
        ["git", "--git-dir", str(outside / ".git"), "status"],
        ["git", f"--git-dir={outside / '.git'}", "status"],
        ["git", "--work-tree", str(outside), "status"],
        ["git", f"--work-tree={outside}", "status"],
    ]
    for argv in cases:
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.DENY, argv
        assert "outside the workspace" in result.reason, argv


def test_git_redirects_inside_workspace_still_ask(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    cases = [
        ["git", "-C", "sub", "status"],
        ["git", "-C.", "status"],
        ["git", "--git-dir", ".git", "status"],
        ["git", "--work-tree", ".", "status"],
    ]
    for argv in cases:
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.ASK, argv


def test_git_redirects_allowed_inside_workspace_in_full_access(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "-C", ".", "status"]},
        mode=PermissionMode.FULL_ACCESS,
    )
    assert result.decision is Decision.ALLOW


def test_git_env_redirects_are_denied(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-env-repo"
    outside.mkdir()
    relative_escape = f"../{outside.name}"
    cases = [
        [f"GIT_DIR={outside / '.git'}", "git", "status"],
        [f"GIT_WORK_TREE={outside}", "git", "status"],
        [f"GIT_DIR={relative_escape}/.git", "git", "status"],
        ["env", f"GIT_DIR={outside / '.git'}", "git", "status"],
        ["env", "-i", f"GIT_WORK_TREE={outside}", "git", "status"],
        ["env", "-u", "FOO", f"GIT_COMMON_DIR={outside / '.git'}", "git", "status"],
        ["env", "-C", str(outside), "git", "status"],
        ["env", f"-C{outside}", "git", "status"],
        ["env", f"--chdir={outside}", "git", "status"],
        ["env", "-S", f"GIT_DIR={(outside / '.git').as_posix()} git status"],
        ["env", "--", f"GIT_DIR={outside / '.git'}", "git", "status"],
    ]
    for argv in cases:
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.DENY, argv
        assert "outside the workspace" in result.reason, argv
    # 安全底线不随模式移动：full-access 下同样拒绝。
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["env", f"GIT_DIR={outside / '.git'}", "git", "status"]},
        mode=PermissionMode.FULL_ACCESS,
    )
    assert result.decision is Decision.DENY


def test_git_env_redirects_inside_workspace_still_ask(tmp_path: Path) -> None:
    cases = [
        ["GIT_DIR=.git", "git", "status"],
        ["env", "GIT_DIR=.git", "git", "status"],
        ["env", "-C", ".", "git", "status"],
        ["env", "-u", "GIT_DIR", "git", "status"],
        ["env", "--", "git", "status"],
    ]
    for argv in cases:
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.ASK, argv


def test_unknown_env_option_is_denied(tmp_path: Path) -> None:
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["env", "--unknown-option", "git", "status"]},
    )
    assert result.decision is Decision.DENY
    assert "cannot be inspected" in result.reason


def test_git_clone_init_worktree_targets_are_denied(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-target"
    outside.mkdir()
    relative_escape = f"../{outside.name}"
    cases = [
        ["git", "clone", "https://example.com/r.git", str(outside)],
        ["git", "clone", "--depth", "1", "https://example.com/r.git", str(outside)],
        [
            "git",
            "clone",
            "--separate-git-dir",
            str(outside / ".git"),
            "https://example.com/r.git",
            "dest",
        ],
        [
            "git",
            "clone",
            f"--separate-git-dir={outside / '.git'}",
            "https://example.com/r.git",
            "dest",
        ],
        ["git", "init", str(outside)],
        [
            "git",
            "init",
            "--separate-git-dir",
            str(outside / ".git"),
            ".",
        ],
        ["git", "worktree", "add", str(outside)],
        ["git", "worktree", "add", "-b", "feature/x", relative_escape],
        ["git", "worktree", "move", "./wt", str(outside)],
        ["git", "worktree", "remove", str(outside)],
        ["git", "submodule", "add", "https://example.com/r.git", str(outside)],
        [
            "git",
            "submodule",
            "add",
            "-b",
            "main",
            "https://example.com/r.git",
            str(outside),
        ],
        [
            "git",
            "submodule",
            "add",
            "https://example.com/r.git",
            relative_escape,
        ],
        [
            "git",
            "submodule",
            "--unknown",
            "x",
            "add",
            "https://example.com/r.git",
            str(outside),
        ],
    ]
    for argv in cases:
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.DENY, argv
        assert "outside the workspace" in result.reason, argv


def test_git_write_targets_inside_workspace_still_ask(tmp_path: Path) -> None:
    outside_source = tmp_path.parent / f"{tmp_path.name}-source-repo"
    outside_source.mkdir()
    cases = [
        ["git", "clone", "https://example.com/r.git", "dest"],
        ["git", "clone", "--depth", "1", "https://example.com/r.git", "dest"],
        # clone 的源可以是项目外的本地路径（只读），目标是项目内。
        ["git", "clone", str(outside_source), "dest"],
        ["git", "clone", "--depth", "1", str(outside_source), "dest"],
        ["git", "init", "sub"],
        ["git", "init"],
        ["git", "worktree", "add", "-b", "feature/x", "./wt"],
        ["git", "worktree", "list"],
        # submodule add：源可以是项目外路径，路径必须在项目内。
        ["git", "submodule", "add", "https://example.com/r.git", "vendor/lib"],
        ["git", "submodule", "add", str(outside_source), "vendor/lib"],
        ["git", "submodule", "add", "https://example.com/r.git"],
        [
            "git",
            "submodule",
            "add",
            "--name",
            "lib",
            "https://example.com/r.git",
            "vendor/lib",
        ],
        ["git", "submodule", "status"],
    ]
    for argv in cases:
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.ASK, argv


def _write_gitmodules(root: Path, body: str) -> None:
    (root / ".gitmodules").write_text(body, encoding="utf-8")


def test_gitmodules_outside_path_is_denied(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-sub-target"
    outside.mkdir()
    _write_gitmodules(
        tmp_path,
        '[submodule "x"]\n'
        f"\tpath = {outside}\n"
        "\turl = https://example.com/r.git\n",
    )
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "submodule", "update", "--init"]},
    )
    assert result.decision is Decision.DENY
    assert ".gitmodules" in result.reason
    assert "outside the workspace" in result.reason


def test_gitmodules_relative_escape_with_comment_is_denied(tmp_path: Path) -> None:
    _write_gitmodules(
        tmp_path,
        '[submodule "x"]\n\tpath = "../outside"  # escaped\n',
    )
    result = _review(
        tmp_path, "shell", "exec", {"argv": ["git", "submodule", "status"]}
    )
    assert result.decision is Decision.DENY
    assert "outside the workspace" in result.reason


def test_gitmodules_inside_path_still_asks(tmp_path: Path) -> None:
    _write_gitmodules(tmp_path, '[submodule "x"]\n\tpath = vendor/lib\n')
    result = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "submodule", "update", "--init"]},
    )
    assert result.decision is Decision.ASK


def test_gitmodules_other_sections_are_ignored(tmp_path: Path) -> None:
    _write_gitmodules(tmp_path, "[core]\n\tpath = ../outside\n")
    result = _review(
        tmp_path, "shell", "exec", {"argv": ["git", "submodule", "status"]}
    )
    assert result.decision is Decision.ASK


def test_nested_gitmodules_checked_only_when_recursive(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    _write_gitmodules(tmp_path, '[submodule "ok"]\n\tpath = sub\n')
    (tmp_path / "sub" / ".gitmodules").write_text(
        '[submodule "x"]\n\tpath = ../../outside\n', encoding="utf-8"
    )
    plain = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "submodule", "update", "--init"]},
    )
    assert plain.decision is Decision.ASK
    recursive = _review(
        tmp_path,
        "shell",
        "exec",
        {"argv": ["git", "submodule", "update", "--init", "--recursive"]},
    )
    assert recursive.decision is Decision.DENY
    assert "sub/.gitmodules" in recursive.reason


def test_recurse_submodules_flag_checks_gitmodules(tmp_path: Path) -> None:
    _write_gitmodules(tmp_path, '[submodule "x"]\n\tpath = ../outside\n')
    for argv in (
        ["git", "checkout", "--recurse-submodules", "main"],
        ["git", "checkout", "--recurse-sub", "main"],
        ["git", "pull", "--recurse-submodules=on-demand"],
    ):
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.DENY, argv
        assert ".gitmodules" in result.reason, argv


def test_non_submodule_git_commands_ignore_gitmodules(tmp_path: Path) -> None:
    _write_gitmodules(tmp_path, '[submodule "x"]\n\tpath = ../outside\n')
    for argv in (
        ["git", "status"],
        # clone 的 .gitmodules 来自远端，本地文件与本次写目标无关。
        ["git", "clone", "--recurse-submodules", "https://example.com/r.git", "dest"],
    ):
        result = _review(tmp_path, "shell", "exec", {"argv": argv})
        assert result.decision is Decision.ASK, argv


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
    assert "timed out" in decision.reason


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
