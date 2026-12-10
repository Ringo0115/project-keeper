# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Cost derivation for the compaction cost probe.

No prices are built in. Rates come from a JSON file shaped like::

    {
      "providers": {
        "anthropic": {
          "_default": {"currency": "USD"},
          "claude-sonnet-4-6": {
            "input_per_1m": 3.0,
            "cached_input_per_1m": 0.3,
            "cache_write_per_1m": 3.75,
            "output_per_1m": 15.0
          }
        },
        "deepseek": {
          "_default": {
            "input_per_1m": 0.3,
            "cached_input_per_1m": 0.03,
            "output_per_1m": 1.5
          }
        }
      }
    }

The top-level ``providers`` wrapper is optional. Resolution is exact
``(provider, model)`` → longest model prefix → provider ``_default`` →
global ``_default``. Missing cache rates fall back to the input rate and mark
the result ``estimated``; a missing entry returns ``None`` (unknown, never 0).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

DEFAULT_PRICING_PATH = "~/.keeper/pricing.json"


@dataclass(frozen=True)
class Rates:
    """Per-1M-token rates in one currency."""

    input_per_1m: float
    output_per_1m: float
    cached_input_per_1m: float | None = None
    cache_write_per_1m: float | None = None
    currency: str = "USD"


@dataclass(frozen=True)
class Cost:
    """Derived cost; ``estimated`` means a cache rate was substituted."""

    amount: float
    currency: str
    estimated: bool = False


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return float(value)
    return None


def _token(usage: Mapping[str, Any], key: str) -> int:
    value = usage.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if value < 0:
        return 0
    return int(value)


def cost_for_usage(usage: Mapping[str, Any], rates: Rates) -> Cost:
    """Derive cost from the four normalized token buckets.

    ``usage`` uses the ``session_stats.normalize_usage`` keys:
    ``uncachedInputTokens``, ``cacheReadTokens``, ``cacheWriteTokens``,
    ``outputTokens``. Missing cache rates fall back to the input rate.
    """
    cached_rate = rates.cached_input_per_1m
    write_rate = rates.cache_write_per_1m
    estimated = False
    if cached_rate is None:
        cached_rate = rates.input_per_1m
        # Only a substituted rate changes the number when that bucket is used.
        estimated = estimated or _token(usage, "cacheReadTokens") > 0
    if write_rate is None:
        write_rate = rates.input_per_1m
        estimated = estimated or _token(usage, "cacheWriteTokens") > 0
    amount = (
        _token(usage, "uncachedInputTokens") * rates.input_per_1m
        + _token(usage, "cacheReadTokens") * cached_rate
        + _token(usage, "cacheWriteTokens") * write_rate
        + _token(usage, "outputTokens") * rates.output_per_1m
    ) / 1_000_000
    return Cost(amount=amount, currency=rates.currency, estimated=estimated)


def _rates_from_entry(entry: Any, currency: str) -> Rates | None:
    if not isinstance(entry, dict):
        return None
    input_rate = _number(entry.get("input_per_1m"))
    output_rate = _number(entry.get("output_per_1m"))
    if input_rate is None or output_rate is None:
        return None
    return Rates(
        input_per_1m=input_rate,
        output_per_1m=output_rate,
        cached_input_per_1m=_number(entry.get("cached_input_per_1m")),
        cache_write_per_1m=_number(entry.get("cache_write_per_1m")),
        currency=str(entry.get("currency") or currency or "USD"),
    )


def load_rates(path: str | Path | None = None) -> dict[tuple[str, str], Rates]:
    """Load ``(provider, model) -> Rates``; a missing file yields ``{}``."""
    raw_path = path or os.getenv("KEEPER_PRICING_FILE") or DEFAULT_PRICING_PATH
    pricing_path = Path(raw_path).expanduser()
    if not pricing_path.exists():
        return {}
    data = json.loads(pricing_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("pricing file must contain a JSON object")
    providers = data.get("providers", data)
    if not isinstance(providers, dict):
        raise ValueError("pricing file 'providers' must be an object")

    table: dict[tuple[str, str], Rates] = {}
    for provider, block in providers.items():
        if not isinstance(provider, str) or not isinstance(block, dict):
            continue
        provider_key = provider.strip().lower()
        provider_currency = str(block.get("_currency") or "USD")
        for model, entry in block.items():
            if not isinstance(model, str) or model == "_currency":
                continue
            rates = _rates_from_entry(entry, provider_currency)
            if rates is not None:
                table[(provider_key, model)] = rates
    return table


def resolve_rates(
    table: Mapping[tuple[str, str], Rates],
    provider: str,
    model: str,
) -> Rates | None:
    """Exact → longest prefix → provider default → global default."""
    provider_key = (provider or "").strip().lower()
    model_key = model or ""
    exact = table.get((provider_key, model_key))
    if exact is not None:
        return exact

    prefix_key = ""
    for (candidate_provider, candidate_model), rates in table.items():
        if candidate_provider != provider_key:
            continue
        if candidate_model.startswith("_"):
            continue
        if model_key.startswith(candidate_model) and len(candidate_model) > len(prefix_key):
            prefix_key = candidate_model
            exact = rates
    if exact is not None:
        return exact

    for key in ((provider_key, "_default"), ("_default", "_default")):
        found = table.get(key)
        if found is not None:
            return found
    return None
