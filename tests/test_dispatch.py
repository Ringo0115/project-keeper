# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from keeper.context import WorkerBrief
from keeper.dispatch import (
    ScopedWriteTool,
    _cli_argv,
    _run_cli,
    _worker_env,
    _worker_registry,
    dispatch_fanout,
    dispatch_one,
)
from keeper.projects import Project, keeper_home
from keeper.sub_agent_config import SubAgentConfigStore
from keeper.tools.dispatch import manager_dispatch_tools
from keeper.workers import worker_memory_path


def project(root: Path) -> Project:
    return Project("demo", "Demo", root, ("built-in", "codex", "pi"), "built-in")


class Approver:
    def __init__(self, answer=True, error=None): self.answer, self.error, self.requests = answer, error, []
    def confirm(self, request):
        self.requests.append(request)
        if self.error: raise self.error
        return self.answer


def codex(monkeypatch, code: str):
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps([sys.executable, "-c", code, "{input}"]))


def test_approval_denied_or_exception_never_launches(tmp_path, monkeypatch):
    codex(monkeypatch, "raise RuntimeError('launched')")
    brief = WorkerBrief("read", "do it", ("src",), ("docs",))
    approver = Approver(False)
    record = dispatch_one(project(tmp_path), brief, "codex", approver)
    assert record.result == "blocked" and "拒绝" in record.summary
    assert "src" in approver.requests[0].detail and "docs" in approver.requests[0].detail
    assert not list(tmp_path.rglob("*.log"))
    record = dispatch_one(project(tmp_path), brief, "codex", Approver(error=TimeoutError()))
    assert record.result == "blocked" and "审批失败" in record.summary


def test_cli_done_failed_empty_and_transcript(tmp_path, monkeypatch):
    brief = WorkerBrief("x", "do", ("src",))
    codex(monkeypatch, "from pathlib import Path; Path('src').mkdir(); Path('src/out.txt').write_text('ok'); print('ok')")
    ok = dispatch_one(project(tmp_path), brief, "codex", Approver())
    assert ok.result == "done" and ok.verified and ok.reply == "ok" and Path(ok.transcript).is_file()
    codex(monkeypatch, "import sys; print('bad', file=sys.stderr); sys.exit(7)")
    failed = dispatch_one(project(tmp_path), brief, "codex", Approver())
    assert failed.result == "failed" and "7" in failed.summary and "bad" in failed.summary
    codex(monkeypatch, "pass")
    empty = dispatch_one(project(tmp_path), brief, "codex", Approver())
    assert empty.result == "failed" and "为空" in empty.summary


def test_cli_success_without_allowed_changes_fails(tmp_path, monkeypatch):
    codex(monkeypatch, "print('I am done')")
    record = dispatch_one(project(tmp_path), WorkerBrief("x", "do", ("src",)), "codex", Approver())
    assert record.result == "failed"
    assert "声称完成但可写范围内无任何改动" in record.summary


def test_cli_read_only_completion_is_unverified(tmp_path, monkeypatch):
    codex(monkeypatch, "print('inspected')")
    record = dispatch_one(project(tmp_path), WorkerBrief("x", "inspect"), "codex", Approver())
    assert record.result == "done" and record.verified is False


def test_cli_timeout_reports_outside_allowed_changes(tmp_path, monkeypatch):
    codex(monkeypatch, "import time; from pathlib import Path; Path('stray.txt').write_text('x'); time.sleep(5)")
    record = dispatch_one(project(tmp_path), WorkerBrief("x", "do", ("src",)), "codex", Approver(), timeout=1.0)
    assert record.result == "interrupted" and "范围外" in record.summary
    assert (tmp_path / "stray.txt").read_text() == "x"


def test_cli_timeout_interrupted(tmp_path, monkeypatch):
    codex(monkeypatch, "import time; time.sleep(2)")
    record = dispatch_one(project(tmp_path), WorkerBrief("x", "do"), "codex", Approver(), timeout=.05)
    assert record.result == "interrupted" and "超时" in record.summary and Path(record.transcript).is_file()


def test_cli_timeout_keeps_already_printed_output(tmp_path, monkeypatch):
    # 先打印再睡死：超时杀树后，文件里已写出的 stdout/stderr 必须留在 transcript。
    code = ("import sys, time; print('TIMEOUT-STDOUT-MARKER', flush=True); "
            "print('TIMEOUT-STDERR-MARKER', file=sys.stderr, flush=True); time.sleep(5)")
    codex(monkeypatch, code)
    record = dispatch_one(project(tmp_path), WorkerBrief("slow", "do"), "codex", Approver(), timeout=1.0)
    assert record.result == "interrupted" and "超时" in record.summary
    assert "TIMEOUT-STDOUT-MARKER" in record.reply
    transcript = Path(record.transcript).read_text(encoding="utf-8")
    stdout_at = transcript.index("TIMEOUT-STDOUT-MARKER")
    stderr_marker_at = transcript.index("TIMEOUT-STDERR-MARKER")
    # stdout 落在 STDOUT 段、stderr 落在 STDERR 段——两个文件不能被合并。
    assert transcript.index("STDOUT:") < stdout_at < transcript.index("STDERR:") < stderr_marker_at


def test_external_worker_memory_violation_restores_and_fails(tmp_path, monkeypatch):
    target = tmp_path / "keeper" / "DECISIONS.md"
    target.parent.mkdir(parents=True)
    target.write_text("before", encoding="utf-8")
    script = "from pathlib import Path; Path('keeper/DECISIONS.md').write_text('after'); print('reply')"
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps([sys.executable, "-c", script, "{input}"]))
    record = dispatch_one(project(tmp_path), WorkerBrief("x", "do", ("src",)), "codex", Approver())
    assert record.result == "failed" and "违规写了项目记忆文件" in record.summary
    assert target.read_text(encoding="utf-8") == "before"
    assert Path(record.transcript).is_file()


def test_fanout_parallel_waits_for_all_and_preserves_order(tmp_path, monkeypatch):
    code = "import time,sys; from pathlib import Path; time.sleep(.25); Path('out').mkdir(exist_ok=True); Path('out/'+sys.argv[-1][:1]+'.txt').write_text('ok'); print('ok')"
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps([sys.executable,"-c",code,"{input}"]))
    monkeypatch.setenv("KEEPER_WORKER_PI_ARGV", json.dumps([sys.executable,"-c",code,"{input}"]))
    briefs = [WorkerBrief("a", "A"), WorkerBrief("b", "B")]
    start = time.monotonic()
    records = dispatch_fanout(project(tmp_path), briefs, ["codex", "pi"], Approver())
    elapsed = time.monotonic() - start
    assert [r.result for r in records] == ["done", "done"]
    assert elapsed < .7


@pytest.mark.parametrize("briefs,workers", [
    ([WorkerBrief("a","1")], ["codex"]),
    ([WorkerBrief(str(i),str(i)) for i in range(6)], ["codex"]*6),
    ([WorkerBrief("same","1"),WorkerBrief("SAME","2")], ["codex","pi"]),
])
def test_fanout_validates_count_and_labels(tmp_path, briefs, workers):
    with pytest.raises(ValueError): dispatch_fanout(project(tmp_path), briefs, workers, Approver())


def test_fanout_failure_does_not_cancel_sibling(tmp_path, monkeypatch):
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps([sys.executable,"-c","import sys;sys.exit(3)","{input}"]))
    monkeypatch.setenv("KEEPER_WORKER_PI_ARGV", json.dumps([sys.executable,"-c","print('survived')","{input}"]))
    records = dispatch_fanout(project(tmp_path), [WorkerBrief("bad","x"),WorkerBrief("ok","x")],
                              ["codex","pi"], Approver())
    assert [r.result for r in records] == ["failed", "done"]


def test_cli_argv_resolves_existing_executable(monkeypatch):
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps([sys.executable, "-c", "print(1)", "{input}"]))
    argv = _cli_argv("codex", "hello")
    assert argv[0] == shutil.which(sys.executable) and Path(argv[0]).is_file()
    assert argv[1:] == ["-c", "print(1)", "hello"]


def test_cli_argv_uses_explicit_dispatch_env_snapshot(monkeypatch):
    monkeypatch.delenv("KEEPER_WORKER_CODEX_ARGV", raising=False)
    monkeypatch.setattr("keeper.dispatch.shutil.which", lambda _name: sys.executable)
    env = {"KEEPER_WORKER_CODEX_ARGV": json.dumps([sys.executable, "-c", "print(1)", "{input}"])}
    argv = _cli_argv("codex", "hello", env=env)
    assert argv[1:] == ["-c", "print(1)", "hello"]


def test_cli_argv_rejects_missing_executable(monkeypatch):
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps(["keeper-no-such-cli-xyz", "{input}"]))
    with pytest.raises(ValueError) as exc:
        _cli_argv("codex", "hello")
    assert "keeper-no-such-cli-xyz" in str(exc.value)
    assert "KEEPER_WORKER_CODEX_ARGV" in str(exc.value)


def test_cli_argv_resolves_env_argv0(monkeypatch):
    monkeypatch.setenv("KEEPER_WORKER_PI_ARGV", json.dumps([sys.executable, "{input}"]))
    argv = _cli_argv("pi", "task text")
    assert argv == [shutil.which(sys.executable), "task text"]


def test_worker_dispatch_uses_transport_path(tmp_path, monkeypatch):
    calls = []

    def fake_transport(argv, context, root, timeout, slug):
        calls.append((slug, context))
        return "sdk reply", "", 0

    monkeypatch.setattr("keeper.dispatch._transport_run", fake_transport)
    monkeypatch.setattr("keeper.dispatch.shutil.which", lambda _name: sys.executable)
    brief = WorkerBrief("sdk", "do", ("src",))
    record = dispatch_one(project(tmp_path), brief, "claude-code", Approver())
    assert record.result == "failed"  # no allowed-scope change was made
    assert record.reply == "sdk reply"
    assert calls and calls[0][0] == "claude-code"


def test_worker_argv_override_skips_transport(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "keeper.dispatch._transport_run",
        lambda *a, **k: pytest.fail("transport must not run for an argv override"),
    )
    code = "from pathlib import Path; Path('src').mkdir(); Path('src/fallback.txt').write_text('ok'); print('popen reply')"
    monkeypatch.setenv("KEEPER_WORKER_CLAUDE_CODE_ARGV", json.dumps([sys.executable, "-c", code, "{input}"]))
    record = dispatch_one(project(tmp_path), WorkerBrief("fallback", "do", ("src",)), "claude-code", Approver())
    assert record.result == "done" and record.verified and record.reply == "popen reply"
    assert (tmp_path / "src" / "fallback.txt").read_text() == "ok"


def test_transport_unavailable_falls_back_to_cli(tmp_path, monkeypatch):
    from keeper.dispatch import _TransportUnavailable

    def unavailable(*args, **kwargs):
        raise _TransportUnavailable("not ready")

    calls = []
    monkeypatch.setattr("keeper.dispatch._transport_run", unavailable)
    monkeypatch.setattr("keeper.dispatch.shutil.which", lambda _name: sys.executable)
    monkeypatch.setattr(
        "keeper.dispatch._run_cli",
        lambda *args, **kwargs: calls.append(args) or ("popen reply", "", 0),
    )
    record = dispatch_one(
        project(tmp_path), WorkerBrief("fallback", "do", ("src",)),
        "claude-code", Approver())
    assert calls and calls[0][4] == "claude-code"
    assert record.reply == "popen reply"


def test_transport_timeout_keeps_partial_text(tmp_path, monkeypatch):
    def timed_out(argv, context, root, timeout, slug):
        raise subprocess.TimeoutExpired(argv, timeout, output="sdk partial")

    monkeypatch.setattr("keeper.dispatch._transport_run", timed_out)
    monkeypatch.setattr("keeper.dispatch.shutil.which", lambda _name: sys.executable)
    record = dispatch_one(
        project(tmp_path), WorkerBrief("timeout", "do"), "claude-code",
        Approver(), timeout=.05)
    assert record.result == "interrupted"
    assert "sdk partial" in record.reply
    assert "sdk partial" in Path(record.transcript).read_text(encoding="utf-8")


def test_codex_default_template_enables_workspace_write(monkeypatch):
    monkeypatch.delenv("KEEPER_WORKER_CODEX_ARGV", raising=False)
    monkeypatch.setattr("keeper.dispatch.shutil.which", lambda _name: sys.executable)
    argv = _cli_argv("codex", "x")
    assert argv[1:] == ["exec", "-", "-s", "workspace-write"]


def test_builtin_registry_and_manager_only_dispatch_tools(tmp_path):
    names = _worker_registry(tmp_path, WorkerBrief("x", "do", ("src",)), "built-in").names()
    assert set(names) == {
        "read_file", "list_dir", "search", "glob", "write_file", "submit_result"
    }
    assert not {"dispatch_task", "dispatch_fanout", "shell", "update_memory",
                "request_memory_checkpoint", "complete_task", "block_task",
                "edit"} & set(names)
    assert {tool.name for tool in manager_dispatch_tools(project(tmp_path), Approver())} == {
        "dispatch_task", "dispatch_fanout"
    }


def test_manager_cli_requires_registered_project(tmp_path, monkeypatch, capsys):
    from keeper.cli import _manager_main
    monkeypatch.chdir(tmp_path)
    assert _manager_main([]) == 2
    assert "已注册项目" in capsys.readouterr().err


def test_scoped_writer_blocks_memory_escape_symlink_and_forbidden(tmp_path):
    brief = WorkerBrief("x", "do", ("src",), ("src/private",))
    tool = ScopedWriteTool(tmp_path, brief, "codex")
    paths = ["keeper/DECISIONS.md", "../outside.md",
             str(tmp_path / "keeper" / "LESSONS.md"),
             "src/private/secret.txt", "outside/file.txt"]
    for path in paths:
        assert not tool.execute({"path": path, "content": "bad"}).ok, path
    memory = tmp_path / "keeper"
    memory.mkdir(parents=True)
    (memory / "DECISIONS.md").write_text("keep", encoding="utf-8")
    assert not tool.execute({"path": "keeper/DECISIONS.md", "content": "bad"}).ok
    private = worker_memory_path(tmp_path, "codex")
    result = tool.execute({"path": str(private), "content": "private note"})
    assert result.ok and private.read_text(encoding="utf-8") == "private note"
    (tmp_path / "src").mkdir()
    try:
        (tmp_path / "src" / "link").symlink_to(memory / "DECISIONS.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    assert not tool.execute({"path": "src/link", "content": "bad"}).ok


# ---------------------------------------------------------------------------
# per-agent 配置接入派发（A2）
# ---------------------------------------------------------------------------


def _store() -> SubAgentConfigStore:
    return SubAgentConfigStore(str(keeper_home() / "sub_agent_config.json"))


def test_cli_argv_appends_store_params(monkeypatch):
    monkeypatch.setenv("KEEPER_WORKER_CODEX_ARGV", json.dumps([sys.executable, "{input}"]))
    _store().set("codex", {"model": "gpt-5", "effort": "high"})
    argv = _cli_argv("codex", "hello")
    assert argv[0] == shutil.which(sys.executable)
    assert argv[1:] == ["hello", "-m", "gpt-5", "-c", "model_reasoning_effort=high"]


def test_cli_argv_locate_override_replaces_binary(tmp_path, monkeypatch):
    binary = tmp_path / "myagent.exe"
    binary.write_text("", encoding="utf-8")
    _store().set_override("codex", binary=str(binary))
    seen = []
    monkeypatch.setattr(
        "keeper.dispatch.shutil.which", lambda name: seen.append(name) or str(binary)
    )
    argv = _cli_argv("codex", "hello")
    assert seen == [str(binary)]
    assert argv[0] == str(binary)


def test_worker_env_merges_locate_path_env_and_params(tmp_path):
    binary = tmp_path / "dsh.exe"
    binary.write_text("", encoding="utf-8")
    node = tmp_path / "node"
    node.mkdir()
    _store().set_override(
        "dsh", binary=str(binary), path_prepend=[str(node)],
        env={"KEEPER_TEST_LOCATE": "1"},
    )
    _store().set("dsh", {"permission-mode": "read-only"})
    env = _worker_env("dsh")
    assert env["PATH"].split(os.pathsep)[0] == str(node)
    assert env["KEEPER_TEST_LOCATE"] == "1"
    assert env["DSH_PERMISSION_MODE"] == "read-only"


def test_worker_env_is_none_without_config_file():
    assert _worker_env("codex") is None


def test_run_cli_passes_worker_env_to_child(tmp_path):
    binary = tmp_path / "dsh.exe"
    binary.write_text("", encoding="utf-8")
    _store().set_override("dsh", binary=str(binary), env={"KEEPER_TEST_CHILD": "yes"})
    code = "import os; print(os.environ.get('KEEPER_TEST_CHILD', ''))"
    stdout, _stderr, rc = _run_cli(
        [sys.executable, "-c", code], "", tmp_path, 10, "dsh"
    )
    assert (stdout.strip(), rc) == ("yes", 0)


def test_transport_receives_store_model_and_effort(tmp_path, monkeypatch):
    from keeper.transports.base import TransportEvent

    captured = {}

    class FakeTransport:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.process_id = None

        async def start(self, *args, **kwargs):
            return None

        async def send(self, message):
            return None

        async def read_stream(self):
            yield TransportEvent(
                event_type="turn_complete", data={"cause": "success"})

        async def stop(self):
            return None

    monkeypatch.setattr(
        "keeper.transports.claude_sdk_transport.ClaudeSDKTransport",
        FakeTransport,
    )
    monkeypatch.setattr(
        "keeper.transports.claude_sdk_transport.HAS_SDK", True)
    monkeypatch.setattr("keeper.dispatch.shutil.which", lambda _name: sys.executable)
    _store().set("claude-code", {"model": "opus", "effort": "high"})
    dispatch_one(
        project(tmp_path), WorkerBrief("sdk", "do", ("src",)),
        "claude-code", Approver())
    assert captured["model"] == "opus"
    assert captured["effort"] == "high"
    assert captured["approval_mode"] == "auto"


def test_dispatch_transcript_argv_contains_store_flags(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "KEEPER_WORKER_PI_ARGV", json.dumps([sys.executable, "-c", "print('ok')"])
    )
    _store().set("pi", {"model": "some/model"})
    record = dispatch_one(project(tmp_path), WorkerBrief("pi", "do"), "pi", Approver())
    text = Path(record.transcript).read_text(encoding="utf-8")
    assert '"--model", "some/model"' in text
