# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""并行修复分片回归：记录回合安全网、任务完成入口、worktree 路径校验与受保护目录。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from keeper import proposals, services, worktrees
from keeper.llm import LLMResponse
from keeper.projects import register_project
from keeper.session import Session
from keeper.tasks import TaskStore
from keeper.tidy import (
    RECORD_SYSTEM_PROMPT,
    _entry_format_issues,
    read_run_record,
    run_record_round,
)
from keeper.tools.edit import EditTool
from keeper.tools.fs import WriteFileTool, ensure_writable
from keeper.tools.tasks import CompleteTaskTool

PY = sys.executable


def _entry(
    title: str, entry_id: str, detail: str = "detail", *, pinned: bool = False
) -> str:
    field = " pinned:1" if pinned else ""
    return (
        f"- {title}\n"
        f"  <!--mem id:{entry_id} created:2026-01-01 touched:2026-01-01{field}-->\n"
        f"  {detail}\n"
    )


def _call(
    name: str, args: dict, call_id: str = "c1", *, content: str | None = None
) -> dict:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        ],
    }


def _final(text: str = "recorded") -> dict:
    return {"role": "assistant", "content": text}


class FakeLLM:
    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    async def chat(self, messages, tools=None, temperature=None, **kwargs):
        self.calls.append([dict(item) for item in messages])
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return LLMResponse(message=response, usage={})


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init")
    _git(path, "config", "user.name", "keeper test")
    _git(path, "config", "user.email", "keeper@example.invalid")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "initial")
    return path


# --------------------------------------------------------- P0-5 记录回合


def test_record_system_prompt_protects_pinned_entries():
    assert "pinned" in RECORD_SYSTEM_PROMPT
    assert "pinned:1" in RECORD_SYSTEM_PROMPT
    assert "不要修改、删除或移动" in RECORD_SYSTEM_PROMPT


def test_record_round_restores_edited_and_deleted_pinned_entries(tmp_path: Path):
    memory = tmp_path / "keeper"
    memory.mkdir(parents=True)
    decisions_original = (
        "# DECISIONS\n\n"
        + _entry("Alpha", "alpha", "original decision", pinned=True)
        + _entry("Beta", "beta", "b")
    )
    state_original = (
        "# PROJECT_STATE\n\n"
        + _entry("Current", "state-a", "keep me", pinned=True)
    )
    (memory / "DECISIONS.md").write_text(decisions_original, encoding="utf-8")
    (memory / "PROJECT_STATE.md").write_text(state_original, encoding="utf-8")

    decisions_changed = (
        "# DECISIONS\n\n"
        + _entry("Alpha", "alpha", "model rewrote this", pinned=True)
        + _entry("Beta", "beta", "b")
    )
    llm = FakeLLM(
        [
            _call(
                "record_write",
                {"path": "DECISIONS.md", "content": decisions_changed},
                "c1",
            ),
            _call(
                "record_write",
                {"path": "PROJECT_STATE.md", "content": "# PROJECT_STATE\n\n"},
                "c2",
            ),
            _final("recorded"),
        ]
    )

    report = asyncio.run(run_record_round(tmp_path, llm, trigger="chat"))

    assert report.kind == "record"
    assert report.outcome == "restored", report.error
    assert report.restored_pinned == ["alpha", "state-a"]
    decisions = (memory / "DECISIONS.md").read_text(encoding="utf-8")
    state = (memory / "PROJECT_STATE.md").read_text(encoding="utf-8")
    assert _entry("Alpha", "alpha", "original decision", pinned=True).strip() in decisions
    assert "model rewrote this" not in decisions
    assert _entry("Current", "state-a", "keep me", pinned=True).strip() in state
    stored = read_run_record(tmp_path)
    assert stored is not None
    assert stored["restored_pinned"] == ["alpha", "state-a"]


def test_record_round_rejects_invalid_format_and_rolls_back(tmp_path: Path):
    memory = tmp_path / "keeper"
    memory.mkdir(parents=True)
    original = (
        "# DECISIONS\n\n" + _entry("Alpha", "alpha", "original detail")
    )
    target = memory / "DECISIONS.md"
    target.write_text(original, encoding="utf-8")
    original_bytes = target.read_bytes()

    invalid = (
        "# DECISIONS\n\n"
        "free floating text that is not an entry\n\n"
        "- entry without mem id\n"
    )
    llm = FakeLLM(
        [
            _call(
                "record_write",
                {"path": "DECISIONS.md", "content": invalid},
                "c1",
            ),
            _final("done"),
        ]
    )

    report = asyncio.run(run_record_round(tmp_path, llm, trigger="chat"))

    assert report.kind == "record"
    assert report.outcome == "failed"
    assert "post-check failed" in report.error
    assert "非条目顶层行" in report.error or "条目缺少有效 mem id" in report.error
    assert target.read_bytes() == original_bytes
    assert not (memory / "INDEX.md").exists()
    stored = read_run_record(tmp_path)
    assert stored is not None and stored["outcome"] == "failed"


def test_record_round_allows_new_facts_beyond_tidy_growth_margin(tmp_path: Path):
    memory = tmp_path / "keeper"
    memory.mkdir(parents=True)
    target = memory / "DECISIONS.md"
    before_text = (
        "# DECISIONS\n\n" + _entry("Alpha", "alpha", "a")
    )
    target.write_text(before_text, encoding="utf-8")

    after_text = (
        "# DECISIONS\n\n"
        + _entry("Alpha", "alpha", "a")
        + "".join(
            _entry(
                f"Fact {index}",
                f"fact-{index}",
                "this is a newly confirmed fact " * 4,
            )
            for index in range(20)
        )
    )
    llm = FakeLLM(
        [
            _call(
                "record_write",
                {"path": "DECISIONS.md", "content": after_text},
                "c1",
            ),
            _final("recorded new facts"),
        ]
    )

    report = asyncio.run(run_record_round(tmp_path, llm, trigger="chat"))

    assert report.outcome == "edited", report.error
    written = target.read_text(encoding="utf-8")
    assert "id:fact-19" in written
    assert _entry_format_issues(written, "DECISIONS.md") == []


def test_record_round_rejects_fabricated_session_citation(tmp_path: Path):
    memory = tmp_path / "keeper"
    memory.mkdir(parents=True)
    target = memory / "DECISIONS.md"
    original = "# DECISIONS\n\n" + _entry("Alpha", "alpha", "a")
    target.write_text(original, encoding="utf-8")

    llm = FakeLLM(
        [
            _call(
                "record_write",
                {"path": "DECISIONS.md", "content": original},
                "c1",
                content="依据 session:fake 记录",
            ),
            _final("done"),
        ]
    )

    report = asyncio.run(run_record_round(tmp_path, llm, trigger="chat"))

    assert report.outcome == "failed"
    assert "引用了不存在的 session:fake" in report.error


# ------------------------------------------------- P0-7 / P1-6 完成入口


def test_complete_task_refuses_unregistered_project(tmp_path: Path):
    store = TaskStore.load(tmp_path)
    task = store.add("外部完成")
    store.start_attempt(task.id, None)

    with pytest.raises(services.ServiceError) as caught:
        services.complete_task(tmp_path, task.id)

    assert caught.value.code == "not_registered"
    message = str(caught.value)
    assert "未注册" in message
    assert f"keeper project register {tmp_path.resolve()}" in message
    current = TaskStore.load(tmp_path).get(task.id)
    assert current is not None
    assert current.status == "running"


def test_complete_task_verified_without_project_still_completes(tmp_path: Path):
    store = TaskStore.load(tmp_path)
    task = store.add("内部管理")
    store.start_attempt(task.id, None)

    result = services.complete_task_verified(
        None, store, task.id, working_root=tmp_path
    )

    assert result.ok is True
    assert result.action == "completed"
    assert TaskStore.load(tmp_path).get(task.id).status == "done"


def test_non_running_task_is_rejected_before_verification_runs(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    marker = tmp_path / "verify-ran.txt"
    command = (
        PY,
        "-c",
        f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
    )
    project = register_project(
        root, project_id="demo", verify_commands=(command,)
    )
    store = TaskStore.load(root)
    task = store.add("排队任务")
    assert task.status == "queued"

    with pytest.raises(services.ServiceError) as caught:
        services.complete_task(root, task.id)
    assert f"任务 {task.id} 当前状态为 queued" in str(caught.value)
    assert "只有 running 任务可以标记完成" in str(caught.value)
    assert not marker.exists()

    tool = CompleteTaskTool(
        store,
        task.id,
        project=project,
        working_root=root,
    )
    result = tool.execute({})
    assert result.ok is False
    assert "只有 running 任务可以标记完成" in result.content
    assert not marker.exists()

    current = TaskStore.load(root).get(task.id)
    assert current is not None
    assert current.status == "queued"
    assert current.verify_failures == 0


# ----------------------------------------------------- P1-19 / P1-28 worktree


def test_discard_worktree_refuses_paths_outside_managed_root(tmp_path: Path):
    victim = tmp_path / "victim"
    victim.mkdir()
    keep = victim / "keep.txt"
    keep.write_text("precious\n", encoding="utf-8")

    assert worktrees.discard_worktree(
        {
            "path": str(victim),
            "branch": "keeper/x",
            "keeper": True,
            "repo": str(tmp_path),
        }
    ) == "refused"
    assert keep.read_text(encoding="utf-8") == "precious\n"

    managed = worktrees.managed_worktrees_root()
    managed.mkdir(parents=True, exist_ok=True)
    marker = managed / "marker.txt"
    marker.write_text("keep\n", encoding="utf-8")
    assert worktrees.discard_worktree(
        {"path": str(managed), "branch": "keeper/x", "keeper": True}
    ) == "refused"
    assert marker.is_file()


@pytest.mark.parametrize("keeper_flag", [True, False])
def test_forged_worktree_meta_rejected_without_touching_victim(
    tmp_path: Path, keeper_flag: bool
):
    project = _init_repo(tmp_path / "project")
    victim = tmp_path / "victim"
    victim.mkdir()
    keep = victim / "keep.txt"
    keep.write_text("precious\n", encoding="utf-8")
    marker = tmp_path / "verify-ran.txt"
    register_project(
        project,
        project_id="demo",
        verify_commands=(
            (
                PY,
                "-c",
                f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
            ),
        ),
    )
    meta = {
        "path": str(victim),
        "branch": "keeper/evil",
        "keeper": keeper_flag,
        "repo": str(project),
    }
    session = Session.create(project, "test", worktree=meta)
    session_id = session.session_id
    session.close()

    with pytest.raises(services.ServiceError) as caught:
        services.run_project_verification(project, session_id=session_id)
    assert caught.value.code in {"invalid", "invalid_worktree"}
    assert not marker.exists()
    assert keep.read_text(encoding="utf-8") == "precious\n"

    with pytest.raises(services.ServiceError) as proposed:
        services.propose_worktree_restore(project, session_id)
    expected = {"invalid_worktree"} if keeper_flag else {"no_worktree"}
    assert proposed.value.code in expected
    assert victim.is_dir() and keep.is_file()

    if keeper_flag:
        with pytest.raises(services.ServiceError) as restored:
            services.restore_session_worktree(project, session_id)
        assert restored.value.code in {"invalid_worktree", "discard_failed"}
        assert victim.is_dir() and keep.is_file()

        # 即使伪造提议绕过了 propose，批准时仍会重新校验并拒绝。
        forged = proposals.create_proposal(
            project,
            kind="worktree_restore",
            args={"session_id": session_id},
            summary="forged restore",
            preview="{}",
            source="mcp",
        )
        with pytest.raises(services.ServiceError):
            services.approve_proposal(project, forged["id"])
        assert victim.is_dir()
        assert keep.read_text(encoding="utf-8") == "precious\n"
        assert services.get_proposal(project, forged["id"])["status"] == "failed"


def test_monorepo_restore_removes_real_worktree_root_and_branch(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "keeper test")
    _git(repo, "config", "user.email", "keeper@example.invalid")
    project_root = repo / "apps" / "web"
    project_root.mkdir(parents=True)
    (project_root / "README.md").write_text("web\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    register_project(project_root, project_id="demo")
    meta = worktrees.create_worktree(
        project_root,
        project_id="demo",
        first_message="mono work",
        session_id="sid",
    )
    worktree_path = Path(meta["path"])
    assert worktree_path.is_dir()
    top = Path(_git(worktree_path, "rev-parse", "--show-toplevel").stdout.strip())
    assert top.resolve() != worktree_path.resolve()
    assert worktree_path.resolve() == top.resolve() / "apps" / "web"

    session = Session.create(project_root, "test", worktree=meta)
    session_id = session.session_id
    session.close()

    result = services.restore_session_worktree(project_root, session_id)

    assert result["status"] == "restored"
    assert not worktree_path.exists()
    assert not top.exists()
    listed = _git(repo, "worktree", "list", "--porcelain").stdout
    listed_keys = {
        os.path.normcase(os.path.realpath(line.split(" ", 1)[1]))
        for line in listed.splitlines()
        if line.startswith("worktree ")
    }
    assert os.path.normcase(os.path.realpath(top)) not in listed_keys
    assert _git(repo, "branch", "--list", meta["branch"]).stdout.strip() == ""


# ---------------------------------------------------- P1-29 受保护目录大小写


@pytest.mark.skipif(os.name != "nt", reason="Windows case-insensitive dirs")
@pytest.mark.parametrize(
    "rel",
    [
        ".AGENT/tasks.json",
        "Keeper/PROJECT_STATE.md",
        ".GIT/config",
        "sub/.GIT/config",
    ],
)
def test_protected_dirs_reject_windows_case_variants(
    tmp_path: Path, rel: str
):
    root = tmp_path / "root"
    root.mkdir()
    (root / "sub").mkdir()
    target = root / Path(rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("old\n", encoding="utf-8")

    write_result = WriteFileTool(root).execute({"path": rel, "content": "new\n"})
    assert not write_result.ok
    assert "refusing to write" in write_result.content
    assert target.read_text(encoding="utf-8") == "old\n"

    edit_result = EditTool(root).execute(
        {"path": rel, "old_string": "old", "new_string": "new"}
    )
    assert not edit_result.ok
    assert "refusing to write" in edit_result.content
    assert target.read_text(encoding="utf-8") == "old\n"


def test_nested_git_dir_is_protected_on_all_platforms(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "sub" / ".git").mkdir(parents=True)
    result = WriteFileTool(root).execute(
        {"path": "sub/.git/config", "content": "x\n"}
    )
    assert not result.ok
    assert "refusing to write" in result.content
    assert not (root / "sub" / ".git" / "config").exists()


def test_ensure_writable_normalizes_protected_names(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    for name in (".git", ".agent", "keeper"):
        (root / name).mkdir()
    assert ensure_writable(root, root / ".git" / "config", ".git/config")
    assert ensure_writable(root, root / ".agent" / "x", ".agent/x")
    assert ensure_writable(root, root / "keeper" / "x", "keeper/x")

    variant = root / ".AGENT" / "x"
    if os.path.normcase(".AGENT") == os.path.normcase(".agent"):
        assert ensure_writable(root, variant, ".AGENT/x")
    else:
        # POSIX 区分大小写：没有规范化折叠时，不同目录名不是受保护目录。
        assert ensure_writable(root, variant, ".AGENT/x") is None
