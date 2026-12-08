# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""U7：回复逐字流式——loop 边收边发增量，桥接不再重复整段。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from keeper.events import AssistantText, AssistantTextDelta, FinalAnswer
from keeper.llm import LLMResponse
from keeper.loop import AgentLoop
from keeper.session import Session
from keeper.tools.fs import ReadFileTool
from keeper.tools.registry import Registry
from keeper.web.bridge import EventBridge


class StreamingLLM:
    """按脚本回放：每个条目是（文本片段, 完整 assistant 消息）。"""

    supports_streaming = True

    def __init__(self, script: list[tuple[list[str], dict]]) -> None:
        self._script = list(script)

    async def chat(
        self,
        messages,
        tools=None,
        temperature=None,
        *,
        cache=False,
        session_id=None,
        max_tokens=None,
        max_retries=None,
        stream=False,
        on_text_delta=None,
    ) -> LLMResponse:
        pieces, message = self._script.pop(0)
        assert stream is True
        for piece in pieces:
            if on_text_delta is not None:
                on_text_delta(piece)
        return LLMResponse(message=message, usage={}, finish_reason="stop")


class PlainLLM:
    """不支持流式的客户端：事件形状必须保持原样。"""

    async def chat(
        self,
        messages,
        tools=None,
        temperature=None,
        *,
        cache=False,
        session_id=None,
        max_tokens=None,
        max_retries=None,
    ) -> LLMResponse:
        return LLMResponse(
            message={"role": "assistant", "content": "done"},
            usage={},
            finish_reason="stop",
        )


def _loop(tmp_path: Path, llm) -> tuple[AgentLoop, Session]:
    (tmp_path / "README.md").write_text("# demo\nhello\n", encoding="utf-8")
    session = Session.create(tmp_path, "test")
    loop = AgentLoop(
        llm=llm,
        registry=Registry([ReadFileTool(tmp_path)]),
        session=session,
        root=tmp_path,
        max_steps=3,
    )
    return loop, session


def _collect(loop: AgentLoop, text: str = "hi") -> list:
    async def run():
        return [event async for event in loop.run(text)]

    return asyncio.run(run())


def test_streaming_reply_yields_deltas_then_one_final(tmp_path: Path) -> None:
    llm = StreamingLLM([
        (["Hel", "lo"], {"role": "assistant", "content": "Hello"}),
    ])
    loop, session = _loop(tmp_path, llm)
    try:
        events = _collect(loop)
    finally:
        session.close()

    deltas = [event for event in events if isinstance(event, AssistantTextDelta)]
    assert [delta.text for delta in deltas] == ["Hel", "lo"]
    final = events[-1]
    assert isinstance(final, FinalAnswer)
    assert final.text == "Hello"
    assert final.streamed is True


def test_streaming_marks_intermediate_text_as_already_sent(tmp_path: Path) -> None:
    tool_message = {
        "role": "assistant",
        "content": "Let me read",
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "README.md"}'},
        }],
    }
    llm = StreamingLLM([
        (["Let me read"], tool_message),
        (["Done"], {"role": "assistant", "content": "Done"}),
    ])
    loop, session = _loop(tmp_path, llm)
    try:
        events = _collect(loop)
    finally:
        session.close()

    deltas = [event.text for event in events if isinstance(event, AssistantTextDelta)]
    assert deltas == ["Let me read", "Done"]

    intermediate = [event for event in events if isinstance(event, AssistantText)]
    assert len(intermediate) == 1
    assert intermediate[0].text == "Let me read"
    assert intermediate[0].streamed is True

    final = events[-1]
    assert isinstance(final, FinalAnswer)
    assert final.text == "Done"
    assert final.streamed is True


def test_non_streaming_client_keeps_legacy_event_shape(tmp_path: Path) -> None:
    loop, session = _loop(tmp_path, PlainLLM())
    try:
        events = _collect(loop)
    finally:
        session.close()

    assert not [event for event in events if isinstance(event, AssistantTextDelta)]
    final = events[-1]
    assert isinstance(final, FinalAnswer)
    assert final.text == "done"
    assert final.streamed is False


def test_closing_the_stream_cancels_the_model_task(tmp_path: Path) -> None:
    class BlockingLLM:
        supports_streaming = True

        def __init__(self) -> None:
            self.cancelled = False

        async def chat(self, messages, tools=None, temperature=None, **kwargs):
            kwargs["on_text_delta"]("hi")
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            return LLMResponse(
                message={"role": "assistant", "content": "late"}, usage={}
            )

    async def scenario() -> bool:
        llm = BlockingLLM()
        loop, session = _loop(tmp_path, llm)
        stream = loop.run("hi")
        try:
            event = await stream.__anext__()
            while not isinstance(event, AssistantTextDelta):
                event = await stream.__anext__()
            started = time.perf_counter()
            await asyncio.wait_for(stream.aclose(), timeout=2)
            assert time.perf_counter() - started < 2
        finally:
            session.close()
        return llm.cancelled

    assert asyncio.run(scenario()) is True


def test_bridge_streams_deltas_and_skips_duplicate_full_text() -> None:
    bridge = EventBridge("proj-1", "sess-1")

    delta = bridge.translate(AssistantTextDelta(text="he"))
    assert delta == [{
        "type": "chat.stream_delta",
        "project_id": "proj-1",
        "session_id": "sess-1",
        "text": "he",
        "source": "management",
        "is_final": False,
        "seq": 1,
    }]

    # 整段文本已经以增量到过前端：桥接不重复下发。
    assert bridge.translate(AssistantText(text="hello", streamed=True)) == []

    final = bridge.translate(FinalAnswer(text="hello", streamed=True))
    assert final[0]["type"] == "chat.stream_delta"
    assert final[0]["is_final"] is True
    assert final[0]["text"] == ""
    assert final[0]["seq"] == 0


def test_bridge_keeps_legacy_full_text_without_streaming() -> None:
    bridge = EventBridge("proj-1", "sess-1")

    intermediate = bridge.translate(AssistantText(text="look"))
    assert intermediate[0]["text"] == "look"
    assert intermediate[0]["is_final"] is False

    final = bridge.translate(FinalAnswer(text="done"))
    assert final[0]["text"] == "done"
    assert final[0]["is_final"] is True
