# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Known model context windows (tokens), used as a runtime fallback.

D-037 put ``context_window`` on the credential card, but a card that predates
that field (or one where the user just picked a model and left the field
blank) still fell back to 65536 even for a 1M model. This module carries a
small curated table plus family rules so using a known model resolves to its
real window without the user typing it again. Unknown models return ``None``
and callers keep their existing env / default behaviour.
"""

from __future__ import annotations

import re

_ONE_M = 1_000_000
_ONE_M_BIN = 1_048_576
_128K = 128_000
_200K = 200_000
_256K = 256_000
_262K = 262_144
_272K = 272_000
_500K = 500_000
_922K = 922_000
_TWO_M = 2_000_000

# Exact ids win over family rules. Lower-case, vendor prefix already removed.
_EXACT: dict[str, int] = {
    # DeepSeek (D-037: deepseek-v4.1-flash is a 1M model)
    "deepseek-chat": _128K,
    "deepseek-reasoner": _128K,
    "deepseek-v3.2": 131_072,
    "deepseek-v4-flash": _ONE_M,
    "deepseek-v4-pro": _ONE_M,
    "deepseek-v4.1-flash": _ONE_M,
    # Anthropic
    "claude-fable-5": _ONE_M,
    "claude-fable-5-1": _ONE_M,
    "claude-fable-5-2": _ONE_M,
    "claude-opus-5": _ONE_M,
    "claude-opus-5-5": _ONE_M,
    "claude-sonnet-5": _ONE_M,
    "claude-sonnet-5-5": _ONE_M,
    "claude-haiku-5-5": _ONE_M,
    "claude-opus-4-6": _ONE_M,
    "claude-opus-4-7": _ONE_M,
    "claude-opus-4-8": _ONE_M,
    "claude-sonnet-4-6": _ONE_M,
    "claude-opus-4-5": _200K,
    "claude-sonnet-4-5": _200K,
    "claude-haiku-4-5": _200K,
    "claude-opus-4-1": _200K,
    "claude-sonnet-4": _200K,
    "claude-opus-4": _200K,
    # OpenAI
    "gpt-6.2-sol": _922K,
    "gpt-6.2-astra": _922K,
    "gpt-6.1-sol": _922K,
    "gpt-6.1-terra": _922K,
    "gpt-6-astra": _922K,
    "gpt-6-sol": _922K,
    "gpt-6-luna": _922K,
    "gpt-5.6-sol": _922K,
    "gpt-5.6-terra": _922K,
    "gpt-5.6-luna": _922K,
    "gpt-5.5": _922K,
    "gpt-5.5-pro": _922K,
    "gpt-5.4": _922K,
    "gpt-5.4-pro": _922K,
    "gpt-5.4-mini": _272K,
    "gpt-5.4-nano": _272K,
    "gpt-5.3-codex": _272K,
    "gpt-5.2": _272K,
    "gpt-5.1": _272K,
    "gpt-5": _272K,
    "gpt-5-mini": _272K,
    "gpt-5-nano": _272K,
    "gpt-4.1": 1_047_576,
    "gpt-4o": _128K,
    "gpt-4o-mini": _128K,
    "o1": _200K,
    "o3": _200K,
    "o3-mini": _200K,
    "o4-mini": _200K,
    # Kimi / Moonshot
    "kimi-k3": _ONE_M_BIN,
    "kimi-k3.1-pro": _ONE_M_BIN,
    "kimi-k3.1-pro-highspeed": _ONE_M_BIN,
    "kimi-k2.5": _262K,
    "kimi-k2.6": _262K,
    "kimi-k2.7-code": _262K,
    "kimi-k2-turbo-preview": _262K,
    "kimi-k2-instruct": 131_072,
    "moonshot-v1-128k": 131_072,
    "moonshot-v1-32k": 32_768,
    # GLM / Zhipu
    "glm-5.3": _ONE_M,
    "glm-5.3-flash": _ONE_M,
    "glm-5.3-flashx": _ONE_M,
    "glm-5.2": _ONE_M,
    "glm-5.1": _200K,
    "glm-5": _200K,
    "glm-5-turbo": _200K,
    "glm-5v-turbo": _200K,
    "glm-4.7": _200K,
    "glm-4.7-flash": _200K,
    "glm-4.7-flashx": _200K,
    "glm-4.6": _200K,
    "glm-4.6v": _128K,
    "glm-4.6v-flash": _128K,
    "glm-4.5": 131_072,
    "glm-4.5-air": _128K,
    "glm-4.5-flash": _128K,
    "glm-4.5v": 64_000,
    # Qwen
    "qwen3.8-max": _ONE_M,
    "qwen3.8-flash": _ONE_M,
    "qwen3.8-plus": _ONE_M,
    "qwen3.7-plus": _ONE_M,
    "qwen3.7-max": _262K,
    "qwen3.6-plus": _262K,
    "qwen3.5-plus": _ONE_M,
    "qwen3.5-flash": _ONE_M,
    "qwen3.5-max": _262K,
    "qwen-plus": _ONE_M,
    "qwen-flash": _ONE_M,
    "qwen-turbo": 131_072,
    "qwen-max": 32_768,
    "qwen3-max": _262K,
    "qwen3-coder-plus": _ONE_M,
    "qwen3-coder-flash": _ONE_M,
    # MiniMax / StepFun / Xiaomi / others
    "minimax-m3": _ONE_M,
    "minimax-m3.1-flash": _ONE_M,
    "minimax-m2.7": 196_608,
    "minimax-m2.5": 196_608,
    "step-3.5-flash": _262K,
    "mimo-v2.6-flash": _ONE_M_BIN,
    "mimo-v2.6-pro": _ONE_M_BIN,
    "mimo-v2.5": _ONE_M,
    "mimo-v2.5-pro": _ONE_M_BIN,
    "big-pickle": 160_000,
    "laguna-s-2.1-free": _256K,
    "nemotron-3-ultra-free": _ONE_M,
    "nemotron-3.5-lightning-free": _262K,
    # xAI
    "grok-4.1-fast-reasoning": _TWO_M,
    "grok-4.1-fast-non-reasoning": _TWO_M,
    "grok-4.1-fast": _TWO_M,
    "grok-4.20": _TWO_M,
    "grok-4.3": _ONE_M,
    "grok-4.5": _500K,
    "grok-4.6": _500K,
    "grok-4.7": _500K,
    "grok-4": _256K,
    "grok-3": 131_072,
    "grok-code-fast-1": _256K,
    # Mistral
    "mistral-large-latest": _ONE_M_BIN,
    "mistral-medium-latest": _262K,
    "mistral-small-latest": _262K,
    "magistral-medium-latest": _128K,
    "magistral-small-latest": _128K,
    "codestral-latest": _256K,
    "devstral-small-latest": _256K,
    "devstral-2-25-12": _128K,
    # Hunyuan
    "hy4-preview": _ONE_M,
    "hy3": 192_000,
    # Groq / Together
    "openai/gpt-oss-20b": 131_072,
    "openai/gpt-oss-120b": 131_072,
    "llama-3.1-8b-instant": 131_072,
    "llama-3.3-70b-versatile": 131_072,
    "llama-3.3-70b-instruct-turbo": 131_072,
    "llama-4-scout-17b-16-instruct": _128K,
    "meta-llama/llama-4-scout-17b-16e-instruct": 131_072,
    "qwen/qwen3-32b": 131_072,
    "moonshotai/kimi-k2-instruct-0905": _262K,
    "qwen/qwen3.5-397b-a17b": _262K,
    "deepseek-r1-distill-llama-70b": _128K,
}

# Ordered family rules used after exact matches.
_RULES: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"^claude-(fable-5|opus-5|sonnet-5|haiku-5)"), _ONE_M),
    (re.compile(r"^claude-opus-4-[6-9]"), _ONE_M),
    (re.compile(r"^claude-(opus|sonnet|haiku)-4"), _200K),
    (re.compile(r"^claude-(opus|sonnet|haiku)-(3|3\.5|3\.7)"), _200K),
    (re.compile(r"^gpt-6(\.|-|$)"), _922K),
    (re.compile(r"^gpt-5\.(5|6)"), _922K),
    (re.compile(r"^gpt-5\.4-(mini|nano)"), _272K),
    (re.compile(r"^gpt-5\.4"), _922K),
    (re.compile(r"^gpt-5"), _272K),
    (re.compile(r"^gemini-(2\.5|3)"), _ONE_M_BIN),
    (re.compile(r"^gemini-"), _ONE_M),
    (re.compile(r"^deepseek-v4"), _ONE_M),
    (re.compile(r"^kimi-k3"), _ONE_M_BIN),
    (re.compile(r"^kimi-k2"), _262K),
    (re.compile(r"^minimax-m3"), _ONE_M),
    (re.compile(r"^minimax-m2"), 196_608),
    (re.compile(r"^glm-5\.(2|3)"), _ONE_M),
    (re.compile(r"^glm-(5|4\.[67])"), _200K),
    (re.compile(r"^mimo-v2\.6"), _ONE_M_BIN),
    (re.compile(r"^mimo-v2"), _ONE_M),
    (re.compile(r"^nemotron-3-ultra"), _ONE_M),
    (re.compile(r"^grok-4\.1-fast|^grok-4\.20"), _TWO_M),
    (re.compile(r"^grok-4\.3"), _ONE_M),
    (re.compile(r"^grok-4\.(5|6|7)"), _500K),
    (re.compile(r"^grok-4"), _256K),
    (re.compile(r"^grok-3"), 131_072),
    (re.compile(r"^mistral-large"), _ONE_M_BIN),
    (re.compile(r"^mistral-(medium|small)"), _262K),
    (re.compile(r"^(codestral|devstral-small)"), _256K),
    (re.compile(r"^devstral-2"), _128K),
    (re.compile(r"^hy4"), _ONE_M),
    (re.compile(r"^hy3"), 192_000),
    (re.compile(r"^qwen3\.8"), _ONE_M),
    (re.compile(r"^qwen3\.7-(plus|flash)"), _ONE_M),
    (re.compile(r"^qwen3\.5-397b"), _262K),
    (re.compile(r"^qwen3\.(5|6)-(plus|flash|coder)"), _ONE_M),
    (re.compile(r"^qwen3\.(5|6)-max"), _262K),
    (re.compile(r"^qwen3-max"), _262K),
    (re.compile(r"^(qwen-plus|qwen-flash|qwen3-coder)"), _ONE_M),
    (re.compile(r"^(llama|meta-llama)"), _128K),
    (re.compile(r"gpt-oss"), _128K),
)


def normalize_model_name(model: str | None) -> str:
    """Lower-case id without a vendor prefix (``google/gemini-4-neon``)."""
    name = (model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return name


def infer_context_window(model: str | None) -> int | None:
    """Known context window for ``model``, or ``None`` when unknown."""
    full = (model or "").strip().lower()
    name = normalize_model_name(model)
    if not name:
        return None
    for candidate in (full, name):
        if candidate.endswith("[1m]") or candidate.endswith(":1m") or candidate.endswith("-1m"):
            return _ONE_M
    exact = _EXACT.get(full) if full in _EXACT else _EXACT.get(name)
    if exact is not None:
        return exact
    for pattern, window in _RULES:
        if pattern.search(name):
            return window
    return None
