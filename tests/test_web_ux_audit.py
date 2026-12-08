# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""UX 巡检修复（2026-12-07）：子 agent 停止 + 项目级 MEMORY.md。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from keeper.projects import register_project
from keeper.web import sub_agent_setup
from keeper.web.app import _stop_sub_agent_runtime, create_app


def _patch_installed(monkeypatch, installed=("claude-code",)) -> None:
    monkeypatch.setattr(
        sub_agent_setup, "detect_all",
        lambda refresh=False: {
            slug: sub_agent_setup.Detection(
                installed=slug in installed, binary_path=slug)
            for slug in ("claude-code", "codex", "pi")
        },
    )


# ---------------------------------------------------------------------------
# U2: sub-agent stop is a real route, not a 501 stub
# ---------------------------------------------------------------------------


class _Actor:
    def __init__(self, status: str = "running") -> None:
        self.status = status
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        self.status = "idle"


class _ManagerRuntime:
    def __init__(self, actors: dict[str, _Actor]) -> None:
        self.agent = "manager"
        self.session_id = "s1"
        self._actors = actors
        self.status = "running"

    def worker_actor(self, slug: str):
        return self._actors.get(slug)


class _WorkerRuntime:
    def __init__(self, agent: str, status: str = "running") -> None:
        self.agent = agent
        self.status = status
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        self.status = "idle"


class _Registry:
    def __init__(self, sessions: dict[str, object]) -> None:
        self._sessions = sessions

    def get_session(self, project_id: str, session_id: str):
        return self._sessions.get(session_id)

    def all_for_project(self, project_id: str):
        return list(self._sessions.values())


def test_stop_helper_cancels_manager_worker_actor() -> None:
    actor = _Actor()
    runtime = _ManagerRuntime({"claude-code": actor})
    result = _stop_sub_agent_runtime(
        _Registry({"s1": runtime}), "p1", "claude-code", "s1")
    assert result["status"] == "stopped"
    assert actor.cancelled is True


def test_stop_helper_cancels_worker_owned_session() -> None:
    runtime = _WorkerRuntime("claude-code")
    result = _stop_sub_agent_runtime(
        _Registry({"s1": runtime}), "p1", "claude-code", "s1")
    assert result["status"] == "stopped"
    assert runtime.cancelled is True


def test_stop_helper_reports_idle_for_an_idle_handle() -> None:
    runtime = _ManagerRuntime({})
    result = _stop_sub_agent_runtime(
        _Registry({"s1": runtime}), "p1", "claude-code", "s1")
    assert result["status"] == "idle"
    assert result["background_terminated"] == []


def test_stop_route_is_no_longer_a_stub(tmp_path: Path, monkeypatch) -> None:
    _patch_installed(monkeypatch)
    project = register_project(tmp_path, project_id="demo")
    client = TestClient(create_app())
    with client:
        response = client.post(
            f"/api/v2/agents/{project.id}/sub-agents/claude-code/stop")
        assert response.status_code == 200
        assert response.json()["status"] == "idle"
        bad = client.post(
            f"/api/v2/agents/{project.id}/sub-agents/nope/stop")
        assert bad.status_code == 422


# ---------------------------------------------------------------------------
# U4: projects/{pid}/sub-agent-memory lists installed CLIs and round-trips
# ---------------------------------------------------------------------------


def test_sub_agent_memory_lists_installed_agents(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_installed(monkeypatch, installed=("claude-code",))
    project = register_project(tmp_path, project_id="demo")
    client = TestClient(create_app())
    with client:
        entries = client.get(
            f"/api/v2/projects/{project.id}/sub-agent-memory").json()
    assert [entry["agent_slug"] for entry in entries] == ["claude-code"]
    entry = entries[0]
    assert entry["agent_name"] == "Claude Code"
    assert entry["exists"] is False
    assert entry["ready"] is True


def test_sub_agent_memory_write_round_trips(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_installed(monkeypatch, installed=("claude-code",))
    project = register_project(tmp_path, project_id="demo")
    client = TestClient(create_app())
    with client:
        saved = client.put(
            f"/api/v2/projects/{project.id}/sub-agent-memory/claude-code",
            json={"content": "# 项目记忆\n- 用中文回复\n"},
        )
        assert saved.status_code == 200
        assert saved.json()["size_bytes"] > 0

        path = (
            Path(project.root) / ".agent" / "sub_agents"
            / "claude-code" / "MEMORY.md"
        )
        assert path.read_text(encoding="utf-8").startswith("# 项目记忆")

        entries = client.get(
            f"/api/v2/projects/{project.id}/sub-agent-memory").json()
        assert entries[0]["exists"] is True
        assert "用中文回复" in entries[0]["content"]


def test_sub_agent_memory_rejects_oversized_write(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_installed(monkeypatch, installed=("claude-code",))
    project = register_project(tmp_path, project_id="demo")
    client = TestClient(create_app())
    with client:
        response = client.put(
            f"/api/v2/projects/{project.id}/sub-agent-memory/claude-code",
            json={"content": "x" * (10 * 1024 + 1)},
        )
    assert response.status_code == 422
