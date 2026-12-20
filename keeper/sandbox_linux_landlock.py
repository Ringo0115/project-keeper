# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Linux Landlock 执行器：纯 Python ctypes runner（不依赖外部二进制）。

由 ``keeper.sandbox`` 经 ``confine()`` 包装成子进程调用::

    python sandbox_linux_landlock.py <mode> <workspace> -- <argv...>

在自身进程安装 Landlock 规则集后 ``os.execvp`` 目标命令；规则集随
``execve`` 继承，所以目标命令及其子进程都受限，而父进程保持不受限。
权限模型与 DSH 的 ``landlock-run`` 一致：

- ``read-only``：只读 ``/``（execute / read file / read dir），仅
  ``/dev/null`` 可写；
- ``workspace-write``：再追加 ``/tmp`` 与 ``workspace`` 的完整访问；
- 其余路径一律拒绝（Landlock 是 allow-list）。

失败（syscall 失败、规则添加失败、exec 失败）打印一行
``keeper-landlock: <detail>`` 到 stderr 并以 125 退出，不执行目标命令。
内核 ABI 低于 5 时按 ``LANDLOCK_CREATE_RULESET_VERSION`` 协商支持的位，
由父进程读 ``landlock_abi()`` 诚实报告 ``full`` / ``partial``。
"""

from __future__ import annotations

import ctypes
import os
import stat
import sys
from typing import NoReturn, Sequence

UNAVAILABLE_EXIT = 125
FATAL_PREFIX = "keeper-landlock: "

_REQUIRED_MODES = {"read-only", "workspace-write"}

# 新内核统一 syscall 号（所有 64 位架构一致）。
_NR_LANDLOCK_CREATE_RULESET = 444
_NR_LANDLOCK_ADD_RULE = 445
_NR_LANDLOCK_RESTRICT_SELF = 446

_LANDLOCK_CREATE_RULESET_VERSION = 1 << 0
_LANDLOCK_RULE_PATH_BENEATH = 1

_PR_SET_NO_NEW_PRIVS = 38
_O_PATH = getattr(os, "O_PATH", 0o10000000)

# 文件系统访问位，按引入它们的 Landlock ABI 分组。
_LL_FS_EXECUTE = 1 << 0
_LL_FS_WRITE_FILE = 1 << 1
_LL_FS_READ_FILE = 1 << 2
_LL_FS_READ_DIR = 1 << 3
_LL_FS_REMOVE_DIR = 1 << 4
_LL_FS_REMOVE_FILE = 1 << 5
_LL_FS_MAKE_CHAR = 1 << 6
_LL_FS_MAKE_DIR = 1 << 7
_LL_FS_MAKE_REG = 1 << 8
_LL_FS_MAKE_SOCK = 1 << 9
_LL_FS_MAKE_FIFO = 1 << 10
_LL_FS_MAKE_BLOCK = 1 << 11
_LL_FS_MAKE_SYM = 1 << 12
_LL_FS_REFER = 1 << 13  # ABI 2
_LL_FS_TRUNCATE = 1 << 14  # ABI 3
_LL_FS_IOCTL_DEV = 1 << 15  # ABI 5

_LL_ABI1_MASK = _LL_FS_REFER - 1  # bits 0..12
MAX_LANDLOCK_ABI = 5

_READ_SIDE = _LL_FS_EXECUTE | _LL_FS_READ_FILE | _LL_FS_READ_DIR
# 非目录（例如 /dev/null）只接受与文件兼容的访问位。
_FILE_ACCESS = (
    _LL_FS_EXECUTE
    | _LL_FS_WRITE_FILE
    | _LL_FS_READ_FILE
    | _LL_FS_TRUNCATE
    | _LL_FS_IOCTL_DEV
)


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    # 内核 UAPI 里该结构是 packed：uint64 + int32 = 12 字节。
    # Python 3.14 起 `_pack_` 必须显式指定布局，否则报警告；`ms` 布局 +
    # `_pack_=1` 与 GCC packed 布局在字段偏移上一致（3.11 起都可用）。
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


class _RuleError(RuntimeError):
    """Landlock 准备阶段失败；调用方转成 125 + ``keeper-landlock:``。"""


_LIBC = None


def _libc():
    global _LIBC
    if _LIBC is None:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        libc.prctl.restype = ctypes.c_int
        _LIBC = libc
    return _LIBC


def _syscall(number: int, *args) -> int:
    """调用 raw syscall；返回负数时抛 ``OSError``。"""
    converted = []
    for arg in args:
        if isinstance(arg, int):
            converted.append(ctypes.c_long(arg))
        else:
            converted.append(arg)
    ctypes.set_errno(0)
    result = _libc().syscall(ctypes.c_long(number), *converted)
    if result < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return int(result)


def landlock_abi() -> int | None:
    """查询内核 Landlock ABI；不支持或被禁用时返回 ``None``。"""
    try:
        abi = _syscall(
            _NR_LANDLOCK_CREATE_RULESET,
            ctypes.c_void_p(None),
            ctypes.c_size_t(0),
            ctypes.c_uint(_LANDLOCK_CREATE_RULESET_VERSION),
        )
    except OSError:
        return None
    return abi if abi > 0 else None


def fs_mask_for_abi(abi: int) -> int:
    """该 ABI 能治理的文件系统访问位。"""
    if abi <= 0:
        return 0
    mask = _LL_ABI1_MASK
    if abi >= 2:
        mask |= _LL_FS_REFER
    if abi >= 3:
        mask |= _LL_FS_TRUNCATE
    if abi >= 5:
        mask |= _LL_FS_IOCTL_DEV
    return mask


def _add_rule(ruleset_fd: int, path: str, access: int, handled: int) -> None:
    try:
        path_fd = os.open(path, _O_PATH | os.O_CLOEXEC)
    except OSError as exc:
        raise _RuleError(f"cannot open rule path {path!r}: {exc}") from exc
    try:
        try:
            is_dir = stat.S_ISDIR(os.fstat(path_fd).st_mode)
        except OSError as exc:
            raise _RuleError(f"cannot stat rule path {path!r}: {exc}") from exc
        allowed = access & handled
        if not is_dir:
            allowed &= _FILE_ACCESS
        attr = _PathBeneathAttr(allowed, path_fd)
        try:
            _syscall(
                _NR_LANDLOCK_ADD_RULE,
                ctypes.c_long(ruleset_fd),
                ctypes.c_long(_LANDLOCK_RULE_PATH_BENEATH),
                ctypes.byref(attr),
                ctypes.c_uint(0),
            )
        except OSError as exc:
            raise _RuleError(f"cannot add rule for {path!r}: {exc}") from exc
    finally:
        os.close(path_fd)


def _install(ro: Sequence[str], rw: Sequence[str]) -> int:
    """给当前进程装上 Landlock 规则集；返回协商后的 ABI。"""
    abi = landlock_abi()
    if abi is None:
        raise _RuleError(
            "Landlock is not enforced by this kernel (ABI unsupported or disabled)"
        )
    handled = fs_mask_for_abi(min(abi, MAX_LANDLOCK_ABI))
    attr = _RulesetAttr(handled)
    try:
        ruleset_fd = _syscall(
            _NR_LANDLOCK_CREATE_RULESET,
            ctypes.byref(attr),
            ctypes.c_size_t(ctypes.sizeof(attr)),
            ctypes.c_uint(0),
        )
    except OSError as exc:
        raise _RuleError(f"landlock_create_ruleset failed: {exc}") from exc
    try:
        for path in ro:
            _add_rule(ruleset_fd, path, _READ_SIDE, handled)
        for path in rw:
            _add_rule(ruleset_fd, path, handled, handled)
        if _libc().prctl(
            ctypes.c_int(_PR_SET_NO_NEW_PRIVS),
            ctypes.c_ulong(1),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
        ) != 0:
            err = ctypes.get_errno()
            raise _RuleError(
                f"prctl(PR_SET_NO_NEW_PRIVS) failed: {os.strerror(err)}"
            )
        try:
            _syscall(
                _NR_LANDLOCK_RESTRICT_SELF,
                ctypes.c_long(ruleset_fd),
                ctypes.c_uint(0),
            )
        except OSError as exc:
            raise _RuleError(f"landlock_restrict_self failed: {exc}") from exc
    finally:
        os.close(ruleset_fd)
    return abi


def _unavailable(message: str) -> NoReturn:
    print(f"{FATAL_PREFIX}{message}", file=sys.stderr, flush=True)
    raise SystemExit(UNAVAILABLE_EXIT)


def _grants(mode: str, workspace: str) -> tuple[list[str], list[str]]:
    ro = ["/"]
    rw = ["/dev/null"]
    if mode == "workspace-write":
        rw.extend(["/tmp", workspace])
    return ro, list(dict.fromkeys(rw))


def main(args: list[str]) -> int:
    if len(args) < 4 or args[2] != "--":
        _unavailable("usage: sandbox_linux_landlock <mode> <workspace> -- <argv...>")

    mode = args[0]
    workspace = args[1]
    command = list(args[3:])
    if mode not in _REQUIRED_MODES:
        _unavailable(f"unsupported mode: {mode!r}")
    if not os.path.isdir(workspace):
        _unavailable(f"workspace is not a directory: {workspace}")

    ro, rw = _grants(mode, workspace)
    try:
        _install(ro, rw)
    except _RuleError as exc:
        _unavailable(f"prepare failed: {exc}")
    except Exception as exc:  # 任何准备失败都必须拒绝执行
        _unavailable(f"prepare failed: {type(exc).__name__}: {exc}")

    try:
        os.execvp(command[0], command)
    except OSError as exc:
        _unavailable(f"exec failed: {exc}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
