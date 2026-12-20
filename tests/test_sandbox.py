# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import keeper.sandbox as sandbox
from keeper.sandbox import (
    FailureClassifier,
    SandboxResult,
    SandboxUnavailable,
    build_env,
    confine,
    env_allow_from_env,
    run_sandboxed,
)
from keeper.permissions import PermissionMode
from keeper.tools.shell import ShellTool


def _run(
    tmp_path: Path, argv: list[str], timeout: float = 10.0, **kwargs
):
    return run_sandboxed(argv, cwd=tmp_path, timeout=timeout, **kwargs)


@pytest.fixture(autouse=True)
def _isolate_linux_probe():
    """进程级探测缓存不能跨测试泄漏（例如 Popen monkeypatch 造成假阴性）。"""
    sandbox._reset_linux_probe()
    yield
    sandbox._reset_linux_probe()


# ---------------------------------------------------------------- env 白名单


def test_build_env_keeps_runtime_vars_and_strips_secrets() -> None:
    env = build_env(
        source={
            "PATH": "/bin",
            "HOME": "/home/demo",
            "DEMO_API_KEY": "secret",
            "GITHUB_TOKEN": "secret",
            "DEMO_PASSWORD": "secret",
            "DEMO_RANDOM": "x",
        }
    )
    assert env == {"PATH": "/bin", "HOME": "/home/demo"}


def test_build_env_extra_allow_list() -> None:
    env = build_env(["DEMO_EXTRA"], source={"DEMO_EXTRA": "x", "PATH": "/bin"})
    assert env["DEMO_EXTRA"] == "x"


def test_build_env_extra_allow_cannot_whitelist_secrets() -> None:
    env = build_env(["DEMO_API_KEY"], source={"DEMO_API_KEY": "secret"})
    assert "DEMO_API_KEY" not in env


def test_env_allow_from_env(monkeypatch) -> None:
    monkeypatch.setenv("KEEPER_SANDBOX_ENV_ALLOW", "A, B ,, ")
    assert env_allow_from_env() == ("A", "B")


def test_subprocess_does_not_inherit_secret(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEMO_API_KEY", "secret")
    result = _run(
        tmp_path,
        [
            sys.executable,
            "-c",
            "import os;print(os.environ.get('DEMO_API_KEY','MISSING'))",
        ],
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "MISSING"


def test_subprocess_keeps_path(monkeypatch, tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        [sys.executable, "-c", "import os;print(bool(os.environ.get('PATH')))"],
    )
    assert result.stdout.strip() == "True"


# ---------------------------------------------------------------- 执行与超时


def test_returns_output_and_exit_code(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        [sys.executable, "-c", "print('hi');raise SystemExit(3)"],
    )
    assert result.returncode == 3
    assert "hi" in result.stdout
    assert not result.timed_out


def test_timeout_marks_timed_out(tmp_path: Path) -> None:
    start = time.monotonic()
    result = _run(
        tmp_path,
        [sys.executable, "-c", "import time;time.sleep(30)"],
        timeout=0.25,
        grace=0.5,
    )
    assert result.timed_out
    assert time.monotonic() - start < 10


def test_normal_exit_kills_descendant_process(tmp_path: Path) -> None:
    """命令正常退出时，它留下的后台进程也必须被清掉。"""
    marker = tmp_path / "beat.txt"
    grand = tmp_path / "grand.py"
    parent = tmp_path / "parent.py"
    grand.write_text(
        "import pathlib,time\n"
        f"p=pathlib.Path({str(marker)!r})\n"
        "i=0\n"
        "while True:\n"
        "    p.write_text(str(i)); i+=1; time.sleep(0.05)\n",
        encoding="utf-8",
    )
    parent.write_text(
        "import pathlib,subprocess,sys,time\n"
        "flags = 0x00000008 | 0x00000200 if sys.platform == 'win32' else 0\n"
        f"c=subprocess.Popen([sys.executable,{str(grand)!r}],"
        " creationflags=flags,"
        " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,"
        " stderr=subprocess.DEVNULL)\n"
        f"m=pathlib.Path({str(marker)!r})\n"
        "end=time.time()+5\n"
        "while not m.exists() and time.time()<end: time.sleep(0.02)\n"
        "print(c.pid)\n",
        encoding="utf-8",
    )
    result = run_sandboxed(
        [sys.executable, str(parent)], cwd=tmp_path, timeout=10
    )
    assert result.returncode == 0
    time.sleep(0.2)
    first = marker.read_text(encoding="utf-8") if marker.exists() else None
    time.sleep(0.8)
    second = marker.read_text(encoding="utf-8") if marker.exists() else None
    assert first == second, "descendant process survived a normal exit"
    # 兜底：Windows 上作业对象分配失败时，测试结束也把可能的逃逸进程清掉。
    # POSIX 由 killpg 清理，没有 taskkill 命令。
    lines = (result.stdout or "").strip().splitlines()
    if sys.platform == "win32" and lines and lines[-1].isdigit():
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", lines[-1]],
            capture_output=True,
        )


def test_timeout_kills_descendant_process(tmp_path: Path) -> None:
    """超时必须杀整组，而不只是直接子进程。"""
    marker = tmp_path / "alive.txt"
    child = (
        "import pathlib,time\n"
        f"p=pathlib.Path({str(marker)!r})\n"
        "while True:\n"
        "    try:\n"
        "        p.write_text(str(time.time()), encoding='utf-8')\n"
        "    except OSError:\n"
        "        pass\n"
        "    time.sleep(0.1)\n"
    )
    parent = (
        "import subprocess,sys,time\n"
        f"subprocess.Popen([sys.executable,'-c',{child!r}])\n"
        "time.sleep(60)\n"
    )
    # 给孙进程足够时间把第一版时间戳写进 marker。
    run_sandboxed(
        [sys.executable, "-c", parent],
        cwd=tmp_path,
        timeout=1.5,
        grace=1.0,
    )
    assert marker.exists()
    first = marker.read_text(encoding="utf-8")
    time.sleep(0.5)
    second = marker.read_text(encoding="utf-8")
    assert first == second, "descendant process is still running after timeout"


# ---------------------------------------------------------------- Fail-Closed


def test_start_failure_is_sandbox_unavailable(monkeypatch, tmp_path: Path) -> None:
    def boom(*_args, **_kwargs):
        raise OSError("sandbox init failed")

    monkeypatch.setattr("keeper.sandbox.subprocess.Popen", boom)
    with pytest.raises(SandboxUnavailable):
        run_sandboxed([sys.executable, "-c", "pass"], cwd=tmp_path, timeout=1)


def test_missing_executable_is_not_sandbox_failure(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_sandboxed(["keeper-no-such-command-xyz"], cwd=tmp_path, timeout=1)


def test_shell_reports_sandbox_unavailable(monkeypatch, tmp_path: Path) -> None:
    def boom(*_args, **_kwargs):
        raise OSError("sandbox init failed")

    monkeypatch.setattr("keeper.sandbox.subprocess.Popen", boom)
    result = ShellTool(tmp_path).execute({"argv": ["python", "-c", "pass"]})
    assert not result.ok
    assert result.content.startswith("ERROR: SANDBOX_UNAVAILABLE")


# ---------------------------------------------------------------- shell 接线


def test_shell_strips_secrets_from_child(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEMO_API_KEY", "secret")
    result = ShellTool(tmp_path).execute(
        {
            "argv": [
                "python",
                "-c",
                "import os;print(os.environ.get('DEMO_API_KEY','MISSING'))",
            ]
        }
    )
    assert result.ok
    assert "MISSING" in result.content


# ---------------------------------------------------------------- OS 级写边界


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL backend")
def test_workspace_write_confines_writes_to_the_workspace(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-blocked.txt"
    tool = ShellTool(tmp_path, permission_mode=PermissionMode.WORKSPACE_WRITE)

    inside = tool.execute(
        {
            "argv": [
                "python",
                "-c",
                f"open({str(tmp_path / 'ok.txt')!r}, 'w').write('ok')",
            ]
        }
    )
    assert inside.ok, inside.content
    assert (tmp_path / "ok.txt").exists()

    blocked = tool.execute(
        {
            "argv": [
                "python",
                "-c",
                f"open({str(outside)!r}, 'w').write('bad')",
            ]
        }
    )
    assert not blocked.ok
    assert not outside.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL backend")
def test_confined_run_leaves_no_temp_dir_in_the_workspace(tmp_path: Path) -> None:
    tool = ShellTool(tmp_path, permission_mode=PermissionMode.WORKSPACE_WRITE)

    result = tool.execute({"argv": ["python", "-c", "print('ok')"]})

    assert result.ok, result.content
    # The sandbox lent the command `.keeper-tmp` as TEMP; it must not linger
    # in the user's workspace once the command is done.
    assert not (tmp_path / ".keeper-tmp").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL backend")
def test_read_only_confines_all_writes(tmp_path: Path) -> None:
    tool = ShellTool(tmp_path, permission_mode=PermissionMode.READ_ONLY)
    result = tool.execute(
        {
            "argv": [
                "python",
                "-c",
                f"open({str(tmp_path / 'x.txt')!r}, 'w').write('x')",
            ]
        }
    )
    assert not result.ok
    assert not (tmp_path / "x.txt").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job limits")
def test_job_memory_limit_is_enforced(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("KEEPER_SANDBOX_PROCESS_MEMORY_MB", "64")
    result = run_sandboxed(
        [
            sys.executable,
            "-c",
            "bytearray(300 * 1024 * 1024)",
        ],
        cwd=tmp_path,
        timeout=20,
    )
    assert not result.timed_out
    assert result.returncode != 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job limits")
def test_job_cpu_limit_is_enforced(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("KEEPER_SANDBOX_CPU_SECONDS", "1")
    start = time.monotonic()
    result = run_sandboxed(
        [sys.executable, "-c", "while True: pass"],
        cwd=tmp_path,
        timeout=20,
    )
    assert not result.timed_out
    assert time.monotonic() - start < 10


# ---------------------------------------------------------------- confine 适配层


def test_confine_leaves_full_access_and_no_workspace_unwrapped(
    tmp_path: Path,
) -> None:
    unwrapped = confine(["true"], "full-access", tmp_path)
    assert unwrapped.enforcement is None
    assert unwrapped.argv == ["true"]
    assert confine(["true"], "workspace-write", None).enforcement is None


def test_failure_classifier_separates_runner_failure_and_policy_denial() -> None:
    landlock = FailureClassifier(
        runner_exit_codes=(125,),
        runner_prefixes=("keeper-landlock: ",),
        denial_signatures=("permission denied",),
    )
    runner_failed = SandboxResult(
        125, "", "keeper-landlock: prepare failed: boom"
    )
    assert landlock.runner_failure(runner_failed)
    # 125 without the runner prefix is an ordinary command result.
    assert not landlock.runner_failure(SandboxResult(125, "", "command says no"))
    # Non-125 with the prefix is not a runner failure (exit gate).
    assert not landlock.runner_failure(
        SandboxResult(1, "", "keeper-landlock: printed by the command")
    )
    denied = SandboxResult(
        1, "", "PermissionError: [Errno 13] Permission denied"
    )
    assert not landlock.runner_failure(denied)
    assert landlock.policy_denied(denied)

    bwrap = FailureClassifier(
        runner_prefixes=("bwrap: ",),
        denial_signatures=("read-only file system",),
    )
    assert bwrap.runner_failure(
        SandboxResult(1, "", "bwrap: Can't find source path")
    )
    denied_ro = SandboxResult(
        1, "", "OSError: [Errno 30] Read-only file system"
    )
    assert not bwrap.runner_failure(denied_ro)
    assert bwrap.policy_denied(denied_ro)


def test_linux_landlock_enforcement_matches_abi(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "_probe_bwrap", lambda _bwrap: False)
    monkeypatch.setattr(sandbox, "_probe_landlock", lambda: True)
    monkeypatch.setattr(sandbox, "_landlock_abi", lambda: 3)
    assert sandbox._select_linux_runner() == ("landlock", "partial")
    monkeypatch.setattr(sandbox, "_landlock_abi", lambda: 5)
    assert sandbox._select_linux_runner() == ("landlock", "full")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL backend")
def test_windows_confine_reports_partial_enforcement(tmp_path: Path) -> None:
    confined = confine(["python", "-c", "pass"], "workspace-write", tmp_path)
    assert confined.enforcement == "partial"
    assert confined.classifier is not None
    assert confined.temp_dir == tmp_path.resolve() / ".keeper-tmp"
    assert (tmp_path / ".keeper-tmp").is_dir()
    assert str(tmp_path.resolve()) in confined.argv


# ---------------------------------------------------------------- Linux 链

_LINUX_ONLY = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux bwrap / Landlock backend"
)


@pytest.fixture
def linux_probe_reset():
    sandbox._reset_linux_probe()
    yield
    sandbox._reset_linux_probe()


def _outside_file(name: str) -> Path:
    return Path.home() / f".keeper-sandbox-{os.getpid()}-{name}"


@_LINUX_ONLY
def test_linux_workspace_write_confines_writes(
    tmp_path: Path, linux_probe_reset
) -> None:
    outside = _outside_file(f"{tmp_path.name}-out.txt")
    tmp_scratch = f"/tmp/keeper-sandbox-{os.getpid()}-{tmp_path.name}"
    try:
        inside = run_sandboxed(
            [
                sys.executable,
                "-c",
                f"open({str(tmp_path / 'inside.txt')!r}, 'w').write('ok')",
            ],
            cwd=tmp_path,
            timeout=15,
            mode=PermissionMode.WORKSPACE_WRITE,
            workspace=tmp_path,
        )
        assert inside.returncode == 0, inside.stderr
        assert inside.enforcement in {"full", "partial"}
        assert not inside.policy_denied
        assert (tmp_path / "inside.txt").exists()

        # /tmp is writable in workspace-write under both backends.
        scratch = run_sandboxed(
            [
                sys.executable,
                "-c",
                "import os\n"
                f"p = {tmp_scratch!r}\n"
                "open(p, 'w').write('tmp-ok')\n"
                "os.unlink(p)\n"
                "print('tmp-ok')",
            ],
            cwd=tmp_path,
            timeout=15,
            mode="workspace-write",
            workspace=tmp_path,
        )
        assert scratch.returncode == 0, scratch.stderr
        assert "tmp-ok" in scratch.stdout

        blocked = run_sandboxed(
            [
                sys.executable,
                "-c",
                f"open({str(outside)!r}, 'w').write('bad')",
            ],
            cwd=tmp_path,
            timeout=15,
            mode="workspace-write",
            workspace=tmp_path,
        )
        assert blocked.returncode not in (0, None)
        assert blocked.policy_denied
        assert not outside.exists()
    finally:
        if outside.exists():
            outside.unlink()
        if Path(tmp_scratch).exists():
            Path(tmp_scratch).unlink()


@_LINUX_ONLY
def test_linux_read_only_only_dev_null_is_writable(
    tmp_path: Path, linux_probe_reset
) -> None:
    host_tmp = Path(f"/tmp/keeper-ro-{os.getpid()}-{tmp_path.name}")
    try:
        blocked_ws = run_sandboxed(
            [
                sys.executable,
                "-c",
                f"open({str(tmp_path / 'ro.txt')!r}, 'w').write('bad')",
            ],
            cwd=tmp_path,
            timeout=15,
            mode=PermissionMode.READ_ONLY,
            workspace=tmp_path,
        )
        assert blocked_ws.returncode not in (0, None)
        assert blocked_ws.policy_denied
        assert not (tmp_path / "ro.txt").exists()

        blocked_tmp = run_sandboxed(
            [
                sys.executable,
                "-c",
                f"open({str(host_tmp)!r}, 'w').write('bad')",
            ],
            cwd=tmp_path,
            timeout=15,
            mode=PermissionMode.READ_ONLY,
            workspace=tmp_path,
        )
        assert blocked_tmp.returncode not in (0, None)
        assert blocked_tmp.policy_denied
        assert not host_tmp.exists()

        dev_null = run_sandboxed(
            [
                sys.executable,
                "-c",
                "open('/dev/null', 'w').write('x'); print('dev-ok')",
            ],
            cwd=tmp_path,
            timeout=15,
            mode=PermissionMode.READ_ONLY,
            workspace=tmp_path,
        )
        assert dev_null.returncode == 0, dev_null.stderr
        assert "dev-ok" in dev_null.stdout
    finally:
        if host_tmp.exists():
            host_tmp.unlink()


@_LINUX_ONLY
def test_linux_shell_marks_policy_denial(
    tmp_path: Path, linux_probe_reset
) -> None:
    outside = _outside_file(f"{tmp_path.name}-shell.txt")
    try:
        tool = ShellTool(tmp_path, permission_mode=PermissionMode.WORKSPACE_WRITE)
        result = tool.execute(
            {
                "argv": [
                    "python",
                    "-c",
                    f"open({str(outside)!r}, 'w').write('bad')",
                ]
            }
        )
        assert not result.ok
        assert result.content.startswith("ERROR: SANDBOX_DENIED")
        assert not outside.exists()
    finally:
        if outside.exists():
            outside.unlink()


@_LINUX_ONLY
def test_linux_prefers_bwrap_and_builds_profile(
    tmp_path: Path, monkeypatch
) -> None:
    sandbox._reset_linux_probe()
    try:
        bwrap = shutil.which("bwrap")
        if not bwrap or not sandbox._probe_bwrap(bwrap):
            pytest.skip("bwrap is not usable on this Linux host")
        sandbox._reset_linux_probe()
        assert sandbox._linux_runner() == ("bwrap", "full")

        workspace_write = confine(
            ["true"], "workspace-write", tmp_path
        )
        argv = workspace_write.argv
        assert Path(argv[0]).name == "bwrap"
        assert workspace_write.enforcement == "full"
        assert "--die-with-parent" in argv
        assert "--unshare-pid" in argv
        assert ["--proc", "/proc"] == argv[argv.index("--proc") :][:2]
        assert ["--ro-bind", "/", "/"] == argv[argv.index("--ro-bind") :][:3]
        assert argv[argv.index("--tmpfs") + 1] == "/tmp"
        bind_index = argv.index("--bind")
        assert argv[bind_index + 1 : bind_index + 3] == [
            str(tmp_path.resolve()),
            str(tmp_path.resolve()),
        ]

        read_only = confine(["true"], "read-only", tmp_path)
        assert read_only.enforcement == "full"
        assert "--tmpfs" not in read_only.argv
        assert "--bind" not in read_only.argv

        result = run_sandboxed(
            [sys.executable, "-c", "print('bwrap-ok')"],
            cwd=tmp_path,
            timeout=15,
            mode=PermissionMode.WORKSPACE_WRITE,
            workspace=tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert "bwrap-ok" in result.stdout
        assert result.enforcement == "full"
    finally:
        sandbox._reset_linux_probe()


@_LINUX_ONLY
def test_linux_falls_back_to_landlock(
    tmp_path: Path, monkeypatch, linux_probe_reset
) -> None:
    monkeypatch.setattr(sandbox, "_probe_bwrap", lambda _bwrap: False)
    selection = sandbox._linux_runner()
    if selection is None or selection[0] != "landlock":
        pytest.skip("Landlock is not available on this kernel")
    assert selection[1] in {"full", "partial"}

    confined = confine([sys.executable, "-c", "print('ll')"], "read-only", tmp_path)
    assert confined.enforcement == selection[1]
    assert any("sandbox_linux_landlock.py" in part for part in confined.argv)

    result = run_sandboxed(
        [sys.executable, "-c", "print('landlock-ok')"],
        cwd=tmp_path,
        timeout=15,
        mode=PermissionMode.WORKSPACE_WRITE,
        workspace=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert "landlock-ok" in result.stdout
    assert result.enforcement == selection[1]


@_LINUX_ONLY
def test_linux_no_runner_fails_closed(
    tmp_path: Path, monkeypatch, linux_probe_reset
) -> None:
    monkeypatch.setattr(sandbox, "_select_linux_runner", lambda: None)
    marker = tmp_path / "should-not-run.txt"
    with pytest.raises(SandboxUnavailable) as excinfo:
        run_sandboxed(
            [
                sys.executable,
                "-c",
                f"open({str(marker)!r}, 'w').write('x')",
            ],
            cwd=tmp_path,
            timeout=10,
            mode=PermissionMode.WORKSPACE_WRITE,
            workspace=tmp_path,
        )
    message = str(excinfo.value)
    assert "bwrap" in message and "Landlock" in message
    assert not marker.exists()
    # 失败结果在进程生命周期内缓存，第二次直接失败。
    with pytest.raises(SandboxUnavailable):
        run_sandboxed(
            [sys.executable, "-c", "print('never')"],
            cwd=tmp_path,
            timeout=10,
            mode="read-only",
            workspace=tmp_path,
        )


@_LINUX_ONLY
def test_linux_runner_failure_raises_sandbox_unavailable(
    tmp_path: Path, monkeypatch, linux_probe_reset
) -> None:
    fake_runner = tmp_path / "fake_landlock_runner.py"
    fake_runner.write_text(
        "import sys\n"
        "print('keeper-landlock: artificial prepare failure', file=sys.stderr)\n"
        "raise SystemExit(125)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sandbox, "_probe_bwrap", lambda _bwrap: False)
    monkeypatch.setattr(sandbox, "_probe_landlock", lambda: True)
    monkeypatch.setattr(sandbox, "_landlock_abi", lambda: 5)
    monkeypatch.setattr(sandbox, "_landlock_runner_path", lambda: fake_runner)
    marker = tmp_path / "never.txt"
    with pytest.raises(SandboxUnavailable) as excinfo:
        run_sandboxed(
            [
                sys.executable,
                "-c",
                f"open({str(marker)!r}, 'w').write('x')",
            ],
            cwd=tmp_path,
            timeout=10,
            mode="read-only",
            workspace=tmp_path,
        )
    assert "artificial prepare failure" in str(excinfo.value)
    assert not marker.exists()
