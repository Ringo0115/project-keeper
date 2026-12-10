# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Cost probe: four-bucket rate derivation and pricing-table lookup."""

from __future__ import annotations

import json

import pytest

from keeper.pricing import Rates, cost_for_usage, load_rates, resolve_rates


def test_cost_for_usage_uses_all_four_buckets() -> None:
    rates = Rates(
        input_per_1m=3.0,
        output_per_1m=15.0,
        cached_input_per_1m=0.3,
        cache_write_per_1m=3.75,
    )
    usage = {
        "uncachedInputTokens": 10_000,
        "cacheReadTokens": 90_000,
        "cacheWriteTokens": 1_000,
        "outputTokens": 2_000,
    }

    cost = cost_for_usage(usage, rates)

    expected = (
        10_000 * 3.0
        + 90_000 * 0.3
        + 1_000 * 3.75
        + 2_000 * 15.0
    ) / 1_000_000
    assert cost.amount == pytest.approx(expected)
    assert cost.currency == "USD"
    assert cost.estimated is False


def test_cost_falls_back_to_input_rate_for_missing_cache_rates() -> None:
    rates = Rates(input_per_1m=3.0, output_per_1m=15.0)

    cost = cost_for_usage({"cacheReadTokens": 1_000_000}, rates)

    assert cost.amount == pytest.approx(3.0)
    assert cost.estimated is True


def test_cost_ignores_missing_or_invalid_token_values() -> None:
    rates = Rates(input_per_1m=3.0, output_per_1m=15.0)

    cost = cost_for_usage(
        {"uncachedInputTokens": -5, "outputTokens": "oops"}, rates
    )

    assert cost.amount == 0.0


def test_cost_missing_cache_rates_is_not_estimated_without_cache_tokens() -> None:
    rates = Rates(input_per_1m=3.0, output_per_1m=15.0)

    cost = cost_for_usage(
        {"uncachedInputTokens": 1_000, "outputTokens": 500}, rates
    )

    assert cost.estimated is False


def test_load_rates_resolves_exact_prefix_and_provider_default(tmp_path) -> None:
    path = tmp_path / "pricing.json"
    path.write_text(
        json.dumps({
            "providers": {
                "anthropic": {
                    "_currency": "USD",
                    "claude-sonnet-4-6": {
                        "input_per_1m": 3.0,
                        "cached_input_per_1m": 0.3,
                        "cache_write_per_1m": 3.75,
                        "output_per_1m": 15.0,
                    },
                },
                "deepseek": {
                    "_default": {
                        "input_per_1m": 0.3,
                        "output_per_1m": 1.5,
                        "currency": "USD",
                    }
                },
                "_default": {
                    "_default": {
                        "input_per_1m": 1.0,
                        "output_per_1m": 2.0,
                    }
                },
            }
        }),
        encoding="utf-8",
    )

    table = load_rates(path)

    exact = resolve_rates(table, "Anthropic", "claude-sonnet-4-6")
    prefix = resolve_rates(table, "anthropic", "claude-sonnet-4-6-20260101")
    provider_default = resolve_rates(table, "deepseek", "anything")
    global_default = resolve_rates(table, "unknown", "anything")

    assert exact is not None and exact.input_per_1m == 3.0
    assert prefix is exact
    assert provider_default is not None and provider_default.input_per_1m == 0.3
    assert global_default is not None and global_default.input_per_1m == 1.0
    assert resolve_rates(table, "unknown", "x") is not None


def test_load_rates_missing_file_is_empty(tmp_path) -> None:
    assert load_rates(tmp_path / "missing.json") == {}
