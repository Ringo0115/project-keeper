# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Translate keeper agent events into the WebSocket payloads the keeper SPA
expects.

The frontend's ``WebSocketEvent`` union lives in ``web/src/types.ts``; field
names and the event categories mirror keeper's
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
    """One bridge per session; ``seq`` follows keeper's stream_delta counter."""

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

        if kind == "assistant_text_delta":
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

        if kind == "assistant_text":
            # 流式模式下增量已经到过前端；整段文本只给 CLI/任务等消费者。
            if data.get("streamed"):
                return []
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
                # 前端把增量累加在 live buffer 里，最终帧只需要收尾；
                # 未流式（无增量）时仍整段下发，老路径不受影响。
                "text": "" if data.get("streamed") else data.get("text", ""),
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
                "tool_args": data.get("tool_args") or {},
                "detail": data.get("detail") or "",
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

    # ---------- worker transport events ----------

    def translate_transport(self, event, *, source: str = "sub_agent") -> list[dict]:
        """Translate a worker ``TransportEvent`` into SPA payloads.

        Batch 2 covers the approval handshake (``permission_request`` ->
        ``approval.request``); Batch 5 extends this for sub-agent streaming
        events. ``source`` is the worker slug the SPA shows on the card.
        """
        if getattr(event, "event_type", None) != "permission_request":
            return []
        data = getattr(event, "data", None) or {}
        request_id = data.get("request_id") or ""
        tool_name = data.get("tool_name") or ""
        return [{
            "type": "approval.request",
            "project_id": self.project_id,
            "session_id": self.session_id,
            "what": tool_name or "tool",
            "tool_name": tool_name,
            "tool_call_id": request_id,
            "tool_args": data.get("tool_input") or {},
            "detail": data.get("detail") or "",
            "recent_activity": [],
            "source": source,
        }]

    def approval_resolved_payload(
        self, request_id: str, approved: bool, reason: str = ""
    ) -> dict:
        """WS payload for a transport approval that resolved without a click."""
        payload = {
            "type": "approval.resolved",
            "project_id": self.project_id,
            "session_id": self.session_id,
            "tool_call_id": request_id,
            "resolution": "approved" if approved else "denied",
        }
        if not approved and reason in ("timeout", "interrupted", "cancelled"):
            payload["auto_denied"] = True
        return payload

    def translate_worker_event(
        self, event, *, source: str, seq: int = 0
    ) -> list[dict]:
        """Translate one worker ``TransportEvent`` into SPA payloads.

        Orbital's wire shapes (spec 100 / 195), so the copied ``ChatView``
        renders without changes:

        - 思考 → ``chat.stream_delta``（``worker: true``，只带
          ``reasoning_content``）；
        - 工具调用 / 结果 → ``agent.activity``（``category:
          "agent_output"`` + ``worker_event``），旧前端会直接丢弃；
        - 审批 → ``approval.request``（``source`` 是 worker slug）；
        - 错误 → ``agent.status``。

        Worker 的可见文字不走这里：一个回合结束时以
        ``chat.sub_agent_message`` 发一条完整消息（见
        :meth:`sub_agent_message_payload`），与 Orbital 一致。
        """
        kind = getattr(event, "event_type", None)
        data = getattr(event, "data", None) or {}
        ts = data.get("timestamp")
        if kind == "thinking":
            text = data.get("text") or getattr(event, "raw_text", "")
            if not text:
                return []
            return [{
                "type": "chat.stream_delta",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "text": "",
                "reasoning_content": text,
                "source": source,
                "is_final": False,
                "worker": True,
            }]
        if kind == "tool_use":
            tool_id = data.get("tool_id") or data.get("tool_call_id") or ""
            name = data.get("tool_name") or "tool"
            return [{
                "type": "agent.activity",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "id": tool_id or uuid.uuid4().hex,
                "category": "agent_output",
                "worker_event": "tool_call",
                "description": f"Using {name}",
                "tool_name": name,
                "arguments": data.get("tool_input") or {},
                "tool_call_id": tool_id,
                "source": source,
                "timestamp": _timestamp(ts),
            }]
        if kind == "tool_result":
            tool_id = data.get("tool_call_id") or ""
            return [{
                "type": "agent.activity",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "id": f"{tool_id}-result" if tool_id else uuid.uuid4().hex,
                "category": "agent_output",
                "worker_event": "tool_result",
                "description": "Tool result received",
                "tool_name": data.get("tool_name") or tool_id,
                "tool_call_id": tool_id,
                "result_preview": _preview(data.get("content") or ""),
                "is_error": bool(data.get("is_error", False)),
                "source": source,
                "timestamp": _timestamp(ts),
            }]
        if kind == "permission_request":
            return self.translate_transport(event, source=source)
        if kind == "error":
            return [{
                "type": "agent.status",
                "project_id": self.project_id,
                "session_id": self.session_id,
                "status": "error",
                "reason": data.get("error") or getattr(event, "raw_text", ""),
                "source": source,
            }]
        # message / turn_complete / thread_started / status / session_created
        # 由 runtime 的回合边界与生命周期广播处理。
        return []

    def sub_agent_message_payload(
        self,
        content: str,
        *,
        source: str,
        dispatch_id: str | None = None,
        initiator: str | None = None,
    ) -> dict:
        """One assistant reply from a worker, as the chat bubble event."""
        payload = {
            "type": "chat.sub_agent_message",
            "project_id": self.project_id,
            "session_id": self.session_id,
            "content": content,
            "source": source,
            "timestamp": _timestamp(),
        }
        if dispatch_id:
            payload["dispatch_id"] = dispatch_id
        if initiator:
            payload["initiator"] = initiator
        return payload

    def sub_agent_lifecycle_payload(
        self,
        kind: str,
        *,
        source: str,
        dispatch_id: str | None = None,
        initiator: str | None = None,
        **fields,
    ) -> dict:
        """``sub_agent.dispatched`` / completed / error / stopped / … ."""
        payload = {
            "type": kind,
            "project_id": self.project_id,
            "session_id": self.session_id,
            "handle": source,
        }
        if dispatch_id:
            payload["dispatch_id"] = dispatch_id
        if initiator:
            payload["initiator"] = initiator
        payload.update({key: value for key, value in fields.items()
                        if value is not None})
        return payload