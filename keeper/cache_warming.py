# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Prompt-cache warming policy (ported from pi ``cache-warming.ts``).

Hosts own the scheduling; this module owns the numbers. A warm request
replays the last request with a one-token output cap, so the provider refreshes
the cached prefix before it expires. The decision is economic: only warm when
the expected saving beats ``CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS``.

Unlike pi, keeper has no model registry; ``keeper/model_cache.py`` carries the
small profile table copied from pi's catalog. Rankings and formulas below are
kept one-for-one with pi.
"""

from __future__ import annotations

from dataclasses import dataclass

from keeper.model_cache import CacheProfile

# Streaming warming never continues past this long after the request that
# started it. Keeper only schedules idle warming for now, but keep the constant
# so the policy matches pi if a streaming phase is added.
CACHE_WARMING_MAX_AGE_SECONDS = 60 * 60

# Idle warming uses a shorter horizon: continuation estimates get less reliable
# as the gap grows.
CACHE_WARMING_MAX_IDLE_AGE_SECONDS = 30 * 60

# A refresh is sent only when it expects to save at least this many dollars.
CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS = 0.05

# Chance that a real request arrives before the cache entry expires while the
# agent sits idle. pi measured this from its own usage.
CACHE_WARMING_IDLE_CONTINUATION_PROBABILITY = 0.15


CacheWarmingPhase = str  # "streaming" | "idle"
CacheWarmingAction = str  # "warm" | "stop"


@dataclass(frozen=True)
class CacheWarmingDecision:
    phase: CacheWarmingPhase
    warm_cost: float
    miss_cost: float
    continuation_probability: float
    expected_savings: float
    economics_available: bool
    action: CacheWarmingAction


def get_cache_warming_delay_seconds(ttl_seconds: int | None) -> float | None:
    """Refresh at 90% of the TTL while preserving at least ten seconds."""
    if ttl_seconds is None or ttl_seconds <= 10:
        return None
    return max(1.0, min(ttl_seconds * 0.9, ttl_seconds - 10))


def get_prompt_cache_ttl_seconds(
    profile: CacheProfile | None,
    retention: str,
) -> int | None:
    """Lifetime of the cache entry, from the model profile for the retention."""
    if profile is None or retention == "none":
        return None
    return profile.ttl_long if retention == "long" else profile.ttl_short


def is_cache_warming_replayable(*, reasoning: bool = False) -> bool:
    """Whether replaying with one output token leaves the cache key intact.

    pi refuses for Anthropic budget-based thinking because ``budget_tokens`` is
    derived from ``max_tokens``. keeper does not send budget-based thinking, so
    every current request is replayable; the flag is kept for the future.
    """
    return True


def get_cache_warming_request_options() -> dict[str, int]:
    """Options of a refresh: one output token, no retries."""
    return {"max_tokens": 1, "max_retries": 0}


def evaluate_cache_warming(
    profile: CacheProfile,
    prompt_tokens: int,
    phase: CacheWarmingPhase = "idle",
) -> CacheWarmingDecision:
    """Decide whether refreshing a ``prompt_tokens`` request pays for itself."""
    cache_hit_cost = _price(profile, cache_read=prompt_tokens)
    if profile.cache_write_price > 0:
        cache_miss_cost = _price(profile, cache_write=prompt_tokens)
    else:
        cache_miss_cost = _price(profile, input=prompt_tokens)
    warm_cost = _price(profile, cache_read=prompt_tokens, output=1)
    miss_cost = max(0.0, cache_miss_cost - cache_hit_cost)
    continuation_probability = (
        CACHE_WARMING_IDLE_CONTINUATION_PROBABILITY if phase == "idle" else 1.0
    )
    economics_available = prompt_tokens > 0 and (
        cache_hit_cost > 0 or cache_miss_cost > 0
    )
    expected_savings = continuation_probability * miss_cost - warm_cost
    return CacheWarmingDecision(
        phase=phase,
        warm_cost=warm_cost,
        miss_cost=miss_cost,
        continuation_probability=continuation_probability,
        expected_savings=expected_savings,
        economics_available=economics_available,
        action=(
            "warm"
            if expected_savings >= CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS
            else "stop"
        ),
    )


def _price(
    profile: CacheProfile,
    *,
    input: int = 0,
    output: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
) -> float:
    """USD cost for token counts; prices in the profile are per million."""
    return (
        input * profile.input_price
        + output * profile.output_price
        + cache_read * profile.cache_read_price
        + cache_write * profile.cache_write_price
    ) / 1_000_000
