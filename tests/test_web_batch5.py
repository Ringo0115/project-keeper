# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Batch 5：后端路由（pin / 直发 / 额度 / 历史 / 记忆触发）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from keeper import projects as projects_module
from keeper.projects import register_project, set_project
from keeper.session import Session, read_session_meta
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web import agent_quota, sub_agent_setup
from keeper.web.app import _project_payload, create_app
from keeper.web.pinned_memory import PinnedMemoryCoordinator
from keeper.web.runtime import RuntimeRegistry, SessionRuntime
from keeper.web.worker_runtime import WorkerSessionRuntime


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []
        self.global_events: list[dict] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))

    def broadcast_global(self, payload: dict) -> None:
        self.global_events.append(payload)


class _FakeTransport(AgentTransport):
    def __init__(self) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self.sent: list[str] = []
        self.stopped = False
        self._session_id = "native-b5"

    async def start(self, command, args, workspace, env=None) -> None:
        return None

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        self._queue.put_nowait(TransportEvent(
            event_type="thinking", data={"text": "pondering"},
            raw_text="ponder"))
        self._queue.put_nowait(TransportEvent(
            event_type="tool_use",
            data={"tool_name": "Bash", "tool_id": "t1",
                  "tool_input": {"command": "ls"}}))
        self._queue.put_nowait(TransportEvent(
            event_type="tool_result",
            data={"tool_call_id": "t1", "content": "a.txt", "is_error": False}))
        self._queue.put_nowait(TransportEvent(
            event_type="message", data={"text": f"reply:{message}"},
            raw_text=f"reply:{message}"))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"}))
        return None

    async def read_stream(self):
        while True:
            yield await self._queue.get()

    async def stop(self) -> None:
        self.stopped = True

    def is_alive(self) -> bool:
        return not self.stopped

    @property
    def session_id(self) -> str | None:
        return self._session_id


def _registry():
    ws = _FakeWS()
    transports: list[_FakeTransport] = []

    def factory():
        transport = _FakeTransport()
        transports.append(transport)
        return transport, ["fake"]

    return RuntimeRegistry(ws, transport_factory=factory), ws, transports


# ---------------------------------------------------------------------------
# session meta / project defaults
# ---------------------------------------------------------------------------


def test_session_meta_roundtrip_for_name_and_sidebar_pin(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "model-x")
    session.set_name("  新 名字 ")
    session.set_pinned(True)
    session.set_pinned_target("claude-code")
    path = session.path
    session_id = session.session_id
    session.close()

    meta = read_session_meta(path)
    assert meta["agent"] == "manager"
    assert meta["name"] == "新 名字"
    assert meta["pinned"] is True
    assert meta["pinned_target"] == "claude-code"

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.session_id == session_id
        assert loaded.name == "新 名字"
        assert loaded.pinned is True
        assert loaded.pinned_target == "claude-code"
    finally:
        loaded.close()


def test_project_default_pin_roundtrip_and_effective_value(
    tmp_path: Path, monkeypatch
) -> None:
    project = register_project(tmp_path, project_id="demo")
    assert project.default_pinned_target is None

    set_project("demo", default_pinned_target="claude-code")
    registry = projects_module.load_registry()
    assert registry.projects["demo"].default_pinned_target == "claude-code"

    payload = _project_payload(registry.projects["demo"])
    assert payload["default_pinned_target"] == "claude-code"
    # claude-code 不在项目名册里（默认只有 built-in），所以不生效。
    assert payload["effective_pinned_target"] is None
    assert payload["available_workers"] == []

    set_project("demo", workers=("built-in", "claude-code"))
    payload = _project_payload(projects_module.load_registry().projects["demo"])
    assert payload["available_workers"] == ["claude-code"]
    assert payload["effective_pinned_target"] == "claude-code"

    set_project("demo", default_pinned_target=None)
    assert projects_module.load_registry().projects["demo"].default_pinned_target is None


# ---------------------------------------------------------------------------
# agents/available: login + quota
# ---------------------------------------------------------------------------


def _fake_detections(**overrides):
    base = {
        "claude-code": sub_agent_setup.Detection(
            installed=True, binary_path="claude", version="2.1.331"),
        "codex": sub_agent_setup.Detection(
            installed=True, binary_path="codex", version="0.153.4"),
        "pi": sub_agent_setup.Detection(installed=False),
    }
    base.update(overrides)
    return base


def test_available_agents_reports_login_readiness_and_quota(
    monkeypatch,
) -> None:
    agent_quota.reset_for_tests()
    monkeypatch.setattr(sub_agent_setup, "detect_all",
                        lambda refresh=False: _fake_detections())
    monkeypatch.setattr(
        sub_agent_setup, "_login_states",
        lambda detections, refresh=False: {
            "claude-code": {"configured": True, "state": "configured",
                            "detail": None},
            "codex": {"configured": False, "state": "missing",
                      "detail": "not logged in"},
        },
    )
    agent_quota.record_codex({
        "planType": "plus",
        "primary": {"usedPercent": 32, "windowDurationMins": 300,
                    "resetsAt": 1900000000},
        "secondary": {"usedPercent": 80, "windowDurationMins": 10080,
                      "resetsAt": 1900100000},
    })
    try:
        rows = {row["slug"]: row
                for row in sub_agent_setup.available_agents_payload()}
        claude = rows["claude-code"]
        assert claude["ready"] is True
        assert claude["credential_state"] == "configured"
        assert claude["not_ready"] is None
        assert "quota" not in claude

        codex = rows["codex"]
        assert codex["ready"] is False
        assert codex["credential_state"] == "missing"
        assert codex["missing_credentials"] == ["codex_auth"]
        assert codex["not_ready"] == {
            "reason": "signed_out", "detail": "not logged in"}
        assert codex["quota"]["agent"] == "codex"
        kinds = {w["kind"] for w in codex["quota"]["windows"]}
        assert kinds == {"five_hour", "weekly"}

        assert rows["pi"]["ready"] is False
        assert rows["pi"]["not_ready"]["reason"] == "not_installed"
        assert rows["pi"]["credential_state"] is None
    finally:
        agent_quota.reset_for_tests()


def test_login_probe_reads_claude_json_and_codex_exit_code(monkeypatch) -> None:
    class _Result:
        def __init__(self, stdout: str = "", stderr: str = "", rc: int = 0):
            self.stdout = stdout
            self.stderr = stderr
            self.returncode = rc

    def claude_ok(*args, **kwargs):
        return _Result('{\n  "loggedIn": true,\n  "authMethod": "oauth"\n}')

    monkeypatch.setattr(sub_agent_setup.subprocess, "run", claude_ok)
    assert sub_agent_setup._run_login_probe(
        "claude-code", "claude", [])["configured"] is True

    def claude_out(*args, **kwargs):
        return _Result('{"loggedIn": false}')

    monkeypatch.setattr(sub_agent_setup.subprocess, "run", claude_out)
    assert sub_agent_setup._run_login_probe(
        "claude-code", "claude", [])["configured"] is False

    def codex_ok(*args, **kwargs):
        return _Result("Logged in using ChatGPT")

    monkeypatch.setattr(sub_agent_setup.subprocess, "run", codex_ok)
    assert sub_agent_setup._run_login_probe(
        "codex", "codex", [])["configured"] is True

    def codex_out(*args, **kwargs):
        return _Result("Not logged in", rc=1)

    monkeypatch.setattr(sub_agent_setup.subprocess, "run", codex_out)
    state = sub_agent_setup._run_login_probe("codex", "codex", [])
    assert state["configured"] is False
    assert state["state"] == "missing"


# ---------------------------------------------------------------------------
# quota normalization
# ---------------------------------------------------------------------------


def test_quota_normalization_and_sparse_merge() -> None:
    agent_quota.reset_for_tests()
    try:
        snapshot = agent_quota.normalize_claude_rate_limit({
            "status": "allowed",
            "unifiedWindows": {
                "five_hour": {"utilization": 42, "resetsAt": 1900000000},
                "seven_day": {"utilization": 91, "resetsAt": 1900200000},
            },
        })
        assert snapshot is not None
        assert [w["used_pct"] for w in snapshot["windows"]] == [42.0, 91.0]
        assert snapshot["limited"] is False

        full = agent_quota.normalize_codex_snapshot({
            "planType": "plus",
            "primary": {"usedPercent": 100, "windowDurationMins": 300,
                        "resetsAt": 1900000000},
        })
        assert full is not None and full["limited"] is False

        agent_quota.record_codex({
            "planType": "plus",
            "primary": {"usedPercent": 20, "windowDurationMins": 300,
                        "resetsAt": 1900000000},
            "secondary": {"usedPercent": 55, "windowDurationMins": 10080,
                          "resetsAt": 1900200000},
        })
        # 稀疏推送只带一个窗口 + null plan：另一个窗口与 plan 保留。
        agent_quota.record_codex({
            "planType": None,
            "primary": {"usedPercent": 64, "windowDurationMins": 300,
                        "resetsAt": 1900000000},
        }, push=True)
        merged = agent_quota.snapshots()["codex"]
        assert merged["plan"] == "plus"
        by_kind = {w["kind"]: w["used_pct"] for w in merged["windows"]}
        assert by_kind == {"five_hour": 64.0, "weekly": 55.0}
    finally:
        agent_quota.reset_for_tests()


# ---------------------------------------------------------------------------
# pin routing through the registry
# ---------------------------------------------------------------------------


class _BlockingTransport(_FakeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        await self.gate.wait()
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"}))
        return None


def test_pinned_send_routes_through_the_shared_session(tmp_path: Path) -> None:
    async def scenario() -> None:
        registry, ws, transports = _registry()
        manager = registry.create_chat_session("p1", tmp_path)
        session_id = manager.session.session_id
        assert isinstance(manager, SessionRuntime)
        try:
            # Orbital's model: the manager session stays; the pin only
            # routes the next send to a worker actor in the same session.
            result = await manager.send(
                "hi", session_id=session_id, target="claude-code")
            assert result["status"] == "started"
            worker = manager.worker_runtime("claude-code")
            await worker.task

            assert isinstance(manager, SessionRuntime)
            assert registry.get_session("p1", session_id) is manager
            assert read_session_meta(
                tmp_path / ".agent" / "sessions" / f"{session_id}.jsonl"
            )["pinned_target"] == "claude-code"

            rows = manager.session.messages
            assert rows[0] == {
                "role": "user", "content": "hi", "target": "claude-code"}
            assert rows[1] == {
                "role": "system", "source": "daemon",
                "content": "[Sub-agent] claude-code started"}
            # 首次派发会带上继承提示，fake transport 把整段 prompt 回显
            # 进回复，所以这里只断言回复的前缀与结尾。
            assert rows[2]["role"] == "assistant"
            assert rows[2]["source"] == "sub_agent"
            assert rows[2]["sub_agent_handle"] == "claude-code"
            assert rows[2]["content"].startswith("reply:")
            assert rows[2]["content"].endswith("hi")
            assert rows[3]["content"].startswith(
                "[Sub-agent] claude-code completed. Summary: reply:")
            assert rows[3]["content"].endswith("hi")

            types = [payload["type"] for _, payload in ws.events]
            assert "sub_agent.dispatched" in types
            assert "sub_agent.completed" in types
            assert "chat.sub_agent_message" in types
            assert "chat.stream_delta" in types  # thinking, worker: true
            assert "agent.activity" in types
            assert len(transports[0].sent) == 1
            assert transports[0].sent[0].endswith("hi")
            assert "## 项目记忆" in transports[0].sent[0]
            assert manager.sub_agent_entries()[0]["handle"] == "claude-code"

            # Unpin: the same runtime, manager again, history intact.
            worker.session.set_pinned_target(None)
            assert await manager.send(
                "hello", session_id=session_id) == {
                    "status": "started", "nonce": None}
            await manager.task
            # The manager ran (or failed to reach its model in this test
            # env); either way the worker history is intact and the session
            # is still the same manager runtime.
            assert manager.last_terminal_event is not None
            assert registry.get_session("p1", session_id) is manager
            assert any(
                row.get("sub_agent_handle") == "claude-code"
                for row in manager.session.messages)
        finally:
            registry.close_project("p1")

    asyncio.run(scenario())


def test_retarget_while_a_worker_runs_keeps_both_actors(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        ws = _FakeWS()
        transports: list[_BlockingTransport] = []

        def factory():
            transport = _BlockingTransport()
            transports.append(transport)
            return transport, ["fake"]

        registry = RuntimeRegistry(ws, transport_factory=factory)
        manager = registry.create_chat_session("p1", tmp_path)
        session_id = manager.session.session_id
        try:
            assert (await manager.send(
                "hold", session_id=session_id, target="claude-code")
            )["status"] == "started"
            await asyncio.sleep(0.02)
            worker = manager.worker_runtime("claude-code")
            assert worker.status == "running"

            # A retarget is only routing: the running worker actor is not
            # killed and the session is not swapped.
            assert (await manager.send(
                "other", session_id=session_id, target="codex")
            )["status"] == "started"
            assert manager.worker_runtime("codex").agent == "codex"
            assert worker.status == "running"

            transports[0].gate.set()
            await worker.task
        finally:
            registry.close_project("p1")
            for transport in transports:
                transport.gate.set()

    asyncio.run(scenario())


def test_pinned_memory_quiescence_cancel_and_trigger(tmp_path: Path) -> None:
    async def scenario() -> None:
        calls: list[tuple[str, str, str]] = []

        def record(project_id, root, session_id) -> None:
            calls.append((project_id, str(root), session_id))

        coordinator = PinnedMemoryCoordinator(
            quiescence_s=0.02, record_fn=record)
        try:
            coordinator.note_terminal("p1", tmp_path, "s1")
            coordinator.note_terminal("p1", tmp_path, "s1")
            await coordinator.flush()
            assert calls == [("p1", str(tmp_path), "s1")]

            # A new dispatch before the quiet period cancels the timer.
            coach_calls = len(calls)
            coordinator.note_terminal("p1", tmp_path, "s1")
            coordinator.note_dispatch("p1", "s1")
            await coordinator.flush()
            assert len(calls) == coach_calls

            # Unpin/retarget triggers immediately.
            coordinator.trigger("p1", tmp_path, "s1", reason="unpin")
            await coordinator.flush()
            assert len(calls) == coach_calls + 1
        finally:
            coordinator.close()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------


def _patch_installed(monkeypatch, installed=("claude-code",)) -> None:
    monkeypatch.setattr(
        sub_agent_setup, "detect_all",
        lambda refresh=False: {
            slug: sub_agent_setup.Detection(
                installed=slug in installed, binary_path=slug)
            for slug in ("claude-code", "codex", "pi")
        },
    )


def _client_and_project(tmp_path: Path):
    project = register_project(tmp_path, project_id="demo")
    return TestClient(create_app()), project


def test_patch_session_persists_pin_and_project_default(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_installed(monkeypatch)
    client, project = _client_and_project(tmp_path)
    with client:
        created = client.post(
            f"/api/v2/agents/{project.id}/new-session").json()
        session_id = created["session_id"]
        response = client.patch(
            f"/api/v2/agents/{project.id}/sessions/{session_id}",
            json={"name": "钉住", "pinned": True,
                  "pinned_target": "claude-code"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "钉住"
        assert body["pinned"] is True
        assert body["pinned_target"] == "claude-code"

        meta = read_session_meta(
            Path(project.root) / ".agent" / "sessions"
            / f"{session_id}.jsonl")
        assert meta["name"] == "钉住"
        assert meta["pinned"] is True
        assert meta["pinned_target"] == "claude-code"

        settings = client.get(f"/api/v2/projects/{project.id}").json()
        assert settings["default_pinned_target"] == "claude-code"

        sessions = client.get(
            f"/api/v2/projects/{project.id}/sessions").json()["sessions"]
        row = next(s for s in sessions if s["session_id"] == session_id)
        assert row["agent"] == "manager"
        assert row["pinned_target"] == "claude-code"
        assert row["pinned"] is True
        assert row["name"] == "钉住"

        # Explicit null unpins; the project's sticky default follows.
        cleared = client.patch(
            f"/api/v2/agents/{project.id}/sessions/{session_id}",
            json={"pinned_target": None},
        )
        assert cleared.status_code == 200
        assert cleared.json()["pinned_target"] is None
        assert read_session_meta(
            Path(project.root) / ".agent" / "sessions"
            / f"{session_id}.jsonl")["pinned_target"] is None
        assert client.get(
            f"/api/v2/projects/{project.id}").json()[
                "default_pinned_target"] is None


def test_patch_and_inject_validate_pin_targets(tmp_path: Path, monkeypatch) -> None:
    _patch_installed(monkeypatch)
    client, project = _client_and_project(tmp_path)
    with client:
        session_id = client.post(
            f"/api/v2/agents/{project.id}/new-session").json()["session_id"]
        base = f"/api/v2/agents/{project.id}"
        assert client.patch(
            f"{base}/sessions/{session_id}",
            json={"pinned_target": "nope"}).status_code == 422
        assert client.patch(
            f"{base}/sessions/{session_id}",
            json={"pinned_target": "codex"}).status_code == 422  # not installed
        assert client.patch(
            f"{base}/sessions/{session_id}",
            json={"pinned_target": "manager"}).status_code == 422
        assert client.patch(
            f"{base}/sessions/{session_id}",
            json={}).status_code == 400

        assert client.post(
            f"{base}/inject",
            json={"content": "hi", "target": "nope"}).status_code == 422
        assert client.post(
            f"{base}/inject",
            json={"content": "hi", "target": "codex"}).status_code == 422
        assert client.post(
            f"{base}/inject",
            json={"content": "hi", "session_id": "missing-session"}
        ).status_code == 404


def test_transcript_route_returns_worker_rows(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_installed(monkeypatch)
    client, project = _client_and_project(tmp_path)
    with client:
        session_id = client.post(
            f"/api/v2/agents/{project.id}/new-session").json()["session_id"]
        path = Path(project.root) / ".agent" / "sessions" / f"{session_id}.jsonl"
        session = Session.load(path, Path(project.root))
        try:
            session.append({"role": "user", "content": "去查一下",
                            "target": "claude-code"})
            session.append({
                "role": "assistant", "content": "查到了",
                "source": "sub_agent", "sub_agent_handle": "claude-code",
            })
            session.append({"role": "assistant", "content": "我是管理者"})
        finally:
            session.close()

        response = client.get(
            f"/api/v2/agents/{project.id}/sub-agents/claude-code/transcript",
            params={"session_id": session_id},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["handle"] == "claude-code"
        assert payload["kind"] == "cli"
        assert payload["session_uuid"] == session_id
        assert [entry["content"] for entry in payload["entries"]] == [
            "去查一下", "查到了"]
        assert [entry["chunk_type"] for entry in payload["entries"]] == [
            "user", "response"]

        missing = client.get(
            f"/api/v2/agents/{project.id}/sub-agents/codex/transcript",
            params={"session_id": session_id},
        )
        assert missing.status_code == 404
