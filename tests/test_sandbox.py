# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from keeper.sandbox import (
    SandboxUnavailable,
    build_env,
    env_allow_from_env,
    run_sandboxed,
)
from keeper.tools.shell import ShellTool


def _run(
    tmp_path: Path, argv: list[str], timeout: float = 10.0, **kwargs
):
    return run_sandboxed(argv, cwd=tmp_path, timeout=timeout, **kwargs)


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
