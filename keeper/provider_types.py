# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared response types for the LLM provider layer.

Owned by Component C. Imported by Component A.
"""

# Copied verbatim from upstream agent_os/agent/providers/types.py: only
# TokenUsage and StreamChunk are carried over (the minimal set that
# anthropic_adapter imports).

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass
class StreamChunk:
    text: str = ""
    tool_calls_delta: list = field(default_factory=list)
    is_final: bool = False
    usage: TokenUsage | None = None
    reasoning_content: str = ""
    # The provider's own finish/stop reason, normalized to OpenAI vocabulary
    # where the adapter knows the mapping ("stop"/"length"/"tool_calls"/...).
    # None on delta chunks and for providers that never report one.
    finish_reason: str | None = None
    # Provider-native fields to persist on the assembled assistant message
    # (merged into ``raw_message`` by StreamAccumulator.finalize). The OpenAI
    # Responses path carries its encrypted reasoning items here, on the final
    # chunk only. None everywhere else.
    raw_extra: dict | None = None