# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""review_before_advance: the manager decides a worker item's terminal state."""

from __future__ import annotations

from pathlib import Path

from keeper.dispatch import CompletionRecord
from keeper.llm import LLMResponse
from keeper.projects import register_project
from keeper.task_runner import run_manager_verdict
from keeper.tasks import TaskStore


class FakeLLM:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)

    async def chat(self, messages, tools=None, temperature=None, **kwargs) -> LLMResponse:
        if not self._responses:
            raise AssertionError("FakeLLM ran out of responses")
        return LLMResponse(message=self._responses.pop(0), usage={})


def _record(result: str = "done") -> CompletionRecord:
    return CompletionRecord(
        worker="codex",
        result=result,
        summary="worker says done",
        reply="implemented",
        transcript=None,
        started_at="2026-12-06T00:00:00+00:00",
        ended_at="2026-12-06T00:01:00+00:00",
    )


def _running_task(tmp_path: Path):
    project = register_project(tmp_path, project_id="demo")
    store = TaskStore.load(tmp_path)
    task = store.add("实现登录", worker="codex")
    store.start_attempt(task.id, None, worker="codex")
    return project, store, task


def test_manager_verdict_completes_the_task(tmp_path: Path) -> None:
    project, store, task = _running_task(tmp_path)
    fake = FakeLLM([
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {"name": "complete_task", "arguments": "{}"},
            }],
        },
        {"role": "assistant", "content": "复核通过"},
    ])

    list(run_manager_verdict(
        project, store, task.id, _record(), llm=fake, approver=None, model="test",
    ))

    assert store.get(task.id).status == "done"


def test_manager_verdict_fails_closed_when_no_verdict(tmp_path: Path) -> None:
    project, store, task = _running_task(tmp_path)
    fake = FakeLLM([{"role": "assistant", "content": "看起来还行"}])

    list(run_manager_verdict(
        project, store, task.id, _record(), llm=fake, approver=None, model="test",
    ))

    current = store.get(task.id)
    assert current.status == "blocked"
    assert "review_before_advance" in (current.block_reason or "")
