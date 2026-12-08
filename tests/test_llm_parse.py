# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""LLM 客户端解析：finish_reason 必须保留，摘要层用它识别被截断的响应。"""

from __future__ import annotations

from types import SimpleNamespace

from keeper.llm import _parse_chat_response


def _response(choice: dict) -> SimpleNamespace:
    message = SimpleNamespace(model_dump=lambda **_: choice["message"])
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=message,
                finish_reason=choice.get("finish_reason"),
            )
        ],
        usage={"total_tokens": 5},
    )


def test_parse_keeps_finish_reason() -> None:
    parsed = _parse_chat_response(
        _response(
            {
                "message": {"role": "assistant", "content": "partial"},
                "finish_reason": "length",
            }
        )
    )

    assert parsed.finish_reason == "length"
    assert parsed.usage == {"total_tokens": 5}


def test_parse_missing_finish_reason_is_none() -> None:
    parsed = _parse_chat_response(
        _response({"message": {"role": "assistant", "content": "ok"}})
    )

    assert parsed.finish_reason is None
