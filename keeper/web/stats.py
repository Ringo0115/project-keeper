# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read a session's persisted status-bar projection without loading messages.

The web endpoint is used for sessions no live ``SessionRuntime`` owns (the
history pane, a restarted desktop shell). It applies the same checkpoint +
event replay as ``Session.load`` but never opens an append handle and never
touches the message list.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from keeper.session_stats import fold, initial_state, validate_state, view
from keeper.web.history import resolve_session_path


def read_session_stats(root: Path, session_id: str | None = None) -> dict[str, Any] | None:
    """Return the finished projection for *session_id*, or None when absent."""
    path = resolve_session_path(root, session_id)
    if path is None:
        return None

    state = initial_state()
    last_event_seq = 0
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
                kind = record.get("type")
                if kind == "stat_state":
                    candidate = validate_state(record.get("state"))
                    if (
                        candidate is not None
                        and candidate["seq"] <= last_event_seq
                        and candidate["seq"] >= state["seq"]
                    ):
                        state = candidate
                elif kind == "stat_event":
                    seq = record.get("seq")
                    event = record.get("event")
                    if isinstance(seq, int) and not isinstance(seq, bool):
                        last_event_seq = max(last_event_seq, seq)
                    if (
                        isinstance(seq, int)
                        and not isinstance(seq, bool)
                        and seq > state["seq"]
                        and isinstance(event, dict)
                    ):
                        state = fold(state, seq, event)
    except OSError:
        return None

    return {"session_id": path.stem, **view(state)}
