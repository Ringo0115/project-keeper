"""Translate keeper agent events into the WebSocket payloads the Orbital SPA
expects.

The frontend's ``WebSocketEvent`` union lives in ``web/src/types.ts``; field
names and the event categories mirror Orbital's
``daemon_v2/activity_translator.py`` so the copied components render keeper
events without changes.
"""

from __future__ import annotations

import time
import uuid


def _timestamp(ts: float | None = None) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(ts or time.time()).isoformat(timespec="seconds")


def _preview(text: str, max_chars: int = 500, max_lines: int = 12) -> str:
    lines = (text or "").splitlines()
    if len(lines) > max_lines:
        lines = [*lines[:max_lines], "…"]
    preview = "\n".join(lines)
    if len(preview) > max_chars:
        preview = preview[:max_chars] + "…"
    return preview


class EventBridge:
    """One bridge per session; ``seq`` follows Orbital's stream_delta counter."""

    def __init__(self, project_id: str, session_id: str) -> None:
        self.project_id = project_id
        self.session_id = session_id
        self._seq = 0

    def translate(self, event) -> list[dict]:
        data = event.to_dict() if hasattr(event, "to_dict") else dict(event)
        kind = data.get("type")
        ts = data.get("ts")

        if kind == "user_message":
            return [{
                "type": "chat.user_message",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "content": data.get("text", ""),
                "nonce": data.get("nonce"),
                "timestamp": _timestamp(ts),
            }]

        if kind == "assistant_text":
            self._seq += 1
            return [{
                "type": "chat.stream_delta",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "text": data.get("text", ""),
                "source": "management",
                "is_final": False,
                "seq": self._seq,
            }]

        if kind == "final_answer":
            self._seq = 0
            return [{
                "type": "chat.stream_delta",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "text": data.get("text", ""),
                "source": "management",
                "is_final": True,
                "seq": self._seq,
            }]

        if kind == "tool_call":
            call_id = data.get("call_id") or ""
            name = data.get("name") or ""
            return [{
                "type": "agent.activity",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "id": call_id or uuid.uuid4().hex,
                "category": "tool_use",
                "description": name,
                "tool_name": name,
                "arguments": data.get("args") or {},
                "tool_call_id": call_id,
                "source": "management",
                "timestamp": _timestamp(ts),
            }]

        if kind == "tool_result":
            call_id = data.get("call_id") or ""
            return [{
                "type": "agent.activity",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "id": f"{call_id}-result" if call_id else uuid.uuid4().hex,
                "category": "tool_result",
                "description": "Tool result received",
                "tool_name": call_id,
                "tool_call_id": call_id,
                "result_preview": _preview(data.get("output") or ""),
                "is_error": not data.get("ok", True),
                "source": "management",
                "timestamp": _timestamp(ts),
            }]

        if kind == "approval_request":
            return [{
                "type": "approval.request",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "tool_call_id": data.get("call_id"),
                "tool_name": data.get("tool"),
                "tool_args": {},
                "what": data.get("summary") or data.get("tool") or "tool",
                "recent_activity": [],
                "source": "management",
            }]

        if kind == "approval_result":
            return [{
                "type": "approval.resolved",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "tool_call_id": data.get("call_id"),
                "resolution": "approved" if data.get("approved") else "denied",
            }]

        if kind == "error":
            return [{
                "type": "agent.status",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "status": "error",
                "reason": data.get("message"),
            }]

        # session_start / step_start / compaction_* / task are not rendered
        # as chat rows by the ported components.
        return []