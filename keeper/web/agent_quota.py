# keeper — 项目级持久化 Agent（桌面 / Web / CLI）
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""进程内的子 agent 订阅额度快照（spec 099 的 keeper 版）。

形状与归一化规则参照 Orbital ``agent_os/daemon_v2/quota_store.py``
（GPL-3.0-or-later，Copyright (C) 2026 Orbital Contributors），只保留
``/agents/available`` 与前端 pin 菜单需要的最小面：

- claude-code：来自 SDK 的 ``RateLimitEvent.rate_limit_info``（`raw` 里的
  ``unifiedWindows``，老 CLI 只有单窗口字段）。只在真实回合里能拿到，
  没跑过回合就没有快照——前端按「无读数」显示，不猜。
- codex：``account/rateLimits/read`` 的完整快照，或
  ``account/rateLimits/updated`` 的稀疏推送（窗口按 kind 合并，null 的
  plan 不清掉已知值，与 schema 的「nullable metadata 不清空」一致）。

快照只放内存：重启后没有读数，下一次回合或 ``/agents/available`` 的
读穿请求会补上。这里不写盘、不做后台轮询；所有入口都不抛异常。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

CODEX_REFRESH_INTERVAL_S = 60.0

_CLAUDE_WINDOW_KINDS = {
    "five_hour": "five_hour",
    "seven_day": "weekly",
    "seven_day_opus": "weekly_opus",
    "seven_day_sonnet": "weekly_sonnet",
}
_CLAUDE_OVERAGE_OK = ("allowed", "allowed_warning")
# codex 的 windowDurationMins -> kind；未知时长丢弃。
_CODEX_WINDOW_KINDS = {300: "five_hour", 10080: "weekly"}

_lock = threading.Lock()
_snapshots: dict[str, dict] = {}
_codex_task: asyncio.Task | None = None
_codex_attempted_at: float | None = None


def _now_iso(clock: Callable[[], float] = time.time) -> str:
    return datetime.fromtimestamp(clock(), tz=timezone.utc).isoformat()


def _ts_iso(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _pct(value: Any, scale: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    pct = float(value) * scale
    if pct != pct:  # NaN
        return None
    return round(min(max(pct, 0.0), 100.0), 1)


def _pct_auto(value: Any) -> float | None:
    """Claude 的 utilization 是 0..1；老版本 / 手写数据可能已经是百分数。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return _pct(value, 1.0 if float(value) > 1.5 else 100.0)


def _window(kind: str, used_pct: float | None, resets_at: Any) -> dict | None:
    if used_pct is None:
        return None
    return {"kind": kind, "used_pct": used_pct, "resets_at": _ts_iso(resets_at)}


def _full_window_reset(windows: list[dict]) -> str | None:
    """所有耗尽窗口都重置后额度才回来：取最晚的 reset（未知则 None）。"""
    resets: list[tuple[float, str]] = []
    for window in windows or ():
        if not isinstance(window, dict) or (window.get("used_pct") or 0) < 100:
            continue
        value = window.get("resets_at")
        if not isinstance(value, str) or not value:
            continue
        try:
            epoch = datetime.fromisoformat(
                value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        resets.append((epoch, value))
    return max(resets)[1] if resets else None


# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------


def normalize_claude_rate_limit(
    info: Any, *, status: str | None = None
) -> dict | None:
    """SDK ``RateLimitInfo``（或原始 dict）→ 快照；无可用窗口时 None。"""
    raw = getattr(info, "raw", info)
    if not isinstance(raw, dict):
        raw = {}
    status = status or getattr(info, "status", None) or raw.get("status")
    windows: list[dict] = []
    unified = raw.get("unifiedWindows")
    if isinstance(unified, dict):
        for key, kind in _CLAUDE_WINDOW_KINDS.items():
            entry = unified.get(key)
            if not isinstance(entry, dict):
                continue
            window = _window(
                kind, _pct_auto(entry.get("utilization")),
                entry.get("resetsAt"))
            if window is not None:
                windows.append(window)
    else:
        # 老 CLI：只有 headline 窗口。
        kind = _CLAUDE_WINDOW_KINDS.get(raw.get("rateLimitType") or "")
        if kind:
            window = _window(
                kind, _pct_auto(raw.get("utilization")), raw.get("resetsAt"))
            if window is not None:
                windows.append(window)
    # SDK 的类型化字段兜底（raw 为空时仍有 headline 读数）。
    if not windows:
        kind = _CLAUDE_WINDOW_KINDS.get(
            getattr(info, "rate_limit_type", None) or "")
        utilization = getattr(info, "utilization", None)
        if kind and isinstance(utilization, (int, float)) and utilization <= 1:
            window = _window(
                kind, _pct_auto(utilization),
                getattr(info, "resets_at", None))
            if window is not None:
                windows.append(window)
    overage = getattr(info, "overage_status", None) or raw.get("overageStatus")
    limited = status == "rejected" and overage not in _CLAUDE_OVERAGE_OK
    if not windows and not limited:
        return None
    return {
        "agent": "claude-code",
        "observed_at": _now_iso(),
        "plan": None,
        "limited": limited,
        "windows": windows,
        "resets_at": (
            _ts_iso(getattr(info, "resets_at", None) or raw.get("resetsAt"))
            if limited else None),
    }


def _codex_windows(snapshot: dict) -> list[dict]:
    windows: list[dict] = []
    for slot in ("primary", "secondary"):
        entry = snapshot.get(slot)
        if not isinstance(entry, dict):
            continue
        kind = _CODEX_WINDOW_KINDS.get(entry.get("windowDurationMins"))
        if kind is None or any(w["kind"] == kind for w in windows):
            continue
        window = _window(
            kind, _pct(entry.get("usedPercent"), 1.0), entry.get("resetsAt"))
        if window is not None:
            windows.append(window)
    return windows


def normalize_codex_snapshot(snapshot: Any) -> dict | None:
    """codex ``RateLimitSnapshot`` → 快照；无窗口且未限流时 None。"""
    if not isinstance(snapshot, dict):
        return None
    windows = _codex_windows(snapshot)
    limited = snapshot.get("rateLimitReachedType") is not None
    if not windows and not limited:
        return None
    plan = snapshot.get("planType")
    return {
        "agent": "codex",
        "observed_at": _now_iso(),
        "plan": plan if isinstance(plan, str) and plan else None,
        "limited": limited,
        "windows": windows,
        "resets_at": _full_window_reset(windows) if limited else None,
    }


def pick_codex_snapshot(read_result: Any) -> dict | None:
    """``account/rateLimits/read`` 结果的 codex bucket。"""
    if not isinstance(read_result, dict):
        return None
    by_id = read_result.get("rateLimitsByLimitId")
    if isinstance(by_id, dict) and isinstance(by_id.get("codex"), dict):
        return by_id["codex"]
    snapshot = read_result.get("rateLimits")
    return snapshot if isinstance(snapshot, dict) else None


# ---------------------------------------------------------------------------
# 进程内快照
# ---------------------------------------------------------------------------


def snapshots() -> dict[str, dict]:
    with _lock:
        return {agent: dict(snap) for agent, snap in _snapshots.items()}


def clear(agent: str | None = None) -> None:
    with _lock:
        if agent is None:
            _snapshots.clear()
        else:
            _snapshots.pop(agent, None)


def _record(agent: str, snapshot: dict | None) -> dict | None:
    if snapshot is None:
        return None
    with _lock:
        _snapshots[agent] = dict(snapshot)
    return snapshot


def record_claude(info: Any, *, status: str | None = None) -> dict | None:
    """记录一次 claude 额度读数；任何异常都只告警。"""
    try:
        return _record("claude-code", normalize_claude_rate_limit(
            info, status=status))
    except Exception:  # noqa: BLE001 — 展示数据，never raise
        logger.warning("quota: claude rate-limit capture failed", exc_info=True)
        return None


def record_codex(snapshot: Any, *, push: bool = False) -> dict | None:
    """记录 codex 读数：``push=True`` 是稀疏推送，按 kind 合并。"""
    try:
        fresh = normalize_codex_snapshot(snapshot)
        if fresh is None:
            return None
        if not push:
            return _record("codex", fresh)
        limit_id = snapshot.get("limitId") if isinstance(snapshot, dict) else None
        if limit_id not in (None, "codex"):
            return None
        with _lock:
            prior = _snapshots.get("codex")
        if prior is not None:
            kinds = {w["kind"] for w in fresh["windows"]}
            fresh["windows"] = fresh["windows"] + [
                w for w in prior.get("windows", [])
                if w.get("kind") not in kinds]
            fresh["plan"] = fresh["plan"] or prior.get("plan")
            if not fresh["limited"]:
                fresh["limited"] = any(
                    (w.get("used_pct") or 0) >= 100
                    for w in fresh["windows"])
            if fresh["limited"]:
                fresh["resets_at"] = _full_window_reset(fresh["windows"])
        return _record("codex", fresh)
    except Exception:  # noqa: BLE001 — 展示数据，never raise
        logger.warning("quota: codex rate-limit capture failed", exc_info=True)
        return None


def ensure_codex_fresh(reader: Callable[[], Awaitable[Any]]) -> asyncio.Task | None:
    """额度过期时启动一次 codex 读穿请求（单飞 + 60s 间隔）。

    ``reader`` 返回 ``account/rateLimits/read`` 的结果；完成后写入快照。
    与 Orbital 一样从不等待调用方：pin 菜单打开只触发刷新，新值通过
    ``agent.quota_updated`` 广播回来。必须在事件循环上调用。
    """
    global _codex_task, _codex_attempted_at
    if _codex_task is not None and not _codex_task.done():
        return _codex_task
    now = time.monotonic()
    with _lock:
        snap = _snapshots.get("codex")
    observed = None
    if snap is not None:
        try:
            observed = datetime.fromisoformat(snap["observed_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            observed = None
    if observed is not None and time.time() - observed < CODEX_REFRESH_INTERVAL_S:
        return None
    if (_codex_attempted_at is not None
            and now - _codex_attempted_at < CODEX_REFRESH_INTERVAL_S):
        return None
    _codex_attempted_at = now

    async def _read() -> None:
        try:
            result = await reader()
        except Exception:  # noqa: BLE001 — 展示数据，never raise
            logger.info("quota: codex read unavailable", exc_info=True)
            return
        record_codex(pick_codex_snapshot(result))

    try:
        _codex_task = asyncio.get_running_loop().create_task(
            _read(), name="keeper-codex-quota")
    except RuntimeError:
        return None
    return _codex_task


def reset_for_tests() -> None:
    global _codex_task, _codex_attempted_at
    with _lock:
        _snapshots.clear()
    _codex_task = None
    _codex_attempted_at = None


__all__ = [
    "clear",
    "ensure_codex_fresh",
    "normalize_claude_rate_limit",
    "normalize_codex_snapshot",
    "pick_codex_snapshot",
    "record_claude",
    "record_codex",
    "reset_for_tests",
    "snapshots",
]
