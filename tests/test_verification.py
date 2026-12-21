# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""本地验收与失败自修闭环（阶段 1）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from keeper.dispatch import CompletionRecord
from keeper.llm import LLMResponse
from keeper.permissions import PermissionMode
from keeper.projects import (
    RegistryError,
    load_registry,
    register_project,
    registry_path,
    set_project,
)
from keeper.session import Session
from keeper.task_runner import (
    prepare_task_run,
    run_manager_verdict,
    run_task_once,
    run_task_worker,
)
from keeper.tasks import TaskStore
from keeper.tools.base import Tool, ToolResult
from keeper.tools.fs import ReadFileTool
from keeper.tools.registry import Registry
from keeper.tools.tasks import CompleteTaskTool
from keeper.verification import (
    READ_ONLY_SKIP_NOTE,
    build_fix_prompt,
    clean_failure_output,
    evaluate_task_verification,
    run_local_verification,
)

PY = sys.executable


class FakeLLM:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)

    async def chat(self, messages, tools=None, temperature=None, **kwargs) -> LLMResponse:
        if not self._responses:
            raise AssertionError("FakeLLM ran out of responses")
        return LLMResponse(message=self._responses.pop(0), usage={})


class Approver:
    def __init__(self, answer: bool = True) -> None:
        self.answer = answer
        self.requests: list = []

    def confirm(self, request) -> bool:
        self.requests.append(request)
        return self.answer


def _final(text: str = "done") -> dict:
    return {"role": "assistant", "content": text}


def _tool_call(name: str, arguments: str = "{}", call_id: str = "call_1") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
        ],
    }


class WriteMarkerTool(Tool):
    name = "write_marker"
    description = "test helper: write a marker file"
    parameters = {"type": "object", "properties": {}}

    def __init__(self, root: Path, content: str = "fixed") -> None:
        self.root = root
        self.content = content

    def execute(self, args: dict) -> ToolResult:
        (self.root / "result.txt").write_text(self.content, encoding="utf-8")
        return ToolResult(ok=True, content="wrote marker")


def _register(tmp_path: Path, commands, **kwargs):
    workers = kwargs.pop("workers", ("built-in", "codex", "pi"))
    return register_project(
        tmp_path,
        project_id=kwargs.pop("project_id", "demo"),
        workers=workers,
        default_worker=kwargs.pop("default_worker", workers[0]),
        verify_commands=commands,
        **kwargs,
    )


def _run_task(
    store: TaskStore,
    task_id: str,
    root: Path,
    responses: list[dict],
    *,
    registry: Registry | None = None,
    max_steps: int = 8,
    permission_mode: PermissionMode = PermissionMode.WORKSPACE_WRITE,
):
    prepared = prepare_task_run(store, task_id, root, "test-model")
    fake = FakeLLM(responses)
    try:
        events = list(
            run_task_once(
                prepared,
                llm=fake,
                registry=registry or Registry([ReadFileTool(root)]),
                approver=None,
                max_steps=max_steps,
                permission_mode=permission_mode,
            )
        )
    finally:
        prepared.session.close()
    return prepared, events


# ------------------------------------------------------------------ 项目配置


def test_project_verify_config_roundtrip_and_validation(tmp_path: Path):
    project = _register(
        tmp_path,
        (("python", "-m", "pytest", "-q"),),
        verify_max_retries=1,
        verify_timeout_seconds=30,
        verify_deadline_seconds=90,
    )
    assert project.verify_commands == (("python", "-m", "pytest", "-q"),)
    assert project.verify_max_retries == 1
    assert project.verify_timeout_seconds == 30
    assert project.verify_deadline_seconds == 90

    raw = json.loads(registry_path().read_text(encoding="utf-8"))
    saved = raw["projects"]["demo"]
    assert saved["verify_commands"] == [["python", "-m", "pytest", "-q"]]
    assert saved["verify_max_retries"] == 1

    updated = set_project(
        "demo",
        verify_commands=(("py", "-c", "print(1)"),),
        verify_max_retries=3,
        verify_timeout_seconds=10,
        verify_deadline_seconds=20,
    )
    assert updated.verify_commands == (("py", "-c", "print(1)"),)
    assert load_registry().projects["demo"].verify_commands == (
        ("py", "-c", "print(1)"),
    )

    cleared = set_project("demo", verify_commands=())
    assert cleared.verify_commands == ()

    with pytest.raises(RegistryError, match="verify_commands"):
        set_project("demo", verify_commands=[["python", ""]])
    with pytest.raises(RegistryError, match="verify_commands"):
        set_project("demo", verify_commands="pytest -q")  # type: ignore[arg-type]
    with pytest.raises(RegistryError, match="verify_max_retries"):
        set_project("demo", verify_max_retries=-1)
    with pytest.raises(RegistryError, match="verify_timeout_seconds"):
        set_project("demo", verify_timeout_seconds=0)


def test_cli_project_set_show_verify_config(tmp_path: Path, capsys):
    from keeper.cli import main

    assert main([
        "project", "register", str(tmp_path), "--id", "demo", "--manager-default"
    ]) == 0
    capsys.readouterr()
    assert main([
        "project", "set", "demo",
        "--verify-command", json.dumps([PY, "-c", "raise SystemExit(0)"]),
        "--verify-max-retries", "4",
        "--verify-timeout-seconds", "15",
        "--verify-deadline-seconds", "45",
    ]) == 0
    assert main(["project", "show", "demo"]) == 0
    out = capsys.readouterr().out
    assert "verify_max_retries: 4" in out
    assert "verify_timeout_seconds: 15" in out
    assert "verify_deadline_seconds: 45" in out
    assert json.dumps([PY, "-c", "raise SystemExit(0)"]) in out

    assert main(["project", "set", "demo", "--verify-command", "not-json"]) == 2
    assert "JSON" in capsys.readouterr().err
    assert main(["project", "set", "demo", "--clear-verify-commands"]) == 0
    capsys.readouterr()
    assert main(["project", "show", "demo"]) == 0
    assert "verify_commands: []" in capsys.readouterr().out


def test_web_project_verify_config_roundtrip_and_validation(tmp_path: Path):
    from fastapi.testclient import TestClient

    from keeper.web.app import create_app

    client = TestClient(create_app())
    register_project(tmp_path, project_id="demo")

    response = client.put(
        "/api/v2/projects/demo",
        json={
            "verify_commands": [["python", "-m", "pytest", "-q"], ["py", "-c", "print(1)"]],
            "verify_max_retries": 1,
            "verify_timeout_seconds": 60,
            "verify_deadline_seconds": 180,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["verify_commands"] == [
        ["python", "-m", "pytest", "-q"],
        ["py", "-c", "print(1)"],
    ]
    assert body["verify_max_retries"] == 1
    assert body["verify_timeout_seconds"] == 60
    assert body["verify_deadline_seconds"] == 180
    assert load_registry().projects["demo"].verify_commands == (
        ("python", "-m", "pytest", "-q"),
        ("py", "-c", "print(1)"),
    )

    fetched = client.get("/api/v2/projects/demo").json()
    assert fetched["verify_commands"][0] == ["python", "-m", "pytest", "-q"]

    assert client.put(
        "/api/v2/projects/demo", json={"verify_commands": "pytest -q"}
    ).status_code == 400
    assert client.put(
        "/api/v2/projects/demo", json={"verify_commands": [["python", ""]]}
    ).status_code == 400
    assert client.put(
        "/api/v2/projects/demo", json={"verify_max_retries": -1}
    ).status_code == 400
    assert client.put(
        "/api/v2/projects/demo", json={"verify_timeout_seconds": True}
    ).status_code == 400

    cleared = client.put("/api/v2/projects/demo", json={"verify_commands": []})
    assert cleared.status_code == 200
    assert cleared.json()["verify_commands"] == []


# --------------------------------------------------------------- 本地执行函数


def test_local_verification_runs_in_working_root_cleans_output_and_env(tmp_path: Path):
    root = tmp_path / "repo"
    work = tmp_path / "worktree"
    root.mkdir()
    work.mkdir()
    (work / "marker.txt").write_text("WORKTREE", encoding="utf-8")

    outcome = run_local_verification(
        (
            (
                PY,
                "-c",
                "import os,pathlib,sys;"
                "assert os.environ.get('PYTHONDONTWRITEBYTECODE')=='1';"
                "assert pathlib.Path('marker.txt').read_text()=='WORKTREE';"
                "pathlib.Path('wrote.txt').write_text(os.getcwd())",
            ),
        ),
        working_root=work,
        permission_mode=PermissionMode.WORKSPACE_WRITE,
        timeout_seconds=10,
        deadline_seconds=30,
    )
    assert outcome.passed is True
    assert (work / "wrote.txt").is_file()
    assert not (root / "wrote.txt").exists()

    failed = run_local_verification(
        (
            (
                PY,
                "-c",
                "import sys; sys.stderr.write('\\x1b[31mBOOM\\x1b[0m\\r\\n'); sys.exit(3)",
            ),
        ),
        working_root=work,
        timeout_seconds=10,
        deadline_seconds=30,
    )
    assert failed.passed is False
    assert failed.exit_code == 3
    assert failed.output == "BOOM"
    assert "\x1b" not in failed.output


def test_local_verification_read_only_skips_without_running(tmp_path: Path):
    marker = tmp_path / "ran.txt"
    outcome = run_local_verification(
        ((PY, "-c", f"import pathlib,sys; pathlib.Path({str(marker)!r}).write_text('x'); sys.exit(1)"),),
        working_root=tmp_path,
        permission_mode=PermissionMode.READ_ONLY,
        timeout_seconds=10,
        deadline_seconds=30,
    )
    assert outcome.passed is True
    assert outcome.skipped is True
    assert outcome.skip_reason == READ_ONLY_SKIP_NOTE
    assert not marker.exists()


def test_local_verification_missing_command_is_config_error(tmp_path: Path):
    outcome = run_local_verification(
        (("definitely-missing-keeper-verify-command",),),
        working_root=tmp_path,
        timeout_seconds=10,
        deadline_seconds=30,
    )
    assert outcome.passed is False
    assert outcome.config_error is True
    assert "配置错误" in outcome.output

    missing_root = run_local_verification(
        ((PY, "-c", "pass"),),
        working_root=tmp_path / "missing",
        timeout_seconds=10,
        deadline_seconds=30,
    )
    assert missing_root.config_error is True


def test_local_verification_deadline_shrinks_command_budget(monkeypatch, tmp_path: Path):
    calls: list[float] = []

    def fake_run(argv, **kwargs):
        calls.append(kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout="", stderr="", timed_out=False)

    clock = iter([100.0, 100.0, 110.0])
    monkeypatch.setattr("keeper.verification.time.monotonic", lambda: next(clock))
    monkeypatch.setattr("keeper.verification.run_sandboxed", fake_run)
    monkeypatch.setattr("keeper.verification.shutil.which", lambda name: name)

    outcome = run_local_verification(
        (("one",), ("two",)),
        working_root=tmp_path,
        timeout_seconds=300,
        deadline_seconds=50,
    )
    assert outcome.passed is True
    assert calls == [50.0, 40.0]

    expired_clock = iter([100.0, 200.0])
    monkeypatch.setattr(
        "keeper.verification.time.monotonic", lambda: next(expired_clock)
    )
    calls.clear()
    expired = run_local_verification(
        (("one",),),
        working_root=tmp_path,
        timeout_seconds=300,
        deadline_seconds=50,
    )
    assert calls == []
    assert expired.passed is False
    assert expired.timed_out is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path / .cmd launch")
def test_local_verification_windows_backslash_path_and_cmd_wrapper(tmp_path: Path):
    cmd = tmp_path / "wrapper.cmd"
    cmd.write_text(
        "@echo off\r\necho CMD-OK %1\r\nexit /b 0\r\n", encoding="utf-8"
    )
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    relative = scripts / "rel.cmd"
    relative.write_text("@echo off\r\nexit /b 0\r\n", encoding="utf-8")
    outcome = run_local_verification(
        (
            (str(cmd), "arg1"),
            (PY.replace("/", "\\"), "-c", "print('PY-OK')"),
            ("scripts\\rel.cmd",),
        ),
        working_root=tmp_path,
        timeout_seconds=15,
        deadline_seconds=30,
    )
    assert outcome.passed is True, outcome


def test_full_access_still_runs_verification_as_workspace_write(tmp_path: Path):
    marker = tmp_path / "ran.txt"
    outcome = run_local_verification(
        (
            (
                PY,
                "-c",
                "import os,pathlib;"
                f"pathlib.Path({str(marker)!r}).write_text('yes');"
                "assert os.environ.get('PYTHONDONTWRITEBYTECODE')=='1'",
            ),
        ),
        working_root=tmp_path,
        permission_mode=PermissionMode.FULL_ACCESS,
        timeout_seconds=10,
        deadline_seconds=30,
    )
    assert outcome.passed is True
    assert marker.is_file()


def test_shared_pure_helpers_strip_and_prompt():
    assert clean_failure_output("out", "\x1b[31mERR\x1b[0m\r\n") == "ERR"
    prompt = build_fix_prompt(
        task_prompt="修 bug",
        acceptance_criteria=["测试通过"],
        failure_number=1,
        max_retries=2,
        outcome=run_local_verification(
            ((PY, "-c", "import sys; sys.stderr.write('Oops'); sys.exit(2)"),),
            working_root=Path("."),
            timeout_seconds=10,
            deadline_seconds=30,
        ),
    )
    assert "修 bug" in prompt
    assert "Oops" in prompt
    assert "1/2" in prompt


# ------------------------------------------------------- 内置 loop + CompleteTask


def test_builtin_loop_complete_task_failure_returns_clean_error_and_self_fixes(
    tmp_path: Path,
):
    _register(
        tmp_path,
        (
            (
                PY,
                "-c",
                "import pathlib,sys\n"
                "p = pathlib.Path('result.txt')\n"
                "text = p.read_text(encoding='utf-8') if p.exists() else ''\n"
                "if text != 'fixed':\n"
                "    sys.stderr.write('\\x1b[31mNOT FIXED YET\\x1b[0m\\r\\n')\n"
                "    sys.exit(3)\n",
            ),
        ),
        verify_max_retries=2,
    )
    store = TaskStore.load(tmp_path)
    task = store.add("修好 result.txt")
    prepared = prepare_task_run(store, task.id, tmp_path, "test-model")
    fake = FakeLLM(
        [
            _tool_call("complete_task"),
            _tool_call("write_marker"),
            _tool_call("complete_task", call_id="call_2"),
            _final("完成了"),
        ]
    )
    try:
        events = list(
            run_task_once(
                prepared,
                llm=fake,
                registry=Registry([ReadFileTool(tmp_path), WriteMarkerTool(tmp_path)]),
                approver=None,
                max_steps=8,
            )
        )
    finally:
        prepared.session.close()

    complete_results = [
        e.output
        for e in events
        if type(e).__name__ == "ToolResultEvent" and e.name == "complete_task"
    ]
    assert len(complete_results) == 2
    assert complete_results[0].startswith("ERROR: verification failed (1/2)")
    assert "NOT FIXED YET" in complete_results[0]
    assert "\x1b" not in complete_results[0]
    assert store.get(task.id).status == "done"
    assert store.get(task.id).verify_failures == 0
    assert store.get(task.id).attempts[-1].outcome == "done"


def test_complete_task_exhaustion_blocks_and_count_persists_across_recover(
    tmp_path: Path,
):
    _register(
        tmp_path,
        ((PY, "-c", "import sys; sys.stderr.write('STILL BROKEN'); sys.exit(1)"),),
        verify_max_retries=1,
    )
    store = TaskStore.load(tmp_path)
    task = store.add("总是失败")
    prepared = prepare_task_run(store, task.id, tmp_path, "test-model")
    try:
        events = list(
            run_task_once(
                prepared,
                llm=FakeLLM([_tool_call("complete_task"), _final("没修好")]),
                registry=Registry([ReadFileTool(tmp_path)]),
                approver=None,
                max_steps=4,
            )
        )
    finally:
        prepared.session.close()
    # 第一次失败未超限：任务仍 running，循环最终以最终回答收尾 → 回队列。
    reloaded = TaskStore.load(tmp_path)
    assert reloaded.get(task.id).status == "queued"
    assert reloaded.get(task.id).verify_failures == 1

    # 模拟重启恢复后重领：失败计数不能归零，再失败一次就超过 1 次上限。
    prepared2 = prepare_task_run(reloaded, task.id, tmp_path, "test-model")
    try:
        list(
            run_task_once(
                prepared2,
                llm=FakeLLM([_tool_call("complete_task"), _final("还是失败")]),
                registry=Registry([ReadFileTool(tmp_path)]),
                approver=None,
                max_steps=4,
            )
        )
    finally:
        prepared2.session.close()
    final = TaskStore.load(tmp_path).get(task.id)
    assert final.status == "blocked"
    assert final.verify_failures == 2
    assert "验收失败" in (final.block_reason or "")
    assert "STILL BROKEN" in (final.block_reason or "")


def test_complete_task_config_error_blocks_without_consuming_retry(tmp_path: Path):
    project = _register(
        tmp_path,
        (("definitely-missing-keeper-verify-command",),),
        verify_max_retries=2,
    )
    store = TaskStore.load(tmp_path)
    task = store.add("配置错误")
    store.start_attempt(task.id, "s-1")
    tool = CompleteTaskTool(
        store,
        task.id,
        project=project,
        working_root=tmp_path,
        permission_mode=PermissionMode.WORKSPACE_WRITE,
    )
    result = tool.execute({})
    assert result.ok is False
    assert result.content.startswith("ERROR: 验收配置错误")
    current = store.get(task.id)
    assert current.status == "blocked"
    assert current.verify_failures == 0
    assert "配置错误" in (current.block_reason or "")


def test_complete_task_read_only_skips_and_notes(tmp_path: Path):
    project = _register(
        tmp_path,
        ((PY, "-c", "import sys; sys.exit(1)"),),
        verify_max_retries=2,
    )
    store = TaskStore.load(tmp_path)
    task = store.add("只读任务")
    store.start_attempt(task.id, "s-1")
    tool = CompleteTaskTool(
        store,
        task.id,
        project=project,
        working_root=tmp_path,
        permission_mode=PermissionMode.READ_ONLY,
    )
    result = tool.execute({})
    assert result.ok is True
    assert f"task {task.id} marked done" in result.content
    assert READ_ONLY_SKIP_NOTE in result.content
    current = store.get(task.id)
    assert current.status == "done"
    assert current.verify_failures == 0


def test_complete_task_unconfigured_project_behaviour_unchanged(tmp_path: Path):
    project = _register(tmp_path, ())
    store = TaskStore.load(tmp_path)
    task = store.add("无验收")
    store.start_attempt(task.id, "s-1")
    tool = CompleteTaskTool(
        store, task.id, project=project, working_root=tmp_path
    )
    result = tool.execute({})
    assert result.ok is True
    assert result.content == f"task {task.id} marked done"


def test_run_task_once_verifies_in_worktree_working_root(tmp_path: Path):
    root = tmp_path / "repo"
    # 会话 meta 的 worktree 路径现在必须落在项目根或受管 worktree 根内
    # （P1-28）；这里用项目内目录模拟会话工作区，只验证验收 cwd 跟随它。
    work = root / "worktree"
    root.mkdir()
    work.mkdir()
    (work / "marker.txt").write_text("IN-WORKTREE", encoding="utf-8")
    _register(
        root,
        (
            (
                PY,
                "-c",
                "import pathlib,sys\n"
                "p = pathlib.Path('marker.txt')\n"
                "sys.exit(0 if p.exists() and p.read_text()=='IN-WORKTREE' else 5)\n",
            ),
        ),
    )
    store = TaskStore.load(root)
    task = store.add("worktree 验收")
    prepared = prepare_task_run(store, task.id, root, "test-model")
    prepared.session.set_worktree({
        "path": str(work), "branch": "keeper/test", "keeper": True,
    })
    try:
        list(
            run_task_once(
                prepared,
                llm=FakeLLM([_tool_call("complete_task"), _final("完成")]),
                registry=Registry([ReadFileTool(root)]),
                approver=None,
                max_steps=4,
            )
        )
    finally:
        prepared.session.close()
    assert store.get(task.id).status == "done"


# ---------------------------------------------------------- 外部 worker 闭环


def _codex_script(monkeypatch, code: str) -> None:
    monkeypatch.setenv(
        "KEEPER_WORKER_CODEX_ARGV",
        json.dumps([PY, "-c", code, "{input}"]),
    )


def test_external_worker_verification_failure_redispatches_and_self_fixes(
    tmp_path: Path, monkeypatch
):
    _register(
        tmp_path,
        (
            (
                PY,
                "-c",
                "import pathlib,sys\n"
                "p = pathlib.Path('out/result.txt')\n"
                "text = p.read_text(encoding='utf-8') if p.exists() else ''\n"
                "if text != 'fixed':\n"
                "    sys.stderr.write('\\x1b[31mRAW FAILURE\\x1b[0m\\r\\n')\n"
                "    sys.exit(4)\n",
            ),
        ),
        verify_max_retries=2,
    )
    log = tmp_path / "contexts.log"
    script = (
        "import pathlib,sys\n"
        f"log = pathlib.Path({str(log)!r})\n"
        "ctx = sys.argv[-1]\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write('===CTX===\\n' + ctx + '\\n')\n"
        "p = pathlib.Path('out'); p.mkdir(exist_ok=True)\n"
        "(p / 'result.txt').write_text('fixed' if 'RAW FAILURE' in ctx else 'wrong')\n"
        "print('ok')\n"
    )
    _codex_script(monkeypatch, script)

    store = TaskStore.load(tmp_path)
    task = store.add("外部 worker 修复", worker="codex")
    approver = Approver()
    record = run_task_worker(
        load_registry().projects["demo"],
        store,
        task.id,
        "codex",
        retry=False,
        approver=approver,
    )
    assert record.result == "done"
    assert store.get(task.id).status == "done"
    assert store.get(task.id).verify_failures == 0
    contexts = log.read_text(encoding="utf-8").split("===CTX===")[1:]
    assert len(contexts) == 2
    assert "失败的验收命令" in contexts[1]
    assert "RAW FAILURE" in contexts[1]
    assert "1/2" in contexts[1]
    assert "\x1b" not in contexts[1]
    assert "失败的验收命令" not in contexts[0]
    # 派发即审批：自动重派不再弹第二次审批。
    assert len(approver.requests) == 1


def test_external_worker_verification_exhaustion_blocks(
    tmp_path: Path, monkeypatch
):
    _register(
        tmp_path,
        ((PY, "-c", "import sys; sys.stderr.write('ALWAYS FAIL'); sys.exit(2)"),),
        verify_max_retries=1,
    )
    log = tmp_path / "contexts.log"
    script = (
        "import pathlib,sys\n"
        f"log = pathlib.Path({str(log)!r})\n"
        "ctx = sys.argv[-1]\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write('===CTX===\\n' + ctx + '\\n')\n"
        "print('ok')\n"
    )
    _codex_script(monkeypatch, script)
    store = TaskStore.load(tmp_path)
    task = store.add("一直失败", worker="codex")
    record = run_task_worker(
        load_registry().projects["demo"],
        store,
        task.id,
        "codex",
        retry=False,
        approver=Approver(),
    )
    current = store.get(task.id)
    assert record.result == "blocked"
    assert current.status == "blocked"
    assert current.verify_failures == 2
    assert "验收失败" in (current.block_reason or "")
    assert "ALWAYS FAIL" in (current.block_reason or "")
    assert len(log.read_text(encoding="utf-8").split("===CTX===")) - 1 == 2


def test_external_worker_config_error_blocks_without_retry(
    tmp_path: Path, monkeypatch
):
    _register(
        tmp_path,
        (("definitely-missing-keeper-verify-command",),),
        verify_max_retries=2,
    )
    log = tmp_path / "contexts.log"
    script = (
        "import pathlib,sys\n"
        f"log = pathlib.Path({str(log)!r})\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write('once\\n')\n"
        "print('ok')\n"
    )
    _codex_script(monkeypatch, script)
    store = TaskStore.load(tmp_path)
    task = store.add("配置错", worker="codex")
    record = run_task_worker(
        load_registry().projects["demo"],
        store,
        task.id,
        "codex",
        retry=False,
        approver=Approver(),
    )
    current = store.get(task.id)
    assert record.result == "blocked"
    assert current.status == "blocked"
    assert current.verify_failures == 0
    assert "配置错误" in (current.block_reason or "")
    assert log.read_text(encoding="utf-8").strip().splitlines() == ["once"]


def test_external_worker_read_only_skips_verification(tmp_path: Path, monkeypatch):
    _register(
        tmp_path,
        ((PY, "-c", "import sys; sys.exit(1)"),),
    )
    script = "print('ok')"
    _codex_script(monkeypatch, script)
    store = TaskStore.load(tmp_path)
    task = store.add("只读外部", worker="codex")
    record = run_task_worker(
        load_registry().projects["demo"],
        store,
        task.id,
        "codex",
        retry=False,
        approver=Approver(),
        permission_mode=PermissionMode.READ_ONLY,
    )
    current = store.get(task.id)
    assert record.result == "done"
    assert current.status == "done"
    assert READ_ONLY_SKIP_NOTE in (record.summary or "")
    assert READ_ONLY_SKIP_NOTE in (current.attempts[-1].summary or "")


def test_external_worker_review_true_verifies_before_done(tmp_path: Path, monkeypatch):
    _register(
        tmp_path,
        (
            (
                PY,
                "-c",
                "import pathlib,sys\n"
                "p = pathlib.Path('out/result.txt')\n"
                "text = p.read_text(encoding='utf-8') if p.exists() else ''\n"
                "if text != 'fixed':\n"
                "    sys.stderr.write('NEEDS FIX'); sys.exit(4)\n",
            ),
        ),
        verify_max_retries=2,
    )
    script = (
        "import pathlib,sys\n"
        "ctx = sys.argv[-1]\n"
        "p = pathlib.Path('out'); p.mkdir(exist_ok=True)\n"
        "(p / 'result.txt').write_text('fixed' if 'NEEDS FIX' in ctx else 'wrong')\n"
        "print('ok')\n"
    )
    _codex_script(monkeypatch, script)
    store = TaskStore.load(tmp_path)
    task = store.add("复核前先验收", worker="codex")
    manager_llm = FakeLLM(
        [
            _tool_call("complete_task"),
            _final("复核通过"),
        ]
    )
    calls: list[str] = []

    def verdict(record: CompletionRecord) -> None:
        calls.append(record.result)
        for _event in run_manager_verdict(
            load_registry().projects["demo"],
            store,
            task.id,
            record,
            llm=manager_llm,
            approver=None,
            model="test",
            max_steps=4,
        ):
            pass

    run_task_worker(
        load_registry().projects["demo"],
        store,
        task.id,
        "codex",
        retry=False,
        approver=Approver(),
        review=True,
        verdict=verdict,
    )
    current = store.get(task.id)
    assert calls == ["done"]
    assert current.status == "done"
    assert current.verify_failures == 0


def test_external_worker_review_true_exhaustion_blocks_before_verdict(
    tmp_path: Path, monkeypatch
):
    _register(
        tmp_path,
        ((PY, "-c", "import sys; sys.stderr.write('NOPE'); sys.exit(2)"),),
        verify_max_retries=0,
    )
    _codex_script(monkeypatch, "print('ok')")
    store = TaskStore.load(tmp_path)
    task = store.add("复核前失败", worker="codex")
    called: list[str] = []

    def verdict(record: CompletionRecord) -> None:
        called.append(record.result)

    record = run_task_worker(
        load_registry().projects["demo"],
        store,
        task.id,
        "codex",
        retry=False,
        approver=Approver(),
        review=True,
        verdict=verdict,
    )
    current = store.get(task.id)
    assert called == []
    assert record.result == "blocked"
    assert current.status == "blocked"
    assert current.verify_failures == 1


def test_task_store_verify_failure_counter_survives_recover(tmp_path: Path):
    store = TaskStore.load(tmp_path)
    task = store.add("中断恢复")
    store.start_attempt(task.id, "s-1")
    assert store.record_verify_failure(task.id) == 1
    store.recover()
    recovered = TaskStore.load(tmp_path).get(task.id)
    assert recovered.status == "queued"
    assert recovered.verify_failures == 1

    # 人工 retry 才获得新的重试预算。
    store.start_attempt(task.id, "s-2")
    store.block(task.id, "转人工")
    retried = store.retry_attempt(task.id, "s-3")
    assert retried is not None
    assert store.get(task.id).verify_failures == 0
