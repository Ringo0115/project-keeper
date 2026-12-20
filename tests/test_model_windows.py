# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""模型上下文窗口推断（D-076）。"""

from __future__ import annotations

from keeper.model_windows import infer_context_window
from keeper.web.provider_routes import _model_details


def test_known_one_million_model_is_inferred():
    assert infer_context_window("deepseek-v4.1-flash") == 1_000_000
    assert infer_context_window("google/gemini-4-neon") == 1_000_000
    assert infer_context_window("claude-fable-5-1[1m]") == 1_000_000
    assert infer_context_window("claude-opus-4-6") == 1_000_000
    assert infer_context_window("claude-opus-4-5") == 200_000
    assert infer_context_window("gpt-5.4-mini") == 272_000


def test_unknown_or_empty_model_returns_none():
    assert infer_context_window("my-local-model") is None
    assert infer_context_window("") is None
    assert infer_context_window(None) is None


def test_model_details_carry_the_inferred_window():
    details = _model_details(["deepseek-v4.1-flash", "unknown-model"])
    assert details == [
        {"id": "deepseek-v4.1-flash", "display_name": None, "context_window": 1_000_000},
        {"id": "unknown-model", "display_name": None, "context_window": None},
    ]
