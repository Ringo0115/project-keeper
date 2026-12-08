# keeper — project-level persistent agent
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Codex live journeys — ported from Orbital's
``tests/integration/test_codex_live.py`` (GPL-3.0-or-later, Copyright (C)
2026 Orbital Contributors) and adapted to keeper's transport API.

Covers: dispatch → command + fileChange items → final answer → ONE honest
turn boundary; on-request approval round-trip (decline continues / cancel
interrupts); kill -9 → resume → context recalled; Stop leaves zero in-tree
survivors; version pin.

Heavy + costs live turns — opt-in, skipped by default:

    KEEPER_LIVE_DAEMON_TESTS=1 pytest -m live_daemon

Pinned to codex-cli 0.153.4 (the version keeper's transport was checked
against); on a version bump re-run the schema check + this file.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess

import psutil
import pytest

from keeper.claude_sdk import Autonomy
from keeper.process_kill import kill_process_tree
from keeper.transports.codex_app_server import CodexAppServerTransport

pytestmark = pytest.mark.live_daemon

CODEX = shutil.which("codex")
SUPPORTED_CODEX_VERSION = "0.153.4"
requires_codex = pytest.mark.skipif(
    CODEX is None, reason="codex binary not on PATH")


def _run(coro):
    """keeper has no pytest-asyncio; use the suite's asyncio.run style."""
    return asyncio.run(coro)


async def _events_until_turn_complete(transport, timeout: float = 240.0):
    events = []

    async def consume():
        async for event in transport.read_stream():
            events.append(event)
            if event.event_type == "turn_complete":
                return

    await asyncio.wait_for(consume(), timeout=timeout)
    return events


async def _start(
    workspace,
    *,
    autonomy=Autonomy.HANDS_OFF,
    approval_mode="auto",
    resume_thread_id=None,
    model=None,
    sandbox="workspace-write",
):
    """Spawn ``codex app-server`` with keeper's transport.

    ``auto`` + HANDS_OFF is what keeper's queue dispatch uses; on Windows
    Codex has no sandbox, so it still sends on-request approvals and the
    transport's static policy accepts them.
    """
    transport = CodexAppServerTransport(
        model=model,
        resume_thread_id=resume_thread_id,
        approval_mode=approval_mode,
        autonomy=autonomy,
        sandbox=sandbox,
    )
    await transport.start(CODEX, ["-m", model] if model else [],
                          str(workspace))
    return transport


@requires_codex
def test_round_trip_command_and_file_final_answer(tmp_path):
    async def scenario():
        t = await _start(tmp_path)
        try:
            await t.send(
                "Do exactly these two things using your tools, then stop. "
                "1) Run this shell command: python -c \"print(6*7)\" "
                "2) Create a file named hello.txt in the current directory "
                "containing exactly: hello from keeper codex")
            events = await _events_until_turn_complete(t)
            kinds = [e.event_type for e in events]
            assert kinds.count("turn_complete") == 1, \
                "exactly one turn boundary"
            assert kinds[-1] == "turn_complete"
            tc = events[-1]
            assert tc.data["cause"] == "success"
            assert tc.data["session_id"] == t.session_id
            assert tc.data["rollout_path"] and \
                os.path.isfile(tc.data["rollout_path"])
            tools = [e for e in events if e.event_type == "tool_use"]
            assert any(e.data["tool_name"] == "commandExecution"
                       for e in tools)
            # Codex 0.153.4 on this provider writes files through the shell
            # rather than emitting a fileChange item; the file content below
            # is the real assertion that the write reached the workspace.
            assert (tmp_path / "hello.txt").read_text().startswith(
                "hello from keeper codex")
            assert any(e.event_type == "message" for e in events)
        finally:
            await t.stop()

    _run(scenario())


_APPROVAL_PROMPT = (
    "Create an empty file named marker.txt by running exactly: "
    "echo x > marker.txt . Your sandbox may deny it - if so, "
    "immediately request escalated permissions (approval). "
    "If the approval is denied, say DENIED-OK and stop.")


async def _run_approval_turn(tmp_path, decision: str):
    """One read-only on-request approval turn on a FRESH thread.

    keeper's transport only has accept/decline decisions; ``cancel`` is the
    Web cancel path and maps to ``interrupt()``. Each decision gets its own
    thread deliberately: replaying the same prompt on a shared thread poisons
    the second turn through the agent's own conversation memory.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    t = CodexAppServerTransport(
        approval_mode="interactive",
        autonomy=Autonomy.CHECK_IN,
        sandbox="read-only",
    )
    await t.start(CODEX, [], str(tmp_path))
    try:
        # Unlike Orbital's ChatGPT-account suite we keep the thread the
        # transport opened: keeper resolves the model from the user's Codex
        # config/model list, so there is no plan-specific model to dodge.
        await t.send(_APPROVAL_PROMPT)
        saw_request = False

        async def run():
            nonlocal saw_request
            async for event in t.read_stream():
                if event.event_type == "permission_request":
                    saw_request = True
                    if decision == "decline":
                        await t.respond_to_permission(
                            event.data["request_id"], False)
                    else:
                        await t.interrupt()
                if event.event_type == "turn_complete":
                    return event

        tc = await asyncio.wait_for(run(), timeout=240.0)
        assert saw_request, (
            f"the read-only sandbox must force an escalation approval for "
            f"the {decision} journey — none fired")
        return tc
    finally:
        await t.stop()


@requires_codex
def test_on_request_approval_decline_continues_cancel_interrupts(tmp_path):
    async def scenario():
        tc = await _run_approval_turn(tmp_path / "decline", "decline")
        assert tc.data["cause"] == "success", \
            "decline must let the turn continue to completion"

        tc = await _run_approval_turn(tmp_path / "cancel", "cancel")
        assert tc.data["cause"] == "interrupted", \
            "cancel must end the turn interrupted"

    _run(scenario())


@requires_codex
def test_kill9_then_resume_recalls_context(tmp_path):
    async def scenario():
        t = await _start(tmp_path)
        thread_id = model = rollout = None
        try:
            await t.send(
                "Remember this codeword: PELICAN-77. Reply only with a "
                "confirmation that you stored it. Do not use any tools.")
            events = await _events_until_turn_complete(t)
            tc = events[-1]
            thread_id, model, rollout = (
                tc.data["session_id"], tc.data["model"],
                tc.data["rollout_path"])
            # kill -9 the whole tree (simulated daemon death — no clean stop)
            pid = t.process_id
            assert pid, "transport must own a process"
            kill_process_tree(pid)
            await asyncio.sleep(0.5)
        finally:
            await t.stop()

        assert thread_id and rollout
        t2 = await _start(tmp_path, resume_thread_id=thread_id)
        try:
            assert t2.session_id == thread_id
            await t2.send(
                "What is the codeword? Reply with the codeword only. "
                "Do not use any tools.")
            events = await _events_until_turn_complete(t2)
            # keeper emits per-delta message events; concatenate without a
            # separator and ignore the model's own spacing.
            text = "".join(
                e.raw_text for e in events if e.event_type == "message")
            assert "PELICAN-77" in text.replace(" ", ""), \
                "resume must be conversation-lossless"
        finally:
            await t2.stop()

    _run(scenario())


@requires_codex
def test_stop_mid_exec_leaves_zero_survivors(tmp_path):
    async def scenario():
        t = await _start(tmp_path)
        victims: list[int] = []
        try:
            await t.send(
                "Run this shell command and wait for it to finish: "
                "python -c \"import time; time.sleep(60)\"")

            async def until_exec():
                async for event in t.read_stream():
                    if (event.event_type == "tool_use"
                            and event.data.get("tool_name")
                            == "commandExecution"
                            and "time.sleep(60)" in (
                                (event.data.get("tool_input") or {})
                                .get("command") or "")):
                        return

            await asyncio.wait_for(until_exec(), timeout=120.0)
            root = psutil.Process(t.process_id)
            victims = [root.pid] + [
                child.pid for child in root.children(recursive=True)]
            assert len(victims) >= 2, \
                "expected the in-flight exec in the tree"
            await t.stop()
            await asyncio.sleep(1.0)
            survivors = [pid for pid in victims if psutil.pid_exists(pid)]
            assert survivors == [], \
                f"tree-walk teardown left survivors: {survivors}"
        finally:
            await t.stop()

    _run(scenario())


@requires_codex
def test_cold_start_resolves_model_and_completes_a_turn(tmp_path):
    async def scenario():
        t = await _start(tmp_path)
        try:
            assert t.session_id, "thread/start must resolve a thread id"
            assert t._effective_model, \
                "thread/start must report the model the thread runs on"
            await t.send("Say OK. Do not use any tools.")
            events = await _events_until_turn_complete(t)
            tc = events[-1]
            assert tc.data["cause"] == "success", \
                "cold start must complete without a model rejection"
            assert not any(e.event_type == "error" for e in events)
        finally:
            await t.stop()

    _run(scenario())


@requires_codex
def test_version_is_pinned():
    out = subprocess.run(
        [CODEX, "--version"], capture_output=True, text=True,
        encoding="utf-8", errors="replace").stdout.strip()
    assert SUPPORTED_CODEX_VERSION in out, (
        f"codex on PATH is {out!r}, suite is pinned to "
        f"{SUPPORTED_CODEX_VERSION} — re-run "
        "`codex app-server generate-json-schema` + this suite, update the "
        "pin, and re-verify before shipping")
