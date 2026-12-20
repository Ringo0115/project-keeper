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
- Windows 上 ``read-only`` / ``workspace-write`` 再套一层受限令牌
  （``keeper.sandbox_win_acl``）：工作区加写 SID，越界写在 OS 层被拒绝；
- Linux 上 ``read-only`` / ``workspace-write`` 走 ``bwrap`` 优先、纯
  Python Landlock（``keeper.sandbox_linux_landlock``）回退的执行链：
  ``bwrap`` 额外隔离 PID 命名空间与 ``/proc``，Landlock 只依赖内核
  syscall；两者都不可用时 fail-closed；
- 沙箱无法建立时抛 ``SandboxUnavailable``，调用方必须拒绝执行
  （Fail-Closed），绝不回退成裸跑。

策略包装由 ``confine()`` 按平台完成，只返回包装后的 argv、隔离等级
（``full`` / ``partial``）和失败归因器；spawn、超时、进程树清理与临时
目录回收仍统一留在 ``run_sandboxed``。

Windows 受限令牌只限制写，读和进程可见性不受影响（这是该机制的边界）。
Linux 的 Landlock 回退同样只治理文件写；Linux 资源限制（cgroup / rlimit）
与 macOS Seatbelt 还没接。网络隔离不在这一层，见远端 ``DockerRunner``
的 ``--network``。
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from keeper.subprocess_flags import hidden_window_kwargs

_WINDOWS = sys.platform == "win32"
_LINUX = sys.platform.startswith("linux")

# 可用性与隔离等级探测的超时（秒）；每个 runner 各探一次。
PROBE_TIMEOUT_S = 5.0

# 温和终止到强杀之间的宽限时间。
DEFAULT_GRACE_S = 2.0

# Windows 作业对象：句柄关闭时把作业里剩下的所有进程一起杀掉。
# 子进程创建出的后代默认继承作业归属，所以这是 Windows 上最接近
# ``--die-with-parent`` 的原语；同时用它设内存 / 进程数 / CPU 时间上限。
# 默认限额：够跑常规构建，又能拦住死循环 / 内存炸弹 / 进程炸弹。
_DEFAULT_PROCESS_MEMORY_MB = 4096
_DEFAULT_JOB_MEMORY_MB = 8192
_DEFAULT_MAX_PROCESSES = 128
_DEFAULT_CPU_SECONDS = 600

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
    # 本次执行的隔离等级："full" / "partial"；未隔离（full-access 或不支持
    # 的平台 / backend）为 None。
    enforcement: str | None = None
    # 输出里出现当前后端的拒绝方言（EACCES / EROFS / EPERM）：命令运行了，
    # 但写操作被沙箱按策略拦下。
    policy_denied: bool = False


@dataclass(frozen=True)
class FailureClassifier:
    """按当前后端区分「runner 自身失败」与「策略拒绝」。

    - runner 失败：命令根本没有执行（Landlock 125 + ``keeper-landlock:``、
      bwrap 的 ``bwrap:`` 行、Windows runner 的 ``SANDBOX_UNAVAILABLE:``），
      调用方应报沙箱环境错误，不消耗模型自修次数；
    - 策略拒绝：命令执行了，但某次文件操作被内核/ACL 按策略拒绝，stderr
      里带对应拒绝方言，按明确的策略拒绝回传。
    """

    runner_exit_codes: tuple[int, ...] = ()
    runner_prefixes: tuple[str, ...] = ()
    informational_lines: tuple[str, ...] = ()
    denial_signatures: tuple[str, ...] = ()

    def runner_failure(self, result: SandboxResult) -> bool:
        if result.returncode in (0, None) or result.timed_out:
            return False
        if (
            self.runner_exit_codes
            and result.returncode not in self.runner_exit_codes
        ):
            return False
        for line in (result.stderr or "").splitlines():
            stripped = line.strip()
            if not stripped or stripped in self.informational_lines:
                continue
            if any(
                stripped.startswith(prefix) for prefix in self.runner_prefixes
            ):
                return True
        return False

    def policy_denied(self, result: SandboxResult) -> bool:
        if result.returncode in (0, None):
            return False
        stderr = (result.stderr or "").lower()
        return any(
            signature in stderr for signature in self.denial_signatures
        )


@dataclass(frozen=True)
class ConfinedArgv:
    """``confine()`` 的返回：实际要 spawn 的 argv 与边界元数据。"""

    argv: list[str]
    enforcement: str | None = None
    classifier: FailureClassifier | None = None
    env_overrides: Mapping[str, str] = field(default_factory=dict)
    # 需要调用方在命令结束后回收的临时目录（目前只有 Windows 的 .keeper-tmp）。
    temp_dir: Path | None = None


_WINDOWS_ACL_CLASSIFIER = FailureClassifier(
    runner_exit_codes=(125,),
    runner_prefixes=("SANDBOX_UNAVAILABLE:",),
    denial_signatures=(
        "access is denied",
        "access to the path",
        "permission denied",
        "operation not permitted",
    ),
)

_BWRAP_CLASSIFIER = FailureClassifier(
    runner_prefixes=("bwrap: ",),
    denial_signatures=(
        "read-only file system",
        "permission denied",
        "operation not permitted",
    ),
)

_LANDLOCK_CLASSIFIER = FailureClassifier(
    runner_exit_codes=(125,),
    runner_prefixes=("keeper-landlock: ",),
    denial_signatures=(
        "permission denied",
        "read-only file system",
        "operation not permitted",
    ),
)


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


def confine(
    argv: Sequence[str],
    mode: object = "workspace-write",
    workspace_root: str | Path | None = None,
) -> ConfinedArgv:
    """按平台把 ``argv`` 包成受限执行，返回 argv + 隔离等级 + 失败归因器。

    只负责策略表达与包装；spawn、超时、进程树清理和临时目录回收仍归
    ``run_sandboxed``。``full-access``、未给 ``workspace_root``、或没有
    OS 级后端的平台（macOS）原样返回（``enforcement=None``）。
    Windows 保持现有受限令牌 runner 并诚实报告 ``partial``；Linux 走
    ``bwrap`` → Landlock 链，无可用 runner 时抛 ``SandboxUnavailable``。
    """
    mode_name = getattr(mode, "value", mode)
    argv_list = [str(part) for part in argv]
    if workspace_root is None or mode_name not in {
        "read-only",
        "workspace-write",
    }:
        return ConfinedArgv(argv_list)

    workspace_path = Path(workspace_root).resolve()
    if _WINDOWS:
        return _confine_windows(argv_list, mode_name, workspace_path)
    if _LINUX:
        return _confine_linux(argv_list, mode_name, workspace_path)
    return ConfinedArgv(argv_list)


def _confine_windows(
    argv: list[str], mode_name: str, workspace_path: Path
) -> ConfinedArgv:
    temp_dir = workspace_path / ".keeper-tmp"
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    env_overrides = {
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
        "TMPDIR": str(temp_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    runner = Path(__file__).with_name("sandbox_win_acl.py")
    return ConfinedArgv(
        argv=[
            sys.executable,
            str(runner),
            mode_name,
            str(workspace_path),
            "--",
            *argv,
        ],
        enforcement="partial",
        classifier=_WINDOWS_ACL_CLASSIFIER,
        env_overrides=env_overrides,
        temp_dir=temp_dir,
    )


# ------------------------------------------------------------------ Linux

_MAX_LANDLOCK_ABI = 5
_UNSET = object()
_linux_selection: object = _UNSET  # ("bwrap" | "landlock", "full" | "partial") | None


def _reset_linux_probe() -> None:
    """清空 Linux runner 探测缓存（测试用）。"""
    global _linux_selection
    _linux_selection = _UNSET


def _landlock_abi() -> int | None:
    try:
        from keeper.sandbox_linux_landlock import landlock_abi
    except Exception:
        return None
    return landlock_abi()


def _probe_ok(argv: list[str]) -> bool:
    try:
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _bwrap_profile_args(
    mode_name: str, workspace_path: Path | None
) -> list[str]:
    """bwrap 文件策略：只读整棵根，workspace-write 才给 /tmp 与工作区可写。"""
    args = [
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--unshare-pid",
        "--proc",
        "/proc",
        "--die-with-parent",
    ]
    if mode_name == "workspace-write":
        args.extend(["--tmpfs", "/tmp"])
        if workspace_path is not None:
            args.extend(
                ["--bind", str(workspace_path), str(workspace_path)]
            )
    return args


def _probe_bwrap(bwrap: str) -> bool:
    return _probe_ok(
        [
            bwrap,
            *_bwrap_profile_args("read-only", None),
            "--",
            shutil.which("true") or "/bin/true",
        ]
    )


def _landlock_runner_path() -> Path:
    return Path(__file__).with_name("sandbox_linux_landlock.py")


def _probe_landlock() -> bool:
    return _probe_ok(
        [
            sys.executable or "python3",
            str(_landlock_runner_path()),
            "read-only",
            "/",
            "--",
            shutil.which("true") or "/bin/true",
        ]
    )


def _select_linux_runner() -> tuple[str, str] | None:
    """探测一次 Linux runner 链：``bwrap`` 优先，失败回退 Landlock。"""
    bwrap = shutil.which("bwrap")
    if bwrap and _probe_bwrap(bwrap):
        return ("bwrap", "full")
    if _probe_landlock():
        abi = _landlock_abi()
        enforcement = (
            "full"
            if abi is not None and abi >= _MAX_LANDLOCK_ABI
            else "partial"
        )
        return ("landlock", enforcement)
    return None


def _linux_runner() -> tuple[str, str] | None:
    global _linux_selection
    if _linux_selection is _UNSET:
        _linux_selection = _select_linux_runner()
    result = _linux_selection
    return result if isinstance(result, tuple) else None


def _confine_linux(
    argv: list[str], mode_name: str, workspace_path: Path
) -> ConfinedArgv:
    selection = _linux_runner()
    if selection is None:
        raise SandboxUnavailable(
            "no usable Linux sandbox runner: bwrap is missing or cannot "
            "create its profile, and Landlock is not enforced by this kernel. "
            "Install bubblewrap or run on a Landlock-enabled kernel "
            "(Linux >= 5.13)."
        )
    runner, enforcement = selection
    if runner == "bwrap":
        bwrap = shutil.which("bwrap") or "bwrap"
        wrapped = [
            bwrap,
            *_bwrap_profile_args(mode_name, workspace_path),
            "--",
            *argv,
        ]
        return ConfinedArgv(
            wrapped, enforcement=enforcement, classifier=_BWRAP_CLASSIFIER
        )
    wrapped = [
        sys.executable or "python3",
        str(_landlock_runner_path()),
        mode_name,
        str(workspace_path),
        "--",
        *argv,
    ]
    return ConfinedArgv(
        wrapped, enforcement=enforcement, classifier=_LANDLOCK_CLASSIFIER
    )


def run_sandboxed(
    argv: Sequence[str],
    *,
    cwd: str | Path,
    timeout: float,
    env_allow: Iterable[str] = (),
    grace: float = DEFAULT_GRACE_S,
    mode: object = "workspace-write",
    workspace: str | Path | None = None,
    env_extra: Mapping[str, str] | None = None,
) -> SandboxResult:
    """在独立进程组里执行 ``argv``，超时后终止整棵进程树。

    ``confine()`` 决定是否按平台套 OS 级写边界：Windows 用受限令牌 runner
    （``partial``），Linux 走 ``bwrap`` → Landlock（无可用 runner 时
    fail-closed）；``read-only`` / ``workspace-write`` 之外的模式不套。
    runner 起不来时按 Fail-Closed 抛 ``SandboxUnavailable``，不会回退成
    裸跑。

    找不到可执行文件时原样抛 ``FileNotFoundError``；其他启动失败包成
    ``SandboxUnavailable``，由调用方返回错误而不是继续执行。
    """
    env = build_env(env_allow)
    confinement = confine(argv, mode=mode, workspace_root=workspace)
    env.update(confinement.env_overrides)
    if env_extra:
        # 调用方显式要求的内部环境变量（例如验收强制
        # PYTHONDONTWRITEBYTECODE=1），最后写入，优先于平台默认。
        env.update({str(key): str(value) for key, value in env_extra.items()})
    spawn_argv = confinement.argv
    spawn_cwd = Path(cwd)
    is_confined = confinement.enforcement is not None
    temp_dir = confinement.temp_dir

    kwargs: dict[str, object] = {
        "cwd": str(spawn_cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": env,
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

    job = _create_kill_on_close_job() if _WINDOWS else None
    try:
        if is_confined and _WINDOWS and job is None:
            raise SandboxUnavailable("cannot create the sandbox job object")
        try:
            proc = subprocess.Popen(spawn_argv, **kwargs)  # type: ignore[arg-type]
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise SandboxUnavailable(
                f"cannot start sandboxed process: {exc}"
            ) from exc

        if job is not None and not _assign_to_job(job, proc):
            # 受限命令必须进作业对象；否则进程树/资源限额都靠不住。
            _close_job(job)
            job = None
            if is_confined:
                proc.kill()
                raise SandboxUnavailable(
                    "cannot assign the sandboxed process to its job object"
                )

        try:
            result = _run_and_collect(proc, timeout=timeout, grace=grace)
        finally:
            # 正常退出也要清掉命令留下的后代进程（后台常驻脚本、脱离的
            # 守护进程）。Windows 走作业对象，POSIX 走进程组。
            _reap_survivors(proc, job)

        result.enforcement = confinement.enforcement
        classifier = confinement.classifier
        if classifier is not None:
            if classifier.runner_failure(result):
                raise SandboxUnavailable(
                    (result.stderr or "").strip() or "sandbox runner failed"
                )
            result.policy_denied = classifier.policy_denied(result)
        return result
    finally:
        if job is not None:
            _close_job(job)
        _cleanup_temp_dir(temp_dir)


def _cleanup_temp_dir(temp_dir: Path | None) -> None:
    if temp_dir is None:
        return
    # The Windows sandboxed process got this folder as its TEMP; drop it once
    # it is empty (rmdir refuses a non-empty folder, so a command's
    # leftovers stay and a concurrent run is never pulled out from under it)
    # instead of leaving an internal dot-dir in the workspace.
    try:
        temp_dir.rmdir()
    except OSError:
        pass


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


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(0, value)


def _create_kill_on_close_job():
    """Windows: 一个句柄关闭时会杀死全部成员的作业对象。

    同时设置内存 / 进程数 / CPU 时间上限；环境变量可覆盖。任何一步失败
    都返回 ``None``，调用方继续走原有的超时终止路径。
    """
    if not _WINDOWS:
        return None
    try:
        import win32job

        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation
        )
        basic = info["BasicLimitInformation"]
        flags = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

        process_memory_mb = _int_env(
            "KEEPER_SANDBOX_PROCESS_MEMORY_MB", _DEFAULT_PROCESS_MEMORY_MB
        )
        if process_memory_mb:
            info["ProcessMemoryLimit"] = process_memory_mb * 1024 * 1024
            flags |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
        job_memory_mb = _int_env(
            "KEEPER_SANDBOX_JOB_MEMORY_MB", _DEFAULT_JOB_MEMORY_MB
        )
        if job_memory_mb:
            info["JobMemoryLimit"] = job_memory_mb * 1024 * 1024
            flags |= win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
        max_processes = _int_env(
            "KEEPER_SANDBOX_MAX_PROCESSES", _DEFAULT_MAX_PROCESSES
        )
        if max_processes:
            basic["ActiveProcessLimit"] = max_processes
            flags |= win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        cpu_seconds = _int_env(
            "KEEPER_SANDBOX_CPU_SECONDS", _DEFAULT_CPU_SECONDS
        )
        if cpu_seconds:
            # FILETIME 单位是 100ns。
            basic["PerProcessUserTimeLimit"] = cpu_seconds * 10_000_000
            flags |= win32job.JOB_OBJECT_LIMIT_PROCESS_TIME

        basic["LimitFlags"] = flags
        win32job.SetInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation, info
        )
        return job
    except Exception:
        return None


def _assign_to_job(job, proc: subprocess.Popen) -> bool:
    """把刚创建的进程放进作业；失败时返回 False。"""
    if not _WINDOWS or job is None:
        return False
    handle = getattr(proc, "_handle", None)
    if handle is None:
        return False
    try:
        import win32job

        # 传裸 handle 整数；pywin32 对 PyHANDLE 包装的进程句柄会把它当成
        # 需要托管/关闭的对象，子进程反而会挂住。
        win32job.AssignProcessToJobObject(job, int(handle))
        return True
    except Exception:
        return False


def _close_job(job) -> None:
    """关闭作业句柄；KILL_ON_JOB_CLOSE 会顺手清掉剩余成员。"""
    if job is None:
        return
    try:
        job.Close()
    except Exception:
        pass


def _reap_survivors(proc: subprocess.Popen, job) -> None:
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
    "PROBE_TIMEOUT_S",
    "ConfinedArgv",
    "FailureClassifier",
    "SandboxResult",
    "SandboxUnavailable",
    "build_env",
    "confine",
    "env_allow_from_env",
    "run_sandboxed",
]
