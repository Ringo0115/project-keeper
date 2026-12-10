#!/usr/bin/env python
"""A/B one compaction input across two credential cards.

This makes two real LLM calls and therefore spends money. It is a dry run
unless ``--yes`` is passed.

Usage:
    python scripts/compaction_ab.py \
        --messages compaction-input.json \
        --utility-card <card-id> \
        [--main-card <card-id>] \
        [--rates ~/.keeper/pricing.json] \
        [--kind history|turn_prefix] [--max-input-tokens N] [--json] --yes

``--messages`` is a JSON list of message objects (or an object with a
``messages`` key) — the same shape ``compaction.summarize`` consumes.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from keeper.cli import _make_llm  # noqa: E402
from keeper.compaction import (  # noqa: E402
    TURN_PREFIX_SECTIONS,
    missing_critical_facts,
    missing_summary_sections,
    summarize,
    validate_summary,
)
from keeper.config import load_config  # noqa: E402
from keeper.pricing import cost_for_usage, load_rates, resolve_rates  # noqa: E402


def _load_messages(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("messages")
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise SystemExit("messages file must be a JSON list of message objects")
    return data


def _describe(result, messages: list[dict], kind: str, table) -> dict:
    rates = resolve_rates(table, result.provider, result.model)
    cost = (
        cost_for_usage(result.usage, rates)
        if rates is not None and result.usage
        else None
    )
    if kind == "history":
        valid = validate_summary(result.text)
    else:
        valid = not missing_summary_sections(result.text, TURN_PREFIX_SECTIONS)
    return {
        "provider": result.provider,
        "model": result.model,
        "usage": result.usage,
        "cost": cost.amount if cost is not None else None,
        "currency": cost.currency if cost is not None else None,
        "estimated": cost.estimated if cost is not None else None,
        "degraded": result.degraded,
        "source": result.source,
        "valid": valid,
        "missing_critical_facts": missing_critical_facts(result.text, messages),
        "summary_preview": result.text[:500],
    }


async def _run(
    card: str | None,
    messages: list[dict],
    kind: str,
    max_input_tokens: int | None,
    table,
) -> dict:
    config = load_config(card_id=card)
    llm = _make_llm(config)
    try:
        result = await summarize(
            llm,
            messages,
            max_input_tokens=max_input_tokens,
            kind=kind,
        )
        return _describe(result, messages, kind, table)
    finally:
        close = getattr(llm, "close", None)
        if close is not None:
            closed = close()
            if inspect.isawaitable(closed):
                await closed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="A/B one compaction input across two cards (spends money)."
    )
    parser.add_argument("--messages", required=True, type=Path)
    parser.add_argument(
        "--main-card",
        default=None,
        help="main card id (default: project/env/default resolution)",
    )
    parser.add_argument("--utility-card", required=True)
    parser.add_argument("--rates", type=Path, default=None)
    parser.add_argument(
        "--kind", choices=("history", "turn_prefix"), default="history"
    )
    parser.add_argument("--max-input-tokens", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="actually make the two LLM calls",
    )
    args = parser.parse_args(argv)

    messages = _load_messages(args.messages)
    if not args.yes:
        print(
            "dry run: pass --yes to call the main and utility cards "
            f"({len(messages)} message(s), kind={args.kind})"
        )
        return 0

    table = load_rates(args.rates)
    try:
        payload = asyncio.run(_run_pair(
            args.main_card,
            args.utility_card,
            messages,
            args.kind,
            args.max_input_tokens,
            table,
        ))
    except Exception as exc:  # noqa: BLE001 - CLI should print a clean failure
        raise SystemExit(f"A/B failed: {exc}") from exc

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    for label in ("main", "utility"):
        item = payload[label]
        print(f"[{label}] {item['provider']} · {item['model']}")
        print(
            f"  degraded={item['degraded']} source={item['source']} "
            f"valid={item['valid']}"
        )
        print(f"  usage={item['usage']}")
        if item["cost"] is None:
            print("  cost=unknown (no matching rate)")
        else:
            print(
                f"  cost={item['cost']:.6f} {item['currency']} "
                f"estimated={item['estimated']}"
            )
        if item["missing_critical_facts"]:
            print(f"  missing_critical_facts={item['missing_critical_facts']}")
        print(f"  summary: {item['summary_preview']!r}")
        print()
    return 0


async def _run_pair(
    main_card: str | None,
    utility_card: str,
    messages: list[dict],
    kind: str,
    max_input_tokens: int | None,
    table,
) -> dict:
    main = await _run(main_card, messages, kind, max_input_tokens, table)
    utility = await _run(utility_card, messages, kind, max_input_tokens, table)
    return {"main": main, "utility": utility}


if __name__ == "__main__":
    raise SystemExit(main())
