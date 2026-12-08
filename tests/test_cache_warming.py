# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Prompt-cache warming policy (keeper/cache_warming.py)."""

from __future__ import annotations

from keeper.cache_warming import (
    CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS,
    evaluate_cache_warming,
    get_cache_warming_delay_seconds,
    get_cache_warming_request_options,
    get_prompt_cache_ttl_seconds,
    is_cache_warming_replayable,
)
from keeper.model_cache import CacheProfile, resolve_cache_profile

FABLE = CacheProfile(300, 3600, 8.0, 40.0, 0.2, 10.0)


def test_delay_is_ninety_percent_with_ten_second_margin():
    assert get_cache_warming_delay_seconds(300) == 270
    assert get_cache_warming_delay_seconds(100) == 90
    assert get_cache_warming_delay_seconds(15) == 5
    assert get_cache_warming_delay_seconds(10) is None
    assert get_cache_warming_delay_seconds(8) is None
    assert get_cache_warming_delay_seconds(None) is None


def test_ttl_comes_from_profile_and_retention():
    assert get_prompt_cache_ttl_seconds(FABLE, "short") == 300
    assert get_prompt_cache_ttl_seconds(FABLE, "long") == 3600
    assert get_prompt_cache_ttl_seconds(FABLE, "none") is None
    assert get_prompt_cache_ttl_seconds(None, "short") is None


def test_only_known_anthropic_models_have_a_profile():
    assert resolve_cache_profile("anthropic", "claude-fable-5-2") == FABLE
    assert resolve_cache_profile("deepseek", "deepseek-chat") is None
    assert resolve_cache_profile("openai", "gpt-5") is None


def test_economics_warm_only_when_expected_savings_clear_the_bar():
    large = evaluate_cache_warming(FABLE, 100_000, "idle")
    assert large.economics_available
    assert large.action == "warm"
    assert large.expected_savings > CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS

    small = evaluate_cache_warming(FABLE, 10_000, "idle")
    assert small.action == "stop"
    assert small.expected_savings < CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS


def test_unknown_prices_do_not_warm():
    free = CacheProfile(300, 3600, 0, 0, 0, 0)
    decision = evaluate_cache_warming(free, 100_000, "idle")
    assert not decision.economics_available
    assert decision.action == "stop"


def test_replay_options_match_pi():
    assert is_cache_warming_replayable(reasoning=True)
    assert get_cache_warming_request_options() == {
        "max_tokens": 1,
        "max_retries": 0,
    }
