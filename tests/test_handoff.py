# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""交接 recap：水位线、原生行过滤、预算裁剪，以及 pin 切换的端到端行为。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from keeper.handoff import (
    build_completed_block,
    build_handoff_recap,
    build_memory_block,
    handoff_budget_bytes,
    recap_scope,
    recent_completions,
)
from keeper.session import Session
from keeper.tasks import TaskStore
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web.worker_runtime import WorkerSessionRuntime


class _FakeWS:
    def broadcast(self, project_id: str, payload: dict) -> None:
        return None

    def broadcast_global(self, payload: dict) -> None:
        return None


class _ReplyTransport(AgentTransport):
    """只回答固定文本，不把收到的 prompt 回显进回复。"""

    def __init__(self, native_id: str, label: str) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self._native_id = native_id
        self.label = label
        self.sent: list[str] = []
        self.stopped = False

    async def start(self, command, args, workspace, env=None) -> None:
        return None

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        self._queue.put_nowait(TransportEvent(
            event_type="message", data={"text": f"REPLY:{self.label}"},
            raw_text=f"REPLY:{self.label}"))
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
        return self._native_id


def _conversation() -> list[dict]:
    return [
        {"role": "user", "content": "U1"},
        {"role": "system", "source": "daemon",
         "content": "[Sub-agent] claude-code started"},
        {"role": "user", "content": "U2", "target": "claude-code"},
        {"role": "assistant", "content": "A2",
         "sub_agent_handle": "claude-code"},
        {"role": "user", "content": "U3", "target": "codex"},
        {"role": "assistant", "content": "A3", "sub_agent_handle": "codex"},
    ]


def test_scope_starts_after_the_agents_last_dispatch_marker() -> None:
    rows = recap_scope(_conversation(), "claude-code", fresh=False)
    assert [row.get("content") for row in rows] == [
        "U2", "A2", "U3", "A3"]


def test_resumed_thread_skips_its_native_rows() -> None:
    text = build_handoff_recap(_conversation(), "claude-code", fresh=False)
    assert "U3" in text and "A3" in text
    # 它自己发过的消息、自己写过的回复都在原生线程里。
    assert "U1" not in text
    assert "U2" not in text
    assert "A2" not in text


def test_fresh_thread_gets_the_whole_conversation() -> None:
    text = build_handoff_recap(_conversation(), "claude-code", fresh=True)
    for marker in ("U1", "U2", "A2", "U3", "A3"):
        assert marker in text
    # 生命周期行不进交接。
    assert "[Sub-agent] claude-code started" not in text


def test_nothing_missed_means_no_block() -> None:
    rows = [
        {"role": "system", "source": "daemon",
         "content": "[Sub-agent] codex started"},
        {"role": "assistant", "content": "own", "sub_agent_handle": "codex"},
    ]
    assert build_handoff_recap(rows, "codex", fresh=False) == ""


def test_budget_keeps_first_user_message_and_notes_the_dropped() -> None:
    rows = [{"role": "user", "content": "OPEN"}]
    rows.extend(
        {"role": "assistant", "content": "x" * 400} for _ in range(40))
    text = build_handoff_recap(
        rows, "codex", fresh=True, chat_log_path="C:/p/s.jsonl",
        budget_bytes=3000)
    assert "OPEN" in text
    assert "未显示" in text
    assert "C:/p/s.jsonl" in text
    assert len(text.encode("utf-8")) <= 3000


def test_budget_shrinks_by_the_receiving_threads_room() -> None:
    assert handoff_budget_bytes() == 60_000
    assert handoff_budget_bytes(reported=(100_000, 50_000)) == 25_000
    assert handoff_budget_bytes(reported=(100_000, 99_000)) == 0


def test_memory_block_lists_paths_without_inlining(tmp_path: Path) -> None:
    text = build_memory_block(tmp_path, "claude-code")
    root = tmp_path.resolve()
    assert "## 项目记忆" in text
    for name in ("DECISIONS.md", "LESSONS.md", "INDEX.md", "PROJECT_STATE.md"):
        assert str(root / "keeper" / name) in text
    assert str(
        root / ".agent" / "sub_agents" / "claude-code" / "MEMORY.md"
    ) in text
    assert "只读" in text


def test_completed_block_reads_done_attempts(tmp_path: Path) -> None:
    store = TaskStore.load(tmp_path)
    task = store.add("修复登录")
    store.start_attempt(task.id, "s1", worker="codex")
    store.complete(task.id, summary="改完了")

    rows = recent_completions(tmp_path)
    assert rows and rows[0]["task"] == "修复登录"
    block = build_completed_block(rows)
    assert "## 最近完成记录" in block
    assert "修复登录" in block
    assert "改完了" in block
    assert "worker=codex" in block


def test_native_threads_are_stored_per_agent(tmp_path: Path) -> None:
    session = Session.create(tmp_path, "model-x")
    session.set_native_session("native-claude", agent="claude-code")
    session.set_native_session("native-codex", agent="codex")
    path = session.path
    session.close()

    loaded = Session.load(path, tmp_path)
    try:
        assert loaded.native_session_for("claude-code")[0] == "native-claude"
        assert loaded.native_session_for("codex")[0] == "native-codex"
        # 管理者会话的单值字段不被任何一个 worker 占用。
        assert loaded.native_session_id is None
    finally:
        loaded.close()


def test_pin_switch_gives_each_agent_what_it_missed(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = TaskStore.load(tmp_path)
        task = store.add("已完成任务")
        store.start_attempt(task.id, "s-task", worker="claude-code")
        store.complete(task.id, summary="任务做完了")

        session = Session.create(tmp_path, "model-x")
        ws = _FakeWS()
        claude_transport = _ReplyTransport("native-claude", "claude")
        codex_transport = _ReplyTransport("native-codex", "codex")
        claude = WorkerSessionRuntime(
            "p1", tmp_path, session, ws,
            transport_factory=lambda: (claude_transport, ["fake"]),
            agent_slug="claude-code", owns_session=False)
        codex = WorkerSessionRuntime(
            "p1", tmp_path, session, ws,
            transport_factory=lambda: (codex_transport, ["fake"]),
            agent_slug="codex", owns_session=False,
        )
        try:
            assert (await claude.send("第一轮"))["status"] == "started"
            await claude.task
            # 首次派发带继承提示与最近完成记录。
            assert "## 项目记忆" in claude_transport.sent[0]
            assert "## 最近完成记录" in claude_transport.sent[0]
            assert "已完成任务" in claude_transport.sent[0]

            # Codex 第一次接手：它没看过 Claude 那一轮，整段补给它。
            assert (await codex.send("第二轮"))["status"] == "started"
            await codex.task
            assert "第一轮" in codex_transport.sent[0]
            assert "REPLY:claude" in codex_transport.sent[0]
            assert "第二轮" in codex_transport.sent[0]
            assert "## 项目记忆" in codex_transport.sent[0]

            # 切回 Claude：只补 Codex 期间的内容，不回灌它自己的原生行；
            # 记忆与完成记录只在首次派发时带，不重复。
            assert (await claude.send("第三轮"))["status"] == "started"
            await claude.task
            assert "第二轮" in claude_transport.sent[1]
            assert "REPLY:codex" in claude_transport.sent[1]
            assert "第一轮" not in claude_transport.sent[1]
            assert "REPLY:claude" not in claude_transport.sent[1]
            assert "## 项目记忆" not in claude_transport.sent[1]
            assert "## 最近完成记录" not in claude_transport.sent[1]

            assert session.native_session_for("claude-code")[0] == "native-claude"
            assert session.native_session_for("codex")[0] == "native-codex"
        finally:
            session.close()

    asyncio.run(scenario())
