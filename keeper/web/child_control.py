# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""阶段二：Manager 派发的 Worker 子会话——用户接管 / 交还管理。

控制权只存一个事实来源 ``Session.controller``：
- ``manager``：由 Manager 控制（默认）；
- ``user``：用户已接管；
- ``handoff_pending``：用户已交还，等待 Manager 读取介入记录并恢复控制。

生命周期 ``Session.lifecycle_status`` 是子会话监督视图；运行态（WS/status）
仍在 ``WorkerSessionRuntime.status``，两者不互相复制。所有状态都走现有
JSONL ``meta_update``（append-only）；接管/交还事件追加为 ``control_event``，
接管期间的工具/审批事件由 WorkerSessionRuntime 追加为 ``worker_event``。

本模块不启动、不停止、不重启 Worker runtime；状态变更只改元数据并广播。
接管/交还后的 Manager 控制入口见 ``RuntimeRegistry.manager_send_to_child``
与 ``claim_handback_for_manager``；Manager 的异步派发工具仍只创建新子会话。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from keeper.session import Session

logger = logging.getLogger(__name__)

# 事件广播类型：前端 useSessions 刷新 + 子会话控制条更新。
CONTROL_EVENT_TYPE = "child_session.control_changed"


class ChildControlError(RuntimeError):
    """控制权接口的业务错误（路由映射 HTTP 状态）。"""

    def __init__(
        self,
        code: str,
        *,
        status: int = 409,
        detail: str | None = None,
    ) -> None:
        self.code = code
        self.status = int(status)
        self.detail = detail or code
        super().__init__(self.detail)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _iso_to_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _record_ts(record: dict[str, Any]) -> float | None:
    ts = record.get("ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    return None


def _require_worker_child(session: Session) -> None:
    if (
        not getattr(session, "parent_session_id", None)
        or getattr(session, "agent", None) == "manager"
    ):
        raise ChildControlError(
            "not_worker_child",
            status=422,
            detail=(
                "target session is not a Manager-dispatched Worker child session"
            ),
        )


def _require_not_cancelled(session: Session) -> None:
    if session.lifecycle_status == "cancelled":
        raise ChildControlError(
            "session_cancelled",
            status=409,
            detail="cancelled child session cannot change control",
        )


def _state_payload(
    session: Session, *, status: str, already: bool
) -> dict[str, Any]:
    return {
        "status": status,
        "already": already,
        "session_id": session.session_id,
        "parent_session_id": session.parent_session_id,
        "worker": session.agent,
        "controller": session.controller,
        "lifecycle_status": session.lifecycle_status,
        "takeover_started_at": session.takeover_started_at,
        "handed_back_at": session.handed_back_at,
        "last_controller_change_at": session.last_controller_change_at,
    }


def _broadcast(
    ws: Any,
    project_id: str | None,
    event: str,
    session: Session,
    *,
    extra: dict[str, Any] | None = None,
) -> None:
    if ws is None or not project_id:
        return
    payload = {
        "type": CONTROL_EVENT_TYPE,
        "event": event,
        "project_id": project_id,
        "session_id": session.session_id,
        "parent_session_id": session.parent_session_id,
        "worker": session.agent,
        "controller": session.controller,
        "lifecycle_status": session.lifecycle_status,
        "takeover_started_at": session.takeover_started_at,
        "handed_back_at": session.handed_back_at,
        "last_controller_change_at": session.last_controller_change_at,
    }
    if extra:
        payload.update(extra)
    try:
        ws.broadcast(project_id, payload)
    except Exception:  # noqa: BLE001 — broadcast cannot fail the state change
        logger.warning("child control broadcast failed", exc_info=True)


def broadcast_control_change(
    ws: Any,
    project_id: str | None,
    event: str,
    session: Session,
    *,
    extra: dict[str, Any] | None = None,
) -> None:
    """Public event-bridge entry for supervision lifecycle changes (phase 3)."""
    _broadcast(ws, project_id, event, session, extra=extra)


# ---------------------------------------------------------------------------
# Persistence helpers (read raw JSONL records; unknown types are ignored by
# SessionTree / trajectory, so control_event and worker_event are append-only
# audit rows alongside messages.)
# ---------------------------------------------------------------------------


def _read_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
    except OSError:
        return []
    return records


def read_session_records(path: Path) -> list[dict[str, Any]]:
    """Public read-only view of a session's JSONL rows (reused by review)."""
    return _read_records(Path(path))


def latest_control_event(
    session: Session, event: str
) -> dict[str, Any] | None:
    """Latest persisted control_event of one event name (old sessions: None)."""
    return _latest_control_event(session, event)


def _latest_control_event(
    session: Session, event: str
) -> dict[str, Any] | None:
    for record in reversed(_read_records(session.path)):
        if record.get("type") == "control_event" and record.get("event") == event:
            return record
    return None


def _latest_control_index(
    rows: list[dict[str, Any]],
    event: str,
    *,
    before_index: int | None = None,
) -> int | None:
    """Index of the latest control_event of one name (JSONL row order)."""
    stop = len(rows) if before_index is None else before_index
    for index in range(stop - 1, -1, -1):
        record = rows[index]
        if (
            record.get("type") == "control_event"
            and record.get("event") == event
        ):
            return index
    return None


def _build_intervention_record(
    session: Session,
    from_at: str,
    to_at: str,
    *,
    from_ts: float | None = None,
    to_ts: float | None = None,
    rows: list[dict[str, Any]] | None = None,
    start_index: int | None = None,
    end_index: int | None = None,
) -> dict[str, Any]:
    """Collect messages / worker events / approvals / control events in a window.

    When JSONL row indexes are available they are the authoritative boundary:
    rows from ``start_index`` (the takeover control_event) up to but excluding
    ``end_index`` (the handback control_event). Timestamps remain display/audit
    metadata only, because coarse clocks can put events on both sides of a
    handback on the same tick. Legacy records without usable event positions
    fall back to the historical timestamp filter.
    """
    records = rows if rows is not None else _read_records(session.path)
    if start_index is not None or end_index is not None:
        lo = 0 if start_index is None else max(0, start_index)
        hi = len(records) if end_index is None else max(lo, end_index)
        selected = records[lo:hi]
    else:
        start = from_ts if from_ts is not None else _iso_to_ts(from_at)
        end = to_ts if to_ts is not None else _iso_to_ts(to_at)
        if start is None:
            start = float("-inf")
        if end is None:
            end = float("inf")
        selected = [
            record for record in records
            if (ts := _record_ts(record)) is not None
            and start <= ts <= end
            and not (ts >= end and record.get("type") == "control_event")
        ]
    messages: list[dict[str, Any]] = []
    tool_events: list[dict[str, Any]] = []
    approval_events: list[dict[str, Any]] = []
    control_events: list[dict[str, Any]] = []
    for record in selected:
        ts = _record_ts(record)
        if ts is None:
            continue
        kind = record.get("type")
        if kind == "message":
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            entry: dict[str, Any] = {
                "role": message.get("role"),
                "content": message.get("content"),
                "timestamp": _iso(ts),
            }
            for key in ("source", "target", "sub_agent_handle"):
                if message.get(key) is not None:
                    entry[key] = message.get(key)
            messages.append(entry)
        elif kind == "worker_event":
            entry = {
                key: value for key, value in record.items()
                if key not in ("type", "ts")
            }
            entry["timestamp"] = _iso(ts)
            if record.get("event") in ("permission_request", "approval_resolved"):
                approval_events.append(entry)
            else:
                tool_events.append(entry)
        elif kind == "control_event":
            entry = {
                key: value for key, value in record.items()
                if key != "type"
            }
            entry.setdefault("timestamp", _iso(ts))
            control_events.append(entry)
    return {
        "window": {"from": from_at, "to": to_at},
        "messages": messages,
        "tool_events": tool_events,
        "approval_events": approval_events,
        "control_events": control_events,
        "counts": {
            "messages": len(messages),
            "tool_events": len(tool_events),
            "approval_events": len(approval_events),
            "control_events": len(control_events),
        },
    }


def read_handback_record(session: Session) -> dict[str, Any] | None:
    """Manager-readable entry: latest handback event + its intervention record."""
    rows = _read_records(session.path)
    event: dict[str, Any] | None = None
    handback_index: int | None = None
    for index in range(len(rows) - 1, -1, -1):
        record = rows[index]
        if (
            record.get("type") == "control_event"
            and record.get("event") == "handback"
        ):
            event = record
            handback_index = index
            break
    if event is None:
        return None
    window = event.get("window") if isinstance(event.get("window"), dict) else {}
    from_at = window.get("from") or event.get("takeover_started_at")
    to_at = window.get("to") or event.get("handed_back_at")
    if not isinstance(from_at, str) or not isinstance(to_at, str):
        return None
    bounds = event.get("bounds") if isinstance(event.get("bounds"), dict) else {}
    from_ts = bounds.get("from_ts")
    to_ts = bounds.get("to_ts")
    takeover_index = (
        _latest_control_index(rows, "takeover", before_index=handback_index)
        if handback_index is not None else None
    )
    if takeover_index is not None and handback_index is not None:
        record = _build_intervention_record(
            session, from_at, to_at,
            rows=rows,
            start_index=takeover_index,
            end_index=handback_index,
        )
    else:
        record = _build_intervention_record(
            session, from_at, to_at,
            from_ts=from_ts if isinstance(from_ts, (int, float)) else None,
            to_ts=to_ts if isinstance(to_ts, (int, float)) else None,
            rows=rows,
        )
    return {
        "session_id": session.session_id,
        "parent_session_id": session.parent_session_id,
        "worker": session.agent,
        "controller": session.controller,
        "lifecycle_status": session.lifecycle_status,
        "takeover_started_at": session.takeover_started_at,
        "handed_back_at": session.handed_back_at,
        "last_controller_change_at": session.last_controller_change_at,
        "window": record["window"],
        "counts": record["counts"],
        "record": record,
        "event": event,
    }


# ---------------------------------------------------------------------------
# Control operations
# ---------------------------------------------------------------------------


def takeover_child_session(
    session: Session,
    *,
    project_id: str | None = None,
    ws: Any = None,
) -> dict[str, Any]:
    """User takes control of one Manager-dispatched Worker child session.

    Idempotent while already under user control; never restarts/stops the
    Worker runtime or drops its native session.
    """
    _require_worker_child(session)
    _require_not_cancelled(session)
    if session.controller == "user":
        return _state_payload(session, status="already_taken_over", already=True)
    if session.controller == "handoff_pending":
        raise ChildControlError(
            "handoff_pending",
            status=409,
            detail=(
                "child session was handed back; Manager must review the "
                "takeover record before another control change"
            ),
        )
    if session.controller != "manager":
        raise ChildControlError(
            "controller_busy",
            status=409,
            detail=f"current controller is {session.controller!r}",
        )
    now = time.time()
    at = _iso(now)
    session.set_control_state(
        controller="user",
        lifecycle_status="user_takeover",
        takeover_started_at=at,
        handed_back_at=None,
        last_controller_change_at=at,
    )
    session.record_control_event(
        "takeover",
        ts=now,
        at=at,
        controller_from="manager",
        controller_to="user",
        controller="user",
        lifecycle_status="user_takeover",
        takeover_started_at=at,
    )
    _broadcast(ws, project_id, "takeover", session)
    return _state_payload(session, status="taken_over", already=False)


def handback_child_session(
    session: Session,
    *,
    project_id: str | None = None,
    ws: Any = None,
) -> dict[str, Any]:
    """Hand control back to the Manager, persisting the intervention window.

    Does not complete/restart/stop the Worker: if it is still running it keeps
    running; if it already finished, handback does not mark it succeeded.
    """
    _require_worker_child(session)
    if session.controller == "handoff_pending":
        data = read_handback_record(session)
        result = _state_payload(
            session, status="already_handed_back", already=True)
        if data is not None:
            result["window"] = data["window"]
            result["counts"] = data["counts"]
            result["record"] = data["record"]
        return result
    if (
        session.controller == "manager"
        and session.lifecycle_status == "manager_review"
        and session.handed_back_at
    ):
        # Phase 3: automatic review claims control immediately after handback.
        # A repeated handback for the same still-under-review cycle stays
        # idempotent and never appends another event or triggers a review.
        data = read_handback_record(session)
        result = _state_payload(
            session, status="already_handed_back", already=True)
        if data is not None:
            result["window"] = data["window"]
            result["counts"] = data["counts"]
            result["record"] = data["record"]
        return result
    if session.controller != "user":
        raise ChildControlError(
            "controller_not_user",
            status=409,
            detail=(
                f"current controller is {session.controller!r}; "
                "user takeover is required before handback"
            ),
        )
    now = time.time()
    at = _iso(now)
    takeover_at = session.takeover_started_at
    takeover_event = _latest_control_event(session, "takeover")
    from_ts = (
        _record_ts(takeover_event) if takeover_event is not None else None
    )
    if from_ts is None:
        from_ts = _iso_to_ts(takeover_at)
    if takeover_event is not None:
        event_at = takeover_event.get("at")
        if not isinstance(takeover_at, str) and isinstance(event_at, str):
            takeover_at = event_at
    if from_ts is None:
        from_ts = now
        if not isinstance(takeover_at, str):
            takeover_at = at
    if not isinstance(takeover_at, str):
        takeover_at = _iso(from_ts)
    rows = _read_records(session.path)
    takeover_index = _latest_control_index(rows, "takeover")
    if takeover_index is not None:
        record = _build_intervention_record(
            session, takeover_at, at, rows=rows,
            start_index=takeover_index, end_index=None)
    else:
        record = _build_intervention_record(
            session, takeover_at, at, from_ts=from_ts, to_ts=now, rows=rows)
    event = session.record_control_event(
        "handback",
        ts=now,
        at=at,
        controller_from="user",
        controller_to="handoff_pending",
        controller="handoff_pending",
        lifecycle_status="manager_review",
        takeover_started_at=takeover_at,
        handed_back_at=at,
        window={"from": takeover_at, "to": at},
        # Exact numeric bounds for reading the same half-open record later
        # (ISO strings round-trip through microseconds).
        bounds={"from_ts": from_ts, "to_ts": now},
        counts=record["counts"],
    )
    session.set_control_state(
        controller="handoff_pending",
        lifecycle_status="manager_review",
        handed_back_at=at,
        last_controller_change_at=at,
    )
    _broadcast(ws, project_id, "handback", session)
    result = _state_payload(session, status="handed_back", already=False)
    result["window"] = record["window"]
    result["counts"] = record["counts"]
    result["record"] = record
    result["handback_event"] = event
    return result


def claim_handback_for_manager(
    session: Session,
    *,
    project_id: str | None = None,
    ws: Any = None,
) -> dict[str, Any]:
    """Minimal Manager control entry: read the intervention record, then resume.

    This is the guard boundary for "Manager must read the takeover-period
    record before controlling the Worker again". It does not send any message
    or mark the task complete; it only flips ``controller`` to ``manager``
    after reading, keeping ``manager_review`` until the next Worker turn.
    """
    _require_worker_child(session)
    if (
        session.controller == "manager"
        and session.lifecycle_status == "manager_review"
    ):
        data = read_handback_record(session)
        if data is None:
            raise ChildControlError(
                "handback_record_missing",
                status=409,
                detail="no persistent handback event found",
            )
        result = _state_payload(session, status="already_claimed", already=True)
        result["window"] = data["window"]
        result["counts"] = data["counts"]
        result["record"] = data["record"]
        return result
    if session.controller != "handoff_pending":
        raise ChildControlError(
            "not_handoff_pending",
            status=409,
            detail=(
                f"current controller is {session.controller!r}; "
                "expected 'handoff_pending'"
            ),
        )
    data = read_handback_record(session)
    if data is None:
        raise ChildControlError(
            "handback_record_missing",
            status=409,
            detail="no persistent handback event found",
        )
    now = time.time()
    at = _iso(now)
    session.set_control_state(
        controller="manager",
        lifecycle_status="manager_review",
        last_controller_change_at=at,
    )
    session.record_control_event(
        "manager_claim",
        ts=now,
        at=at,
        controller_from="handoff_pending",
        controller_to="manager",
        controller="manager",
        lifecycle_status="manager_review",
        takeover_started_at=session.takeover_started_at,
        handed_back_at=session.handed_back_at,
    )
    _broadcast(ws, project_id, "manager_claim", session)
    result = _state_payload(session, status="claimed", already=False)
    result["window"] = data["window"]
    result["counts"] = data["counts"]
    result["record"] = data["record"]
    return result


# ---------------------------------------------------------------------------
# Send guards
# ---------------------------------------------------------------------------


def assert_user_may_send(session: Session) -> None:
    """User messages are accepted only after the user took control."""
    _require_worker_child(session)
    _require_not_cancelled(session)
    if session.controller == "user":
        return
    if session.controller == "handoff_pending":
        detail = (
            "child session was handed back; waiting for Manager review"
        )
    else:
        detail = (
            "child session is managed by its parent; "
            "take it over before sending"
        )
    raise ChildControlError("not_user_controlled", status=409, detail=detail)


def assert_manager_may_send(session: Session) -> None:
    """Manager control is suspended while the user controls the Worker.

    After handback the Manager must first read the intervention record and
    claim control (``claim_handback_for_manager``); this guard rejects both
    ``user`` and ``handoff_pending`` without restarting the Worker.
    """
    _require_worker_child(session)
    _require_not_cancelled(session)
    if session.controller == "manager":
        return
    if session.controller == "user":
        raise ChildControlError(
            "user_takeover",
            status=409,
            detail="Worker is under user takeover; Manager cannot send new instructions",
        )
    if session.controller == "handoff_pending":
        raise ChildControlError(
            "handback_pending",
            status=409,
            detail=(
                "Worker was handed back; Manager must read the takeover "
                "record and claim control first"
            ),
        )
    raise ChildControlError(
        "controller_busy",
        status=409,
        detail=f"current controller is {session.controller!r}",
    )


__all__ = [
    "CONTROL_EVENT_TYPE",
    "ChildControlError",
    "takeover_child_session",
    "handback_child_session",
    "read_handback_record",
    "claim_handback_for_manager",
    "assert_user_may_send",
    "assert_manager_may_send",
    "read_session_records",
    "latest_control_event",
    "broadcast_control_change",
]
