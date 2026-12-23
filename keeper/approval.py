# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""审批策略：按权限模式决定「能不能做、要不要问」。

``review`` 是纯函数：输入工具、危险等级、参数、项目根和权限模式，输出
``ALLOW / ASK / DENY``。确认动作（``Approver.confirm``）通过参数注入，
测试不依赖 stdin。任何异常、无输入、EOF、超时都按拒绝处理（fail-closed）。

三个模式（见 ``keeper.permissions``）：

- ``read-only``：只读放行，写与执行直接拒绝。
- ``workspace-write``：根内写免审批；根外写和 shell 命令逐次审批，
  批准后本次放行（对齐 dsh 的 approval: ask）。
- ``full-access``：写与执行免审批；高危命令和受保护目录仍然拦截。
"""

from __future__ import annotations

import asyncio
import difflib
import os
import re
import shlex
import sys
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, Sequence, TextIO

from keeper.events import ApprovalRequest
from keeper.memory import MemoryOpError, format_plan, plan_update
from keeper.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
    allows_outside_workspace,
)
from keeper.tools.fs import resolve_path

DEFAULT_TIMEOUT = 60.0

PREVIEW_DIFF_LINES = 80
PREVIEW_NEW_LINES = 20
PREVIEW_SOURCE_LINES = 5000
PREVIEW_MAX_BYTES = 1_000_000

_DELETE_COMMANDS = {"rm", "del", "erase", "rmdir", "rd", "unlink", "shred"}
_ALWAYS_DANGEROUS = {"format", "shutdown"}

# 环境变量也能把 git 指向另一个仓库：GIT_DIR / GIT_WORK_TREE，以及
# 共享目录重定向 GIT_COMMON_DIR。相对路径按项目根（shell 的 cwd）解析。
_GIT_REDIRECT_ENV_VARS = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"})
_ENV_ASSIGNMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ENV_FLAG_OPTIONS = frozenset(
    {"-i", "--ignore-environment", "-0", "--null", "-v", "--debug"}
)


class Decision(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Review:
    decision: Decision
    reason: str = ""
    summary: str = ""
    detail: str = ""
    # 批准后是否只对本次执行放行根外写（workspace-write 的越界写）。
    allow_outside_on_approve: bool = False


@dataclass(frozen=True)
class ApprovalDecision:
    """审批回复的分类结果。

    ``interruption`` 非空表示审批等待期间用户输入了一整行非审批文本；
    按 upstream ``agent_manager.py:3784-3882`` Case 1b 的语义，这行是用户
    插话：当前审批按拒绝处理，整行交回 loop 作为 steering 消息送达。

    ``reason`` 是给工具结果的拒绝原因（例如 "approval timed out after 60s"），
    留空时由 loop 统一记成 "denied by user"。
    """

    approved: bool
    interruption: str | None = None
    reason: str = ""


class Approver(Protocol):
    """审批器只负责回答「用户是否同意」，策略判断在 review() 里。"""

    async def confirm(
        self, request: ApprovalRequest
    ) -> ApprovalDecision | bool: ...


def review(
    *,
    tool_name: str,
    danger: str,
    args: dict[str, Any],
    root: Path,
    mode: PermissionMode = DEFAULT_PERMISSION_MODE,
    extra_roots: Sequence[Path] = (),
    isolated: bool = False,
) -> Review:
    """执行前的静态判断。不碰 stdin，不执行工具。

    ``extra_roots`` 是 workspace-write 下额外放行的可写目录（平台临时目录、
    部署方配置的根），与工具层使用同一份边界。``isolated`` 表示当前会话
    工作在隔离 worktree 里：workspace-write 下写越界直接拒绝而不是弹审批
    （full-access 仍是全盘放行）。
    """
    summary = _summary(tool_name, args)

    if tool_name in {"complete_task", "block_task"}:
        # 任务簿记：只做终态转换、不写文件内容，也不需要人审。
        return Review(decision=Decision.ALLOW, summary=summary)

    if tool_name == "request_memory_checkpoint":
        # 只写请求标记；不整理、不写记忆，任何模式都放行。
        return Review(decision=Decision.ALLOW, summary=summary)

    if mode is PermissionMode.READ_ONLY:
        # 只读模式：读放行，其余一律拒绝。这里是模式边界，不是「问人」。
        if danger == "read":
            return Review(decision=Decision.ALLOW, summary=summary)
        return Review(
            decision=Decision.DENY,
            reason=f"read-only mode: {tool_name} is not allowed",
            summary=summary,
        )

    if danger == "external":
        # 外部工具（MCP 连接器）的写入边界在远端，keeper 无法用 ``path``
        # 判断它会不会碰工作区；因此工作区写模式下每次弹审批，完全访问
        # 模式放行，只读模式已在上面拒绝。
        if mode is PermissionMode.FULL_ACCESS:
            return Review(decision=Decision.ALLOW, summary=summary)
        return Review(
            decision=Decision.ASK,
            reason="external MCP tool; approving runs this call once",
            summary=summary,
        )

    if tool_name == "update_memory":
        # 预览与执行共用同一份纯规划；非法参数直接拒绝，不弹审批。
        try:
            plan = plan_update(root, args)
        except MemoryOpError as exc:
            return Review(
                decision=Decision.DENY,
                reason=f"invalid memory update: {exc}",
                summary=summary,
            )
        except Exception as exc:  # fail-closed：预览失败也不放行
            return Review(
                decision=Decision.DENY,
                reason=f"memory preview failed: {type(exc).__name__}: {exc}",
                summary=summary,
            )
        return Review(
            decision=Decision.ALLOW,
            summary=summary,
            detail=format_plan(plan),
        )

    if tool_name == "shell":
        detail = _shell_detail(args)
        # 先剥掉前置的 VAR=value 与 env 包装，再对真正的命令做检查：
        # `env GIT_DIR=... git ...` 和 `GIT_DIR=... git ...` 与直接写
        # `git --git-dir=...` 等价，不能从静态检查里漏掉。
        argv, env_assignments, env_chdirs, env_problem = _unwrap_shell_argv(
            args.get("argv")
        )
        hazard = env_problem
        if not hazard:
            hazard = env_redirect_reason(
                argv, env_assignments, env_chdirs, root
            )
        if not hazard:
            hazard = dangerous_command(argv)
        if not hazard:
            # -C / --git-dir / --work-tree 能把 git 指向项目外另一个仓库；
            # 相对路径按 shell 的 cwd（项目根）解析，越界即拒绝。
            hazard = git_cross_repo_reason(argv, root)
        if not hazard:
            # clone / init / worktree / submodule add 的目标路径同样受项目根约束。
            hazard = git_write_target_reason(argv, root)
        if not hazard:
            # 会读取 .gitmodules 的命令：文件里的 path 也必须落在项目根内。
            hazard = git_submodule_config_reason(argv, root)
        if hazard:
            return Review(
                decision=Decision.DENY,
                reason=hazard,
                summary=summary,
                detail=detail,
            )
        if mode is PermissionMode.FULL_ACCESS:
            return Review(decision=Decision.ALLOW, summary=summary, detail=detail)
        # workspace-write：白名单只保证「命令可执行」，不保证它不越界。
        # python -c 能读写任意路径、pip/git 会写项目外，所以每次执行都要
        # 用户确认一次；批准只对本次调用生效。
        return Review(
            decision=Decision.ASK,
            reason=(
                "shell runs with your user permissions; "
                "approving runs this command once"
            ),
            summary=summary,
            detail=detail,
        )

    if danger == "read":
        return Review(decision=Decision.ALLOW, summary=summary)

    if danger == "delete":
        return Review(
            decision=Decision.DENY,
            reason="delete operations are not allowed",
            summary=summary,
        )

    if danger == "write":
        if allows_outside_workspace(mode):
            return Review(decision=Decision.ALLOW, summary=summary)
        if _writes_within_roots(args, root, extra_roots):
            return Review(decision=Decision.ALLOW, summary=summary)
        if isolated:
            # 隔离会话的文件写必须留在 worktree 内：越界不是「问一次」，
            # 而是直接拒绝（Agent 只能改自己分支的工作目录）。
            return Review(
                decision=Decision.DENY,
                reason=(
                    "worktree session: path is outside the isolated "
                    "working folder"
                ),
                summary=summary,
                detail=_write_preview(args, root, allow_outside=True),
            )
        # 对齐 dsh 的 workspace-write 预设（approval: ask）：越界不是永久
        # 拒绝，而是问一次；批准只对本次调用生效。
        return Review(
            decision=Decision.ASK,
            reason="path is outside the workspace; approving grants this one write",
            summary=summary,
            detail=_write_preview(args, root, allow_outside=True),
            allow_outside_on_approve=True,
        )

    if danger == "exec":
        # shell 已在上面单独处理；其他 exec 工具的执行边界由工具自身保证。
        return Review(decision=Decision.ALLOW, summary=summary)

    return Review(
        decision=Decision.DENY,
        reason=f"unknown danger level '{danger}' (fail-closed)",
        summary=summary,
    )


def _writes_within_roots(
    args: dict[str, Any], root: Path, extra_roots: Sequence[Path] = ()
) -> bool:
    """写目标是否落在项目根或额外可写根内；路径非法或越界都返回 False。"""
    raw_path = args.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    try:
        resolve_path(root, raw_path, extra_roots=extra_roots)
    except ValueError:
        return False
    return True


def _command_basename(item: str) -> str:
    """命令名归一化：取 basename、小写、去掉 .exe。"""
    name = _basename(item).lower()
    return name[:-4] if name.endswith(".exe") else name


def _env_assignment(token: str) -> tuple[str, str] | None:
    """``NAME=value`` 形式的环境赋值；其余返回 None。"""
    name, separator, value = token.partition("=")
    if not separator or not _ENV_ASSIGNMENT_NAME.fullmatch(name):
        return None
    return name, value


def _strip_env_call(tokens: list[str]) -> tuple[list[str], list[tuple[str, str]], str | None]:
    """剥掉一个 ``env`` 调用。

    返回（被包装的命令 token, ``-C`` 目标列表, 无法静态检查的原因）。
    未知选项、缺少取值或 ``-S`` 解析失败都返回原因（fail-closed）。
    """
    chdirs: list[tuple[str, str]] = []
    index = 1
    rest: list[str] = []
    while index < len(tokens):
        item = tokens[index]
        if item == "--":
            rest = tokens[index + 1 :]
            break
        if not item.startswith("-") or item == "-":
            rest = tokens[index:]
            break
        if item in _ENV_FLAG_OPTIONS:
            index += 1
            continue
        if item in {"-u", "--unset"}:
            if index + 1 >= len(tokens):
                return [], chdirs, f"env {item} is missing its argument"
            index += 2
            continue
        if item.startswith("--unset=") or (
            item.startswith("-u") and not item.startswith("--") and len(item) > 2
        ):
            index += 1
            continue
        if item in {"-C", "--chdir"}:
            if index + 1 >= len(tokens):
                return [], chdirs, f"env {item} is missing its argument"
            chdirs.append((item, tokens[index + 1]))
            index += 2
            continue
        if item.startswith("--chdir="):
            chdirs.append(("--chdir", item.split("=", 1)[1]))
            index += 1
            continue
        if item.startswith("-C") and not item.startswith("--"):
            chdirs.append(("-C", item[2:]))
            index += 1
            continue
        if (
            item in {"-S", "--split-string"}
            or item.startswith("--split-string=")
            or (item.startswith("-S") and len(item) > 2)
        ):
            if item.startswith("--split-string="):
                text = item.split("=", 1)[1]
                consumed = 1
            elif item.startswith("-S") and len(item) > 2:
                text = item[2:]
                consumed = 1
            else:
                if index + 1 >= len(tokens):
                    return [], chdirs, f"env {item} is missing its argument"
                text = tokens[index + 1]
                consumed = 2
            try:
                parts = shlex.split(text, posix=True)
            except ValueError as exc:
                return [], chdirs, f"env {item} cannot be parsed: {exc}"
            rest = parts + tokens[index + consumed :]
            break
        return [], chdirs, f"env option {item!r} cannot be inspected"
    return rest, chdirs, None


def _unwrap_shell_argv(
    argv: Any,
) -> tuple[Any, list[tuple[str, str]], list[tuple[str, str]], str | None]:
    """剥离 argv 前置的 ``VAR=value`` 与 ``env`` 包装。

    返回（有效 argv, 环境赋值列表, env -C 目标列表, 无法检查的原因）。
    argv 不是合法字符串数组时原样返回（由下游校验），不在这里报错。
    """
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(item, str) and item for item in argv)
    ):
        return argv, [], [], None

    tokens = list(argv)
    assignments: list[tuple[str, str]] = []
    chdirs: list[tuple[str, str]] = []
    while tokens:
        assignment = _env_assignment(tokens[0])
        if assignment is not None:
            assignments.append(assignment)
            tokens = tokens[1:]
            continue
        if _command_basename(tokens[0]) != "env":
            break
        rest, targets, problem = _strip_env_call(tokens)
        chdirs.extend(targets)
        if problem:
            return rest, assignments, chdirs, problem
        tokens = rest
    return tokens, assignments, chdirs, None


def env_redirect_reason(
    argv: Any,
    assignments: Sequence[tuple[str, str]],
    chdirs: Sequence[tuple[str, str]],
    root: Path,
) -> str | None:
    """``env -C`` 或 git 环境变量是否把执行位置 / 仓库指向项目根之外。

    ``GIT_DIR`` / ``GIT_WORK_TREE`` / ``GIT_COMMON_DIR`` 的相对路径按项目根
    （shell 的 cwd）解析，先 ``resolve()`` 再判断，软链接同样拦。
    """
    base = Path(root).resolve()
    for option, raw in chdirs:
        reason = _outside_workspace_reason(raw, base)
        if reason:
            return f"env {option} target {reason}"
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(item, str) and item for item in argv)
        or _command_basename(argv[0]) != "git"
    ):
        return None
    for name, value in assignments:
        if name in _GIT_REDIRECT_ENV_VARS:
            reason = _outside_workspace_reason(value, base)
            if reason:
                return f"git {name} {reason}"
    return None


def dangerous_command(argv: Any) -> str | None:
    """识别直接拒绝的命令；正常命令返回 None。"""
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(item, str) and item for item in argv)
    ):
        return None

    command = _basename(argv[0]).lower()
    if command.endswith(".exe"):
        command = command[:-4]
    # git 的子命令和选项区分大小写（-C 是换目录，-c 是改配置），保留原样。
    rest = list(argv[1:])

    if command in _DELETE_COMMANDS:
        return f"delete command '{command}' is not allowed"
    if command in _ALWAYS_DANGEROUS:
        return f"high-risk command '{command}' is not allowed"

    if command == "git":
        return _dangerous_git(rest)

    return None


# git 全局选项里带独立取值的那些：解析子命令时要跳过它们的值。
_GIT_GLOBAL_VALUE_OPTS = frozenset(
    {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--exec-path",
        "--config-env",
        "--attr-source",
    }
)


def _git_subcommand_span(rest: Sequence[str]) -> tuple[str | None, int]:
    """返回（子命令, 子命令在 rest 中的下标）；没有子命令时下标为长度。"""
    index = 0
    while index < len(rest):
        item = rest[index]
        if not item.startswith("-"):
            return item, index
        if item in _GIT_GLOBAL_VALUE_OPTS and index + 1 < len(rest):
            index += 2
            continue
        index += 1
    return None, len(rest)


def _git_subcommand(rest: list[str]) -> tuple[str | None, list[str]]:
    """把 git 参数拆成（子命令, 子命令之前的全局选项）；大小写原样保留。"""
    subcommand, index = _git_subcommand_span(rest)
    return subcommand, list(rest[:index])


def _is_short_config_flag(item: str) -> bool:
    """``-c`` / ``-cKEY=VALUE``；``--config`` 由调用方单独判断。"""
    return item.startswith("-c") and not item.startswith("--")


def _outside_workspace_reason(
    raw: str, base: Path, *, boundary: Path | None = None
) -> str | None:
    """路径是否落在项目根外；落在根内返回 None。

    ``base`` 用于解析相对路径（通常是项目根；嵌套 ``.gitmodules`` 用
    文件所在目录），``boundary`` 是必须落在其中的边界（默认同 ``base``）。
    """
    boundary = boundary or base
    candidate = Path(raw)
    drive, _ = os.path.splitdrive(raw)
    if drive and not candidate.is_absolute():
        # Windows 的 drive-relative 路径（C:foo）不跟项目根走，拒绝。
        return f"is not allowed: {raw}"
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        return f"cannot be resolved: {raw}"
    if not resolved.is_relative_to(boundary):
        return f"points outside the workspace: {raw}"
    return None


def _git_redirect_targets(rest: Sequence[str]) -> list[tuple[str, str]]:
    """子命令之前把仓库指向别处的全局选项，返回 (选项, 路径)。

    识别 ``-C path`` / ``-Cpath`` / ``--git-dir=path`` / ``--work-tree=path``
    的两种取值写法；其他带独立取值的全局选项整体跳过，避免把它们的值
    误当成子命令。
    """
    targets: list[tuple[str, str]] = []
    index = 0
    while index < len(rest):
        item = rest[index]
        if not item.startswith("-"):
            break
        if item in {"-C", "--git-dir", "--work-tree"}:
            if index + 1 < len(rest):
                targets.append((item, rest[index + 1]))
                index += 2
                continue
        elif item.startswith("-C") and not item.startswith("--"):
            targets.append(("-C", item[2:]))
        elif item.startswith("--git-dir="):
            targets.append(("--git-dir", item.split("=", 1)[1]))
        elif item.startswith("--work-tree="):
            targets.append(("--work-tree", item.split("=", 1)[1]))
        if item in _GIT_GLOBAL_VALUE_OPTS and index + 1 < len(rest):
            index += 2
            continue
        index += 1
    return targets


def git_cross_repo_reason(argv: Any, root: Path) -> str | None:
    """git 是否被 ``-C`` / ``--git-dir`` / ``--work-tree`` 指向项目根之外。

    相对路径按 shell 的 cwd（项目根）解析；路径先 ``resolve()``，软链接
    指到项目外同样拒绝。不是 git 或没有这类选项时返回 ``None``。
    """
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(item, str) and item for item in argv)
    ):
        return None

    command = _basename(argv[0]).lower()
    if command.endswith(".exe"):
        command = command[:-4]
    if command != "git":
        return None

    base = Path(root).resolve()
    for option, raw in _git_redirect_targets(argv[1:]):
        reason = _outside_workspace_reason(raw, base)
        if reason:
            return f"git {option} target {reason}"
    return None


# clone / init / worktree 会按位置参数写文件；目标必须落在项目根内。
_GIT_WRITE_TARGET_SUBCOMMANDS = frozenset(
    {"clone", "init", "worktree", "submodule"}
)
_WORKTREE_TARGET_ACTIONS = frozenset(
    {"add", "move", "remove", "repair", "lock", "unlock"}
)
# 这些子命令里必须跟一个独立取值的选项。可选值（--shared、--recurse-
# submodules 等）只能用 `=` 附值，不能把后一个位置参数吞掉。
_GIT_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "clone": frozenset(
        {
            "--template",
            "-b",
            "--branch",
            "-o",
            "--origin",
            "-u",
            "--upload-pack",
            "--reference",
            "--reference-if-able",
            "--depth",
            "--shallow-since",
            "--shallow-exclude",
            "--filter",
            "--separate-git-dir",
            "-c",
            "--config",
            "-j",
            "--jobs",
            "--server-option",
            "--revision",
            "--ref-format",
            "--bundle-uri",
        }
    ),
    "init": frozenset(
        {
            "--template",
            "--separate-git-dir",
            "--object-format",
            "--ref-format",
            "-b",
            "--initial-branch",
        }
    ),
    "worktree": frozenset(
        {"-b", "--branch", "-B", "--reason", "--expire"}
    ),
    "submodule": frozenset(
        {"-b", "--branch", "--name", "--reference", "--depth", "-j", "--jobs"}
    ),
}


def _git_positionals(
    tokens: Sequence[str], value_opts: frozenset[str]
) -> tuple[list[str], list[tuple[str, str]]]:
    """从子命令之后的参数里取位置参数和 ``--separate-git-dir`` 的取值。

    已知带独立取值的选项会连同值一起跳过；``--`` 之后的 token 全是位置
    参数。未知选项按无值处理——它的值会落进位置参数并被当作路径校验，
    宁可误拒也不漏掉真正的写目标。
    """
    positionals: list[str] = []
    path_opts: list[tuple[str, str]] = []
    after_separator = False
    index = 0
    while index < len(tokens):
        item = tokens[index]
        if after_separator:
            positionals.append(item)
            index += 1
            continue
        if item == "--":
            after_separator = True
            index += 1
            continue
        if item.startswith("--"):
            if item.startswith("--separate-git-dir="):
                path_opts.append(("--separate-git-dir", item.split("=", 1)[1]))
            elif item == "--separate-git-dir":
                if index + 1 < len(tokens):
                    path_opts.append((item, tokens[index + 1]))
                    index += 2
                    continue
            elif item in value_opts:
                index += 2
                continue
            index += 1
            continue
        if item.startswith("-") and item != "-":
            if item in value_opts:
                index += 2
                continue
            if len(item) > 2 and item[:2] in value_opts:
                # -bmain / -cKEY=VALUE 这种附值写法。
                index += 1
                continue
            index += 1
            continue
        positionals.append(item)
        index += 1
    return positionals, path_opts


def git_write_target_reason(argv: Any, root: Path) -> str | None:
    """``git clone/init/worktree`` 的写目标是否逃出项目根。

    clone 的第一个位置参数是源仓库（URL 或项目外本地路径，只读），不校验；
    其余位置参数和 ``--separate-git-dir`` 都按路径检查。worktree 先找到
    ``add/move/remove/...`` 动作，动作之后的参数都校验。
    """
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(item, str) and item for item in argv)
    ):
        return None

    command = _basename(argv[0]).lower()
    if command.endswith(".exe"):
        command = command[:-4]
    if command != "git":
        return None

    tail = list(argv[1:])
    subcommand, index = _git_subcommand_span(tail)
    if subcommand not in _GIT_WRITE_TARGET_SUBCOMMANDS:
        return None

    positionals, path_opts = _git_positionals(
        tail[index + 1 :], _GIT_VALUE_OPTIONS.get(subcommand, frozenset())
    )
    targets: list[tuple[str, str]] = [
        (f"{subcommand} {option}", raw) for option, raw in path_opts
    ]

    if subcommand == "clone":
        # 第一个位置参数是源；之后的都是写目标（或能被当作路径的选项值）。
        for raw in positionals[1:]:
            targets.append(("clone", raw))
    elif subcommand == "worktree":
        action_index = next(
            (
                position
                for position, token in enumerate(positionals)
                if token in _WORKTREE_TARGET_ACTIONS
            ),
            None,
        )
        if action_index is None:
            return None
        action = positionals[action_index]
        for raw in positionals[action_index + 1 :]:
            targets.append((f"worktree {action}", raw))
    elif subcommand == "submodule":
        # ``submodule add <repository> [<path>]``：源可读项目外，路径必须
        # 在项目内；按动作 token 定位，未知选项值插入也不会漏掉路径。
        action_index = next(
            (
                position
                for position, token in enumerate(positionals)
                if token == "add"
            ),
            None,
        )
        if action_index is None:
            return None
        for raw in positionals[action_index + 2 :]:
            targets.append(("submodule add", raw))
    else:  # init
        for raw in positionals:
            targets.append(("init", raw))

    base = Path(root).resolve()
    for label, raw in targets:
        reason = _outside_workspace_reason(raw, base)
        if reason:
            return f"git {label} target {reason}"
    return None


# .gitmodules 里每个 path 都会被 git 用来签出/切换子模块；嵌套子模块在
# --recursive / --recurse-submodules 时才会被读到。按 .gitmodules 声明的
# 子模块目录逐层下探，不遍历整个项目树。
_GITMODULES_MAX_DEPTH = 16
_GITMODULES_MAX_FILES = 500


def _strip_git_comment(value: str) -> str:
    """去掉 git config 值末尾的 ``#`` / ``;`` 注释（引号内不算）。"""
    quoted = False
    kept: list[str] = []
    for char in value:
        if char == '"':
            quoted = not quoted
        elif not quoted and char in "#;":
            break
        kept.append(char)
    return "".join(kept).strip()


def _gitmodules_paths(text: str) -> list[str]:
    """只取 ``[submodule "..."]`` 段里的 ``path`` 值。"""
    text = text.replace("\\\r\n", "").replace("\\\n", "")
    paths: list[str] = []
    in_submodule = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("["):
            in_submodule = line.lower().startswith("[submodule")
            continue
        if not in_submodule:
            continue
        key, separator, value = line.partition("=")
        if not separator or key.strip().lower() != "path":
            continue
        value = _strip_git_comment(value)
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        if value:
            paths.append(value)
    return paths


def _gitmodules_reason_for_file(file: Path, root: Path) -> str | None:
    """校验一个 .gitmodules 里的全部 path。"""
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"cannot read {file}: {exc}"
    base = file.parent.resolve()
    for raw in _gitmodules_paths(text):
        reason = _outside_workspace_reason(raw, base, boundary=root)
        if reason:
            label = file.relative_to(root).as_posix()
            return f"{label} path {reason}"
    return None


def gitmodules_reason(root: Path, *, recursive: bool = False) -> str | None:
    """``.gitmodules`` 里的 path 是否都落在项目根内。

    从项目根的 ``.gitmodules`` 开始，按其中声明的子模块目录逐层检查嵌套
    的 ``.gitmodules``；嵌套 path 相对它所在的子模块目录解析，但边界仍
    是项目根。读不到文件、层数或文件数超限时 fail-closed。
    """
    root = Path(root).resolve()
    root_file = root / ".gitmodules"
    if not root_file.is_file():
        return None

    pending: list[tuple[Path, int]] = [(root_file, 0)]
    seen: set[Path] = set()
    while pending:
        file, depth = pending.pop()
        if file in seen:
            continue
        seen.add(file)
        if len(seen) > _GITMODULES_MAX_FILES:
            return "cannot verify nested .gitmodules: file limit reached"

        reason = _gitmodules_reason_for_file(file, root)
        if reason:
            return reason
        if not recursive:
            continue
        if depth >= _GITMODULES_MAX_DEPTH:
            return "cannot verify nested .gitmodules: depth limit reached"

        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"cannot read {file}: {exc}"
        base = file.parent.resolve()
        for raw in _gitmodules_paths(text):
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = base / candidate
            try:
                submodule_dir = candidate.resolve()
            except OSError:
                continue
            nested = submodule_dir / ".gitmodules"
            if nested.is_file():
                pending.append((nested, depth + 1))
    return None


def git_submodule_config_reason(argv: Any, root: Path) -> str | None:
    """git 命令会读 ``.gitmodules`` 时，校验其中的 path。

    ``submodule`` 子命令全部检查；其它命令只在带 ``--recurse-submodules``
    时检查（checkout / pull / fetch 等）。``clone`` 的 ``.gitmodules`` 来自
    远端，本地文件与本次写目标无关，不在这里校验。
    """
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(item, str) and item for item in argv)
    ):
        return None

    command = _basename(argv[0]).lower()
    if command.endswith(".exe"):
        command = command[:-4]
    if command != "git":
        return None

    tail = list(argv[1:])
    subcommand, index = _git_subcommand_span(tail)
    tokens = tail[index + 1 :]
    recursive = any(item.startswith("--recurse") for item in tokens)
    if subcommand == "submodule":
        recursive = recursive or any(
            item in {"-r", "--recursive"} for item in tokens
        )
        return gitmodules_reason(root, recursive=recursive)
    if subcommand == "clone":
        return None
    if recursive:
        return gitmodules_reason(root, recursive=True)
    return None


def _dangerous_git(rest: list[str]) -> str | None:
    """git 的持久化 / 借配置执行任意程序的入口，一律拒绝。"""
    subcommand, global_opts = _git_subcommand(rest)
    before_separator = rest[: rest.index("--")] if "--" in rest else rest

    if subcommand == "config":
        # .git/config、~/.gitconfig、core.hooksPath / fsmonitor / pager /
        # alias 都能在后续 git 操作里执行任意程序；读配置用 read_file。
        return "git config is not allowed (can persist hooks or config)"
    if subcommand == "credential" or (subcommand or "").startswith("credential-"):
        return f"git {subcommand} is not allowed (writes credentials to disk)"
    if subcommand == "maintenance" and any(
        item in {"start", "register"} for item in rest
    ):
        return "git maintenance start/register is not allowed (persistent scheduler)"
    if subcommand == "lfs" and "install" in rest:
        return "git lfs install is not allowed (writes persistent hooks)"

    for item in global_opts:
        if _is_short_config_flag(item):
            return "git -c is not allowed (can execute or persist config)"
        # git 接受长选项的合法缩写（--config-e、--exec-p 等），按前缀拦。
        if item.startswith("--config"):
            return "git --config-env is not allowed (can execute or persist config)"
        if item.startswith("--exec"):
            return "git --exec-path is not allowed (runs a different git-<command>)"

    if subcommand in {"clone", "init"} and any(
        # --template 及其合法缩写（--templ / --temp / --te）。
        item.startswith("--te") for item in before_separator
    ):
        return "git --template is not allowed (can install persistent hooks)"
    if subcommand == "clone" and any(
        # clone 的 --config 可以缩写到 --co（--c 有歧义，git 会拒绝）。
        item.startswith("--co") or _is_short_config_flag(item)
        for item in before_separator
    ):
        return "git clone -c/--config is not allowed (can persist hooks or config)"

    if "reset" in rest and "--hard" in rest:
        return "git reset --hard is not allowed"
    if "push" in rest and any(
        item == "--force" or _short_flag_has(item, "f") for item in rest
    ):
        return "git push --force is not allowed"
    if "clean" in rest and any(_short_flag_has(item, "f") for item in rest):
        return "git clean -f is not allowed"
    return None


def _basename(raw: str) -> str:
    return raw.replace("\\", "/").rsplit("/", 1)[-1]


def _short_flag_has(item: str, flag: str) -> bool:
    return item.startswith("-") and not item.startswith("--") and flag in item[1:]


def _summary(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "complete_task":
        return "complete_task"
    if tool_name == "block_task":
        reason = args.get("reason")
        if isinstance(reason, str) and reason.strip():
            return f"block_task: {reason.strip()}"
        return "block_task"
    if tool_name == "update_memory":
        file = args.get("file") or "?"
        action = args.get("action") or "?"
        return f"update_memory: {file}/{action}"
    path = args.get("path")
    if tool_name == "shell":
        argv = args.get("argv")
        if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv):
            return f"shell: {shlex.join(argv)}"
        return "shell"
    if isinstance(path, str) and path:
        return f"{tool_name}: {path}"
    return tool_name


def _shell_detail(args: dict[str, Any]) -> str:
    argv = args.get("argv")
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
        return "(invalid argv)"
    timeout = args.get("timeout_sec")
    suffix = f"\ntimeout: {timeout}s" if timeout is not None else ""
    return f"$ {shlex.join(argv)}\ncwd: project root{suffix}"


def _diff_preview(rel: str, old: str, new: str) -> str:
    """旧文本与新文本的 unified diff，带行数与字节上限。"""
    if old == new:
        return "no changes: new content is identical to the existing file"

    old_lines = old.splitlines()
    new_lines = new.splitlines()
    diff = list(
        difflib.unified_diff(
            old_lines[:PREVIEW_SOURCE_LINES],
            new_lines[:PREVIEW_SOURCE_LINES],
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
            lineterm="",
            n=2,
        )
    )
    if not diff:
        return "no line changes (content differs only in trailing newline)"
    shown = diff[:PREVIEW_DIFF_LINES]
    omitted = len(diff) - len(shown)
    note = f"\n... ({omitted} diff lines omitted)" if omitted > 0 else ""
    return "\n".join(shown) + note


def _edit_preview(
    raw_path: str,
    old_string: str,
    new_string: str,
    root: Path,
    *,
    replace_all: bool,
    allow_outside: bool = False,
) -> str:
    """``edit`` 的审批预览：把替换结果渲染成与 write_file 相同的 diff。"""
    try:
        path = resolve_path(root, raw_path, allow_outside=allow_outside)
    except ValueError as exc:
        return f"(cannot preview: {exc})"

    try:
        rel = path.relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        rel = raw_path

    if not path.exists():
        return "(cannot preview: file not found; edit will fail)"
    if path.is_dir():
        return "(path is a directory)"

    try:
        if path.stat().st_size > PREVIEW_MAX_BYTES:
            return "(existing file too large to diff)"
        old = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(cannot read existing file: {exc})"

    count = old.count(old_string)
    if count == 0:
        return "(old_string not found; edit will fail)"
    if count > 1 and not replace_all:
        return f"(old_string appears {count} times; edit will fail without replace_all)"

    new = old.replace(old_string, new_string, -1 if replace_all else 1)
    return _diff_preview(rel, old, new)


def _write_preview(
    args: dict[str, Any],
    root: Path,
    *,
    allow_outside: bool = False,
) -> str:
    raw_path = args.get("path")
    if not isinstance(raw_path, str):
        return "(cannot preview: path missing)"

    old_string = args.get("old_string")
    new_string = args.get("new_string")
    if isinstance(old_string, str) and isinstance(new_string, str):
        return _edit_preview(
            raw_path,
            old_string,
            new_string,
            root,
            replace_all=args.get("replace_all") is True,
            allow_outside=allow_outside,
        )

    content = args.get("content")
    if not isinstance(content, str):
        return "(cannot preview: path/content missing)"

    try:
        path = resolve_path(root, raw_path, allow_outside=allow_outside)
    except ValueError as exc:
        return f"(cannot preview: {exc})"

    try:
        rel = path.relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        rel = raw_path

    if path.exists() and path.is_dir():
        return "(path is a directory)"

    if not path.exists():
        lines = content.splitlines()
        shown = lines[:PREVIEW_NEW_LINES]
        body = "\n".join(f"+{line}" for line in shown)
        omitted = len(lines) - len(shown)
        note = f"\n... ({omitted} more lines)" if omitted > 0 else ""
        size = len(content.encode("utf-8"))
        return f"new file ({size} bytes, {len(lines)} lines)\n{body}{note}"

    try:
        if path.stat().st_size > PREVIEW_MAX_BYTES:
            return "(existing file too large to diff; it will be replaced)"
        old = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(cannot read existing file: {exc})"

    return _diff_preview(rel, old, content)


class StdioApprover:
    """在终端询问 y/N。EOF、异常、超时、空回答一律视为拒绝。"""

    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT,
        stream: TextIO | None = None,
        *,
        input_pause: threading.Event | None = None,
        keyboard_lock: threading.Lock | None = None,
    ) -> None:
        self.timeout = timeout
        self.stream = stream or sys.stderr
        self.input_pause = input_pause
        self.keyboard_lock = keyboard_lock

    async def confirm(self, request: ApprovalRequest) -> ApprovalDecision:
        self._set_input_pause(True)
        try:
            print(
                f"approve {request.summary}? [y/N] ",
                end="",
                file=self.stream,
                flush=True,
            )
            if request.detail:
                print(request.detail, file=self.stream, flush=True)
            try:
                answer = await _read_line_async(
                    self.timeout,
                    self.stream,
                    keyboard_lock=self.keyboard_lock,
                )
            except (EOFError, KeyboardInterrupt, OSError):
                print(file=self.stream)
                return ApprovalDecision(False)
            print(file=self.stream)
            if answer is None:
                print(
                    f"[approval] timeout after {self.timeout:g}s, denied",
                    file=self.stream,
                )
                return ApprovalDecision(
                    False, reason=f"approval timed out after {self.timeout:g}s"
                )
            text = answer.strip()
            lowered = text.lower()
            if lowered in {"y", "yes"}:
                return ApprovalDecision(True)
            if lowered in {"n", "no", ""}:
                return ApprovalDecision(False)
            # upstream agent_manager.py:3784-3882 Case 1b：审批等待期间收到
            # 非审批文本 = 用户插话，驳回当前审批并把整行交回 loop。
            return ApprovalDecision(False, interruption=text)
        finally:
            self._set_input_pause(False)

    def _set_input_pause(self, paused: bool) -> None:
        if self.input_pause is None:
            return
        if self.keyboard_lock is not None:
            self.keyboard_lock.acquire()
        try:
            self.input_pause.set() if paused else self.input_pause.clear()
        finally:
            if self.keyboard_lock is not None:
                self.keyboard_lock.release()


class SyncApproverAdapter:
    """在既有同步派发边界中消费 async 审批器。"""

    def __init__(self, approver: Approver) -> None:
        self.approver = approver

    def confirm(self, request: ApprovalRequest) -> bool:
        result = asyncio.run(self.approver.confirm(request))
        if isinstance(result, ApprovalDecision):
            # 同步派发边界没有对应的 steering 队列，插话只按拒绝处理。
            return result.approved
        return bool(result)


async def _read_line_async(
    timeout: float,
    stream: TextIO,
    *,
    keyboard_lock: threading.Lock | None = None,
) -> str | None:
    """异步读行；TTY 超时返回 None，非 TTY 保留 readline/EOF 语义。"""
    if timeout > 0 and sys.stdin.isatty():
        if os.name == "nt":
            return await _read_line_windows_async(
                timeout, stream, keyboard_lock=keyboard_lock
            )
        return await asyncio.to_thread(_read_line_posix, timeout)

    return await asyncio.to_thread(_read_line_non_tty)


def _read_line_non_tty() -> str:
    line = sys.stdin.readline()
    if line == "":
        raise EOFError
    return line.rstrip("\r\n")


async def _read_line_windows_async(
    timeout: float,
    stream: TextIO,
    *,
    keyboard_lock: threading.Lock | None = None,
) -> str | None:
    import msvcrt

    chars: list[str] = []
    skip_extended = False
    deadline = time.monotonic() + timeout
    while True:
        if time.monotonic() >= deadline:
            return None
        acquired = keyboard_lock is None or keyboard_lock.acquire(blocking=False)
        if not acquired:
            await asyncio.sleep(0.03)
            continue
        char = None
        try:
            if msvcrt.kbhit():
                char = msvcrt.getwch()
        finally:
            if keyboard_lock is not None:
                keyboard_lock.release()
        if char is None:
            await asyncio.sleep(0.03)
            continue
        if skip_extended:
            skip_extended = False
            continue
        if char in ("\r", "\n"):
            return "".join(chars)
        if char == "\x08":
            if chars:
                chars.pop()
                stream.write("\b \b")
                stream.flush()
            continue
        if char == "\x03":
            raise KeyboardInterrupt
        if char == "\x1a":
            raise EOFError
        if char in ("\x00", "\xe0"):
            skip_extended = True
            continue
        chars.append(char)
        stream.write(char)
        stream.flush()


def _read_line_posix(timeout: float) -> str | None:
    import select

    ready, _, _ = select.select([sys.stdin], [], [], timeout)
    if not ready:
        return None
    line = sys.stdin.readline()
    if line == "":
        raise EOFError
    return line.rstrip("\r\n")
