# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""会话状态栏的纯折叠逻辑（移植自 deepseek-harness 的 session-stats /
token-meter）。

设计口径（不要"顺手优化"）：

- 只认 ``step_end`` 计步，不认渲染出来的 assistant 消息。``step_end`` 由
  ``AgentLoop`` 在 ``finally`` 里写一次，因此失败、取消、截断的步都计数。
- 轮数在 ``step_end`` 的 turn 变化时 +1；没有闭合步的轮不计数。
- token 四个桶互不重叠；同一 ``(turn, step)`` 的新样本替换旧样本；
  ``retry_started`` 清空该步旧样本。推理 token 已包含在 output 里，不重复加。
- 上下文分子只用提示词侧（input + cache read + cache write），输出不计；
  分母是模型窗口。``projectedTokens`` 在最近一次 usage 样本上加上 surface
  的增量，压缩事件立即扣减，所以压缩后百分比会马上下降。
- 所有数值非负；加载坏数据不能让 UI 崩。

这个模块不 import ``keeper.compaction``（compaction 反向 import
``keeper.session``），需要估算时由 ``session.py`` 在方法内延迟 import。
"""

from __future__ import annotations

import math
from typing import Any

STATE_VERSION = 1

# 折叠状态的标量整数字段。``seq`` 单独处理。
_COUNTER_FIELDS = (
    "turns",
    "steps",
    "llmMs",
    "toolMs",
    "ttftMs",
    "ttftSteps",
    "decodeMs",
    "decodeTokens",
    "uncachedInputTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "outputTokens",
    "surfaceTokens",
    "systemTokens",
    "toolsTokens",
    "messageTokens",
    "turnSeq",
)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonneg(value: Any) -> int | None:
    """把外部数字收成非负整数；非法值返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            return None
        return int(value)
    return None


def _nonneg_or_zero(value: Any) -> int:
    parsed = _nonneg(value)
    return parsed if parsed is not None else 0


def initial_state() -> dict[str, Any]:
    """空会话的折叠状态；所有字段都是纯 JSON。"""
    return {
        "stateVersion": STATE_VERSION,
        "seq": 0,
        "turns": 0,
        "steps": 0,
        "llmMs": 0,
        "toolMs": 0,
        "ttftMs": 0,
        "ttftSteps": 0,
        "decodeMs": 0,
        "decodeTokens": 0,
        "uncachedInputTokens": 0,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 0,
        "outputTokens": 0,
        "contextWindow": None,
        "pressureTokens": None,
        "surfaceTokens": 0,
        "sampledSurfaceTokens": None,
        "lastTurn": None,
        "lastStep": None,
        "lastUsageKey": None,
        "lastUsageBuckets": None,
        "pendingCalls": {},
        "openStep": None,
        "baseline": False,
        "systemTokens": 0,
        "toolsTokens": 0,
        "messageTokens": 0,
        "turnSeq": 0,
    }


def normalize_usage(usage: Any) -> dict[str, int] | None:
    """把一个 provider usage 归一成四个互不重叠的桶。

    - Anthropic：``input_tokens`` 是未命中缓存的输入，``cache_read_input_tokens``
      与 ``cache_creation_input_tokens`` 分开；keeper 的 ``_usage_dict`` 已把
      三者合成 ``prompt_tokens``，可以直接反推。
    - OpenAI/DeepSeek：``prompt_tokens`` 含缓存；缓存读看
      ``prompt_tokens_details.cached_tokens`` 或
      ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens``；缓存写通常
      没有上报，记 0。
    - 输出用 ``completion_tokens``（Anthropic 的 ``output_tokens`` 已被
      ``_usage_dict`` 映射成它）。推理 token 已包含在输出里。
    """
    if not isinstance(usage, dict):
        return None

    prompt = _nonneg(usage.get("prompt_tokens"))
    output = _nonneg(usage.get("completion_tokens"))
    if output is None:
        output = _nonneg(usage.get("output_tokens"))

    cache_read = _nonneg(usage.get("cache_read_tokens")) or 0
    cache_write = _nonneg(usage.get("cache_write_tokens")) or 0

    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = _nonneg(details.get("cached_tokens"))
        if cached is not None:
            cache_read = max(cache_read, cached)

    cache_hit = _nonneg(usage.get("prompt_cache_hit_tokens"))
    cache_miss = _nonneg(usage.get("prompt_cache_miss_tokens"))
    if cache_hit is not None:
        cache_read = max(cache_read, cache_hit)

    if prompt is None:
        if cache_miss is None and output is None:
            return None
        prompt = (cache_miss or 0) + cache_read + cache_write

    if cache_miss is not None:
        uncached = cache_miss
    else:
        uncached = max(0, prompt - cache_read - cache_write)

    if output is None:
        output = 0

    return {
        "uncachedInputTokens": max(0, uncached),
        "cacheReadTokens": max(0, cache_read),
        "cacheWriteTokens": max(0, cache_write),
        "outputTokens": max(0, output),
    }


def _buckets_from_event(event: dict) -> dict[str, int]:
    return {
        "uncachedInputTokens": _nonneg_or_zero(event.get("uncachedInputTokens")),
        "cacheReadTokens": _nonneg_or_zero(event.get("cacheReadTokens")),
        "cacheWriteTokens": _nonneg_or_zero(event.get("cacheWriteTokens")),
        "outputTokens": _nonneg_or_zero(event.get("outputTokens")),
    }


def _buckets_equal(left: dict | None, right: dict | None) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    return all(left.get(key) == right.get(key) for key in (
        "uncachedInputTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "outputTokens",
    ))


def _add_replacing(
    state: dict,
    previous: dict | None,
    next_buckets: dict,
) -> None:
    for key in (
        "uncachedInputTokens",
        "cacheReadTokens",
        "cacheWriteTokens",
        "outputTokens",
    ):
        total = int(state.get(key, 0)) - int((previous or {}).get(key, 0)) + int(next_buckets[key])
        state[key] = max(0, total)


def _usage_key(turn: Any, step: Any) -> list[int] | None:
    if _is_int(turn) and _is_int(step):
        return [turn, step]
    return None


def _same_key(left: Any, right: Any) -> bool:
    return (
        isinstance(left, list)
        and isinstance(right, list)
        and len(left) == 2
        and len(right) == 2
        and left[0] == right[0]
        and left[1] == right[1]
    )


def _call_key(raw: Any) -> str | None:
    """模型生成的 tool call id；空值/非字符串不参与配对。

    Python 的 dict 本身没有原型链污染问题，但这里仍然按"自有键"的语义
    处理：只有非空字符串才作为 pending 的键。
    """
    if not isinstance(raw, str):
        return None
    return raw or None


def fold(state: dict, seq: int, event: dict) -> dict:
    """把一条事件折叠进状态；返回新状态（纯 JSON、O(1) 大小）。

    ``seq`` 必须单调递增；小于等于当前 seq 的重复事件原样返回，从而保证
    同一段日志重放两次不会重复计数。
    """
    if not _is_int(seq) or seq <= 0:
        return state
    if seq <= int(state.get("seq", 0)):
        return state
    if not isinstance(event, dict):
        return state

    kind = event.get("type")
    # 浅拷贝：嵌套的 pendingCalls 在修改时单独重建，保持调用方的 state 不变。
    next_state = dict(state)
    next_state["seq"] = seq

    if kind == "turn_start":
        turn = _nonneg(event.get("turn"))
        if turn is not None:
            next_state["turnSeq"] = turn
        return next_state

    if kind == "turn_end":
        # 取消/失败的轮里没落地的工具结果不能把计时带到下一轮。
        next_state["pendingCalls"] = {}
        next_state["openStep"] = None
        return next_state

    if kind == "step_start":
        turn = _nonneg(event.get("turn"))
        step = _nonneg(event.get("step"))
        if turn is not None and step is not None:
            next_state["openStep"] = {"turn": turn, "step": step}
        return next_state

    if kind == "step_end":
        turn = _nonneg(event.get("turn"))
        step = _nonneg(event.get("step"))
        if turn is None or step is None:
            return next_state

        last_turn = next_state.get("lastTurn")
        last_step = next_state.get("lastStep")
        if (
            _is_int(last_turn)
            and _is_int(last_step)
            and (turn, step) <= (last_turn, last_step)
        ):
            # 重复的 step_end（例如异常路径又写了一次）不能重复计步。
            return next_state

        if last_turn != turn:
            next_state["turns"] = int(next_state.get("turns", 0)) + 1
        next_state["steps"] = int(next_state.get("steps", 0)) + 1
        next_state["lastTurn"] = turn
        next_state["lastStep"] = step
        next_state["openStep"] = None

        llm_ms = _nonneg(event.get("llmMs"))
        if llm_ms is not None:
            next_state["llmMs"] = int(next_state.get("llmMs", 0)) + llm_ms

        ttft_ms = _nonneg(event.get("ttftMs"))
        if ttft_ms is not None:
            next_state["ttftMs"] = int(next_state.get("ttftMs", 0)) + ttft_ms
            next_state["ttftSteps"] = int(next_state.get("ttftSteps", 0)) + 1

        decode_ms = _nonneg(event.get("decodeMs"))
        usage_key = _usage_key(turn, step)
        output_tokens = None
        if usage_key is not None and _same_key(next_state.get("lastUsageKey"), usage_key):
            buckets = next_state.get("lastUsageBuckets")
            if isinstance(buckets, dict):
                output_tokens = _nonneg(buckets.get("outputTokens"))
        if decode_ms is not None and output_tokens is not None:
            next_state["decodeMs"] = int(next_state.get("decodeMs", 0)) + decode_ms
            next_state["decodeTokens"] = int(next_state.get("decodeTokens", 0)) + output_tokens
        return next_state

    if kind == "usage":
        turn = _nonneg(event.get("turn"))
        step = _nonneg(event.get("step"))
        usage_key = _usage_key(turn, step)
        if usage_key is None:
            return next_state

        buckets = _buckets_from_event(event)
        previous = None
        if _same_key(next_state.get("lastUsageKey"), usage_key):
            candidate = next_state.get("lastUsageBuckets")
            if isinstance(candidate, dict):
                previous = candidate

        if previous is not None and _buckets_equal(previous, buckets):
            # 参考实现：四桶相等时保持原状态（避免无意义的重渲染），这里
            # 只推进 seq。
            return next_state

        _add_replacing(next_state, previous, buckets)
        next_state["lastUsageKey"] = usage_key
        next_state["lastUsageBuckets"] = buckets
        next_state["pressureTokens"] = (
            buckets["uncachedInputTokens"]
            + buckets["cacheReadTokens"]
            + buckets["cacheWriteTokens"]
        )
        sampled = _nonneg(event.get("sampledSurfaceTokens"))
        next_state["sampledSurfaceTokens"] = (
            sampled if sampled is not None else int(next_state.get("surfaceTokens", 0))
        )
        return next_state

    if kind == "retry_started":
        turn = _nonneg(event.get("turn"))
        step = _nonneg(event.get("step"))
        usage_key = _usage_key(turn, step)
        if usage_key is not None and _same_key(next_state.get("lastUsageKey"), usage_key):
            next_state["lastUsageKey"] = None
            next_state["lastUsageBuckets"] = None
        return next_state

    if kind == "tool_call":
        key = _call_key(event.get("callId"))
        at = event.get("at")
        if key is not None and isinstance(at, (int, float)) and not isinstance(at, bool):
            pending = dict(next_state.get("pendingCalls") or {})
            pending[key] = float(at)
            next_state["pendingCalls"] = pending
        return next_state

    if kind == "tool_result":
        key = _call_key(event.get("callId"))
        at = event.get("at")
        pending = next_state.get("pendingCalls")
        if (
            key is not None
            and isinstance(at, (int, float))
            and not isinstance(at, bool)
            and isinstance(pending, dict)
            and key in pending
        ):
            dispatched = pending.get(key)
            if isinstance(dispatched, (int, float)):
                delta_ms = max(0, int((float(at) - float(dispatched)) * 1000))
                next_state["toolMs"] = int(next_state.get("toolMs", 0)) + delta_ms
            remaining = {k: v for k, v in pending.items() if k != key}
            next_state["pendingCalls"] = remaining
        return next_state

    if kind == "surface_baseline":
        tokens = _nonneg(event.get("tokens"))
        if tokens is not None:
            next_state["surfaceTokens"] = tokens
        system_tokens = _nonneg(event.get("systemTokens"))
        tools_tokens = _nonneg(event.get("toolsTokens"))
        message_tokens = _nonneg(event.get("messageTokens"))
        if system_tokens is not None:
            next_state["systemTokens"] = system_tokens
        if tools_tokens is not None:
            next_state["toolsTokens"] = tools_tokens
        if message_tokens is not None:
            next_state["messageTokens"] = message_tokens
        next_state["baseline"] = True
        return next_state

    if kind in ("surface_append", "surface_replace", "surface_context_delta"):
        if kind == "surface_append":
            delta = _nonneg(event.get("tokens"))
        else:
            raw_delta = event.get("deltaTokens")
            if not isinstance(raw_delta, int) or isinstance(raw_delta, bool):
                return next_state
            delta = raw_delta
        if delta is None:
            return next_state
        next_state["surfaceTokens"] = max(0, int(next_state.get("surfaceTokens", 0)) + delta)
        next_state["messageTokens"] = max(0, int(next_state.get("messageTokens", 0)) + delta)
        return next_state

    if kind == "context_window":
        tokens = _nonneg(event.get("tokens"))
        if tokens is not None and tokens > 0:
            next_state["contextWindow"] = tokens
        return next_state

    return next_state


def view(state: dict) -> dict[str, Any]:
    """给客户端的完成值；客户端只做格式化，不再做领域折叠。"""
    pressure = _nonneg(state.get("pressureTokens"))
    sampled = _nonneg(state.get("sampledSurfaceTokens"))
    projected = None
    if pressure is not None and sampled is not None:
        projected = max(0, pressure + int(state.get("surfaceTokens", 0)) - sampled)

    context: dict[str, int] = {}
    if pressure is not None:
        context["pressureTokens"] = pressure
    if projected is not None:
        context["projectedTokens"] = projected
    window = _nonneg(state.get("contextWindow"))
    if window is not None and window > 0:
        context["contextWindow"] = window

    return {
        "revision": int(state.get("seq", 0)),
        "turns": _nonneg_or_zero(state.get("turns")),
        "steps": _nonneg_or_zero(state.get("steps")),
        "llmMs": _nonneg_or_zero(state.get("llmMs")),
        "toolMs": _nonneg_or_zero(state.get("toolMs")),
        "ttftMs": _nonneg_or_zero(state.get("ttftMs")),
        "ttftSteps": _nonneg_or_zero(state.get("ttftSteps")),
        "decodeMs": _nonneg_or_zero(state.get("decodeMs")),
        "decodeTokens": _nonneg_or_zero(state.get("decodeTokens")),
        "usage": {
            "uncachedInputTokens": _nonneg_or_zero(state.get("uncachedInputTokens")),
            "cacheReadTokens": _nonneg_or_zero(state.get("cacheReadTokens")),
            "cacheWriteTokens": _nonneg_or_zero(state.get("cacheWriteTokens")),
            "outputTokens": _nonneg_or_zero(state.get("outputTokens")),
        },
        "context": context,
        "breakdown": {
            "systemTokens": _nonneg_or_zero(state.get("systemTokens")),
            "toolsTokens": _nonneg_or_zero(state.get("toolsTokens")),
            "messageTokens": _nonneg_or_zero(state.get("messageTokens")),
        },
    }


def empty_view() -> dict[str, Any]:
    return view(initial_state())


def _valid_buckets(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    return all(
        _is_int(value.get(key)) and value[key] >= 0
        for key in (
            "uncachedInputTokens",
            "cacheReadTokens",
            "cacheWriteTokens",
            "outputTokens",
        )
    )


def validate_state(raw: Any) -> dict[str, Any] | None:
    """校验持久化的 checkpoint；坏数据返回 None，让调用方从事件重建。"""
    if not isinstance(raw, dict):
        return None
    if raw.get("stateVersion") != STATE_VERSION:
        return None
    if not _is_int(raw.get("seq")) or raw["seq"] < 0:
        return None

    state = initial_state()
    state["seq"] = raw["seq"]
    for key in _COUNTER_FIELDS:
        value = raw.get(key)
        if not _is_int(value) or value < 0:
            return None
        state[key] = value

    for key in ("contextWindow",):
        value = raw.get(key)
        if value is not None and (not _is_int(value) or value <= 0):
            return None
        state[key] = value

    for key in ("pressureTokens", "sampledSurfaceTokens", "lastTurn", "lastStep"):
        value = raw.get(key)
        if value is not None and (not _is_int(value) or value < 0):
            return None
        state[key] = value

    usage_key = raw.get("lastUsageKey")
    if usage_key is not None and not (
        isinstance(usage_key, list)
        and len(usage_key) == 2
        and all(_is_int(part) and part >= 0 for part in usage_key)
    ):
        return None
    state["lastUsageKey"] = usage_key

    buckets = raw.get("lastUsageBuckets")
    if buckets is not None and not _valid_buckets(buckets):
        return None
    state["lastUsageBuckets"] = buckets

    pending = raw.get("pendingCalls", {})
    if not isinstance(pending, dict):
        return None
    for key, value in pending.items():
        if not isinstance(key, str) or not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        if not math.isfinite(float(value)) or float(value) < 0:
            return None
    state["pendingCalls"] = {str(k): float(v) for k, v in pending.items()}

    open_step = raw.get("openStep")
    if open_step is not None:
        if not isinstance(open_step, dict):
            return None
        turn = open_step.get("turn")
        step = open_step.get("step")
        if not (_is_int(turn) and turn >= 0 and _is_int(step) and step >= 0):
            return None
    state["openStep"] = open_step

    baseline = raw.get("baseline", False)
    if not isinstance(baseline, bool):
        return None
    state["baseline"] = baseline
    return state
