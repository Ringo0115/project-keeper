#!/usr/bin/env python
"""Report compaction LLM usage recorded by the M4 cost probe.

Session JSONL files contain ``stat_event`` rows whose ``event.type`` is
``compaction_usage``. This script aggregates them by provider/model/kind and,
when a pricing file is available, derives the cost.

Usage:
    python scripts/compaction_report.py --session-file <session.jsonl> \
        [--session-file <more.jsonl>] [--rates ~/.keeper/pricing.json] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from keeper.pricing import cost_for_usage, load_rates, resolve_rates  # noqa: E402

BUCKETS = (
    "uncachedInputTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "outputTokens",
)


@dataclass
class Row:
    provider: str = ""
    model: str = ""
    kind: str = ""
    calls: int = 0
    degraded: int = 0
    tokens: dict[str, int] = field(
        default_factory=lambda: {bucket: 0 for bucket in BUCKETS}
    )


def _iter_usage_events(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("type") != "stat_event":
                continue
            event = record.get("event")
            if isinstance(event, dict) and event.get("type") == "compaction_usage":
                yield event


def _aggregate(paths: list[Path]) -> dict[tuple[str, str, str], Row]:
    rows: dict[tuple[str, str, str], Row] = {}
    for path in paths:
        for event in _iter_usage_events(path):
            key = (
                str(event.get("provider") or "unknown"),
                str(event.get("model") or "unknown"),
                str(event.get("kind") or "history"),
            )
            row = rows.setdefault(key, Row(*key))
            row.calls += 1
            if event.get("degraded"):
                row.degraded += 1
            for bucket in BUCKETS:
                value = event.get(bucket)
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and value > 0
                ):
                    row.tokens[bucket] += int(value)
    return rows


def _cost(row: Row, table):
    rates = resolve_rates(table, row.provider, row.model)
    if rates is None:
        return None
    return cost_for_usage(row.tokens, rates)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Aggregate compaction_usage events from session JSONL."
    )
    parser.add_argument(
        "--session-file",
        action="append",
        required=True,
        type=Path,
        help="session JSONL path; repeat for multiple files",
    )
    parser.add_argument(
        "--rates",
        type=Path,
        default=None,
        help="pricing JSON (default: KEEPER_PRICING_FILE or ~/.keeper/pricing.json)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    table = load_rates(args.rates)
    rows = _aggregate(args.session_file)

    payload = []
    totals: dict[str, float] = {}
    unknown = 0
    for key, row in sorted(rows.items()):
        cost = _cost(row, table)
        if cost is None:
            unknown += 1
        else:
            totals[cost.currency] = totals.get(cost.currency, 0.0) + cost.amount
        payload.append({
            "provider": row.provider,
            "model": row.model,
            "kind": row.kind,
            "calls": row.calls,
            "degraded": row.degraded,
            **row.tokens,
            "cost": cost.amount if cost is not None else None,
            "currency": cost.currency if cost is not None else None,
            "estimated": cost.estimated if cost is not None else None,
        })

    if args.json:
        print(json.dumps(
            {"rows": payload, "totals": totals, "unknown_rate_rows": unknown},
            ensure_ascii=False,
            indent=2,
        ))
        return 0

    if not payload:
        print("no compaction_usage events found")
        return 0

    header = (
        f"{'provider':<12} {'model':<28} {'kind':<12} {'calls':>5} "
        f"{'input':>10} {'cache_r':>10} {'cache_w':>10} {'output':>10} {'cost':>16}"
    )
    print(header)
    print("-" * len(header))
    for item in payload:
        if item["cost"] is None:
            cost_text = "unknown rate"
        else:
            cost_text = f"{item['cost']:.6f} {item['currency']}"
            if item["estimated"]:
                cost_text += "*"
        print(
            f"{item['provider']:<12} {item['model']:<28} {item['kind']:<12} "
            f"{item['calls']:>5} {item['uncachedInputTokens']:>10} "
            f"{item['cacheReadTokens']:>10} {item['cacheWriteTokens']:>10} "
            f"{item['outputTokens']:>10} {cost_text:>16}"
        )
    if totals:
        print("-" * len(header))
        for currency, amount in sorted(totals.items()):
            print(f"total: {amount:.6f} {currency}")
    if unknown:
        print(f"unknown rates: {unknown} row(s); provide --rates to price them")
    if any(item["estimated"] for item in payload):
        print("* estimated: a cache rate was missing and the input rate was used")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
