# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""U6: the loop keeps plain text on disk but sends image blocks to the model."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

from keeper.llm import LLMResponse
from keeper.loop import AgentLoop
from keeper.session import Session
from keeper.tools.fs import ReadFileTool
from keeper.tools.registry import Registry

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class FakeLLM:
    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    async def chat(self, messages: list[dict], **kwargs) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(
            message={"role": "assistant", "content": "done"}, usage={})


def _run(loop: AgentLoop, text: str, attachments=None):
    async def scenario():
        return [
            event
            async for event in loop.run(text, attachments=attachments)
        ]

    return asyncio.run(scenario())


def _loop(tmp_path: Path) -> tuple[AgentLoop, FakeLLM, Session]:
    llm = FakeLLM()
    session = Session.create(tmp_path, "test")
    loop = AgentLoop(
        llm=llm,
        registry=Registry([ReadFileTool(tmp_path)]),
        session=session,
        root=tmp_path,
        max_steps=2,
    )
    return loop, llm, session


def test_image_attachments_reach_the_model_as_content_blocks(
    tmp_path: Path,
) -> None:
    image = tmp_path / "shot.png"
    image.write_bytes(PNG)
    loop, llm, session = _loop(tmp_path)
    try:
        _run(
            loop,
            "图里是什么？",
            [{"path": str(image), "mime": "image/png"}],
        )
        row = session.messages[0]
        # The persisted row stays text-first (history rendering and the WS
        # echo both use it); only the outbound copy carries blocks.
        assert row["content"] == "图里是什么？"
        assert row["attachments"][0]["path"] == str(image)

        outbound = llm.calls[0]
        user_message = outbound[-1]
        assert user_message["role"] == "user"
        assert "attachments" not in user_message
        blocks = user_message["content"]
        assert isinstance(blocks, list)
        assert blocks[0] == {"type": "text", "text": "图里是什么？"}
        assert blocks[1]["type"] == "image_url"
        assert blocks[1]["image_url"]["url"].startswith(
            "data:image/png;base64,")
    finally:
        session.close()


def test_non_image_attachments_keep_the_text_only_request(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1.4")
    loop, llm, session = _loop(tmp_path)
    try:
        _run(
            loop,
            "读一下",
            [{"path": str(doc), "mime": "application/pdf"}],
        )
        user_message = llm.calls[0][-1]
        assert user_message["content"] == "读一下"
        assert "attachments" not in user_message
    finally:
        session.close()
