# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Windows 子进程的窗口控制。

桌面壳是 ``console=False`` 的 GUI 进程，没有控制台。默认情况下
``subprocess`` 给 ``claude`` / ``codex`` / ``pi`` 这类控制台程序新建进程时，
Windows 会额外弹一个终端窗口。探测一次弹一个，用户打开设置页、派发 worker
时都会看到。``CREATE_NO_WINDOW`` 让程序照常运行、只是不建控制台窗口；
``STARTUPINFO`` 的 ``SW_HIDE`` 再兜住读显示模式的程序。
"""

from __future__ import annotations

import subprocess
import sys


def hidden_window_kwargs() -> dict:
    """``subprocess`` 的 Windows 隐藏窗口参数；其他平台返回空字典。"""
    if sys.platform != "win32":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": startupinfo,
    }


__all__ = ["hidden_window_kwargs"]
