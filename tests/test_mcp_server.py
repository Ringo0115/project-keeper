# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""keeper MCP Server（阶段 3）：stdio / Streamable HTTP、安全边界与共享服务。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from keeper import mcp_server, services, worktrees
from keeper.projects import load_registry, register_project, set_project
from keeper.session import SESSIONS_DIR, Session, read_session_meta
from keeper.tasks import TaskStore

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _text(result) -> str:
    return "".join(
        getattr(block, "text", "")
        for block in (getattr(result, "content", None) or [])
    )


def _is_error(result) -> bool:
    return bool(
        getattr(result, "is_error", False)
        or getattr(result, "isError", False)
    )


def _call_json(result) -> dict:
    return json.loads(_text(result))


def _register(root: Path, **kwargs):
    return register_project(
        root, project_id=kwargs.pop("project_id", "demo"), **kwargs
    )


def _write_memory(root: Path, name: str, text: str) -> None:
    target = root / "keeper" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "keeper test")
    _git(tmp_path, "config", "user.email", "keeper@example.invalid")
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "initial")
    return tmp_path


def _run_stdio(root: Path, scenario):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def runner():
        params = StdioServerParameters(
            command=PY,
            args=["-m", "keeper", "mcp", "--root", str(root)],
            env=_subprocess_env(),
            cwd=str(ROOT),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await scenario(session)

    return asyncio.run(runner())


# --------------------------------------------------------------- token / HTTP


def test_http_token_is_persisted_and_env_can_override(monkeypatch):
    monkeypatch.delenv(mcp_server.TOKEN_ENV, raising=False)
    first = mcp_server.load_or_create_http_token()
    second = mcp_server.load_or_create_http_token()
    assert first == second
    assert len(first) >= 32
    path = mcp_server.http_token_path()
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["token"] == first
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600

    monkeypatch.setenv(mcp_server.TOKEN_ENV, "env-token")
    assert mcp_server.load_or_create_http_token() == "env-token"


def test_corrupt_token_file_is_an_explicit_error(monkeypatch):
    monkeypatch.delenv(mcp_server.TOKEN_ENV, raising=False)
    path = mcp_server.http_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(mcp_server.MCPConfigError):
        mcp_server.load_or_create_http_token()
    # 不会静默覆盖损坏文件。
    assert path.read_text(encoding="utf-8") == "{not json"


def test_cli_mcp_dispatches_stdio_and_streamable_http(monkeypatch, tmp_path):
    from keeper.cli import main

    calls: list[tuple] = []
    monkeypatch.setattr(
        mcp_server, "run_stdio", lambda root: calls.append(("stdio", root))
    )
    monkeypatch.setattr(
        mcp_server,
        "run_streamable_http",
        lambda root, **kwargs: calls.append(("http", root, kwargs)),
    )
    assert main(["mcp", "--root", str(tmp_path)]) == 0
    assert main([
        "mcp",
        "--root",
        str(tmp_path),
        "--transport",
        "streamable-http",
        "--port",
        "9001",
    ]) == 0
    assert calls[0] == ("stdio", tmp_path.resolve())
    assert calls[1] == (
        "http",
        tmp_path.resolve(),
        {"port": 9001},
    )


def test_run_streamable_http_is_hardcoded_to_loopback(monkeypatch, tmp_path):
    captured: dict = {}

    def fake_run(app, **kwargs):
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    mcp_server.run_streamable_http(
        tmp_path, port=9876, token="secret-token"
    )
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 9876
    assert isinstance(captured["app"], mcp_server.BearerTokenMiddleware)


def test_streamable_http_rejects_missing_token_and_works_with_real_client(
    tmp_path: Path,
):
    import httpx
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    root = tmp_path / "proj"
    root.mkdir()
    _write_memory(root, "DECISIONS.md", "# DECISIONS\n\n- 决策一\n")
    _register(root)
    token = mcp_server.load_or_create_http_token()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    app = mcp_server.build_http_app(root, token=token)
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="critical"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if getattr(server, "started", False):
            break
        time.sleep(0.05)
    assert server.started, "uvicorn did not start"

    url = f"http://127.0.0.1:{port}/mcp"
    try:
        with httpx.Client(timeout=5) as client:
            no_token = client.post(url, json={})
            assert no_token.status_code == 401
            assert no_token.headers.get("www-authenticate") == "Bearer"
            wrong_token = client.post(
                url,
                headers={"Authorization": "Bearer definitely-wrong"},
                json={},
            )
            assert wrong_token.status_code == 401
            other_path = client.get(f"http://127.0.0.1:{port}/not-mcp")
            assert other_path.status_code == 401

        async def scenario(session):
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {
                "read_memory",
                "complete_task",
                "run_verification",
                "propose_memory_update",
            } <= names
            result = await session.call_tool(
                "read_memory", {"file": "decisions"}
            )
            assert not _is_error(result)
            assert "- 决策一" in _call_json(result)["content"]
            resource = await session.read_resource(
                "keeper://memory/decisions"
            )
            assert "- 决策一" in resource.contents[0].text

        async def runner():
            http_client = create_mcp_http_client(
                headers={"Authorization": f"Bearer {token}"}
            )
            async with http_client:
                async with streamable_http_client(
                    url, http_client=http_client
                ) as streams:
                    read, write = streams[0], streams[1]
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return await scenario(session)

        asyncio.run(runner())
    finally:
        server.should_exit = True
        thread.join(10)


# ------------------------------------------------------------------- stdio


def test_stdio_resources_read_only_tools_and_proposals(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    _write_memory(root, "DECISIONS.md", "# DECISIONS\n\n- 已有决策\n")
    _register(root)
    store = TaskStore.load(root)
    active = store.add("正在排队的任务")
    failed = store.add("失败的任务")
    store.start_attempt(failed.id, None)
    store.block(failed.id, "模拟失败原因")

    async def scenario(session):
        tools = await session.list_tools()
        names = {tool.name for tool in tools.tools}
        assert {
            "project_info",
            "read_memory",
            "list_tasks",
            "get_task",
            "complete_task",
            "block_task",
            "run_verification",
            "check_session_merge",
            "list_worktrees",
            "list_proposals",
            "propose_memory_update",
            "propose_project_config_update",
            "propose_worktree_restore",
        } == names

        resources = await session.list_resources()
        uris = {str(resource.uri) for resource in resources.resources}
        assert {
            "keeper://memory/decisions",
            "keeper://memory/lessons",
            "keeper://memory/project_state",
            "keeper://memory/index",
            "keeper://tasks/active",
            "keeper://tasks/recent-failures",
        } == uris

        decisions = await session.read_resource("keeper://memory/decisions")
        assert "- 已有决策" in decisions.contents[0].text

        active_res = await session.read_resource("keeper://tasks/active")
        active_payload = json.loads(active_res.contents[0].text)
        assert [task["id"] for task in active_payload["tasks"]] == [active.id]

        failures_res = await session.read_resource(
            "keeper://tasks/recent-failures"
        )
        failures_payload = json.loads(failures_res.contents[0].text)
        assert [task["id"] for task in failures_payload["failures"]] == [
            failed.id
        ]
        assert (
            failures_payload["failures"][0]["block_reason"] == "模拟失败原因"
        )

        read = await session.call_tool("read_memory", {"file": "decisions"})
        assert not _is_error(read)
        assert "- 已有决策" in _call_json(read)["content"]

        info = await session.call_tool("project_info", {})
        assert _call_json(info)["project"]["id"] == "demo"

        listed = await session.call_tool("list_tasks", {})
        assert not _is_error(listed)
        assert {task["id"] for task in _call_json(listed)} == {
            active.id,
            failed.id,
        }
        queued = await session.call_tool("list_tasks", {"status": "queued"})
        assert [task["id"] for task in _call_json(queued)] == [active.id]

        detail = await session.call_tool("get_task", {"task_id": active.id})
        assert _call_json(detail)["status"] == "queued"

        verify = await session.call_tool("run_verification", {})
        verify_payload = _call_json(verify)
        assert verify_payload["configured"] is False
        assert verify_payload["passed"] is True

        worktrees_payload = _call_json(
            await session.call_tool("list_worktrees", {})
        )
        assert worktrees_payload["session_worktrees"] == []
        assert worktrees_payload["options"] == {"available": False}

        proposed = await session.call_tool(
            "propose_memory_update",
            {
                "file": "decisions",
                "action": "add",
                "entry": "新的决策",
                "detail": ["细节"],
            },
        )
        assert not _is_error(proposed)
        proposal = _call_json(proposed)
        assert proposal["status"] == "pending"
        assert proposal["kind"] == "memory_update"
        assert "- 新的决策" in proposal["preview"]
        # 提议不直接写记忆文件。
        assert "新的决策" not in (
            root / "keeper" / "DECISIONS.md"
        ).read_text(encoding="utf-8")

        listed_props = await session.call_tool(
            "list_proposals", {"status": "pending"}
        )
        assert [item["id"] for item in _call_json(listed_props)] == [
            proposal["id"]
        ]

        config_proposal = await session.call_tool(
            "propose_project_config_update",
            {
                "verify_commands": [[PY, "-c", "print(1)"]],
                "verify_max_retries": 1,
            },
        )
        assert not _is_error(config_proposal)
        config_payload = _call_json(config_proposal)
        assert config_payload["kind"] == "project_config"
        assert config_payload["status"] == "pending"
        # 提议不直接改注册表。
        assert load_registry().projects["demo"].verify_commands == ()

        bad_config = await session.call_tool(
            "propose_project_config_update",
            {"verify_commands": "pytest -q"},
        )
        assert _is_error(bad_config)

    _run_stdio(root, scenario)


def test_mcp_complete_task_cannot_bypass_verification(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    _register(
        root,
        verify_commands=((PY, "-c", "import sys; sys.exit(2)"),),
        verify_max_retries=1,
        verify_timeout_seconds=10,
        verify_deadline_seconds=20,
    )
    store = TaskStore.load(root)
    task = store.add("需要验收的任务")
    store.start_attempt(task.id, None)

    state: dict = {}

    async def scenario(session):
        verify = await session.call_tool("run_verification", {})
        payload = _call_json(verify)
        assert payload["configured"] is True
        assert payload["passed"] is False
        assert payload["exit_code"] == 2

        first = await session.call_tool(
            "complete_task", {"task_id": task.id}
        )
        assert _is_error(first)
        assert "verification failed" in _text(first)
        state["after_first"] = TaskStore.load(root).get(task.id)
        assert state["after_first"].status == "running"
        assert state["after_first"].verify_failures == 1

        second = await session.call_tool(
            "complete_task", {"task_id": task.id}
        )
        assert _is_error(second)
        assert "验收失败" in _text(second)
        state["after_second"] = TaskStore.load(root).get(task.id)
        assert state["after_second"].status == "blocked"
        assert state["after_second"].verify_failures == 2
        assert state["after_second"].block_reason

        # 验收通过后，同一完成入口才允许标记 done。
        set_project(
            "demo",
            verify_commands=((PY, "-c", "import sys; sys.exit(0)"),),
        )
        ok = await session.call_tool(
            "complete_task", {"task_id": task.id}
        )
        assert _is_error(ok)
        assert "blocked" in _text(ok)

        store2 = TaskStore.load(root)
        second_task = store2.add("验收通过的任务")
        store2.start_attempt(second_task.id, None)
        passed = await session.call_tool(
            "complete_task", {"task_id": second_task.id}
        )
        assert not _is_error(passed)
        done = _call_json(passed)
        assert done["status"] == "done"
        assert TaskStore.load(root).get(second_task.id).status == "done"

    _run_stdio(root, scenario)


# ----------------------------------------------------------- shared services


def test_memory_proposal_requires_approval_and_cli_can_list_and_reject(
    tmp_path: Path, capsys
):
    from keeper.cli import main

    root = tmp_path / "proj"
    root.mkdir()
    _write_memory(root, "DECISIONS.md", "# DECISIONS\n\n- 已有决策\n")
    _register(root)

    proposal = services.propose_memory_update(
        root, {"file": "decisions", "action": "add", "entry": "新的决策"}
    )
    assert proposal["status"] == "pending"
    assert "新的决策" not in (
        root / "keeper" / "DECISIONS.md"
    ).read_text(encoding="utf-8")

    assert main(["proposal", "list", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert proposal["id"] in out
    assert "pending" in out

    assert main(["proposal", "approve", "--root", str(root), proposal["id"]]) == 0
    assert "新的决策" in (
        root / "keeper" / "DECISIONS.md"
    ).read_text(encoding="utf-8")
    assert services.get_proposal(root, proposal["id"])["status"] == "approved"
    assert main(["proposal", "approve", "--root", str(root), proposal["id"]]) == 2

    rejected = services.propose_memory_update(
        root, {"file": "decisions", "action": "add", "entry": "被拒绝的决策"}
    )
    assert main([
        "proposal", "reject", "--root", str(root), rejected["id"], "--reason", "不要"
    ]) == 0
    assert "被拒绝的决策" not in (
        root / "keeper" / "DECISIONS.md"
    ).read_text(encoding="utf-8")
    stored = services.get_proposal(root, rejected["id"])
    assert stored["status"] == "rejected"
    assert stored["result"] == {"reason": "不要"}


def test_project_config_proposal_validates_and_applies_on_approval(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    _register(root)

    with pytest.raises(services.ServiceError):
        services.propose_project_config_update(
            root, {"verify_commands": "pytest -q"}
        )
    with pytest.raises(services.ServiceError):
        services.propose_project_config_update(root, {"unknown_field": 1})
    with pytest.raises(services.ServiceError):
        services.propose_project_config_update(root, {})

    proposal = services.propose_project_config_update(
        root,
        {
            "verify_commands": [[PY, "-c", "print(1)"]],
            "verify_max_retries": 0,
            "verify_timeout_seconds": 15,
            "verify_deadline_seconds": 30,
        },
    )
    assert load_registry().projects["demo"].verify_commands == ()
    assert load_registry().projects["demo"].verify_max_retries == 2

    approved = services.approve_proposal(root, proposal["id"])
    assert approved["status"] == "approved"
    project = load_registry().projects["demo"]
    assert project.verify_commands == ((PY, "-c", "print(1)"),)
    assert project.verify_max_retries == 0
    assert project.verify_timeout_seconds == 15
    assert project.verify_deadline_seconds == 30


def test_worktree_restore_proposal_waits_for_approval(
    git_repo: Path, tmp_path: Path
):
    _register(git_repo)
    meta = worktrees.create_worktree(
        git_repo,
        project_id="demo",
        first_message="restore me",
        session_id="sid",
    )
    worktree_path = Path(meta["path"])
    (worktree_path / "agent.txt").write_text("work\n", encoding="utf-8")
    session = Session.create(git_repo, "test", worktree=meta)
    session_id = session.session_id
    session.close()

    listed = services.list_session_worktrees(git_repo)
    assert [item["session_id"] for item in listed["session_worktrees"]] == [
        session_id
    ]

    proposal = services.propose_worktree_restore(git_repo, session_id)
    assert proposal["status"] == "pending"
    assert proposal["kind"] == "worktree_restore"
    assert worktree_path.is_dir()
    assert (worktree_path / "agent.txt").is_file()

    # 未批准的直接执行入口仍需明确调用，提议本身不动文件。
    rejected = services.reject_proposal(git_repo, proposal["id"], "先留着")
    assert rejected["status"] == "rejected"
    assert worktree_path.is_dir()

    second = services.propose_worktree_restore(git_repo, session_id)
    approved = services.approve_proposal(git_repo, second["id"])
    assert approved["status"] == "approved"
    assert not worktree_path.exists()
    reloaded = Session.load(
        git_repo / SESSIONS_DIR / f"{session_id}.jsonl", git_repo
    )
    try:
        assert reloaded.worktree is None
    finally:
        reloaded.close()


def test_web_proposal_routes_and_worktree_restore_use_shared_services(
    git_repo: Path,
):
    from fastapi.testclient import TestClient

    from keeper.web.app import create_app

    client = TestClient(create_app())
    _register(git_repo)
    proposal = services.propose_memory_update(
        git_repo, {"file": "decisions", "action": "add", "entry": "Web 批准"}
    )

    listed = client.get("/api/v2/projects/demo/proposals")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["proposals"]] == [
        proposal["id"]
    ]
    fetched = client.get(
        f"/api/v2/projects/demo/proposals/{proposal['id']}"
    )
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "pending"

    approved = client.post(
        f"/api/v2/projects/demo/proposals/{proposal['id']}/approve"
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert "Web 批准" in (
        git_repo / "keeper" / "DECISIONS.md"
    ).read_text(encoding="utf-8")

    meta = worktrees.create_worktree(
        git_repo,
        project_id="demo",
        first_message="web restore",
        session_id="sid",
    )
    session = Session.create(git_repo, "test", worktree=meta)
    session_id = session.session_id
    session.close()
    response = client.post(
        f"/api/v2/agents/demo/sessions/{session_id}/worktree/restore"
    )
    assert response.status_code == 200, response.text
    assert not Path(meta["path"]).exists()


def test_mcp_complete_refuses_when_registry_is_corrupt(tmp_path: Path):
    from keeper.projects import registry_path

    root = tmp_path / "proj"
    root.mkdir()
    _register(
        root,
        verify_commands=((PY, "-c", "import sys; sys.exit(0)"),),
    )
    store = TaskStore.load(root)
    task = store.add("注册表损坏时不能跳过验收")
    store.start_attempt(task.id, None)
    registry_path().write_text("{broken", encoding="utf-8")

    with pytest.raises(services.ServiceError, match="project registry"):
        services.complete_task(root, task.id)
    assert TaskStore.load(root).get(task.id).status == "running"


def test_complete_task_tool_and_mcp_share_verification_hook(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    project = _register(
        root,
        verify_commands=((PY, "-c", "import sys; sys.exit(5)"),),
        verify_max_retries=1,
        verify_timeout_seconds=10,
        verify_deadline_seconds=20,
    )
    store = TaskStore.load(root)
    task = store.add("工具验收")
    store.start_attempt(task.id, None)

    from keeper.tools.tasks import CompleteTaskTool

    result = CompleteTaskTool(
        store,
        task.id,
        project=project,
        working_root=root,
        permission_mode=services.PermissionMode.WORKSPACE_WRITE,
    ).execute({})
    assert result.ok is False
    assert "verification failed" in result.content
    assert TaskStore.load(root).get(task.id).verify_failures == 1


def test_mcp_check_session_merge_tool(git_repo: Path) -> None:
    _register(git_repo)
    meta = worktrees.create_worktree(
        git_repo,
        project_id="demo",
        first_message="merge check",
        session_id="sid",
    )
    worktree = Path(meta["path"])
    (worktree / "feature.txt").write_text("new\n", encoding="utf-8")
    _git(worktree, "add", "feature.txt")
    _git(worktree, "commit", "-m", "add feature")
    session = Session.create(git_repo, "test", worktree=meta)
    session_id = session.session_id
    session.close()

    async def scenario(session):
        result = await session.call_tool(
            "check_session_merge", {"session_id": session_id}
        )
        assert not _is_error(result)
        payload = _call_json(result)
        assert payload["ok"] is True
        assert payload["reason"] == "ok"
        assert "feature.txt" in payload["changed_files"]
        assert payload["verification"]["configured"] is False
        assert payload["recorded"] is True
        stored = read_session_meta(
            git_repo / SESSIONS_DIR / f"{session_id}.jsonl"
        )["worktree"]["merge_check"]
        assert stored["ok"] is True

    _run_stdio(git_repo, scenario)
