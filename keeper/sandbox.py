# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""受控子进程执行：本地 sandbox 的进程边界。

这一层只解决"进程树是否还在控制之下"，不声称是完整的 OS 沙箱：

- 子进程有独立的进程组 / 会话，超时后整组终止，孙进程不会变成孤儿；
- 命令正常退出时同样清理它留下的后代进程：POSIX 补一次进程组
  ``SIGKILL``，Windows 把子进程放进 ``KILL_ON_JOB_CLOSE`` 作业对象并在
  调用结束时关闭句柄，后台常驻进程不能借着父进程退出逃逸；
- 终止先温和（POSIX ``SIGTERM`` / Windows ``taskkill /T``），宽限期后
  才强杀（``SIGKILL`` / ``taskkill /F /T``）；
- 环境变量按白名单构造，API Key / Token / 密码不会进入子进程；
- 沙箱无法建立时抛 ``SandboxUnavailable``，调用方必须拒绝执行
  （Fail-Closed），绝不回退成裸跑。

文件系统边界与网络隔离不在这一层：Windows 上没有轻量的 OS 级方案，
需要那两项能力时应使用云端 ``DockerRunner`` 的每任务容器。
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from keeper.subprocess_flags import hidden_window_kwargs

_WINDOWS = sys.platform == "win32"

# 温和终止到强杀之间的宽限时间。
DEFAULT_GRACE_S = 2.0

# Windows 作业对象：句柄关闭时把作业里剩下的所有进程一起杀掉。
# 子进程创建出的后代默认继承作业归属，所以这是 Windows 上最接近
# ``--die-with-parent`` 的原语。
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x0000_2000

if _WINDOWS:
    import ctypes

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", ctypes.c_ulong),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_ulong),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_ulong),
            ("SchedulingClass", ctypes.c_ulong),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _KERNEL32.CreateJobObjectW.restype = ctypes.c_void_p
    _KERNEL32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _KERNEL32.SetInformationJobObject.restype = ctypes.c_int
    _KERNEL32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_ulong,
    ]
    _KERNEL32.AssignProcessToJobObject.restype = ctypes.c_int
    _KERNEL32.AssignProcessToJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _KERNEL32.CloseHandle.restype = ctypes.c_int
    _KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]

# 运行命令真正需要的变量。这不是一份"安全清单"，而是一份功能清单：
# 缺了它们，git / pip / pytest 会在 Windows 上找不到 DLL 或配置。
_BASE_ENV_ALLOW = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "NUMBER_OF_PROCESSORS",
        "OS",
        "PROCESSOR_ARCHITECTURE",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TZ",
        "USER",
        "LOGNAME",
        "SHELL",
        "PYTHONPATH",
        "PYTHONIOENCODING",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
    }
)

# 即使列进白名单也不放行：名字像是凭据的一律剥掉。
_SENSITIVE_ENV_RE = re.compile(
    r"(API[_-]?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE[_-]?KEY"
    r"|ACCESS[_-]?KEY)",
    re.IGNORECASE,
)


class SandboxUnavailable(RuntimeError):
    """沙箱无法建立。调用方必须拒绝执行，不能降级为裸跑。"""


@dataclass
class SandboxResult:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    killed: bool = False


def build_env(
    extra: Iterable[str] = (),
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """按白名单构造子进程环境；敏感名字永远不通过。"""
    environ = os.environ if source is None else source
    allow = {name.upper() for name in _BASE_ENV_ALLOW}
    for name in extra:
        name = name.strip()
        if name and not _SENSITIVE_ENV_RE.search(name):
            allow.add(name.upper())
    return {
        key: value
        for key, value in environ.items()
        if key.upper() in allow and not _SENSITIVE_ENV_RE.search(key)
    }


def env_allow_from_env(source: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """``KEEPER_SANDBOX_ENV_ALLOW`` 的逗号分隔补充白名单。"""
    environ = os.environ if source is None else source
    raw = environ.get("KEEPER_SANDBOX_ENV_ALLOW", "")
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def run_sandboxed(
    argv: Sequence[str],
    *,
    cwd: str | Path,
    timeout: float,
    env_allow: Iterable[str] = (),
    grace: float = DEFAULT_GRACE_S,
) -> SandboxResult:
    """在独立进程组里执行 ``argv``，超时后终止整棵进程树。

    找不到可执行文件时原样抛 ``FileNotFoundError``；其他启动失败包成
    ``SandboxUnavailable``，由调用方返回错误而不是继续执行。
    """
    kwargs: dict[str, object] = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": build_env(env_allow),
        "shell": False,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if _WINDOWS:
        window_kwargs = hidden_window_kwargs()
        window_kwargs["creationflags"] = window_kwargs.get("creationflags", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        kwargs.update(window_kwargs)
    else:
        # 新会话 = 新进程组，pgid 等于子进程 pid，整组信号不会误伤自己。
        kwargs["start_new_session"] = True

    job: int | None = _create_kill_on_close_job() if _WINDOWS else None
    try:
        try:
            proc = subprocess.Popen(list(argv), **kwargs)  # type: ignore[arg-type]
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise SandboxUnavailable(
                f"cannot start sandboxed process: {exc}"
            ) from exc

        if job is not None and not _assign_to_job(job, proc):
            # 作业归属失败时退回到超时 taskkill 的旧路径；至少不要漏关句柄。
            _close_job(job)
            job = None

        try:
            return _run_and_collect(proc, timeout=timeout, grace=grace)
        finally:
            # 正常退出也要清掉命令留下的后代进程（后台常驻脚本、脱离的
            # 守护进程）。Windows 走作业对象，POSIX 走进程组。
            _reap_survivors(proc, job)
    finally:
        if job is not None:
            _close_job(job)


def _run_and_collect(
    proc: subprocess.Popen, *, timeout: float, grace: float
) -> SandboxResult:
    """等待命令结束；超时时按进程组/进程树终止。"""
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return SandboxResult(proc.returncode, stdout or "", stderr or "")
    except subprocess.TimeoutExpired as exc:
        stdout = _text(exc.stdout)
        stderr = _text(exc.stderr)

    # 先温和终止整组；宽限期内还没退，再强杀。孙子进程可能继承并占住
    # stdout/stderr 管道，所以最后一次等待也必须带超时，不能永久阻塞。
    _signal_tree(proc, force=False)
    try:
        stdout, stderr = proc.communicate(timeout=grace)
    except subprocess.TimeoutExpired as exc:
        stdout = _text(exc.stdout) or stdout
        stderr = _text(exc.stderr) or stderr
        _signal_tree(proc, force=True)
        try:
            stdout, stderr = proc.communicate(timeout=grace)
        except subprocess.TimeoutExpired as exc:
            stdout = _text(exc.stdout) or stdout
            stderr = _text(exc.stderr) or stderr

    return SandboxResult(
        proc.returncode,
        stdout,
        stderr,
        timed_out=True,
        killed=True,
    )


def _create_kill_on_close_job() -> int | None:
    """Windows: 一个句柄关闭时会杀死全部成员的作业对象。

    任何一步失败都返回 ``None``，调用方继续走原有的超时终止路径。
    """
    if not _WINDOWS:
        return None
    try:
        handle = _KERNEL32.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        ok = _KERNEL32.SetInformationJobObject(
            ctypes.c_void_p(handle),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            _KERNEL32.CloseHandle(ctypes.c_void_p(handle))
            return None
        return int(handle)
    except Exception:
        return None


def _assign_to_job(job: int, proc: subprocess.Popen) -> bool:
    """把刚创建的进程放进作业；失败时返回 False。"""
    if not _WINDOWS:
        return False
    handle = getattr(proc, "_handle", None)
    if handle is None:
        return False
    try:
        return bool(
            _KERNEL32.AssignProcessToJobObject(
                ctypes.c_void_p(job), ctypes.c_void_p(int(handle))
            )
        )
    except Exception:
        return False


def _close_job(job: int) -> None:
    """关闭作业句柄；KILL_ON_JOB_CLOSE 会顺手清掉剩余成员。"""
    if not _WINDOWS:
        return
    try:
        _KERNEL32.CloseHandle(ctypes.c_void_p(job))
    except Exception:
        pass


def _reap_survivors(proc: subprocess.Popen, job: int | None) -> None:
    """命令结束后清掉它留下的后代进程；best-effort，不抛异常。

    Windows 有作业对象时由调用方关闭句柄完成清理；没有作业时退回到
    ``taskkill /T``。POSIX 的进程组 id 在后代存活期间仍然有效，直接补
    一次 ``SIGKILL``。直接子进程已被回收，但进程组不会因此消失。
    """
    if _WINDOWS:
        if job is None:
            _signal_tree(proc, force=True)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _signal_tree(proc: subprocess.Popen, *, force: bool) -> None:
    """向子进程所在的整个进程组发信号；best-effort，不抛异常。"""
    if _WINDOWS:
        args = ["taskkill", "/T", "/PID", str(proc.pid)]
        if force:
            args.insert(1, "/F")
        try:
            subprocess.run(
                args,
                capture_output=True,
                timeout=10,
                **hidden_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            pass
        return

    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass
    except OSError:
        with suppress(OSError):
            proc.send_signal(sig)


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


__all__ = [
    "DEFAULT_GRACE_S",
    "SandboxResult",
    "SandboxUnavailable",
    "build_env",
    "env_allow_from_env",
    "run_sandboxed",
]
