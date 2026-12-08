# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Runtime-marker constants used by the Anthropic adapter.

Copied verbatim from upstream agent_os/agent/context.py: only the two
constants anthropic_adapter imports are carried over.
"""

# Frame for the per-call runtime block so the model reads it as an injected
# runtime note rather than something the user typed (backlog #38).
_RUNTIME_MARKER = "[runtime]"
_RUNTIME_SEP = "\n\n"