# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""审批策略：按权限模式决定「能不能做、要不要问」。

``review`` 是纯函数：输入工具、危险等级、参数、项目根和权限模式，输出
``ALLOW / ASK / DENY``。确认动作（``Approver.confirm``）通过参数注入，
测试不依赖 stdin。任何异常、无输入、EOF、超时都按拒绝处理（fail-closed）。

三个模式（见 ``keeper.permissions``）：

- ``read-only``：只读放行，写与执行直接拒绝。
- ``workspace-write``：根内写、白名单内 shell 免审批；根外写弹一次审批，
  批准后本次放行（对齐 dsh 的 approval: ask）。
- ``full-access``：写与执行免审批；高危命令和受保护目录仍然拦截。
"""

from __future__ import annotations

import asyncio
import difflib
import os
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
    """

    approved: bool
    interruption: str | None = None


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
) -> Review:
    """执行前的静态判断。不碰 stdin，不执行工具。

    ``extra_roots`` 是 workspace-write 下额外放行的可写目录（平台临时目录、
    部署方配置的根），与工具层使用同一份边界。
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
        hazard = dangerous_command(args.get("argv"))
        if hazard:
            return Review(
                decision=Decision.DENY,
                reason=hazard,
                summary=summary,
                detail=detail,
            )
        # 命令白名单和 cwd 由 ShellTool 自己保证；走到这里说明命令可执行。
        return Review(decision=Decision.ALLOW, summary=summary, detail=detail)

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
    rest = [item.lower() for item in argv[1:]]

    if command in _DELETE_COMMANDS:
        return f"delete command '{command}' is not allowed"
    if command in _ALWAYS_DANGEROUS:
        return f"high-risk command '{command}' is not allowed"

    if command == "git":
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
                return ApprovalDecision(False)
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
