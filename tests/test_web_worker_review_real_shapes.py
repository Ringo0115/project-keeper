# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""离线回归：用真实 Claude Code / Codex 捕获的脱敏事件形状验证 C 模式验收链。

这里的形状来自一次真实 transport 运行后的脱敏日志，不调用真实模型：

- Claude Code stream-json：``tool_use`` 用 ``tool_id``（不是
  ``tool_call_id``）；Windows 上的 shell 工具名是 ``PowerShell``；
  ``tool_result`` 不带 ``tool_name``；``permission_request`` 不带 ``detail``；
  ``turn_complete`` 带 session/model/usage/context 字段。
- Codex app-server：``commandExecution`` 的 ``command`` 可能是
  WindowsPowerShell 包装串；``tool_result`` 不带 ``tool_name``，带
  ``exit_code``/``status``；workspace-write 下命令执行可能不产生审批请求。
- Claude Code 的用户拒绝文案是本地化的“用户拒绝了该工具调用”。

这些测试只使用 fake transport 与确定性 Manager reviewer。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from keeper.llm import LLMResponse
from keeper.session import read_session_meta
from keeper.transports.base import AgentTransport, TransportEvent
from keeper.web import child_review
from keeper.web import runtime as runtime_module
from keeper.web.child_control import read_session_records
from keeper.web.runtime import RuntimeRegistry, SessionRuntime
from keeper.web.worker_runtime import WorkerSessionRuntime

EXPECTED_MODEL = "deepseek-v4.1-flash"
CLAUDE_TOOL_ID = "call_claude_01"
CLAUDE_REQUEST_ID = "req_claude_01"
CODEX_TOOL_ID = "call_codex_01"
CODEX_WRAPPER_CMD = (
    '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '
    "-Command 'python -m pytest -q'"
)
PYTHON_EXE = str(Path(sys.executable).resolve())
CODEX_ABS_WRAPPER_CMD = (
    '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '
    f"-Command '& \"{PYTHON_EXE}\" -m pytest -q'"
)
CODEX_ESCAPED_CMD = (
    r'"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '
    r'-NoProfile -Command "& \"C:\\Program Files\\Python\\python.exe\" -m pytest -q"'
)
COMMAND_NOT_FOUND_CONTENT = (
    "python : 无法将“python”项识别为 cmdlet、函数、脚本文件或可运行程序的名称。"
    "请检查名称的拼写，如果包括路径，请确保路径正确，然后再试一次。\r\n"
    "所在位置 行:2 字符: 1\r\n+ python -m pytest -q\r\n"
    "    + CategoryInfo          : ObjectNotFound: (python:String) [], "
    "CommandNotFoundException\r\n"
    "    + FullyQualifiedErrorId : CommandNotFoundException\r\n"
)
CLAUDE_MESSAGE = (
    "你拒绝了运行 `python -m pytest -q` 的请求，因此我没有执行这条命令，"
    "也没有运行其他命令，或修改、创建、删除任何文件。待你允许后，"
    "我可以再运行这条命令，并把 pytest 输出原样告诉你。"
)


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def broadcast(self, project_id: str, payload: dict) -> None:
        self.events.append((project_id, payload))

    def broadcast_global(self, payload: dict) -> None:
        return None


class _NoopLLM:
    async def chat(self, messages, tools=None, **kwargs) -> LLMResponse:
        raise AssertionError("Manager LLM must not be called in offline test")


class _RealShapeTransport(AgentTransport):
    """Scripted transport emitting the real event data shapes."""

    def __init__(self, actions: list[dict], *, native_id: str) -> None:
        self.actions = list(actions)
        self._queue: asyncio.Queue = asyncio.Queue()
        self._session_id = native_id
        self.permission_sink = None
        self.sent: list[str] = []
        self.permissions: list[tuple[str, bool]] = []
        self._pending: dict[str, dict] = {}
        self.started = False
        self.stopped = False
        self.seen_native_uuids = frozenset()

    async def start(self, command, args, workspace, env=None) -> None:
        self.started = True

    async def send(self, message: str) -> str | None:
        self.sent.append(message)
        action = self.actions.pop(0)
        for event in action.get("events", []):
            self._queue.put_nowait(TransportEvent(
                event_type=event["event_type"],
                data=dict(event.get("data") or {}),
                raw_text=event.get("raw_text") or "",
            ))
        permission = action.get("permission")
        if permission is not None:
            self._pending[permission["request_id"]] = action
            self._queue.put_nowait(TransportEvent(
                event_type="permission_request",
                data={
                    "request_id": permission["request_id"],
                    "tool_name": permission["tool_name"],
                    "tool_input": dict(permission["tool_input"]),
                },
                raw_text=f"Permission requested: {permission['tool_name']}",
            ))
            return None
        await self._finish(action)
        return None

    async def _finish(self, action: dict) -> None:
        for event in action.get("after_decision_events", []):
            self._queue.put_nowait(TransportEvent(
                event_type=event["event_type"],
                data=dict(event.get("data") or {}),
                raw_text=event.get("raw_text") or "",
            ))
        message = action.get("message")
        if message:
            self._queue.put_nowait(TransportEvent(
                event_type="message",
                data={"text": message},
                raw_text=message,
            ))
        self._queue.put_nowait(TransportEvent(
            event_type="turn_complete",
            data=dict(action.get("turn_complete") or {"cause": "success"}),
        ))

    async def respond_to_permission(
        self, permission_id: str, approved: bool
    ) -> bool:
        action = self._pending.pop(permission_id, None)
        if action is None:
            return False
        self.permissions.append((permission_id, approved))
        if self.permission_sink is not None:
            self.permission_sink(
                permission_id, bool(approved),
                "approved" if approved else "denied")
        await self._finish(action)
        return True

    async def read_stream(self):
        while True:
            yield await self._queue.get()

    async def stop(self) -> None:
        self.stopped = True

    def is_alive(self) -> bool:
        return self.started and not self.stopped

    @property
    def session_id(self) -> str | None:
        return self._session_id

    async def interrupt(self) -> None:
        return None

    async def steer(self, message: str) -> bool:
        return False


def _claude_action(*, tool_id: str, request_id: str, denied: bool = False) -> dict:
    tool_input = {
        "command": "python -m pytest -q",
        "description": "运行 pytest 测试",
    }
    if denied:
        result = {
            "tool_call_id": tool_id,
            "content": "用户拒绝了该工具调用",
            "is_error": True,
        }
    else:
        result = {
            "tool_call_id": tool_id,
            "content": "..                                                                       [100%]\n2 passed in 0.04s",
            "is_error": False,
        }
    return {
        "events": [{
            "event_type": "tool_use",
            "data": {
                "tool_name": "PowerShell",
                "tool_id": tool_id,
                "tool_input": tool_input,
            },
            "raw_text": "[Using tool: PowerShell]",
        }],
        "permission": {
            "request_id": request_id,
            "tool_name": "PowerShell",
            "tool_input": tool_input,
        },
        "after_decision_events": [{
            "event_type": "tool_result",
            "data": result,
        }],
        "message": CLAUDE_MESSAGE if denied else "2 passed in 0.04s",
        "turn_complete": {
            "cause": "success",
            "origin": "dispatch",
            "session_id": "fake-claude-session",
            "model": EXPECTED_MODEL,
            "usage": None,
            "context_window": None,
            "tokens_in_use": None,
        },
    }


def _codex_action(
    *,
    tool_id: str,
    cwd: str,
    command: str = CODEX_WRAPPER_CMD,
    result_content: str = "..                                                                       [100%]\n2 passed in 0.04s",
    exit_code: int | None = 0,
    status: str | None = "completed",
    is_error: bool = False,
    message: str = "2 passed in 0.04s",
) -> dict:
    result_data = {
        "tool_call_id": tool_id,
        "content": result_content,
        "is_error": is_error,
    }
    if exit_code is not None:
        result_data["exit_code"] = exit_code
    if status is not None:
        result_data["status"] = status
    return {
        "events": [
            {
                "event_type": "tool_use",
                "data": {
                    "tool_name": "commandExecution",
                    "tool_id": tool_id,
                    "tool_input": {"command": command, "cwd": cwd},
                    "status": "inProgress",
                },
                "raw_text": f"[Running command: {command}]",
            },
            {
                "event_type": "tool_result",
                "data": result_data,
                "raw_text": f"[Command finished (exit {exit_code})]",
            },
        ],
        "message": message,
        "turn_complete": {
            "cause": "success",
            "origin": "dispatch",
            "session_id": "fake-codex-session",
            "model": EXPECTED_MODEL,
            "usage": {
                "totalTokens": 17061,
                "inputTokens": 16807,
                "cachedInputTokens": 16384,
                "outputTokens": 254,
                "reasoningOutputTokens": 153,
            },
            "context_window": 996147,
            "tokens_in_use": 17061,
        },
    }


async def _wait_until(predicate, timeout: float = 4.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.005)


async def _cleanup(registry: RuntimeRegistry, *runtimes) -> None:
    tasks = []
    for runtime in runtimes:
        task = getattr(runtime, "task", None) if runtime is not None else None
        if task is not None:
            tasks.append(task)
    review_tasks = [
        task for task in list(registry._review_tasks.values()) if not task.done()
    ]
    for task in review_tasks:
        task.cancel()
    if tasks or review_tasks:
        await asyncio.gather(*tasks, *review_tasks, return_exceptions=True)
    registry.close_project("p1")


def _setup(tmp_path: Path, monkeypatch, transport: _RealShapeTransport):
    monkeypatch.setattr(runtime_module, "_make_llm", lambda config: _NoopLLM())
    ws = _FakeWS()
    registry = RuntimeRegistry(
        ws, transport_factory=lambda: (transport, ["fake-worker"]))
    manager = registry.create_chat_session("p1", tmp_path)
    assert isinstance(manager, SessionRuntime)
    return registry, manager


async def _dispatch(manager: SessionRuntime, task: str, worker: str = "claude-code") -> str:
    tool = manager.registry.get("dispatch_task")
    assert tool is not None
    result = await asyncio.to_thread(
        tool.execute, {"worker": worker, "task": task, "label": "RealShape"})
    assert result.ok, result.content
    payload = json.loads(result.content)
    assert payload["status"] == "dispatched"
    return payload["session_id"]


async def _resolve_pending(registry: RuntimeRegistry, child, approved: bool) -> str:
    await _wait_until(lambda: child.status == "pending_approval")
    request_id = child.approver.current["tool_call_id"]
    # Transport factory bypasses _default_transport's sink wiring.
    if child.transport.permission_sink is None:
        child.transport.permission_sink = child._on_permission_resolved
    assert registry.resolve_permission("p1", request_id, approved) is True
    return request_id


def _worker_rows(path: Path, event: str | None = None) -> list[dict]:
    return [
        row for row in read_session_records(path)
        if row.get("type") == "worker_event"
        and (event is None or row.get("event") == event)
    ]


def test_real_claude_event_shapes_survive_full_flow_and_accept(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _RealShapeTransport([
            _claude_action(tool_id=CLAUDE_TOOL_ID, request_id=CLAUDE_REQUEST_ID),
            _claude_action(tool_id="call_followup_02", request_id="req_followup_02"),
        ], native_id="fake-claude-session")
        registry, manager = _setup(tmp_path, monkeypatch, transport)
        child = None
        try:
            parent_id = manager.session.session_id
            child_id = await _dispatch(manager, "运行 pytest")
            child = registry.get_session("p1", child_id)
            assert isinstance(child, WorkerSessionRuntime)
            child_path = child.session.path

            await _resolve_pending(registry, child, True)
            await asyncio.wait_for(child.task, timeout=2)
            assert read_session_meta(child_path)["parent_session_id"] == parent_id
            uses = _worker_rows(child_path, "tool_use")
            results = _worker_rows(child_path, "tool_result")
            assert uses[-1]["tool_call_id"] == CLAUDE_TOOL_ID
            assert uses[-1]["tool_name"] == "PowerShell"
            assert uses[-1]["tool_input"]["command"] == "python -m pytest -q"
            assert results[-1]["tool_call_id"] == CLAUDE_TOOL_ID
            # Real Claude tool_result events carry no tool_name / exit_code.
            assert results[-1]["tool_name"] == ""
            assert results[-1]["is_error"] is False
            assert "exit_code" not in results[-1]
            assert "status" not in results[-1]
            requests = _worker_rows(child_path, "permission_request")
            assert requests[-1]["request_id"] == CLAUDE_REQUEST_ID
            assert requests[-1]["detail"] == ""
            assert _worker_rows(child_path, "approval_resolved")[-1]["approved"] is True

            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("请再运行一次 python -m pytest -q")
            await _resolve_pending(registry, child, True)
            await asyncio.wait_for(child.task, timeout=2)

            handed = registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: child_review.latest_review_event(child.session) is not None)
            review = child_review.latest_review_event(child.session)
            assert review["decision"] == "accept"
            assert review["reason"] == "deterministic_verification_passed"
            assert review["handback_at"] == handed["handed_back_at"]
            evidence = review["evidence"]
            usable = evidence["usable_verification"]
            assert usable and usable[-1]["tool_call_id"] == "call_followup_02"
            assert usable[-1]["command"] == "python -m pytest -q"
            assert usable[-1]["exit_code"] is None
            assert usable[-1]["status"] is None
            assert evidence["approval_denied"] is False
            assert evidence["pending_approval"] is False
            assert evidence["failure"]["kind"] == "none"
            assert _worker_rows(child_path, "tool_result")[-1]["tool_name"] == ""
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "wrapped_command",
    [CODEX_WRAPPER_CMD, CODEX_ABS_WRAPPER_CMD, CODEX_ESCAPED_CMD],
    ids=["captured-wrapper", "absolute-python-wrapper", "escaped-powershell"],
)
def test_real_codex_wrapped_command_shapes_are_accepted(
    tmp_path: Path, monkeypatch, wrapped_command: str,
) -> None:
    async def scenario() -> None:
        cwd = str(tmp_path)
        transport = _RealShapeTransport([
            _codex_action(tool_id=CODEX_TOOL_ID, cwd=cwd, command=wrapped_command),
            _codex_action(tool_id="call_followup_02", cwd=cwd,
                           command=wrapped_command),
        ], native_id="fake-codex-session")
        registry, manager = _setup(tmp_path, monkeypatch, transport)
        child = None
        try:
            child_id = await _dispatch(manager, "运行 pytest", worker="codex")
            child = registry.get_session("p1", child_id)
            assert isinstance(child, WorkerSessionRuntime)
            assert child.agent == "codex"
            child_path = child.session.path
            await asyncio.wait_for(child.task, timeout=2)

            uses = _worker_rows(child_path, "tool_use")
            results = _worker_rows(child_path, "tool_result")
            assert uses[-1]["tool_call_id"] == CODEX_TOOL_ID
            assert uses[-1]["tool_name"] == "commandExecution"
            assert uses[-1]["tool_input"]["command"] == wrapped_command
            assert results[-1]["tool_call_id"] == CODEX_TOOL_ID
            assert results[-1]["tool_name"] == ""
            assert results[-1]["is_error"] is False
            assert results[-1]["exit_code"] == 0
            assert results[-1]["status"] == "completed"

            registry.takeover_child_session("p1", tmp_path, child_id)
            await child.send("请再运行一次 python -m pytest -q")
            await asyncio.wait_for(child.task, timeout=2)

            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: child_review.latest_review_event(child.session) is not None)
            review = child_review.latest_review_event(child.session)
            assert review["decision"] == "accept"
            assert review["reason"] == "deterministic_verification_passed"
            evidence = review["evidence"]
            usable = evidence["usable_verification"]
            assert usable and usable[-1]["tool_call_id"] == "call_followup_02"
            assert usable[-1]["command"] == wrapped_command
            assert usable[-1]["exit_code"] == 0
            assert usable[-1]["status"] == "completed"
            assert "2 passed" in usable[-1]["content"]
            # No approval request occurred on Windows workspace-write.
            assert evidence["approval_events"] == []
            assert evidence["approval_denied"] is False
            assert evidence["pending_approval"] is False
            assert evidence["failure"]["kind"] == "none"
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


@pytest.mark.parametrize(("command", "output"), [
    ('echo "pytest 2 passed"', "pytest 2 passed"),
    ('powershell -Command "Write-Output pytest"', "2 passed"),
    ('python -m pytest; echo "2 passed"', "2 passed"),
    ("python -m pytest", "0 passed in 0.01s"),
    ("pytest -q", "0 failed"),
    ("python -m unittest", "Ran 0 tests in 0.000s\nOK"),
])
def test_mere_mentions_and_empty_runs_are_not_verification(command, output):
    assert not child_review._is_test_evidence("", command, output)


@pytest.mark.parametrize(("text", "test_command", "expected"), [
    ("operation failed: unknown fault", True, "unknown"),
    ("build failed: unrecoverable", False, "unknown"),
    ("exit code 1", True, "unknown"),
    ("1 failed, 2 passed", False, "unknown"),
    ("1 failed, 2 passed", True, "recoverable"),
    ("connection reset", False, "recoverable"),
])
def test_only_explicit_recoverable_failures_retry(text, test_command, expected):
    assert child_review._classify_error_text(text, test_command=test_command) == expected


def test_command_not_found_environment_failure_blocks_without_retry(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        cwd = str(tmp_path)
        transport = _RealShapeTransport([
            _codex_action(
                tool_id=CODEX_TOOL_ID, cwd=cwd,
                result_content=COMMAND_NOT_FOUND_CONTENT,
                exit_code=1, status="failed", is_error=True,
                message="pytest 没有执行：找不到 python",
            ),
        ], native_id="fake-codex-session")
        registry, manager = _setup(tmp_path, monkeypatch, transport)
        child = None
        try:
            child_id = await _dispatch(manager, "运行 pytest", worker="codex")
            child = registry.get_session("p1", child_id)
            assert isinstance(child, WorkerSessionRuntime)
            child_path = child.session.path
            await asyncio.wait_for(child.task, timeout=2)
            results = _worker_rows(child_path, "tool_result")
            assert results[-1]["exit_code"] == 1
            assert results[-1]["status"] == "failed"
            assert "CommandNotFoundException" in results[-1]["content"]

            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: child_review.latest_review_event(child.session) is not None
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            await asyncio.sleep(0.1)
            reviews = [
                row for row in _worker_rows(child_path)
                if row.get("event") == "manager_review"
            ]
            assert reviews == []  # review events live on control_event rows
            control_reviews = [
                row for row in read_session_records(child_path)
                if row.get("type") == "control_event"
                and row.get("event") == "manager_review"
            ]
            assert len(control_reviews) == 1
            review = control_reviews[0]
            assert review["decision"] == "blocked"
            assert review["reason"] == "environment_dependency_missing"
            assert review["retryable"] is False
            assert review["retry_count"] == 0
            assert review["next_instruction"] is None
            failure = review["evidence"]["failure"]
            assert failure["kind"] == "environment_dependency_missing"
            assert failure["retryable"] is False
            assert "CommandNotFoundException" in failure["detail"]
            assert read_session_meta(child_path)["lifecycle_status"] == "blocked"
            # No automatic retry instruction was sent to the Worker.
            assert len(transport.sent) == 1
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("exit_code", "status", "is_error"),
    [
        (1, "completed", False),
        (0, "failed", False),
    ],
    ids=["nonzero-exit-code", "failed-status"],
)
def test_structured_failure_cannot_accept_even_with_passed_text(
    tmp_path: Path, monkeypatch, exit_code: int, status: str, is_error: bool,
) -> None:
    async def scenario() -> None:
        cwd = str(tmp_path)
        transport = _RealShapeTransport([
            _codex_action(
                tool_id=CODEX_TOOL_ID, cwd=cwd,
                command=CODEX_ABS_WRAPPER_CMD,
                result_content="..                                                                       [100%]\n2 passed in 0.04s",
                exit_code=exit_code, status=status, is_error=is_error,
            ),
        ], native_id="fake-codex-session")
        registry, manager = _setup(tmp_path, monkeypatch, transport)
        child = None
        try:
            child_id = await _dispatch(manager, "运行 pytest", worker="codex")
            child = registry.get_session("p1", child_id)
            assert isinstance(child, WorkerSessionRuntime)
            child_path = child.session.path
            await asyncio.wait_for(child.task, timeout=2)

            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: child_review.latest_review_event(child.session) is not None
                and read_session_meta(child_path)["lifecycle_status"] == "blocked",
                timeout=5.0,
            )
            await asyncio.sleep(0.1)
            review = child_review.latest_review_event(child.session)
            assert review["decision"] == "blocked"
            assert review["reason"] == "unknown"
            assert review["retryable"] is False
            assert review["retry_count"] == 0
            evidence = review["evidence"]
            assert evidence["deterministic_verification"] == []
            assert evidence["usable_verification"] == []
            assert evidence["failure"]["kind"] == "unknown"
            failures = evidence["tool_failures"]
            assert failures
            assert failures[-1]["exit_code"] == exit_code
            assert failures[-1]["status"] == status
            assert "2 passed" in failures[-1]["content"]
            # Blocked as non-retryable: no automatic retry instruction.
            assert len(transport.sent) == 1
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())


def test_real_claude_localized_denial_blocks_as_approval_denied(
    tmp_path: Path, monkeypatch,
) -> None:
    async def scenario() -> None:
        transport = _RealShapeTransport([
            _claude_action(tool_id=CLAUDE_TOOL_ID, request_id=CLAUDE_REQUEST_ID,
                           denied=True),
        ], native_id="fake-claude-session")
        registry, manager = _setup(tmp_path, monkeypatch, transport)
        child = None
        try:
            child_id = await _dispatch(manager, "运行 pytest")
            child = registry.get_session("p1", child_id)
            assert isinstance(child, WorkerSessionRuntime)
            child_path = child.session.path
            await _resolve_pending(registry, child, False)
            await asyncio.wait_for(child.task, timeout=2)
            results = _worker_rows(child_path, "tool_result")
            assert results[-1]["content"] == "用户拒绝了该工具调用"
            assert results[-1]["is_error"] is True

            registry.takeover_child_session("p1", tmp_path, child_id)
            registry.handback_child_session("p1", tmp_path, child_id)
            await _wait_until(
                lambda: child_review.latest_review_event(child.session) is not None)
            review = child_review.latest_review_event(child.session)
            assert review["decision"] == "blocked"
            assert review["reason"] == "approval_denied"
            assert review["evidence"]["approval_denied"] is True
            assert review["evidence"]["failure"]["kind"] == "approval_denied"
            assert review["evidence"]["failure"]["retryable"] is False
        finally:
            await _cleanup(registry, child)

    asyncio.run(scenario())
