#!/usr/bin/env python3
# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Keeper C-mode phase 5 browser E2E.

Real browser (system Edge via Playwright) + real keeper SPA / FastAPI / WebSocket
/ Session JSONL / RuntimeRegistry.  Only the LLM client and the Worker transport
are deterministic fakes; no real model, no real Claude Code / Codex process.

Usage (from the repository root, after ``cd web && npm run build``)::

    python scripts/c_mode_browser_e2e.py --scenario all
    python scripts/c_mode_browser_e2e.py --scenario main
    python scripts/c_mode_browser_e2e.py --scenario reject
    python scripts/c_mode_browser_e2e.py --scenario async

Each scenario runs in its own process, its own temporary KEEPER_HOME / project,
its own random loopback port and its own browser profile.  Evidence (sanitized
summary JSON, server log, screenshots, Playwright trace) is written outside the
repository under ``E:\\study\\prac\\_c_browser_e2e\\<timestamp>-<scenario>-<pid>``.
Exit code is 0 only when every selected scenario passed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
DEFAULT_EVIDENCE_ROOT = WORKSPACE_ROOT / "_c_browser_e2e"
SPA_DIR = REPO_ROOT / "web" / "dist"

# Make the checkout importable without installing it.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from keeper.transports.base import AgentTransport, TransportEvent  # noqa: E402

SEMANTIC_MODEL = "deepseek-v4.1-flash"
PROJECT_ID = "e2e-project"
PROJECT_NAME = "E2E Project"

TASK_MAIN = "Draft the release notes for the 0.5 release."
FOLLOWUP_MAIN = (
    "Please verify the release with `python -m pytest -q` and report the result."
)
INITIAL_REPLY_MAIN = "Release notes drafted."
APPROVED_REPLY_MAIN = "Verification passed: 2 passed in 0.08s."
ACCEPT_SUMMARY_MAIN = "Follow-up verification passes for the requested check."

TASK_REJECT_A = "Prepare the release checklist."
INITIAL_REPLY_REJECT_A = "Release checklist prepared."
TASK_REJECT_B = "Draft the release notes for the 0.5 release."
FOLLOWUP_REJECT_B = (
    "Please verify the release with `python -m pytest -q` and report the result."
)
INITIAL_REPLY_REJECT_B = "Release notes draft ready."
DENIED_REPLY_REJECT_B = "I did not run the command because you denied permission."
DENIED_RESULT_REJECT_B = "User denied this tool call."

TASK_ASYNC = "Draft the release notes for the 0.5 release."
FOLLOWUP_ASYNC = (
    "Please verify the release with `python -m pytest -q` and report the result."
)
INITIAL_REPLY_ASYNC = "Release notes draft ready."
APPROVED_REPLY_ASYNC = "Verification complete: 2 passed in 0.08s."
ACCEPT_SUMMARY_ASYNC = "Stale review decision that must never be applied."

PASS_CONTENT = "2 passed in 0.08s"
TEST_COMMAND = "python -m pytest -q"


# ---------------------------------------------------------------------------
# Environment isolation helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def patched_attr(obj: Any, name: str, value: Any):
    had = hasattr(obj, name)
    old = getattr(obj, name, None)
    setattr(obj, name, value)
    try:
        yield
    finally:
        if had:
            setattr(obj, name, old)
        else:
            try:
                delattr(obj, name)
            except AttributeError:
                pass


@contextlib.contextmanager
def isolated_environ(overrides: dict[str, str]):
    saved = {key: os.environ.get(key) for key in overrides}
    for key, value in overrides.items():
        os.environ[key] = value
    try:
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class NetworkGuard:
    """Refuse non-loopback TCP connects from the keeper server process."""

    def __init__(self) -> None:
        self.blocked: list[str] = []
        self._original: tuple[Any, Any] | None = None

    @staticmethod
    def _is_local(address: Any) -> bool:
        if not isinstance(address, tuple) or not address:
            return True
        host = address[0]
        if not isinstance(host, str):
            return False
        return host in ("127.0.0.1", "::1", "localhost", "0.0.0.0", "::")

    def _guard(self, original):
        def connect(sock_self, address):
            if (
                getattr(sock_self, "family", None) in (socket.AF_INET, socket.AF_INET6)
                and not self._is_local(address)
            ):
                text = f"blocked outbound connect to {address!r}"
                self.blocked.append(text)
                raise OSError(text)
            return original(sock_self, address)

        return connect

    def __enter__(self) -> "NetworkGuard":
        self._original = (socket.socket.connect, socket.socket.connect_ex)
        socket.socket.connect = self._guard(self._original[0])  # type: ignore[method-assign]
        socket.socket.connect_ex = self._guard(self._original[1])  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc) -> None:
        if self._original is not None:
            socket.socket.connect, socket.socket.connect_ex = self._original  # type: ignore[method-assign]
            self._original = None


class ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(f"{record.levelname} {record.name}: {self.format(record)}")
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Deterministic fakes (LLM + Worker transport)
# ---------------------------------------------------------------------------


def make_fake_llm_cls():
    from keeper.llm import LLMClient, LLMResponse

    class SemanticFakeLLM(LLMClient):
        """Strictly shaped OpenAI-compatible fake used only by review."""

        def __init__(self, *, gate: asyncio.Event | None = None) -> None:
            # Deliberately do not call super().__init__(): no network client.
            self._model = SEMANTIC_MODEL
            self.gate = gate
            self.entered = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.calls: list[dict[str, Any]] = []

        async def close(self) -> None:
            return None

        async def chat(self, messages, tools=None, **kwargs):
            payload: Any = None
            try:
                if (
                    isinstance(messages, list)
                    and len(messages) == 2
                    and isinstance(messages[1], dict)
                    and isinstance(messages[1].get("content"), str)
                ):
                    payload = json.loads(messages[1]["content"])
            except Exception:  # noqa: BLE001
                payload = None
            entry: dict[str, Any] = {
                "messages": messages,
                "tools": tools,
                "kwargs": kwargs,
                "payload": payload,
                "cancelled": False,
            }
            self.calls.append(entry)
            self.entered.set()
            try:
                if self.gate is not None:
                    await self.gate.wait()
            except asyncio.CancelledError:
                entry["cancelled"] = True
                self.cancelled.set()
                raise
            usable = []
            if isinstance(payload, dict):
                usable = (
                    (payload.get("verification") or {}).get("current_usable") or []
                )
            if usable and isinstance(usable[0], dict) and usable[0].get("evidence_id"):
                body = {
                    "decision": "accept",
                    "summary": (
                        ACCEPT_SUMMARY_ASYNC
                        if self.gate is not None
                        else ACCEPT_SUMMARY_MAIN
                    ),
                    "evidence_id": usable[0]["evidence_id"],
                }
            else:
                body = {
                    "decision": "blocked",
                    "summary": "No current usable verification in input.",
                }
            content = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            return LLMResponse(
                message={"role": "assistant", "content": content},
                usage={},
                finish_reason="stop",
                response_model=SEMANTIC_MODEL,
            )

    return SemanticFakeLLM


class E2ETransport(AgentTransport):
    """Scripted Worker transport (no process, no external agent)."""

    def __init__(self, script: list[dict[str, Any]], *, native_id: str, label: str):
        self.script = list(script)
        self.native_id = native_id
        self.label = label
        self.start_count = 0
        self.started = False
        self.stopped = False
        self.sent: list[str] = []
        self.permissions: list[dict[str, Any]] = []
        self.pending_permission: dict[str, dict[str, Any]] = {}
        self.permission_sink = None
        self._queue: asyncio.Queue = asyncio.Queue()
        self._started_workspace: str | None = None

    async def start(self, command, args, workspace, env=None) -> None:
        self.start_count += 1
        self.started = True
        self._started_workspace = str(workspace)

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        if not self.script:
            raise AssertionError(f"{self.label}: unexpected worker send {message!r}")
        action = self.script.pop(0)
        kind = action["kind"]
        if kind == "final":
            self._queue.put_nowait(TransportEvent(
                event_type="message",
                data={"text": action["message"]},
                raw_text=action["message"],
            ))
            self._queue.put_nowait(TransportEvent(
                event_type="turn_complete",
                data={"cause": action.get("cause", "success")},
            ))
            return None
        if kind == "approval":
            tool_call_id = action["tool_call_id"]
            tool_input = {"command": action["command"]}
            self._queue.put_nowait(TransportEvent(
                event_type="tool_use",
                data={
                    "tool_name": action.get("tool_name", "Bash"),
                    "tool_id": tool_call_id,
                    "tool_input": tool_input,
                },
                raw_text=f"[Using tool: {action.get('tool_name', 'Bash')}]",
            ))
            self._queue.put_nowait(TransportEvent(
                event_type="permission_request",
                data={
                    "request_id": action["request_id"],
                    "tool_name": action.get("tool_name", "Bash"),
                    "tool_input": tool_input,
                    "detail": action.get("detail", f"$ {action['command']}"),
                },
                raw_text="Permission requested",
            ))
            self.pending_permission[action["request_id"]] = action
            return None
        raise AssertionError(f"{self.label}: unknown script action {kind!r}")

    def _emit_result(self, action: dict[str, Any], approved: bool) -> None:
        tool_call_id = action["tool_call_id"]
        if approved:
            result = {
                "tool_call_id": tool_call_id,
                "tool_name": "Bash",
                "content": action.get("approved_result", PASS_CONTENT),
                "is_error": False,
                "exit_code": 0,
                "status": "completed",
            }
            message = action.get("approved_message", APPROVED_REPLY_MAIN)
        else:
            result = {
                "tool_call_id": tool_call_id,
                "tool_name": "Bash",
                "content": action.get("denied_result", DENIED_RESULT_REJECT_B),
                "is_error": True,
            }
            message = action.get("denied_message", DENIED_REPLY_REJECT_B)
        self._queue.put_nowait(TransportEvent(
            event_type="tool_result", data=result, raw_text=result["content"],
        ))
        self._queue.put_nowait(TransportEvent(
            event_type="message", data={"text": message}, raw_text=message,
        ))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete", data={"cause": "success"},
        ))

    async def read_stream(self):
        while True:
            yield await self._queue.get()

    async def stop(self) -> None:
        self.stopped = True

    def is_alive(self) -> bool:
        return self.started and not self.stopped

    @property
    def session_id(self) -> str | None:
        return self.native_id

    async def interrupt(self) -> None:
        return None

    async def steer(self, message: str) -> bool:
        return False

    async def respond_to_permission(self, permission_id: str, approved: bool) -> bool:
        action = self.pending_permission.pop(permission_id, None)
        if action is None:
            return False
        self.permissions.append({"permission_id": permission_id, "approved": bool(approved)})
        if self.permission_sink is not None:
            self.permission_sink(permission_id, bool(approved), "e2e-answer")
        self._emit_result(action, bool(approved))
        return True


# ---------------------------------------------------------------------------
# Evidence recorder
# ---------------------------------------------------------------------------


class E2EFailure(AssertionError):
    pass


class Evidence:
    def __init__(self, scenario: str, run_dir: Path, temp_root: Path) -> None:
        self.scenario = scenario
        self.run_dir = run_dir
        self.temp_root = str(temp_root)
        self.shots_dir = run_dir / "screenshots"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.summary: dict[str, Any] = {
            "scenario": scenario,
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "checks": [],
            "steps": [],
            "screenshots": [],
            "console": [],
            "page_errors": [],
            "api_responses": [],
            "api_errors": [],
            "ws_frames": [],
            "assertions_notes": [],
        }
        self._started = time.monotonic()

    def sanitize(self, value: Any) -> Any:
        if isinstance(value, str):
            text = value.replace(self.temp_root, "<TMP>")
            return text.replace(self.temp_root.replace("\\", "/"), "<TMP>")
        if isinstance(value, dict):
            return {str(k): self.sanitize(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.sanitize(v) for v in value]
        return value

    def check(self, name: str, cond: Any, detail: Any = None) -> None:
        ok = bool(cond)
        entry = {"name": name, "ok": ok, "detail": self.sanitize(detail)}
        self.summary["checks"].append(entry)
        if not ok:
            raise E2EFailure(f"{name}: {entry['detail']}")

    def step(self, name: str, **data: Any) -> None:
        entry = {"step": len(self.summary["steps"]) + 1, "name": name, "ts": time.time()}
        entry.update(self.sanitize(data))
        self.summary["steps"].append(entry)

    def note(self, key: str, value: Any) -> None:
        self.summary[key] = self.sanitize(value)

    async def screenshot(self, page, name: str) -> str:
        path = self.shots_dir / f"{name}.png"
        try:
            await page.screenshot(path=str(path), full_page=False)
            rel = path.relative_to(self.run_dir).as_posix()
            self.summary["screenshots"].append(rel)
            return rel
        except Exception as exc:  # noqa: BLE001
            self.summary["screenshots"].append(f"FAILED:{name}:{exc}")
            return ""

    def write(self, server_lines: list[str], extra: dict[str, Any] | None = None) -> None:
        if extra:
            self.summary.update(extra)
        self.summary["duration_s"] = round(time.monotonic() - self._started, 3)
        finished = datetime.now(timezone.utc).isoformat()
        self.summary["finished_at"] = finished
        data = self.sanitize(self.summary)
        (self.run_dir / "summary.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        log_text = "\n".join(server_lines)
        log_text = log_text.replace(self.temp_root, "<TMP>")
        (self.run_dir / "server.log").write_text(log_text, encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    except OSError:
        pass
    return rows


def message_rows(path: Path) -> list[dict[str, Any]]:
    return [row for row in read_jsonl(path) if row.get("type") == "message"]


def worker_events(path: Path, event: str | None = None) -> list[dict[str, Any]]:
    return [
        row for row in read_jsonl(path)
        if row.get("type") == "worker_event"
        and (event is None or row.get("event") == event)
    ]


def control_events(path: Path, event: str | None = None) -> list[dict[str, Any]]:
    return [
        row for row in read_jsonl(path)
        if row.get("type") == "control_event"
        and (event is None or row.get("event") == event)
    ]


# ---------------------------------------------------------------------------
# Small async helpers
# ---------------------------------------------------------------------------


async def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 15.0,
    interval: float = 0.02,
    label: str = "condition",
) -> Any:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last_error: Any = None
    while True:
        try:
            value = predicate()
            if asyncio.iscoroutine(value):
                value = await value
            if value:
                return value
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        if loop.time() >= deadline:
            raise E2EFailure(
                f"timed out waiting for {label}; last error: {last_error!r}"
            )
        await asyncio.sleep(interval)


def control_event_names(path: Path) -> list[str]:
    return [str(row.get("event")) for row in control_events(path)]


async def locator_count_is(locator, expected: int) -> bool:
    return await locator.count() == expected


async def locator_text_is(locator, expected: str) -> bool:
    return (await locator.inner_text()).strip() == expected


async def locator_text_contains(locator, needle: str) -> bool:
    return needle in await locator.inner_text()


async def locator_attr_is(locator, name: str, expected: str | None) -> bool:
    return await locator.get_attribute(name) == expected


async def _review_is_accepted(review_el) -> bool:
    text = await review_el.inner_text()
    return "accepted" in text and ACCEPT_SUMMARY_MAIN in text


async def _review_is_blocked_denial(review_el) -> bool:
    text = await review_el.inner_text()
    return (
        "blocked" in text
        and "Approval was denied; semantic review was not called." in text
    )


def ws_control_events(ev: "Evidence", session_id: str) -> list[dict[str, Any]]:
    return [
        frame for frame in ev.summary["ws_frames"]
        if frame.get("type") == "child_session.control_changed"
        and frame.get("session_id") == session_id
    ]


def ws_type_events(ev: "Evidence", frame_type: str, session_id: str | None = None) -> list[dict[str, Any]]:
    return [
        frame for frame in ev.summary["ws_frames"]
        if frame.get("type") == frame_type
        and (session_id is None or frame.get("session_id") == session_id)
    ]


def sent_matches(transport: "E2ETransport", expected: list[str]) -> bool:
    """Dispatch/send may be prefixed by keeper's handoff block; the prompt is last."""
    if len(transport.sent) != len(expected):
        return False
    for actual, wanted in zip(transport.sent, expected):
        if actual != wanted and not actual.endswith("\n\n" + wanted):
            return False
    return True


def native_id_of(meta: dict[str, Any], slug: str = "claude-code") -> str | None:
    slot = (meta.get("native_sessions") or {}).get(slug)
    if isinstance(slot, dict) and isinstance(slot.get("session_id"), str):
        return slot.get("session_id")
    return meta.get("native_session_id")


async def click_child(page, child_id: str) -> None:
    row = page.locator(f'[data-testid="session-child-row-{child_id}"]')
    await row.wait_for(state="visible", timeout=15000)
    item = row.locator('[role="button"]').first
    await item.click()
    await page.locator(f'[data-testid="session-list-item-{child_id}"]').wait_for(
        state="visible", timeout=15000
    )


async def open_project(page, base_url: str, project_name: str) -> None:
    await page.goto(base_url + "/", wait_until="domcontentloaded")
    wrapper = page.get_by_test_id("edge-strip-wrapper")
    await wrapper.wait_for(state="visible", timeout=20000)
    if await wrapper.get_attribute("data-pinned") != "true":
        await wrapper.locator("button[aria-pressed]").first.click()
        await wrapper.wait_for(state="visible", timeout=5000)
    await wait_until(
        lambda: locator_attr_is(wrapper, "data-pinned", "true"),
        timeout=5,
        label="project sidebar pinned",
    )
    project_btn = wrapper.get_by_role("button", name=project_name, exact=True)
    await project_btn.wait_for(state="visible", timeout=15000)
    await project_btn.click()
    await page.get_by_test_id("project-main").wait_for(state="visible", timeout=15000)


# ---------------------------------------------------------------------------
# Scenario execution
# ---------------------------------------------------------------------------


def _make_scenarios(scenario: str) -> dict[str, Any]:
    """Return transport scripts + metadata for one scenario."""
    if scenario == "main":
        return {
            "project_id": PROJECT_ID,
            "manager_children": [
                {
                    "label": "Worker E2E Main",
                    "native_id": "native-e2e-main-1",
                    "task": TASK_MAIN,
                    "script": [
                        {"kind": "final", "message": INITIAL_REPLY_MAIN},
                        {
                            "kind": "approval",
                            "tool_call_id": "call-e2e-main-1",
                            "request_id": "perm-e2e-main-1",
                            "command": TEST_COMMAND,
                            "approved_message": APPROVED_REPLY_MAIN,
                            "approved_result": PASS_CONTENT,
                        },
                    ],
                },
            ],
        }
    if scenario == "reject":
        return {
            "project_id": PROJECT_ID,
            "manager_children": [
                {
                    "label": "Worker E2E Control",
                    "native_id": "native-e2e-control-1",
                    "task": TASK_REJECT_A,
                    "script": [
                        {"kind": "final", "message": INITIAL_REPLY_REJECT_A},
                    ],
                },
                {
                    "label": "Worker E2E Reject",
                    "native_id": "native-e2e-reject-1",
                    "task": TASK_REJECT_B,
                    "script": [
                        {"kind": "final", "message": INITIAL_REPLY_REJECT_B},
                        {
                            "kind": "approval",
                            "tool_call_id": "call-e2e-reject-1",
                            "request_id": "perm-e2e-reject-1",
                            "command": TEST_COMMAND,
                            "denied_message": DENIED_REPLY_REJECT_B,
                            "denied_result": DENIED_RESULT_REJECT_B,
                        },
                    ],
                },
            ],
        }
    if scenario == "async":
        return {
            "project_id": PROJECT_ID,
            "manager_children": [
                {
                    "label": "Worker E2E Async",
                    "native_id": "native-e2e-async-1",
                    "task": TASK_ASYNC,
                    "script": [
                        {"kind": "final", "message": INITIAL_REPLY_ASYNC},
                        {
                            "kind": "approval",
                            "tool_call_id": "call-e2e-async-1",
                            "request_id": "perm-e2e-async-1",
                            "command": TEST_COMMAND,
                            "approved_message": APPROVED_REPLY_ASYNC,
                            "approved_result": PASS_CONTENT,
                        },
                    ],
                },
            ],
        }
    raise ValueError(f"unknown scenario {scenario!r}")


async def _prepare_children(
    registry,
    project_id: str,
    project_root: Path,
    manager_id: str,
    specs: list[dict[str, Any]],
    transports: list[E2ETransport],
    ev: Evidence,
    loop: asyncio.AbstractEventLoop,
) -> list[dict[str, Any]]:
    from keeper.session import read_session_meta

    children: list[dict[str, Any]] = []
    for index, spec in enumerate(specs):
        before = len(transports)
        dispatched = await asyncio.to_thread(
            registry.dispatch_worker,
            project_id,
            project_root,
            manager_id,
            "claude-code",
            spec["task"],
            spec["label"],
            loop=loop,
        )
        ev.check(
            f"dispatch[{index}] returned a child session",
            isinstance(dispatched, dict)
            and dispatched.get("status") == "dispatched"
            and isinstance(dispatched.get("session_id"), str),
            dispatched,
        )
        child_id = dispatched["session_id"]
        child_path = project_root / ".agent" / "sessions" / f"{child_id}.jsonl"
        await wait_until(
            lambda cid=child_id, n=before: (
                len(transports) > n
                and registry.get_session(project_id, cid) is not None
                and registry.get_session(project_id, cid).transport is not None
            ),
            timeout=10,
            label=f"transport created for {child_id}",
        )
        runtime = registry.get_session(project_id, child_id)
        transport = transports[before]
        ev.check(
            f"child[{index}] uses the produced scripted transport",
            runtime.transport is transport,
            {"transport_label": transport.label},
        )
        # The injected fake transport has no constructor parameter for the
        # permission sink; wire the same callback the real transports receive.
        transport.permission_sink = runtime._on_permission_resolved

        await wait_until(
            lambda r=runtime: (r.task is not None and r.task.done()) and r.status == "idle",
            timeout=15,
            label=f"initial turn finished for {child_id}",
        )
        meta = read_session_meta(child_path)
        ev.check(
            f"child[{index}] initial turn persisted as manager/succeeded",
            meta.get("controller") == "manager"
            and meta.get("lifecycle_status") == "succeeded"
            and meta.get("parent_session_id") == manager_id,
            meta,
        )
        ev.check(
            f"child[{index}] started once and announced its native thread",
            transport.start_count == 1
            and sent_matches(transport, [spec["task"]])
            and native_id_of(meta) == spec["native_id"],
            {
                "start_count": transport.start_count,
                "sent": transport.sent,
                "native_session_id": meta.get("native_session_id"),
                "native_sessions": meta.get("native_sessions"),
            },
        )
        children.append({
            "index": index,
            "spec": spec,
            "session_id": child_id,
            "path": child_path,
            "runtime": runtime,
            "transport": transport,
            "initial_meta": meta,
            "runtime_identity": id(runtime),
        })
    return children


def _wire_evidence(ev: Evidence, page, base_url: str) -> None:
    def short_path(url: str) -> str:
        if url.startswith(base_url):
            return url[len(base_url):] or "/"
        return url

    def on_response(response) -> None:
        try:
            req = response.request
            url = req.url
            if "/api/" not in url:
                return
            entry = {
                "method": req.method,
                "path": short_path(url),
                "status": response.status,
                "resource_type": req.resource_type,
            }
            ev.summary["api_responses"].append(entry)
            if response.status >= 400:
                ev.summary["api_errors"].append(entry)
        except Exception:  # noqa: BLE001
            pass

    def on_console(msg) -> None:
        try:
            if msg.type in ("error", "warning"):
                ev.summary["console"].append({"type": msg.type, "text": msg.text})
        except Exception:  # noqa: BLE001
            pass

    def on_pageerror(error) -> None:
        ev.summary["page_errors"].append(str(error))

    def on_ws(ws) -> None:
        def on_frame(payload) -> None:
            try:
                text = payload.decode("utf-8") if isinstance(payload, bytes) else payload
                if not isinstance(text, str):
                    return
                data = json.loads(text)
            except Exception:  # noqa: BLE001
                return
            if not isinstance(data, dict):
                return
            keep_keys = (
                "type", "project_id", "session_id", "event", "controller",
                "lifecycle_status", "decision", "reason", "status", "source",
                "agent", "tool_call_id", "retry_count", "content", "resolution",
            )
            slim = {k: data[k] for k in keep_keys if k in data}
            for key in ("parent_session_id", "worker"):
                if key in data:
                    slim[key] = data[key]
            if "content" in slim and isinstance(slim["content"], str):
                slim["content"] = slim["content"][:200]
            slim["ts"] = round(time.time(), 3)
            ev.summary["ws_frames"].append(slim)

        ws.on("framereceived", on_frame)

    page.on("response", on_response)
    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("websocket", on_ws)


async def _run_main_flow(
    *,
    page,
    base_url: str,
    project_id: str,
    project_root: Path,
    manager: dict[str, Any],
    children: list[dict[str, Any]],
    fake_llm,
    registry,
    ev: Evidence,
) -> None:
    from keeper.session import read_session_meta

    child = children[0]
    child_id = child["session_id"]
    child_path: Path = child["path"]
    runtime = registry.get_session(project_id, child_id)
    transport: E2ETransport = child["transport"]
    parent_path: Path = manager["path"]
    parent_before = sha256_file(parent_path)
    rows_before_browser = len(read_jsonl(child_path))

    ev.step("open app and select project", base_url=base_url, project=PROJECT_NAME)
    await open_project(page, base_url, PROJECT_NAME)
    await ev.screenshot(page, "01-project-opened")

    ev.step("select child session from the session tree")
    await click_child(page, child_id)
    bar = page.get_by_test_id("managed-child-bar")
    await bar.wait_for(state="visible", timeout=15000)
    await page.get_by_test_id("managed-child-controller").wait_for(state="visible")
    initial_text = page.get_by_text(INITIAL_REPLY_MAIN, exact=False).first
    await initial_text.wait_for(state="visible", timeout=15000)
    await ev.screenshot(page, "02-child-readonly")

    ev.check(
        "child session opens read-only by default",
        await page.get_by_test_id("managed-child-controller").inner_text()
        == "Controller: Manager"
        and await page.get_by_test_id("managed-child-input").count() == 0
        and await page.get_by_test_id("managed-child-takeover").count() == 1
        and "Read-only view" in await bar.inner_text(),
        {"bar": await bar.inner_text()},
    )
    ev.check(
        "selecting the child did not start or message the Worker",
        transport.start_count == 1
        and sent_matches(transport, [TASK_MAIN])
        and len(read_jsonl(child_path)) == rows_before_browser,
        {
            "start_count": transport.start_count,
            "sent": transport.sent,
            "row_count": len(read_jsonl(child_path)),
        },
    )

    ev.step("take over via managed-child-takeover")
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{child_id}/takeover" in r.url
    ) as take_info:
        await page.get_by_test_id("managed-child-takeover").click()
    take_resp = await take_info.value
    take_body = await take_resp.json()
    ev.check(
        "takeover API persisted user control without restarting the Worker",
        take_resp.status == 200
        and take_body.get("status") == "taken_over"
        and take_body.get("controller") == "user"
        and take_body.get("already") is False
        and transport.start_count == 1
        and registry.get_session(project_id, child_id) is runtime,
        {"response": take_body},
    )
    input_box = page.get_by_test_id("managed-child-input")
    await input_box.wait_for(state="visible", timeout=10000)
    await wait_until(
        lambda: locator_text_is(
            page.get_by_test_id("managed-child-controller"), "Controller: you"
        ),
        timeout=10,
        label="UI controller label switches to user",
    )
    await ev.screenshot(page, "03-taken-over")

    ev.step("send follow-up requirement via managed-child-input + send")
    await input_box.fill(FOLLOWUP_MAIN)
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/inject")
    ) as send_info:
        await page.get_by_test_id("managed-child-send").click()
    send_resp = await send_info.value
    send_body = await send_resp.json()
    ev.check(
        "inject API accepted the user follow-up for the taken-over child",
        send_resp.status == 200
        and send_body.get("status") in ("started", "queued")
        and send_body.get("session_id") == child_id,
        {"response": send_body},
    )
    followup_bubble = page.get_by_text(FOLLOWUP_MAIN, exact=False).first
    await followup_bubble.wait_for(state="visible", timeout=10000)

    ev.step("wait for approval card in the child session")
    await page.get_by_test_id("approval-asker").first.wait_for(
        state="visible", timeout=15000
    )
    card = approval_card(page)
    await card.wait_for(state="visible", timeout=5000)
    card_text = await card.inner_text()
    asker_agent = await page.get_by_test_id("approval-asker").first.get_attribute(
        "data-agent"
    )
    await wait_until(
        lambda: locator_text_is(
            page.get_by_test_id("managed-child-status"), "Waiting for approval"
        ),
        timeout=10,
        label="child status shows waiting for approval",
    )
    await ev.screenshot(page, "04-approval-pending-child")
    ev.check(
        "approval card belongs to the viewed Worker child and shows the follow-up command",
        asker_agent == "claude-code"
        and TEST_COMMAND in card_text
        and sent_matches(transport, [TASK_MAIN, FOLLOWUP_MAIN])
        and transport.start_count == 1
        and len(transport.permissions) == 0,
        {
            "asker": asker_agent,
            "card_text": card_text,
            "sent": transport.sent,
            "permissions": transport.permissions,
        },
    )
    pending_events = worker_events(child_path, "permission_request")
    ev.check(
        "permission request is persisted in the child JSONL only",
        len(pending_events) == 1
        and pending_events[0].get("request_id") == "perm-e2e-main-1"
        and pending_events[0].get("tool_name") == "Bash",
        pending_events,
    )
    child_meta_pending = read_session_meta(child_path)
    ev.check(
        "child control/lifecycle stay user control while approval is pending",
        child_meta_pending.get("controller") == "user"
        and child_meta_pending.get("lifecycle_status") == "user_takeover",
        child_meta_pending,
    )

    # Switch to the Manager parent while approval is pending: no card, no bar,
    # no runtime/transport restart, and the approval recovers on switch back.
    ev.step("switch to parent session during pending approval")
    parent_item = page.get_by_test_id(f"session-list-item-{manager['session_id']}")
    await parent_item.click()
    async def _parent_view_clean() -> bool:
        return (
            await page.get_by_test_id("managed-child-bar").count() == 0
            and await page.get_by_test_id("approval-asker").count() == 0
        )

    await wait_until(
        _parent_view_clean,
        timeout=10,
        label="parent view hides child bar and approval card",
    )
    parent_meta = read_session_meta(parent_path)
    ev.check(
        "parent view does not inherit the child approval or control bar",
        await page.get_by_test_id("managed-child-bar").count() == 0
        and await page.get_by_test_id("approval-asker").count() == 0
        and parent_meta.get("parent_session_id") is None
        and transport.start_count == 1
        and registry.get_session(project_id, child_id) is runtime,
        {
            "parent_meta_parent": parent_meta.get("parent_session_id"),
            "child_start_count": transport.start_count,
            "approval_count": await page.get_by_test_id("approval-asker").count(),
        },
    )
    await ev.screenshot(page, "05-parent-no-approval")

    ev.step("switch back to child and recover pending approval card")
    await click_child(page, child_id)
    await page.get_by_test_id("managed-child-bar").wait_for(
        state="visible", timeout=10000
    )
    await page.get_by_test_id("approval-asker").first.wait_for(
        state="visible", timeout=10000
    )
    card = approval_card(page)
    await card.wait_for(state="visible", timeout=5000)
    await wait_until(
        lambda: locator_text_contains(card, "python -m pytest -q"),
        timeout=5,
        label="recovered approval card still shows the follow-up command",
    )
    ev.check(
        "switching sessions did not restart the Worker or change its identity",
        transport.start_count == 1
        and registry.get_session(project_id, child_id) is runtime
        and runtime.transport is transport
        and sent_matches(transport, [TASK_MAIN, FOLLOWUP_MAIN])
        and await page.get_by_test_id("managed-child-controller").inner_text()
        == "Controller: you",
        {
            "start_count": transport.start_count,
            "same_runtime": registry.get_session(project_id, child_id) is runtime,
            "controller": await page.get_by_test_id("managed-child-controller").inner_text(),
            "sent": transport.sent,
        },
    )
    await ev.screenshot(page, "06-approval-recovered")

    # Full browser reload while approval is pending: same child, same card,
    # same control state, same Worker runtime/transport.
    ev.step("browser reload during pending approval and reopen child")
    rows_before_pending_reload = len(read_jsonl(child_path))
    await page.reload(wait_until="domcontentloaded")
    await open_project(page, base_url, PROJECT_NAME)
    await click_child(page, child_id)
    await page.get_by_test_id("managed-child-bar").wait_for(
        state="visible", timeout=15000
    )
    await wait_until(
        lambda: locator_text_is(
            page.get_by_test_id("managed-child-controller"), "Controller: you"
        ),
        timeout=10,
        label="control label persists as user after pending approval reload",
    )
    await wait_until(
        lambda: locator_text_is(
            page.get_by_test_id("managed-child-status"), "Waiting for approval"
        ),
        timeout=10,
        label="approval status persists after reload",
    )
    await page.get_by_test_id("approval-asker").first.wait_for(
        state="visible", timeout=15000
    )
    card = approval_card(page)
    await card.wait_for(state="visible", timeout=5000)
    await wait_until(
        lambda: locator_text_contains(card, "python -m pytest -q"),
        timeout=5,
        label="approval card command restored after reload",
    )
    ev.check(
        "page reload while approval pending restores the card in the same child",
        await page.get_by_test_id("approval-asker").first.get_attribute("data-agent")
        == "claude-code"
        and await page.get_by_test_id("managed-child-input").count() == 1
        and transport.start_count == 1
        and registry.get_session(project_id, child_id) is runtime
        and sent_matches(transport, [TASK_MAIN, FOLLOWUP_MAIN])
        and len(read_jsonl(child_path)) == rows_before_pending_reload
        and len(transport.permissions) == 0,
        {
            "asker": await page.get_by_test_id("approval-asker").first.get_attribute("data-agent"),
            "start_count": transport.start_count,
            "rows_before": rows_before_pending_reload,
            "rows_after": len(read_jsonl(child_path)),
            "sent": transport.sent,
            "permissions": transport.permissions,
        },
    )
    await ev.screenshot(page, "06b-approval-after-page-reload")

    ev.step("approve approval card in the browser")
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/approve")
    ) as approve_info:
        await card.get_by_role("button", name="Approve", exact=True).click()
    approve_resp = await approve_info.value
    approve_body = await approve_resp.json()
    ev.check(
        "approve API resolved the pending Worker permission",
        approve_resp.status == 200 and approve_body.get("status") == "approved",
        {"response": approve_body},
    )
    await wait_until(
        lambda: locator_count_is(page.get_by_test_id("approval-asker"), 0),
        timeout=10,
        label="approval card disappears after approval",
    )
    final_msg = page.get_by_text(APPROVED_REPLY_MAIN, exact=False).first
    await final_msg.wait_for(state="visible", timeout=15000)
    await wait_until(
        lambda: runtime.task is not None and runtime.task.done() and runtime.status == "idle",
        timeout=15,
        label="approved Worker turn completes",
    )
    await ev.screenshot(page, "07-approved-final")

    # Inspect persisted rows: tool_use -> permission_request -> approval_resolved
    # (approved) -> tool_result (pass) -> final assistant message inside the
    # follow-up window, and tool result came from the follow-up send.
    rows = read_jsonl(child_path)
    indexes: dict[str, list[int]] = {}
    for idx, row in enumerate(rows):
        key = row.get("type") if row.get("type") != "worker_event" else f"worker:{row.get('event')}"
        if row.get("type") == "control_event":
            key = f"control:{row.get('event')}"
        if key:
            indexes.setdefault(str(key), []).append(idx)
    followup_idx = None
    for row in rows:
        if (
            row.get("type") == "message"
            and (row.get("message") or {}).get("role") == "user"
            and (row.get("message") or {}).get("content") == FOLLOWUP_MAIN
        ):
            followup_idx = rows.index(row)
            break
    tool_use_rows = worker_events(child_path, "tool_use")
    tool_results = worker_events(child_path, "tool_result")
    approval_rows = worker_events(child_path, "approval_resolved")
    assistant_msgs = [
        row for row in message_rows(child_path)
        if (row.get("message") or {}).get("role") == "assistant"
        and (row.get("message") or {}).get("content") == APPROVED_REPLY_MAIN
    ]
    ev.check(
        "Worker tool result paired with the follow-up tool call and passed",
        followup_idx is not None
        and len(tool_use_rows) == 1
        and len(tool_results) == 1
        and len(approval_rows) == 1
        and tool_use_rows[0].get("tool_call_id") == "call-e2e-main-1"
        and tool_use_rows[0].get("tool_input", {}).get("command") == TEST_COMMAND
        and tool_results[0].get("tool_call_id") == "call-e2e-main-1"
        and tool_results[0].get("content") == PASS_CONTENT
        and tool_results[0].get("exit_code") == 0
        and tool_results[0].get("status") == "completed"
        and tool_results[0].get("is_error") is False
        and approval_rows[0].get("approved") is True
        and approval_rows[0].get("permission_id") == "perm-e2e-main-1"
        and len(assistant_msgs) == 1
        and rows.index(tool_use_rows[0]) > followup_idx
        and rows.index(tool_use_rows[0])
        < rows.index(next(r for r in rows if r.get("event") == "permission_request" and r.get("type") == "worker_event"))
        < rows.index(approval_rows[0])
        < rows.index(tool_results[0])
        < rows.index(assistant_msgs[0]),
        {
            "followup_index": followup_idx,
            "tool_use": tool_use_rows,
            "approval_resolved": approval_rows,
            "tool_result": tool_results,
            "assistant_messages": assistant_msgs,
        },
    )
    ev.check(
        "approval callback armed the scripted tool result from this follow-up",
        transport.permissions
        == [{"permission_id": "perm-e2e-main-1", "approved": True}]
        and transport.start_count == 1
        and sent_matches(transport, [TASK_MAIN, FOLLOWUP_MAIN])
        and transport.session_id == "native-e2e-main-1",
        {
            "permissions": transport.permissions,
            "sent": transport.sent,
            "start_count": transport.start_count,
            "native_id": transport.session_id,
        },
    )
    meta_after_approval = read_session_meta(child_path)
    ev.check(
        "second turn reused the same native thread and kept user control",
        meta_after_approval.get("controller") == "user"
        and meta_after_approval.get("lifecycle_status") == "user_takeover"
        and native_id_of(meta_after_approval) == "native-e2e-main-1",
        meta_after_approval,
    )

    ev.step("hand back to Manager via managed-child-handback")
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{child_id}/handback" in r.url
    ) as hb_info:
        await page.get_by_test_id("managed-child-handback").click()
    hb_resp = await hb_info.value
    hb_body = await hb_resp.json()
    ev.check(
        "handback API persisted the intervention record and released control",
        hb_resp.status == 200
        and hb_body.get("status") == "handed_back"
        and hb_body.get("controller") == "handoff_pending"
        and hb_body.get("lifecycle_status") == "manager_review"
        and isinstance(hb_body.get("record"), dict)
        and hb_body["record"].get("counts", {}).get("messages", 0) >= 2,
        {
            "status": hb_body.get("status"),
            "controller": hb_body.get("controller"),
            "lifecycle_status": hb_body.get("lifecycle_status"),
            "counts": hb_body.get("counts"),
            "window": hb_body.get("window"),
        },
    )
    await wait_until(
        lambda: locator_count_is(page.get_by_test_id("managed-child-input"), 0),
        timeout=10,
        label="managed-child-input disappears after handback",
    )

    review_el = page.get_by_test_id("managed-child-review")
    await review_el.wait_for(state="visible", timeout=20000)
    await wait_until(
        lambda: _review_is_accepted(review_el),
        timeout=10,
        label="Manager review accepted text visible",
    )
    review_text = await review_el.inner_text()
    await wait_until(
        lambda: locator_text_is(
            page.get_by_test_id("managed-child-controller"), "Controller: Manager"
        ),
        timeout=10,
        label="UI controller returns to Manager after review",
    )
    await ev.screenshot(page, "08-handback-review-accepted")

    events = control_event_names(child_path)
    ev.check(
        "control event order is takeover -> handback -> manager_claim -> manager_review",
        events == ["takeover", "handback", "manager_claim", "manager_review"],
        events,
    )
    review_events = control_events(child_path, "manager_review")
    review_event = review_events[-1] if review_events else {}
    ev.check(
        "semantic review event records the accepted decision and audit fields",
        review_event.get("decision") == "accept"
        and review_event.get("reason") == "semantic_review_accepted"
        and review_event.get("summary") == ACCEPT_SUMMARY_MAIN
        and review_event.get("review_source") == "semantic"
        and review_event.get("requested_model") == SEMANTIC_MODEL
        and review_event.get("llm_called") is True
        and review_event.get("verification_index") == 0
        and review_event.get("retry_count") == 0,
        review_event,
    )
    meta_final = read_session_meta(child_path)
    ev.check(
        "child session finishes manager/succeeded after handback review",
        meta_final.get("controller") == "manager"
        and meta_final.get("lifecycle_status") == "succeeded"
        and native_id_of(meta_final) == "native-e2e-main-1",
        meta_final,
    )
    ev.check(
        "fake semantic LLM was called exactly once for the accepted review",
        len(fake_llm.calls) == 1
        and fake_llm.calls[0]["kwargs"].get("max_retries") == 0
        and fake_llm.calls[0]["kwargs"].get("max_tokens") == 768
        and fake_llm.calls[0]["kwargs"].get("stream") is False
        and fake_llm.calls[0]["kwargs"].get("tools") is None
        and fake_llm.calls[0]["kwargs"].get("session_id") == child_id
        and fake_llm.calls[0]["payload"]["verification"]["current_usable"][0][
            "evidence_id"
        ]
        == "ev-1",
        {"call_count": len(fake_llm.calls), "kwargs": fake_llm.calls[0]["kwargs"] if fake_llm.calls else None},
    )
    ev.check(
        "parent session JSONL was untouched by child activity",
        sha256_file(parent_path) == parent_before,
        {"same_sha256": sha256_file(parent_path) == parent_before},
    )
    ws_controls = ws_control_events(ev, child_id)
    ws_requests = ws_type_events(ev, "approval.request", child_id)
    ws_resolutions = ws_type_events(ev, "approval.resolved", child_id)
    ev.check(
        "WebSocket control updates follow takeover -> handback -> claim -> review",
        [f.get("event") for f in ws_controls]
        == ["takeover", "handback", "manager_claim", "manager_review"]
        and ws_controls[0].get("controller") == "user"
        and ws_controls[-1].get("controller") == "manager"
        and ws_controls[-1].get("lifecycle_status") == "succeeded"
        and ws_controls[-1].get("decision") == "accept"
        and ws_controls[-1].get("reason") == "semantic_review_accepted",
        ws_controls,
    )
    ev.check(
        "WebSocket approval request/resolution stay scoped to the correct child",
        len(ws_requests) == 1
        and ws_requests[0].get("session_id") == child_id
        and ws_requests[0].get("tool_call_id") == "perm-e2e-main-1"
        and len(ws_resolutions) == 1
        and ws_resolutions[0].get("session_id") == child_id
        and ws_resolutions[0].get("tool_call_id") == "perm-e2e-main-1"
        and ws_resolutions[0].get("resolution") == "approved",
        {"requests": ws_requests, "resolutions": ws_resolutions},
    )
    ev.step(
        "main path complete",
        review_text=review_text,
        control_events=events,
        meta_lifecycle=meta_final.get("lifecycle_status"),
    )

    # Full page refresh: same server, same runtime, persisted UI restored.
    ev.step("browser page reload and reopen the same child session")
    rows_before_reload = len(read_jsonl(child_path))
    runtime_before_reload = registry.get_session(project_id, child_id)
    await page.reload(wait_until="domcontentloaded")
    await open_project(page, base_url, PROJECT_NAME)
    await click_child(page, child_id)
    await page.get_by_test_id("managed-child-bar").wait_for(
        state="visible", timeout=15000
    )
    review_el = page.get_by_test_id("managed-child-review")
    await review_el.wait_for(state="visible", timeout=15000)
    await wait_until(
        lambda: _review_is_accepted(review_el),
        timeout=10,
        label="review persists after page reload",
    )
    await page.get_by_text(FOLLOWUP_MAIN, exact=False).first.wait_for(
        state="visible", timeout=15000
    )
    await page.get_by_text(APPROVED_REPLY_MAIN, exact=False).first.wait_for(
        state="visible", timeout=15000
    )
    await ev.screenshot(page, "09-after-page-reload")
    ev.check(
        "page reload reopens the same child session with persisted messages and review",
        await page.get_by_test_id("managed-child-controller").inner_text()
        == "Controller: Manager"
        and await page.get_by_test_id("managed-child-input").count() == 0
        and await page.get_by_test_id("approval-asker").count() == 0,
        {"review_text": await review_el.inner_text()},
    )
    ev.check(
        "page reload did not restart the server runtime or append session rows",
        registry.get_session(project_id, child_id) is runtime_before_reload
        and runtime_before_reload is runtime
        and transport.start_count == 1
        and len(read_jsonl(child_path)) == rows_before_reload
        and len(fake_llm.calls) == 1,
        {
            "same_runtime": registry.get_session(project_id, child_id) is runtime,
            "start_count": transport.start_count,
            "rows_before": rows_before_reload,
            "rows_after": len(read_jsonl(child_path)),
            "llm_calls": len(fake_llm.calls),
        },
    )


def approval_card(page):
    asker = page.get_by_test_id("approval-asker").first
    return asker.locator(
        "xpath=ancestor::div[contains(@class,'border-l-warning')][1]"
    )


async def _run_reject_flow(
    *,
    page,
    base_url: str,
    project_id: str,
    manager: dict[str, Any],
    children: list[dict[str, Any]],
    fake_llm,
    registry,
    ev: Evidence,
) -> None:
    from keeper.session import read_session_meta

    child_a, child_b = children
    control_id = child_a["session_id"]
    control_path: Path = child_a["path"]
    control_snapshot = sha256_file(control_path)
    reject_id = child_b["session_id"]
    reject_path: Path = child_b["path"]
    reject_runtime = registry.get_session(project_id, reject_id)
    reject_transport: E2ETransport = child_b["transport"]
    control_transport: E2ETransport = child_a["transport"]
    control_before_rows = message_rows(control_path)

    ev.step("open app and select project (reject scenario)", base_url=base_url)
    await open_project(page, base_url, PROJECT_NAME)
    await click_child(page, reject_id)
    await page.get_by_test_id("managed-child-bar").wait_for(
        state="visible", timeout=15000
    )
    await page.get_by_text(INITIAL_REPLY_REJECT_B, exact=False).first.wait_for(
        state="visible", timeout=15000
    )
    ev.check(
        "second child starts read-only under Manager control",
        await page.get_by_test_id("managed-child-controller").inner_text()
        == "Controller: Manager"
        and await page.get_by_test_id("managed-child-input").count() == 0,
        {"controller": await page.get_by_test_id("managed-child-controller").inner_text()},
    )

    # Non-user-controlled direct inject must be refused before any send.
    ev.step("direct inject while not user-controlled is rejected by backend")
    forbidden = "Injected while Manager owns control"
    result = await page.evaluate(
        """
        async ({url, body}) => {
          const response = await fetch(url, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body),
          });
          return {status: response.status, body: await response.text()};
        }
        """,
        {
            "url": f"/api/v2/agents/{project_id}/inject",
            "body": {"session_id": reject_id, "content": forbidden},
        },
    )
    forbidden_count = sum(
        1 for row in message_rows(reject_path)
        if (row.get("message") or {}).get("content") == forbidden
    )
    ev.check(
        "backend rejects direct inject when controller is not the user",
        result.get("status") == 409
        and "managed by its parent" in str(result.get("body"))
        and "take it over before sending" in str(result.get("body"))
        and sent_matches(reject_transport, [TASK_REJECT_B])
        and reject_transport.start_count == 1
        and forbidden_count == 0,
        {
            "http": result,
            "sent": reject_transport.sent,
            "forbidden_messages": forbidden_count,
        },
    )

    ev.step("take over second child")
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{reject_id}/takeover" in r.url
    ) as take_info:
        await page.get_by_test_id("managed-child-takeover").click()
    take_resp = await take_info.value
    take_body = await take_resp.json()
    ev.check(
        "second child takeover succeeded",
        take_resp.status == 200
        and take_body.get("status") == "taken_over"
        and take_body.get("controller") == "user",
        {"response": take_body},
    )
    input_box = page.get_by_test_id("managed-child-input")
    await input_box.wait_for(state="visible", timeout=10000)

    ev.step("send follow-up and wait for approval")
    await input_box.fill(FOLLOWUP_REJECT_B)
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/inject")
    ) as send_info:
        await page.get_by_test_id("managed-child-send").click()
    send_resp = await send_info.value
    send_body = await send_resp.json()
    ev.check(
        "second child accepted its user follow-up",
        send_resp.status == 200
        and send_body.get("status") in ("started", "queued")
        and send_body.get("session_id") == reject_id,
        {"response": send_body},
    )
    await page.get_by_test_id("approval-asker").first.wait_for(
        state="visible", timeout=15000
    )
    card = approval_card(page)
    await card.wait_for(state="visible", timeout=5000)
    await ev.screenshot(page, "01-deny-approval-pending")

    ev.step("switch to control child while denial approval is pending")
    await click_child(page, control_id)
    async def _control_child_view() -> bool:
        return (
            await page.get_by_test_id("managed-child-bar").count() == 1
            and await page.get_by_test_id("approval-asker").count() == 0
        )

    await wait_until(
        _control_child_view,
        timeout=10,
        label="control child shows no approval card from reject child",
    )
    control_msg_visible = await page.get_by_text(
        INITIAL_REPLY_REJECT_A, exact=False
    ).first.is_visible()
    ev.check(
        "pending approval does not bleed into the sibling child session",
        await page.get_by_test_id("approval-asker").count() == 0
        and control_msg_visible
        and sha256_file(control_path) == control_snapshot
        and sent_matches(control_transport, [TASK_REJECT_A])
        and sent_matches(reject_transport, [TASK_REJECT_B, FOLLOWUP_REJECT_B]),
        {
            "control_msg_visible": control_msg_visible,
            "control_sha_same": sha256_file(control_path) == control_snapshot,
            "control_sent": control_transport.sent,
            "reject_sent": reject_transport.sent,
        },
    )
    await ev.screenshot(page, "02-sibling-child-no-approval")

    ev.step("return to second child and deny approval")
    await click_child(page, reject_id)
    await page.get_by_test_id("managed-child-bar").wait_for(
        state="visible", timeout=10000
    )
    await page.get_by_test_id("approval-asker").first.wait_for(
        state="visible", timeout=10000
    )
    card = approval_card(page)
    await card.wait_for(state="visible", timeout=5000)
    await card.get_by_role("button", name="Deny", exact=True).click()
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/deny")
    ) as deny_info:
        await card.get_by_role("button", name="Confirm Deny", exact=True).click()
    deny_resp = await deny_info.value
    deny_body = await deny_resp.json()
    ev.check(
        "deny API resolved the pending Worker permission as denied",
        deny_resp.status == 200 and deny_body.get("status") == "denied",
        {"response": deny_body},
    )
    await wait_until(
        lambda: locator_count_is(page.get_by_test_id("approval-asker"), 0),
        timeout=10,
        label="approval card disappears after denial",
    )
    await page.get_by_text(DENIED_REPLY_REJECT_B, exact=False).first.wait_for(
        state="visible", timeout=15000
    )
    await wait_until(
        lambda: reject_runtime.task is not None
        and reject_runtime.task.done()
        and reject_runtime.status == "idle",
        timeout=15,
        label="denied Worker turn finishes",
    )
    await ev.screenshot(page, "03-denied")

    rows_after_deny = read_jsonl(reject_path)
    messages_after_deny = message_rows(reject_path)
    approval_rows = worker_events(reject_path, "approval_resolved")
    tool_results = worker_events(reject_path, "tool_result")
    ev.check(
        "denial persisted approval_resolved(False) and an error tool result",
        len(approval_rows) == 1
        and approval_rows[0].get("approved") is False
        and approval_rows[0].get("permission_id") == "perm-e2e-reject-1"
        and len(tool_results) == 1
        and tool_results[0].get("tool_call_id") == "call-e2e-reject-1"
        and tool_results[0].get("is_error") is True
        and reject_transport.permissions
        == [{"permission_id": "perm-e2e-reject-1", "approved": False}]
        and sent_matches(reject_transport, [TASK_REJECT_B, FOLLOWUP_REJECT_B])
        and reject_transport.start_count == 1,
        {
            "approval_resolved": approval_rows,
            "tool_result": tool_results,
            "permissions": reject_transport.permissions,
            "sent": reject_transport.sent,
        },
    )

    ev.step("hand back second child after denied approval")
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{reject_id}/handback" in r.url
    ) as hb_info:
        await page.get_by_test_id("managed-child-handback").click()
    hb_resp = await hb_info.value
    hb_body = await hb_resp.json()
    ev.check(
        "handback after denial returned handed_back",
        hb_resp.status == 200 and hb_body.get("status") == "handed_back",
        {"response_status": hb_body.get("status")},
    )
    review_el = page.get_by_test_id("managed-child-review")
    await review_el.wait_for(state="visible", timeout=20000)
    await wait_until(
        lambda: _review_is_blocked_denial(review_el),
        timeout=10,
        label="blocked review visible after denial",
    )
    review_text = await review_el.inner_text()
    await ev.screenshot(page, "04-denied-blocked-review")

    review_event = (control_events(reject_path, "manager_review") or [{}])[-1]
    meta = read_session_meta(reject_path)
    ev.check(
        "denied handback is blocked locally without calling the semantic model",
        review_event.get("decision") == "blocked"
        and review_event.get("reason") == "approval_denied"
        and review_event.get("review_source") == "semantic"
        and review_event.get("requested_model") is None
        and review_event.get("llm_called") is False
        and len(fake_llm.calls) == 0
        and meta.get("lifecycle_status") == "blocked"
        and meta.get("controller") == "manager",
        {
            "review_event": review_event,
            "llm_calls": len(fake_llm.calls),
            "meta": meta,
        },
    )
    ev.check(
        "blocked review sent no extra Worker message and did not restart the Worker",
        sent_matches(reject_transport, [TASK_REJECT_B, FOLLOWUP_REJECT_B])
        and reject_transport.start_count == 1
        and message_rows(reject_path) == messages_after_deny
        and len(worker_events(reject_path)) == len(
            [r for r in rows_after_deny if r.get("type") == "worker_event"]
        )
        and native_id_of(meta) == "native-e2e-reject-1",
        {
            "sent": reject_transport.sent,
            "start_count": reject_transport.start_count,
            "messages_before": len(messages_after_deny),
            "messages_after": len(message_rows(reject_path)),
            "worker_events_before": len(
                [r for r in rows_after_deny if r.get("type") == "worker_event"]
            ),
            "worker_events_after": len(worker_events(reject_path)),
        },
    )
    ev.check(
        "sibling child session stayed untouched by rejection and handback",
        sha256_file(control_path) == control_snapshot
        and message_rows(control_path) == control_before_rows
        and control_transport.start_count == 1
        and sent_matches(control_transport, [TASK_REJECT_A])
        and len(control_events(control_path)) == 0,
        {
            "sha_same": sha256_file(control_path) == control_snapshot,
            "control_messages": len(message_rows(control_path)),
            "control_events": control_event_names(control_path),
        },
    )
    ws_controls = ws_control_events(ev, reject_id)
    ws_requests = ws_type_events(ev, "approval.request", reject_id)
    ws_resolutions = ws_type_events(ev, "approval.resolved", reject_id)
    foreign_requests = [
        f for f in ev.summary["ws_frames"]
        if f.get("type") == "approval.request" and f.get("session_id") != reject_id
    ]
    ev.check(
        "WebSocket updates report denial, blocked review, and no cross-session approval",
        [f.get("event") for f in ws_controls]
        == ["takeover", "handback", "manager_claim", "manager_review"]
        and ws_controls[-1].get("controller") == "manager"
        and ws_controls[-1].get("lifecycle_status") == "blocked"
        and ws_controls[-1].get("decision") == "blocked"
        and ws_controls[-1].get("reason") == "approval_denied"
        and len(ws_requests) == 1
        and ws_requests[0].get("session_id") == reject_id
        and ws_requests[0].get("tool_call_id") == "perm-e2e-reject-1"
        and len(ws_resolutions) == 1
        and ws_resolutions[0].get("session_id") == reject_id
        and ws_resolutions[0].get("resolution") == "denied"
        and not foreign_requests,
        {"controls": ws_controls, "requests": ws_requests, "resolutions": ws_resolutions, "foreign": foreign_requests},
    )
    ev.step(
        "reject path complete",
        review_text=review_text,
        control_events=control_event_names(reject_path),
        meta_lifecycle=meta.get("lifecycle_status"),
    )


async def _run_async_flow(
    *,
    page,
    base_url: str,
    project_id: str,
    manager: dict[str, Any],
    children: list[dict[str, Any]],
    fake_llm,
    registry,
    ev: Evidence,
) -> None:
    from keeper.session import read_session_meta

    child = children[0]
    child_id = child["session_id"]
    child_path: Path = child["path"]
    runtime = registry.get_session(project_id, child_id)
    transport: E2ETransport = child["transport"]
    gate: asyncio.Event | None = fake_llm.gate
    ev.check("async scenario configured with a closed semantic gate", gate is not None)

    ev.step("open app, take over, send follow-up, approve (async scenario)")
    await open_project(page, base_url, PROJECT_NAME)
    await click_child(page, child_id)
    await page.get_by_test_id("managed-child-bar").wait_for(
        state="visible", timeout=15000
    )
    await page.get_by_text(INITIAL_REPLY_ASYNC, exact=False).first.wait_for(
        state="visible", timeout=15000
    )
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{child_id}/takeover" in r.url
    ) as take_info:
        await page.get_by_test_id("managed-child-takeover").click()
    take_body = await (await take_info.value).json()
    ev.check("takeover succeeded", take_body.get("controller") == "user", take_body)
    input_box = page.get_by_test_id("managed-child-input")
    await input_box.wait_for(state="visible", timeout=10000)
    await input_box.fill(FOLLOWUP_ASYNC)
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/inject")
    ) as send_info:
        await page.get_by_test_id("managed-child-send").click()
    send_body = await (await send_info.value).json()
    ev.check(
        "follow-up accepted",
        send_body.get("status") in ("started", "queued"),
        send_body,
    )
    await page.get_by_test_id("approval-asker").first.wait_for(
        state="visible", timeout=15000
    )
    card = approval_card(page)
    await card.wait_for(state="visible", timeout=5000)
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/approve")
    ) as approve_info:
        await card.get_by_role("button", name="Approve", exact=True).click()
    approve_body = await (await approve_info.value).json()
    ev.check(
        "approval resolved",
        approve_body.get("status") == "approved",
        approve_body,
    )
    await page.get_by_text(APPROVED_REPLY_ASYNC, exact=False).first.wait_for(
        state="visible", timeout=15000
    )
    await wait_until(
        lambda: runtime.task is not None and runtime.task.done() and runtime.status == "idle",
        timeout=15,
        label="worker turn finished before handback",
    )

    ev.step("hand back while semantic model is gated")
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{child_id}/handback" in r.url
    ) as hb_info:
        await page.get_by_test_id("managed-child-handback").click()
    hb_body = await (await hb_info.value).json()
    ev.check(
        "handback entered handoff_pending/manager_review",
        hb_body.get("status") == "handed_back"
        and hb_body.get("controller") == "handoff_pending",
        {"status": hb_body.get("status")},
    )
    await asyncio.wait_for(fake_llm.entered.wait(), timeout=20)
    meta_during = read_session_meta(child_path)
    ev.check(
        "in-flight semantic review claimed manager control before awaiting the model",
        meta_during.get("controller") == "manager"
        and meta_during.get("lifecycle_status") == "manager_review"
        and len(fake_llm.calls) == 1
        and fake_llm.calls[0]["cancelled"] is False,
        {"meta": meta_during, "llm_calls": len(fake_llm.calls)},
    )
    await ev.screenshot(page, "01-semantic-review-waiting")

    ev.step("retake control from the browser while semantic review is awaiting")
    takeover = page.get_by_test_id("managed-child-takeover")
    await takeover.wait_for(state="visible", timeout=15000)
    async with page.expect_response(
        lambda r: r.request.method == "POST"
        and f"/sessions/{child_id}/takeover" in r.url
    ) as retake_info:
        await takeover.click()
    retake_resp = await retake_info.value
    retake_body = await retake_resp.json()
    ev.check(
        "re-takeover succeeded while review was awaiting the model",
        retake_resp.status == 200
        and retake_body.get("status") == "taken_over"
        and retake_body.get("controller") == "user",
        {"response": retake_body},
    )
    await page.get_by_test_id("managed-child-input").wait_for(
        state="visible", timeout=10000
    )
    await wait_until(
        lambda: locator_text_is(
            page.get_by_test_id("managed-child-controller"), "Controller: you"
        ),
        timeout=10,
        label="UI shows user control after re-takeover",
    )
    await asyncio.wait_for(fake_llm.cancelled.wait(), timeout=15)
    ev.check(
        "in-flight semantic call was cancelled by re-takeover",
        fake_llm.calls[0]["cancelled"] is True,
        {"calls": len(fake_llm.calls)},
    )

    # Release the gate so a stale reply would be produced if the coroutine
    # were still alive; then drain the review tasks deterministically.
    gate.set()
    review_tasks = [
        task for task in list(registry._review_tasks.values()) if not task.done()
    ]
    if review_tasks:
        await asyncio.wait_for(
            asyncio.gather(*review_tasks, return_exceptions=True), timeout=10
        )
    await asyncio.sleep(0)
    meta_after = read_session_meta(child_path)
    rows_after = read_jsonl(child_path)
    review_events = control_events(child_path, "manager_review")
    ev.check(
        "stale accept from the cancelled semantic review was never applied",
        meta_after.get("controller") == "user"
        and meta_after.get("lifecycle_status") == "user_takeover"
        and not review_events
        and len(fake_llm.calls) == 1
        and fake_llm.calls[0]["cancelled"] is True,
        {
            "meta": meta_after,
            "review_events": review_events,
            "llm_calls": [
                {"cancelled": c["cancelled"]} for c in fake_llm.calls
            ],
        },
    )
    ev.check(
        "re-takeover did not send any Manager instruction to the Worker",
        sent_matches(transport, [TASK_ASYNC, FOLLOWUP_ASYNC])
        and transport.start_count == 1
        and runtime.status == "idle"
        and native_id_of(meta_after) == "native-e2e-async-1",
        {
            "sent": transport.sent,
            "start_count": transport.start_count,
            "runtime_status": runtime.status,
            "native_id": native_id_of(meta_after),
        },
    )
    ev.check(
        "UI shows no review result after re-takeover",
        await page.get_by_test_id("managed-child-review").count() == 0
        and await page.get_by_test_id("managed-child-controller").inner_text()
        == "Controller: you",
        {
            "review_count": await page.get_by_test_id("managed-child-review").count(),
            "controller": await page.get_by_test_id("managed-child-controller").inner_text(),
        },
    )
    await ev.screenshot(page, "02-retaken-no-stale-review")
    ws_controls = ws_control_events(ev, child_id)
    ws_review_frames = [
        f for f in ev.summary["ws_frames"]
        if f.get("type") == "child_session.control_changed"
        and f.get("session_id") == child_id
        and f.get("event") == "manager_review"
    ]
    ev.check(
        "WebSocket updates show re-takeover and no stale manager_review event",
        [f.get("event") for f in ws_controls]
        == ["takeover", "handback", "manager_claim", "takeover"]
        and ws_controls[-1].get("controller") == "user"
        and ws_controls[-1].get("lifecycle_status") == "user_takeover"
        and not ws_review_frames,
        ws_controls,
    )
    ev.step(
        "async guard scenario complete",
        control_events=control_event_names(child_path),
        meta_lifecycle=meta_after.get("lifecycle_status"),
    )


# ---------------------------------------------------------------------------
# Scenario harness
# ---------------------------------------------------------------------------


async def execute_scenario(scenario: str, evidence_root: Path) -> tuple[bool, Path, str]:
    if scenario not in ("main", "reject", "async"):
        raise ValueError(scenario)
    evidence_root = Path(evidence_root).expanduser().resolve()
    if not (SPA_DIR / "index.html").is_file():
        raise RuntimeError(
            f"frontend build missing at {SPA_DIR}; run `npm run build` in web/ first"
        )
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"{stamp}-{scenario}-{os.getpid()}"
    run_dir = evidence_root / base_name
    suffix = 2
    while run_dir.exists():
        run_dir = evidence_root / f"{base_name}-{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)

    temp_root = Path(tempfile.mkdtemp(prefix=f"keeper-e2e-{scenario}-"))
    saved_cwd = os.getcwd()
    os.chdir(temp_root)
    ev = Evidence(scenario, run_dir, temp_root)
    config = _make_scenarios(scenario)
    project_id = config["project_id"]
    child_specs = config["manager_children"]

    keeper_home = temp_root / "keeper-home"
    project_root = temp_root / "project"
    skills_home = temp_root / "skills"
    for folder in (keeper_home, project_root, skills_home):
        folder.mkdir(parents=True, exist_ok=True)
    (skills_home / ".keep").write_text("", encoding="utf-8")

    # Git/build provenance (read-only).
    try:
        head = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        branch = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "branch", "--show-current"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        head, branch = "", ""
    ev.note("provenance", {
        "git_head": head,
        "git_branch": branch,
        "spa_index_sha256": sha256_file(SPA_DIR / "index.html"),
        "viewport": "1440x900",
        "browser": "system Edge (channel=msedge)",
        "python": sys.version.split()[0],
        "model_mode": SEMANTIC_MODEL,
        "review_mode": "semantic",
    })

    server_lines: list[str] = []
    passed = False
    error_text = ""

    from playwright.async_api import async_playwright

    # Import keeper modules after environment is in place (inside the with).
    env_overrides = {
        "KEEPER_HOME": str(keeper_home),
        "KEEPER_SKILLS_HOME": str(skills_home),
        "KEEPER_MODEL": SEMANTIC_MODEL,
        "KEEPER_API_KEY": "e2e-fake-key-not-real",
        "KEEPER_BASE_URL": "http://127.0.0.1:9",
        "KEEPER_MEMORY_AUTO": "0",
        "KEEPER_CACHE_WARMING": "off",
        "KEEPER_FILE_HISTORY": "0",
        "KEEPER_WORKTREE_CLEANUP": "0",
        "KEEPER_APPROVAL_TIMEOUT": "120",
        "KEEPER_C_REVIEW_MODE": "semantic",
        "KEEPER_SPA_DIR": str(SPA_DIR),
    }

    browser = None
    browser_closed = False
    server_stopped = False
    loop = None
    previous_loop_handler = None
    pw = None
    context = None
    page = None
    server = None
    server_task = None
    server_sock = None
    log_handler = ListLogHandler()
    log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    attached_loggers: list[logging.Logger] = []
    transport_objects: list[E2ETransport] = []
    guard = NetworkGuard()
    registry_holder: list[Any] = []
    registry = None
    manager = None
    fake_llm = None
    stack = contextlib.ExitStack()

    try:
        stack.enter_context(isolated_environ(env_overrides))
        stack.enter_context(guard)

        # Import modules under the isolated environment.
        from keeper.projects import register_project
        from keeper.session import read_session_meta
        from keeper.web import worker_settings as worker_settings_module
        from keeper.web import sub_agent_setup as sub_agent_setup_module
        from keeper.web.sub_agent_setup import CLI_SLUGS, Detection
        from keeper.web import runtime as runtime_module
        from keeper.web import app as app_module
        from keeper.web import worker_runtime as worker_runtime_module
        import keeper.cli as cli_module

        project = register_project(
            project_root, project_id=project_id, name=PROJECT_NAME,
            workers=("built-in", "claude-code"), default_worker="built-in",
        )
        ev.check(
            "isolated project registered",
            project.id == project_id and project.root == project_root,
            {"project_id": project.id},
        )

        # No real CLI installation / login / quota probes.
        detections = {slug: Detection(installed=False) for slug in CLI_SLUGS}
        stack.enter_context(
            patched_attr(
                sub_agent_setup_module, "detect_all",
                lambda refresh=False: dict(detections),
            )
        )
        stack.enter_context(
            patched_attr(
                worker_settings_module, "detect_all",
                lambda refresh=False: dict(detections),
            )
        )
        # No real worker transport process can ever be created.
        def _no_real_transport(self):  # noqa: ANN001
            raise AssertionError("E2E forbids the real worker transport")

        stack.enter_context(
            patched_attr(
                worker_runtime_module.WorkerSessionRuntime,
                "_default_transport",
                _no_real_transport,
            )
        )

        FakeLLM = make_fake_llm_cls()
        fake_gate = asyncio.Event() if scenario == "async" else None
        fake_llm = FakeLLM(gate=fake_gate)

        def _make_llm(_config):
            return fake_llm

        stack.enter_context(patched_attr(runtime_module, "_make_llm", _make_llm))
        stack.enter_context(patched_attr(cli_module, "_make_llm", _make_llm))

        # Transport factory: one scripted fake per dispatched child, in order.
        script_queue = [dict(spec) for spec in child_specs]

        def transport_factory():
            if not script_queue:
                raise AssertionError("unexpected extra worker transport requested")
            spec = script_queue.pop(0)
            transport = E2ETransport(
                spec["script"], native_id=spec["native_id"], label=spec["label"]
            )
            transport_objects.append(transport)
            return transport, ["fake-worker"]

        base_registry_cls = runtime_module.RuntimeRegistry

        class E2ERegistry(base_registry_cls):
            def __init__(self, ws_manager, *args, **kwargs):
                kwargs["transport_factory"] = transport_factory
                super().__init__(ws_manager, *args, **kwargs)
                registry_holder.append(self)

        stack.enter_context(
            patched_attr(app_module, "RuntimeRegistry", E2ERegistry)
        )

        app = app_module.create_app()
        ev.check(
            "real FastAPI app created with injected fakes",
            app is not None and len(registry_holder) == 1,
            {"registry_instances": len(registry_holder)},
        )
        registry = registry_holder[0]

        # Plain logging capture for uvicorn + keeper warnings.
        for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "keeper"):
            logger = logging.getLogger(logger_name)
            attached_loggers.append(logger)
            logger.addHandler(log_handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
        import uvicorn

        loop = asyncio.get_running_loop()
        previous_loop_handler = loop.get_exception_handler()

        def _capture_loop_exception(loop_obj, context):  # noqa: ANN001
            exc = context.get("exception")
            ev.summary.setdefault("asyncio_loop_exceptions", []).append({
                "message": ev.sanitize(str(context.get("message", ""))),
                "exception": (
                    f"{type(exc).__name__}: {exc}" if exc is not None else None
                ),
                "where": str(context.get("handle"))
                if context.get("handle") is not None else None,
            })

        loop.set_exception_handler(_capture_loop_exception)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(2048)
        server_sock = sock
        port = sock.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        ev.note("server", {"bind": "127.0.0.1", "port": port, "base_url": base_url})

        uconfig = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_config=None,
            log_level="info",
            access_log=True,
            lifespan="on",
        )
        server = uvicorn.Server(uconfig)
        server_task = asyncio.create_task(server.serve(sockets=[sock]))
        await wait_until(
            lambda: server.started and server_task is not None and not server_task.done(),
            timeout=20,
            label="uvicorn server started",
        )
        ev.step("server started", port=port)

        # Scenario preparation through the real registry / dispatch entry.
        manager_rt = registry.create_chat_session(project_id, project_root)
        manager_id = manager_rt.session.session_id
        manager_path = manager_rt.session.path
        ev.check(
            "manager session created with the locked model",
            manager_rt.session.agent == "manager"
            and manager_path.is_file()
            and getattr(manager_rt.config, "model", None) == SEMANTIC_MODEL,
            {
                "manager_session_id": manager_id,
                "model": getattr(manager_rt.config, "model", None),
            },
        )
        manager = {
            "runtime": manager_rt,
            "session_id": manager_id,
            "path": manager_path,
        }
        children = await _prepare_children(
            registry,
            project_id,
            project_root,
            manager_id,
            child_specs,
            transport_objects,
            ev,
            loop,
        )
        all_paths = [manager_path] + [c["path"] for c in children]
        ev.check(
            "manager and every child own distinct JSONL session logs",
            len({str(p.resolve()) for p in all_paths}) == len(all_paths)
            and all(p.is_file() for p in all_paths),
            {"paths_count": len(all_paths)},
        )
        ev.note("sessions", {
            "manager_session_id": manager_id,
            "children": [
                {
                    "session_id": c["session_id"],
                    "native_id": c["spec"]["native_id"],
                    "worker": "claude-code",
                    "label": c["spec"]["label"],
                    "initial_meta": {
                        k: c["initial_meta"].get(k)
                        for k in (
                            "agent", "controller", "lifecycle_status",
                            "parent_session_id", "native_session_id",
                        )
                    },
                    "initial_transport_identity": id(c["transport"]),
                }
                for c in children
            ],
        })

        # Start browser only after server is ready.
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=[
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-default-apps",
                "--disable-sync",
                "--disable-features=OptimizationHints,MediaRouter,Translate",
                "--no-first-run",
                "--metrics-recording-only",
            ],
        )
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            accept_downloads=False,
        )
        await context.tracing.start(screenshots=True, snapshots=False, sources=False)
        page = await context.new_page()
        _wire_evidence(ev, page, base_url)
        ev.note("browser_version", browser.version)
        ev.step("browser launched", version=browser.version)

        if scenario == "main":
            await _run_main_flow(
                page=page,
                base_url=base_url,
                project_id=project_id,
                project_root=project_root,
                manager=manager,
                children=children,
                fake_llm=fake_llm,
                registry=registry,
                ev=ev,
            )
        elif scenario == "reject":
            await _run_reject_flow(
                page=page,
                base_url=base_url,
                project_id=project_id,
                manager=manager,
                children=children,
                fake_llm=fake_llm,
                registry=registry,
                ev=ev,
            )
        else:
            await _run_async_flow(
                page=page,
                base_url=base_url,
                project_id=project_id,
                manager=manager,
                children=children,
                fake_llm=fake_llm,
                registry=registry,
                ev=ev,
            )

        # Global browser-level checks.
        ev.check(
            "no uncaught page errors during the scenario",
            not ev.summary["page_errors"],
            ev.summary["page_errors"],
        )
        console_errors = [
            item for item in ev.summary["console"]
            if item.get("type") == "error"
            and not (
                scenario == "reject"
                and "status of 409" in str(item.get("text", ""))
            )
        ]
        ev.check(
            "no unexpected browser console errors during the scenario",
            not console_errors,
            console_errors,
        )
        # 409 from the intentional non-user inject is the only expected API 4xx.
        unexpected_api_errors = [
            item for item in ev.summary["api_errors"]
            if not (
                scenario == "reject"
                and item.get("method") == "POST"
                and item.get("path", "").endswith("/inject")
                and item.get("status") == 409
            )
        ]
        ev.check(
            "no unexpected core API error responses",
            not unexpected_api_errors,
            unexpected_api_errors,
        )
        ev.check(
            "no blocked outbound network attempts",
            not guard.blocked,
            guard.blocked,
        )
        ev.note("network_guard", {"blocked_attempts": guard.blocked})
        loop_exceptions = ev.summary.get("asyncio_loop_exceptions", [])
        # Browser reloads can reset a loopback TCP connection on Windows; the
        # Proactor transport logs ConnectionResetError from its own callback.
        # Anything else at the event loop level is unexpected.
        unexpected_loop = [
            item for item in loop_exceptions
            if "ConnectionResetError" not in str(item.get("exception", ""))
            and "ConnectionResetError" not in str(item.get("message", ""))
        ]
        ev.check(
            "no unexpected asyncio event-loop exceptions",
            not unexpected_loop,
            unexpected_loop,
        )
        ev.note("fake_llm", {
            "call_count": len(fake_llm.calls),
            "calls": [
                {
                    "session_id": c["kwargs"].get("session_id"),
                    "max_retries": c["kwargs"].get("max_retries"),
                    "max_tokens": c["kwargs"].get("max_tokens"),
                    "stream": c["kwargs"].get("stream"),
                    "tools": c["tools"],
                    "cancelled": c["cancelled"],
                    "payload": c["payload"],
                }
                for c in fake_llm.calls
            ],
        })
        ev.note("transports", [
            {
                "label": t.label,
                "native_id": t.native_id,
                "start_count": t.start_count,
                "sent_count": len(t.sent),
                "sent": t.sent,
                "permissions": t.permissions,
            }
            for t in transport_objects
        ])
        passed = True
        ev.summary["status"] = "passed"

    except Exception as exc:  # noqa: BLE001
        error_text = f"{type(exc).__name__}: {exc}"
        ev.summary["status"] = "failed"
        ev.summary["error"] = ev.sanitize(error_text)
        ev.summary["traceback"] = ev.sanitize(traceback.format_exc())
        if page is not None:
            try:
                await ev.screenshot(page, "failure")
            except Exception:  # noqa: BLE001
                pass
    finally:
        # Stop browser + save trace.
        if context is not None:
            try:
                trace_path = run_dir / "trace.zip"
                await context.tracing.stop(path=str(trace_path))
                ev.summary["trace"] = trace_path.name
            except Exception:  # noqa: BLE001
                try:
                    await context.tracing.stop()
                except Exception:
                    pass
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.close()
                browser_closed = True
            except Exception:
                pass
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

        # Close runtimes / review tasks deterministically.
        if registry is not None:
            try:
                # Let in-flight worker turns observe cancellation and write
                # their terminal marker while the session file is still open
                # (direct close_project mid-turn hits the known teardown risk).
                worker_tasks = []
                for rt in registry.all_for_project(project_id):
                    task = getattr(rt, "task", None)
                    if task is not None and not task.done():
                        task.cancel()
                        worker_tasks.append(task)
                if worker_tasks:
                    await asyncio.gather(*worker_tasks, return_exceptions=True)
                pending_reviews = [
                    t for t in list(registry._review_tasks.values()) if not t.done()
                ]
                registry.close_project(project_id)
                for t in pending_reviews:
                    t.cancel()
                if pending_reviews:
                    await asyncio.gather(*pending_reviews, return_exceptions=True)
            except Exception as exc:  # noqa: BLE001
                ev.summary.setdefault("cleanup_errors", []).append(str(exc))
        # Release fake gate after cancelling reviewers; a cancelled review must
        # not linger waiting on the model gate.
        try:
            if fake_llm is not None and getattr(fake_llm, "gate", None) is not None:
                fake_llm.gate.set()
        except Exception:
            pass
        if transport_objects:
            try:
                await wait_until(
                    lambda: all(t.stopped for t in transport_objects),
                    timeout=3,
                    label="fake transports stopped",
                )
            except Exception:
                pass
        # Shutdown uvicorn.
        if server is not None and server_task is not None:
            try:
                server.should_exit = True
                await asyncio.wait_for(server_task, timeout=10)
                server_stopped = True
            except Exception:
                server_task.cancel()
                try:
                    await server_task
                except Exception:
                    pass
        if server_sock is not None:
            try:
                server_sock.close()
            except Exception:
                pass
        for logger in attached_loggers:
            try:
                logger.removeHandler(log_handler)
            except Exception:
                pass
        stack.close()
        import shutil

        try:
            os.chdir(saved_cwd)
        except Exception:
            pass
        try:
            shutil.rmtree(temp_root, ignore_errors=True)
        except Exception:
            pass

        if loop is not None and loop is not asyncio.get_running_loop():
            loop = None
        if loop is not None:
            try:
                loop.set_exception_handler(previous_loop_handler)
            except Exception:
                pass
        # Residual asyncio tasks after cleanup (excluding current): cancel and
        # record what they were (e.g. pinned-memory quiet timers, driver tasks).
        try:
            current = asyncio.current_task()
            residual = [
                t for t in asyncio.all_tasks()
                if t is not current and not t.done()
            ]
            ev.summary["residual_tasks_cancelled"] = [
                {
                    "name": t.get_name(),
                    "coro": repr(t.get_coro())[:120],
                }
                for t in residual
            ]
            for task in residual:
                task.cancel()
            if residual:
                await asyncio.gather(*residual, return_exceptions=True)
            remaining = [
                t.get_name() for t in asyncio.all_tasks()
                if t is not current and not t.done()
            ]
            ev.summary["residual_tasks_remaining"] = remaining
        except Exception:
            pass

        server_lines = list(log_handler.lines)
        ev.summary["cleanup"] = {
            "browser_closed": browser_closed,
            "server_stopped": server_stopped,
            "transports": [
                {
                    "label": t.label,
                    "native_id": t.native_id,
                    "start_count": t.start_count,
                    "sent_count": len(t.sent),
                    "stopped": t.stopped,
                }
                for t in transport_objects
            ],
            "temp_removed": not temp_root.exists(),
            "residual_tasks_remaining": ev.summary.get("residual_tasks_remaining", []),
            "cwd_restored": os.getcwd() == saved_cwd,
        }
        ev.write(server_lines)

    if passed:
        return True, run_dir, ""
    return False, run_dir, error_text or "scenario failed"


def _print_result(scenario: str, ok: bool, run_dir: Path, error: str) -> None:
    status = "PASS" if ok else "FAIL"
    print(f"[E2E] {scenario}: {status}")
    print(f"[E2E] evidence: {run_dir}")
    if not ok:
        print(f"[E2E] error: {error}")


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Keeper C-mode browser E2E")
    parser.add_argument(
        "--scenario",
        choices=("main", "reject", "async", "all"),
        default="all",
    )
    parser.add_argument(
        "--evidence-root",
        default=str(DEFAULT_EVIDENCE_ROOT),
        help="Directory outside the repository for timestamped evidence",
    )
    parser.add_argument(
        "--child-process",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    evidence_root = Path(args.evidence_root).expanduser()
    evidence_root.mkdir(parents=True, exist_ok=True)

    if args.scenario == "all" and not args.child_process:
        scenarios = ["main", "reject", "async"]
        all_ok = True
        for name in scenarios:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--scenario", name,
                    "--evidence-root", str(evidence_root),
                    "--child-process",
                ]
            )
            if proc.returncode != 0:
                all_ok = False
                print(f"[E2E] {name} exited with code {proc.returncode}")
        print(f"[E2E] ALL: {'PASS' if all_ok else 'FAIL'}")
        return 0 if all_ok else 1

    if args.scenario == "all":
        # Defensive: child mode with 'all' should not happen.
        return 2
    ok, run_dir, error = asyncio.run(execute_scenario(args.scenario, evidence_root))
    _print_result(args.scenario, ok, run_dir, error)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
