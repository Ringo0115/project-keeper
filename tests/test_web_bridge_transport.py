# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Batch 2：worker transport 的审批事件 -> SPA payload 映射。"""

from __future__ import annotations

from keeper.transports.base import TransportEvent
from keeper.web.bridge import EventBridge


def test_permission_request_maps_to_approval_request() -> None:
    bridge = EventBridge("proj-1", "sess-1")
    event = TransportEvent(
        event_type="permission_request",
        data={
            "request_id": "req-1",
            "tool_name": "Bash",
            "tool_input": {"command": "echo hi"},
        },
    )

    payloads = bridge.translate_transport(event, source="claude-code")

    assert payloads == [{
        "type": "approval.request",
        "project_id": "proj-1",
        "session_id": "sess-1",
        "what": "Bash",
        "tool_name": "Bash",
        "tool_call_id": "req-1",
        "tool_args": {"command": "echo hi"},
        "detail": "",
        "recent_activity": [],
        "source": "claude-code",
    }]


def test_non_permission_transport_event_is_not_rendered() -> None:
    bridge = EventBridge("proj-1", "sess-1")
    assert bridge.translate_transport(
        TransportEvent(event_type="message", data={"text": "hi"})
    ) == []


def test_user_denial_is_not_marked_auto_denied() -> None:
    bridge = EventBridge("proj-1", "sess-1")
    payload = bridge.approval_resolved_payload("req-1", False, "denied")
    assert payload == {
        "type": "approval.resolved",
        "project_id": "proj-1",
        "session_id": "sess-1",
        "tool_call_id": "req-1",
        "resolution": "denied",
    }


def test_timeout_and_interrupt_are_marked_auto_denied() -> None:
    bridge = EventBridge("proj-1", "sess-1")
    for reason in ("timeout", "interrupted", "cancelled"):
        payload = bridge.approval_resolved_payload("req-1", False, reason)
        assert payload["resolution"] == "denied"
        assert payload["auto_denied"] is True


def test_approval_is_not_auto_denied() -> None:
    bridge = EventBridge("proj-1", "sess-1")
    payload = bridge.approval_resolved_payload("req-1", True, "approved")
    assert payload["resolution"] == "approved"
    assert "auto_denied" not in payload
