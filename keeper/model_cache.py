# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Minimal model cache profile (ported from pi's model catalog).

pi keeps prompt-cache TTLs and prices in its model catalog; keeper has no
model registry. This module carries the smallest table needed by
``keeper/cache_warming.py``. Only Anthropic direct is annotated, matching pi:
its catalog sets ``promptCache`` on Anthropic models and leaves DeepSeek /
OpenAI without a TTL, so pi does not warm those either.

Prices are USD per million tokens, copied from pi's Anthropic catalog.
Unknown models deliberately return ``None``; without TTL and prices the
warming economics cannot be evaluated, and pi's policy is then "stop".
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CacheProfile:
    ttl_short: int | None
    ttl_long: int | None
    input_price: float
    output_price: float
    cache_read_price: float
    cache_write_price: float


# pi catalog/providers/anthropic.ts: promptCache {short: 300, long: 3600}.
_ANTHROPIC_PROFILES: dict[str, CacheProfile] = {
    "claude-fable-5-2": CacheProfile(300, 3600, 8.0, 40.0, 0.2, 10.0),
    "claude-fable-5": CacheProfile(300, 3600, 10.0, 50.0, 1.0, 12.5),
    "claude-opus-5-5": CacheProfile(300, 3600, 4.0, 20.0, 0.2, 5.0),
    "claude-sonnet-5-5": CacheProfile(300, 3600, 2.0, 10.0, 0.1, 2.5),
    "claude-haiku-5-5": CacheProfile(300, 3600, 0.1, 0.5, 0.01, 0.125),
    "claude-opus-5": CacheProfile(300, 3600, 5.0, 25.0, 0.5, 6.25),
}


def resolve_cache_profile(provider: str, model: str) -> CacheProfile | None:
    """Return the cache profile for a configured provider/model, if known."""
    if (provider or "").strip().lower() != "anthropic":
        return None
    return _ANTHROPIC_PROFILES.get((model or "").strip())
