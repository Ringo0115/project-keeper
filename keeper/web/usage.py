# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""项目用量 / 成本聚合：把会话 JSONL 里的 usage 事件折成页面需要的数字。

为什么单独成模块：``/context`` 的响应形状和 Orbital 插件共用（vendor
shape 测试要求两端一致），不能往里加字段；用量页需要一套自己的、只读的
聚合结果。数据源仍然是 keeper 已有的 append-only 会话文件：

- 每次模型调用落一条 ``stat_event``（``event.type == "usage"``），带
  ``ts`` 和四个互斥 token 桶；新记录还带 provider/model。
- 压缩调用落 ``compaction_usage``，本身带 provider/model。
- 成本不落盘：用 ``keeper.pricing`` 的费率表现算；没有费率的 token 单独
  计数（``uncosted_tokens``），绝不当成 0 元。

读取按 ``(mtime_ns, size)`` 缓存；会话文件只追加，所以一次页面加载只会
重读有变化的文件。阻塞 IO，调用方放到线程里跑。
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from keeper.config import load_config
from keeper.pricing import Rates, cost_for_usage, load_rates
from keeper.projects import Project
from keeper.session import SESSIONS_DIR
from keeper.session_stats import normalize_usage
from keeper.web.context import memory_payload

BUCKETS = ("uncached_input", "cache_read", "cache_write", "output")
_CAMEL = {
    "uncached_input": "uncachedInputTokens",
    "cache_read": "cacheReadTokens",
    "cache_write": "cacheWriteTokens",
    "output": "outputTokens",
}
_DAY_WINDOW = 30


@dataclass(frozen=True)
class UsageEvent:
    ts: float
    day: str
    provider: str
    model: str
    agent: str
    buckets: dict[str, int]


@dataclass
class SessionUsage:
    session_id: str
    path: Path
    mtime: float
    size: int
    name: str | None
    agent: str
    model: str
    origin: str
    last_activity_at: str
    events: list[UsageEvent]


_CACHE: dict[str, tuple[int, int, SessionUsage]] = {}
_CACHE_LOCK = threading.Lock()


def _zero() -> dict[str, int]:
    return {key: 0 for key in BUCKETS}


def _total(buckets: dict[str, int]) -> int:
    return sum(buckets.get(key, 0) for key in BUCKETS)


def _add(target: dict[str, int], source: dict[str, int]) -> None:
    for key in BUCKETS:
        target[key] = target.get(key, 0) + int(source.get(key, 0))


def _day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts).date().isoformat()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _first_user_text(record: dict[str, Any]) -> str | None:
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if not isinstance(content, str):
        return None
    text = " ".join(content.split())
    return text or None


def _parse_session(path: Path, mtime: float, size: int) -> SessionUsage:
    agent = "keeper"
    model = ""
    name: str | None = None
    origin = "chat"
    first_user: str | None = None
    events: list[UsageEvent] = []

    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                kind = record.get("type")
                if kind == "meta":
                    if isinstance(record.get("agent"), str):
                        agent = record["agent"]
                    if isinstance(record.get("model"), str):
                        model = record["model"]
                    if isinstance(record.get("name"), str):
                        name = record["name"] or None
                    if isinstance(record.get("origin"), str):
                        origin = record["origin"]
                elif kind == "meta_update":
                    if isinstance(record.get("agent"), str):
                        agent = record["agent"]
                    if isinstance(record.get("name"), str):
                        name = record["name"] or None
                    if isinstance(record.get("origin"), str):
                        origin = record["origin"]
                elif kind == "message":
                    if first_user is None:
                        first_user = _first_user_text(record)
                elif kind == "stat_event":
                    event = record.get("event")
                    if not isinstance(event, dict):
                        continue
                    kind_event = event.get("type")
                    if kind_event == "usage":
                        # 事件里的四个桶就是 normalize_usage 的结果，直接读
                        # camelCase 字段；不要再过一次 normalize（会重复拆桶）。
                        buckets = {
                            camel: int(event.get(camel) or 0)
                            for camel in _CAMEL.values()
                        }
                        provider = str(
                            event.get("provider_id") or event.get("provider") or ""
                        )
                        event_model = str(event.get("model") or model or "")
                    elif kind_event == "compaction_usage":
                        buckets = normalize_usage(event)
                        if buckets is None:
                            continue
                        provider = str(event.get("provider") or "")
                        event_model = str(event.get("model") or model or "")
                    else:
                        continue
                    if sum(int(buckets.get(camel) or 0) for camel in _CAMEL.values()) <= 0:
                        continue
                    ts = record.get("ts")
                    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
                        ts = mtime
                    normalized = {
                        key: int(buckets.get(camel, 0) or 0)
                        for key, camel in _CAMEL.items()
                    }
                    events.append(
                        UsageEvent(
                            ts=float(ts),
                            day=_day_of(float(ts)),
                            provider=provider,
                            model=event_model,
                            agent=agent,
                            buckets=normalized,
                        )
                    )
    except (OSError, UnicodeDecodeError):
        pass

    return SessionUsage(
        session_id=path.stem,
        path=path,
        mtime=mtime,
        size=size,
        name=name or first_user,
        agent=agent,
        model=model,
        origin=origin,
        last_activity_at=_iso(mtime),
        events=events,
    )


def _session_usage(path: Path) -> SessionUsage | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path)
    signature = (stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and (cached[0], cached[1]) == signature:
            return cached[2]
    parsed = _parse_session(path, stat.st_mtime, stat.st_size)
    with _CACHE_LOCK:
        _CACHE[key] = (signature[0], signature[1], parsed)
    return parsed


def _match_rates(
    table: dict[tuple[str, str], Rates], provider: str, model: str
) -> Rates | None:
    """Exact → longest model prefix → provider ``_default``. No global default."""
    provider_key = (provider or "").strip().lower()
    exact = table.get((provider_key, model))
    if exact is not None:
        return exact
    prefix: Rates | None = None
    prefix_len = -1
    for (candidate_provider, candidate_model), rates in table.items():
        if candidate_provider != provider_key or candidate_model.startswith("_"):
            continue
        if model.startswith(candidate_model) and len(candidate_model) > prefix_len:
            prefix = rates
            prefix_len = len(candidate_model)
    if prefix is not None:
        return prefix
    return table.get((provider_key, "_default"))


def _resolve_rates(
    table: dict[tuple[str, str], Rates],
    provider: str,
    model: str,
    hint: str,
) -> Rates | None:
    """Attribution order that avoids a provider default beating another's exact match."""
    for candidate in (provider, hint):
        if candidate:
            found = _match_rates(table, candidate, model)
            if found is not None:
                return found
    matches: list[Rates] = []
    for (candidate_provider, candidate_model), rates in table.items():
        if candidate_model.startswith("_"):
            continue
        if candidate_model == model or (
            candidate_model and model.startswith(candidate_model)
        ):
            if rates not in matches:
                matches.append(rates)
    if len(matches) == 1:
        return matches[0]
    return table.get(("_default", "_default"))


class _Sum:
    def __init__(self) -> None:
        self.buckets = _zero()
        self.costs: dict[str, dict[str, Any]] = {}
        self.uncosted_tokens = 0

    def add(self, buckets: dict[str, int], rates: Rates | None) -> None:
        _add(self.buckets, buckets)
        if rates is None:
            self.uncosted_tokens += _total(buckets)
            return
        cost = cost_for_usage(
            {camel: buckets[key] for key, camel in _CAMEL.items()}, rates
        )
        row = self.costs.setdefault(
            cost.currency, {"amount": 0.0, "estimated": False}
        )
        row["amount"] += cost.amount
        row["estimated"] = bool(row["estimated"] or cost.estimated)

    def payload(self) -> dict[str, Any]:
        return {
            "buckets": dict(self.buckets),
            "total": _total(self.buckets),
            "costs": [
                {
                    "currency": currency,
                    "amount": round(float(row["amount"]), 6),
                    "estimated": bool(row["estimated"]),
                }
                for currency, row in sorted(self.costs.items())
            ],
            "uncosted_tokens": self.uncosted_tokens,
        }


def _cache_hit_rate(buckets: dict[str, int]) -> float | None:
    prompt = (
        buckets["uncached_input"]
        + buckets["cache_read"]
        + buckets["cache_write"]
    )
    if prompt <= 0:
        return None
    return buckets["cache_read"] / prompt


def project_usage_payload(project: Project) -> dict[str, Any]:
    """Assemble GET /projects/{id}/usage. Blocking: run it in a thread."""
    root = Path(project.root)
    sessions_dir = root / SESSIONS_DIR
    try:
        files = list(sessions_dir.glob("*.jsonl"))
    except OSError:
        files = []
    sessions: list[SessionUsage] = []
    for path in files:
        parsed = _session_usage(path)
        if parsed is not None:
            sessions.append(parsed)

    try:
        pricing = load_rates()
    except (OSError, ValueError):
        pricing = {}
    try:
        config = load_config(card_id=project.card_id, root=project.root)
        provider_hint = config.provider_id or config.provider or ""
    except Exception:
        provider_hint = ""

    today = date.today()
    day_keys = [
        (today - timedelta(days=offset)).isoformat()
        for offset in range(_DAY_WINDOW - 1, -1, -1)
    ]
    day_sums = {key: _Sum() for key in day_keys}
    recent_keys = set(day_keys[-7:])
    recent_30 = set(day_keys)

    total = _Sum()
    today_sum = _Sum()
    last_7 = _Sum()
    last_30 = _Sum()
    by_model: dict[tuple[str, str], _Sum] = {}
    by_agent: dict[str, _Sum] = {}
    session_rows: list[dict[str, Any]] = []

    for session in sessions:
        if not session.events:
            continue
        session_sum = _Sum()
        for event in session.events:
            rates = _resolve_rates(
                pricing, event.provider, event.model, provider_hint
            )
            total.add(event.buckets, rates)
            if event.day == today.isoformat():
                today_sum.add(event.buckets, rates)
            if event.day in recent_keys:
                last_7.add(event.buckets, rates)
            if event.day in recent_30:
                last_30.add(event.buckets, rates)
            if event.day in day_sums:
                day_sums[event.day].add(event.buckets, rates)
            model_key = (
                event.provider or provider_hint or "?",
                event.model or "?",
            )
            by_model.setdefault(model_key, _Sum()).add(event.buckets, rates)
            by_agent.setdefault(event.agent or "keeper", _Sum()).add(
                event.buckets, rates
            )
            session_sum.add(event.buckets, rates)
        if _total(session_sum.buckets) > 0:
            session_rows.append(
                {
                    "session_id": session.session_id,
                    "name": session.name or session.session_id,
                    "agent": session.agent,
                    "model": session.model,
                    "origin": session.origin,
                    "last_activity_at": session.last_activity_at,
                    **session_sum.payload(),
                }
            )

    session_rows.sort(key=lambda row: row["last_activity_at"], reverse=True)
    model_rows = [
        {
            "provider": provider,
            "model": model,
            **value.payload(),
        }
        for (provider, model), value in by_model.items()
    ]
    model_rows.sort(key=lambda row: row["total"], reverse=True)
    agent_rows = [
        {"agent": agent, **value.payload()}
        for agent, value in by_agent.items()
    ]
    agent_rows.sort(key=lambda row: row["total"], reverse=True)

    memory: dict[str, Any] | None = None
    try:
        memory = memory_payload(project)
    except Exception:
        memory = None

    return {
        "project_id": project.id,
        "now": datetime.now().isoformat(timespec="seconds"),
        "pricing_available": bool(pricing),
        "today": today_sum.payload(),
        "last_7_days": last_7.payload(),
        "last_30_days": last_30.payload(),
        "total": total.payload(),
        "cache_hit_rate": _cache_hit_rate(total.buckets),
        "days": [
            {"day": key, **day_sums[key].payload()}
            for key in day_keys
        ],
        "by_model": model_rows,
        "by_agent": agent_rows,
        "sessions": session_rows[:50],
        "memory": memory,
    }


def attempt_usage(
    root: Path,
    session_id: str,
    started_at: str,
    ended_at: str | None,
    *,
    provider_hint: str = "",
) -> dict[str, Any]:
    """One attempt's tokens/costs: usage events inside [started_at, ended_at].

    A resumed task reuses its session, so the attempt window — not the whole
    session — is what attributes a run. Timestamps are compared as epochs;
    an unparseable bound is ignored on that side.
    """
    if not session_id:
        return {"buckets": _zero(), "total": 0, "costs": [], "uncosted_tokens": 0}
    parsed = _session_usage(Path(root).resolve() / SESSIONS_DIR / f"{session_id}.jsonl")
    if parsed is None:
        return {"buckets": _zero(), "total": 0, "costs": [], "uncosted_tokens": 0}

    def _epoch(value: str | None) -> float | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            return None

    start = _epoch(started_at)
    end = _epoch(ended_at)
    # Attempt timestamps are stored with second precision (now_iso); a
    # sub-second event near the end would otherwise fall outside the window.
    if end is not None:
        end += 1.0
    try:
        pricing = load_rates()
    except (OSError, ValueError):
        pricing = {}

    result = _Sum()
    for event in parsed.events:
        if start is not None and event.ts < start:
            continue
        if end is not None and event.ts > end:
            continue
        rates = _resolve_rates(pricing, event.provider, event.model, provider_hint)
        result.add(event.buckets, rates)
    return result.payload()
