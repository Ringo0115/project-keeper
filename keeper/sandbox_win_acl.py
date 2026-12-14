# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Windows 受限令牌执行器：给命令加一层“只能写工作区”的 OS 级边界。

由 ``keeper.sandbox.run_sandboxed`` 以子进程方式调用::

    python -m keeper.sandbox_win_acl <mode> <workspace> -- <argv...>

``workspace-write`` 用一个按工作区路径派生的写 SID 给工作区加可继承
ACE，再把这个 SID 放进 restricting SID 列表；``read-only`` 不给任何写
SID。受限令牌只限制写，读和进程可见性不受影响——这是 Windows 受限令牌
本身的边界，和 dsh 的 Windows ACL 后端一致。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import NoReturn, Sequence

UNAVAILABLE_EXIT = 125

_FILE_ALL_ACCESS = 0x001F01FF
_INHERIT = 0x2 | 0x1  # CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE
_WRITE_RESTRICTED = 0x8
_LOGON_SID_ATTRIBUTE = 0xC0000000
_REQUIRED_MODES = {"read-only", "workspace-write"}


def _unavailable(message: str) -> NoReturn:
    print(f"SANDBOX_UNAVAILABLE: {message}", file=sys.stderr, flush=True)
    raise SystemExit(UNAVAILABLE_EXIT)


def _write_sid(workspace: str):
    """按工作区路径派生稳定的写 SID；同一个工作区复用同一条 ACE。"""
    import win32security

    digest = hashlib.sha256(workspace.lower().encode("utf-8")).digest()
    parts = [
        (int.from_bytes(digest[index : index + 4], "big") % 0x7FFFFFFF) or 1
        for index in range(0, 16, 4)
    ]
    text = "S-1-5-21-" + "-".join(str(part) for part in parts)
    return win32security.ConvertStringSidToSid(text)


def _has_ace(dacl, sid) -> bool:
    target = str(sid)
    for index in range(dacl.GetAceCount()):
        ace = dacl.GetAce(index)
        if len(ace) >= 3 and str(ace[2]) == target:
            return True
    return False


def _grant_workspace(workspace: Path, sid) -> None:
    """给工作区加一条可继承的写 ACE（已存在则跳过）。"""
    import win32security

    sd = win32security.GetNamedSecurityInfo(
        str(workspace),
        win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION,
    )
    dacl = sd.GetSecurityDescriptorDacl()
    if dacl is None:
        raise RuntimeError("workspace has no DACL")
    if _has_ace(dacl, sid):
        return
    dacl.AddAccessAllowedAceEx(
        win32security.ACL_REVISION, _INHERIT, _FILE_ALL_ACCESS, sid
    )
    win32security.SetNamedSecurityInfo(
        str(workspace),
        win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION,
        None,
        None,
        dacl,
        None,
    )


def _restricted_token(mode: str, sid):
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_ALL_ACCESS
    )
    groups = win32security.GetTokenInformation(token, win32security.TokenGroups)
    logon_sid = next(
        (group_sid for group_sid, attributes in groups
         if int(attributes) & _LOGON_SID_ATTRIBUTE),
        None,
    )
    everyone = win32security.CreateWellKnownSid(win32security.WinWorldSid, None)
    restricting = [sid] if mode == "workspace-write" else []
    if logon_sid is not None:
        restricting.append(logon_sid)
    restricting.append(everyone)
    return win32security.CreateRestrictedToken(
        token,
        _WRITE_RESTRICTED,
        None,
        None,
        [(item, 0) for item in restricting],
    )


def _spawn(token, command: Sequence[str], cwd: Path, env: dict[str, str]) -> int:
    import win32api
    import win32con
    import win32event
    import win32process

    startup = win32process.STARTUPINFO()
    startup.dwFlags |= (
        win32con.STARTF_USESTDHANDLES | win32con.STARTF_USESHOWWINDOW
    )
    startup.wShowWindow = win32con.SW_HIDE
    startup.hStdInput = win32api.GetStdHandle(win32api.STD_INPUT_HANDLE)
    startup.hStdOutput = win32api.GetStdHandle(win32api.STD_OUTPUT_HANDLE)
    startup.hStdError = win32api.GetStdHandle(win32api.STD_ERROR_HANDLE)

    process, _thread, _pid, _tid = win32process.CreateProcessAsUser(
        token,
        None,
        subprocess.list2cmdline(list(command)),
        None,
        None,
        True,
        0,
        env,
        str(cwd),
        startup,
    )
    win32event.WaitForSingleObject(process, win32event.INFINITE)
    return win32process.GetExitCodeProcess(process)


def main(args: list[str]) -> int:
    if len(args) < 4 or args[2] != "--":
        _unavailable("usage: sandbox_win_acl <mode> <workspace> -- <argv...>")

    mode = args[0]
    workspace = Path(args[1]).resolve()
    command = list(args[3:])
    if mode not in _REQUIRED_MODES:
        _unavailable(f"unsupported mode: {mode!r}")
    if not workspace.is_dir():
        _unavailable(f"workspace is not a directory: {workspace}")

    try:
        sid = _write_sid(str(workspace)) if mode == "workspace-write" else None
        if sid is not None:
            _grant_workspace(workspace, sid)
        token = _restricted_token(mode, sid)
    except Exception as exc:  # 任何准备失败都必须拒绝执行
        _unavailable(f"prepare failed: {type(exc).__name__}: {exc}")

    try:
        return _spawn(token, command, workspace, dict(os.environ))
    except Exception as exc:  # 启动失败同样 fail-closed
        _unavailable(f"spawn failed: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
