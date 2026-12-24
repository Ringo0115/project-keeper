# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""阶段三：handback 后 Manager 自动复核（最小可解释验收闭环）。

控制权事实仍由 ``child_control`` 持有：本模块只负责在 handback 持久化之后
读取 handback 记录、claim 恢复 Manager 控制、构造复核上下文、得到一个
明确的复核结果，并按结果验收 / 继续 / 最多一次重试 / 阻塞。

复核结果只有一个结构 ``ManagerReviewResult``，落盘为追加式
``control_event(event="manager_review")``；不新增第二份 intervention log。
所有状态可从 child session JSONL 恢复读取，旧 session 没有该事件时为空。
"""

from __future__ import annotations

import json
import ntpath
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from keeper.session import Session
from keeper.web import child_control

REVIEW_EVENT = "manager_review"
REVIEW_DECISIONS = ("accept", "continue", "retry", "blocked")
REVIEW_TRIGGERS = ("handback", "followup")
MAX_AUTO_RETRIES = 1
# Automatic continue is also bounded per handback cycle. Retry has its own
# child-session-wide limit; continue is a separate instruction loop and must
# terminate in blocked rather than auto-sending forever.
MAX_AUTO_CONTINUES = 1

# 非可恢复失败：这些理由不会触发自动重试。
NON_RETRYABLE_KINDS = frozenset({
    "cancelled_by_user",
    "approval_denied",
    "permission_denied",
    "non_retryable_input",
    "approval_pending",
    "environment_dependency_missing",
    "unknown",
})

_PERMISSION_RE = re.compile(
    r"permission denied|access denied|not permitted|forbidden|unauthori[sz]ed|"
    r"sandbox_denied|denied by policy|permission mode|policy denied",
    re.IGNORECASE,
)
_INPUT_RE = re.compile(
    r"invalid (argument|input|option|parameter|request)|missing required|"
    r"unknown (option|argument|tool)|schema validation|usage error|"
    r"bad request|type error|value error|jsondecodeerror",
    re.IGNORECASE,
)
_CANCEL_RE = re.compile(
    r"stopped by user|cancelled by user|canceled by user|user cancel|"
    r"was stopped before completing|aborted by user",
    re.IGNORECASE,
)
_DENY_RE = re.compile(
    r"approval denied|permission denied|denied by user|user denied|"
    r"\bdenied\b",
    re.IGNORECASE,
)
# Only match a runner at the executable position, never a mention in e.g.
# `echo "pytest 2 passed"`. Codex displays PowerShell as a quoted wrapper.
_EXECUTABLE_RE = re.compile(r'''(?:"([^"]+)"|'([^']+)'|([^\s'"]+))(?:\s+|$)''')
_POWERSHELL_ARGS_RE = re.compile(
    r"(?:-(?:NoLogo|NoProfile|NonInteractive)\s+)*-(?:Command|c)\s+(.+)",
    re.IGNORECASE,
)
_TEST_CMD_RE = re.compile(
    r"(?:(?:python(?:\d+(?:\.\d+)?)?|py)\s+-m\s+(?:pytest|unittest)|"
    r"pytest|py\.test|unittest|vitest|jest|mocha|rspec|ctest|tox|nox|run[_-]?tests?|"
    r"(?:cargo|go|make|yarn|pnpm|npm(?:\s+run)?)\s+test)(?=\s|$)",
    re.IGNORECASE,
)
_TEST_FAIL_RE = re.compile(
    r"\b[1-9]\d*\s+failed\b|\b[1-9]\d*\s+errors?\b|\bFAILED\b|\bERRORS?\b|"
    r"AssertionError|Traceback \(most recent call last\)|"
    r"\bno tests ran\b|\bcommand not found\b|\bexit code [1-9]\d*\b|"
    r"\b0\s+(?:passed|passing|tests?\s+(?:passed|ran))\b|\bran 0 tests?\b",
    re.IGNORECASE,
)
_TEST_PASS_RE = re.compile(
    r"\b[1-9]\d*\s+(?:passed|passing)\b|\btests?\s+passed\b|"
    r"^OK\s*$|\btest result:\s*ok\b",
    re.IGNORECASE | re.MULTILINE,
)
# 明确的解释器/可执行文件缺失等环境问题：不可恢复，不应原样重试。
_ENV_MISSING_RE = re.compile(
    r"commandnotfoundexception|command not found|"
    r"is not recognized as (?:an )?(?:internal or external command|the name of a cmdlet)|"
    r"无法将[^\n]{0,60}?识别为|不是内部或外部命令|"
    r"\b(?:python(?:\.exe)?|node|npm|npx|bash|sh|zsh|cmd|powershell|codex|claude)\b"
    r"[^\n]{0,40}?\b(?:not found|not recognized|does not exist)\b|"
    r"\b(?:executable|interpreter|command)\b[^\n]{0,40}?\b(?:not found|missing)\b|"
    r"no such file or directory[^\n]{0,80}?\b(?:python(?:\.exe)?|node|bash|sh|cmd|codex|claude)\b|"
    r"\b(?:python(?:\.exe)?|node|bash|sh|cmd|codex|claude)\b[^\n]{0,80}?"
    r"no such file or directory|找不到[^\n]{0,20}?(?:python|命令|程序|解释器)",
    re.IGNORECASE,
)
# 确实可恢复的临时失败（连接/超时/服务暂时不可用）或失败的测试运行。
_RECOVERABLE_RE = re.compile(
    r"temporar(?:y|ily)|connection (?:reset|refused|aborted|closed|dropped|error)|"
    r"timed? ?out|timeout|econnreset|econnrefused|etimedout|epipe|"
    r"socket hang up|network (?:error|unreachable|is unreachable)|"
    r"service unavailable|bad gateway|gateway timeout|rate[ -]?limit|overloaded|"
    r"try again|暂时|超时|连接(?:重置|失败|中断)|网络(?:错误|不可达)",
    re.IGNORECASE,
)
_TEST_FAILURE_SIGNAL_RE = re.compile(
    r"\b[1-9]\d*\s+(?:failed|errors?)\b|\bAssertionError\b|^FAILED\s+\S+::",
    re.IGNORECASE | re.MULTILINE,
)
_FAILED_TOOL_STATUSES = frozenset({
    "failed", "failure", "error", "errored", "declined", "cancelled",
    "canceled", "interrupted", "timeout", "timed_out", "killed", "aborted",
})


def _exit_code_of(value: Any) -> int | None:
    """Structured exit code from a real transport (None when absent/old)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _status_of(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text[:64] if text else None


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


def _ts(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _clip(value: Any, limit: int = 2000) -> str:
    text = value if isinstance(value, str) else str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return str(content)


@dataclass
class ManagerReviewResult:
    """Single Manager review decision shape (persisted verbatim as fields)."""

    decision: str
    reason: str
    summary: str = ""
    retryable: bool = False
    retry_count: int = 0
    reviewed_at: str = ""
    next_instruction: str | None = None
    handback_at: str | None = None
    trigger: str = "handback"
    followup_of_ts: float | None = None
    manager_session_id: str | None = None
    worker: str | None = None
    # Audit-only fields (phase 4): which reviewer strategy produced this
    # decision, whether an LLM was asked, and which locked model was requested.
    # Old review events lack these keys; readers default them safely.
    review_source: str = "deterministic"
    requested_model: str | None = None
    llm_called: bool = False
    # Index into this event's usable_verification, not an LLM-supplied ID.
    verification_index: int | None = None

    def event_fields(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "summary": self.summary,
            "retryable": bool(self.retryable),
            "retry_count": int(self.retry_count),
            "reviewed_at": self.reviewed_at,
            "next_instruction": self.next_instruction,
            "handback_at": self.handback_at,
            "trigger": self.trigger,
            "followup_of_ts": self.followup_of_ts,
            "manager_session_id": self.manager_session_id,
            "worker": self.worker,
            "review_source": self.review_source,
            "requested_model": self.requested_model,
            "llm_called": bool(self.llm_called),
            "verification_index": self.verification_index,
        }


# ---------------------------------------------------------------------------
# Persisted review events (single source of truth; no parallel memory state)
# ---------------------------------------------------------------------------


def review_events(session: Session) -> list[dict[str, Any]]:
    return [
        record
        for record in child_control.read_session_records(session.path)
        if record.get("type") == "control_event"
        and record.get("event") == REVIEW_EVENT
    ]


def latest_review_event(session: Session) -> dict[str, Any] | None:
    events = review_events(session)
    return events[-1] if events else None


def latest_review_from_path(path: Path) -> dict[str, Any] | None:
    """Read the latest manager_review event directly from a session JSONL."""
    try:
        rows = child_control.read_session_records(Path(path))
    except Exception:  # noqa: BLE001 — read-only UI/listing helper
        return None
    latest = None
    for row in rows:
        if (
            row.get("type") == "control_event"
            and row.get("event") == REVIEW_EVENT
        ):
            latest = row
    return latest


def latest_review_summary_from_path(path: Path) -> dict[str, Any] | None:
    event = latest_review_from_path(path)
    if event is None:
        return None
    return review_summary(event)


def review_summary(event: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(event, dict):
        return None
    return {
        "decision": event.get("decision"),
        "reason": event.get("reason"),
        "summary": event.get("summary"),
        "retryable": bool(event.get("retryable", False)),
        "retry_count": int(event.get("retry_count") or 0),
        "reviewed_at": event.get("reviewed_at") or event.get("at"),
        "next_instruction": event.get("next_instruction"),
        "handback_at": event.get("handback_at"),
        "trigger": event.get("trigger") or "handback",
        "review_source": event.get("review_source") or "deterministic",
        "requested_model": event.get("requested_model"),
        "llm_called": bool(event.get("llm_called", False)),
    }


def auto_retry_count(session: Session) -> int:
    """Cumulative automatic retries evidenced by persisted review events."""
    return sum(
        1 for event in review_events(session)
        if event.get("decision") == "retry"
    )


def _latest_handback_row_index(rows: list[dict[str, Any]]) -> int | None:
    for row_index in range(len(rows) - 1, -1, -1):
        row = rows[row_index]
        if (
            row.get("type") == "control_event"
            and row.get("event") == "handback"
        ):
            return row_index
    return None


def _rows_auto_continue_count(rows: list[dict[str, Any]]) -> int:
    """Continues in the current handback cycle, computed from JSONL order.

    A new handback control_event starts a new intervention/review cycle. The
    count is derived from persisted manager_review rows after that boundary,
    so no extra state or counter needs to be stored.
    """
    start = _latest_handback_row_index(rows)
    scoped = rows[(start + 1):] if start is not None else rows
    return sum(
        1 for row in scoped
        if row.get("type") == "control_event"
        and row.get("event") == REVIEW_EVENT
        and row.get("decision") == "continue"
    )


def auto_continue_count(session: Session) -> int:
    """Current-cycle automatic continues computed from persisted review rows."""
    return _rows_auto_continue_count(
        child_control.read_session_records(session.path))


def _same_review_token(
    record: dict[str, Any],
    *,
    handback_at: str | None,
    followup_of_ts: float | None,
) -> bool:
    if handback_at is not None and record.get("handback_at") != handback_at:
        return False
    stored_followup = _ts(record.get("followup_of_ts"))
    if followup_of_ts is None:
        return stored_followup is None
    return (
        stored_followup is not None
        and abs(stored_followup - followup_of_ts) <= 1e-6
    )


def review_marker_exists(
    session: Session,
    event: str,
    *,
    handback_at: str | None,
    followup_of_ts: float | None = None,
) -> bool:
    """True when a deferred/aborted audit row already exists for this token."""
    for record in child_control.read_session_records(session.path):
        if (
            record.get("type") != "control_event"
            or record.get("event") != event
        ):
            continue
        if _same_review_token(
            record,
            handback_at=handback_at,
            followup_of_ts=followup_of_ts,
        ):
            return True
    return False


def review_for_handback(session: Session, handback_at: str) -> dict[str, Any] | None:
    for event in reversed(review_events(session)):
        if (
            (event.get("trigger") or "handback") == "handback"
            and event.get("handback_at") == handback_at
        ):
            return event
    return None


def review_for_followup(
    session: Session, followup_of_ts: float
) -> dict[str, Any] | None:
    for event in reversed(review_events(session)):
        stored = _ts(event.get("followup_of_ts"))
        if stored is not None and abs(stored - followup_of_ts) <= 1e-6:
            return event
    return None


def active_followup_review(session: Session) -> dict[str, Any] | None:
    """Latest continue/retry review if it still owns an active auto loop.

    The review decision must belong to the current handback cycle, no later
    takeover/handback/claim may have superseded it, it must not already have a
    follow-up review, and lifecycle must still be an active supervisable state
    (not blocked/succeeded/cancelled after e.g. a send failure).
    """
    if not getattr(session, "parent_session_id", None):
        return None
    if getattr(session, "controller", "manager") != "manager":
        return None
    if getattr(session, "lifecycle_status", "") not in (
        "running", "manager_review", "awaiting_approval",
    ):
        return None
    rows = child_control.read_session_records(session.path)
    latest: dict[str, Any] | None = None
    latest_index: int | None = None
    for row_index, row in enumerate(rows):
        if (
            row.get("type") == "control_event"
            and row.get("event") == REVIEW_EVENT
        ):
            latest = row
            latest_index = row_index
    if latest is None or latest_index is None:
        return None
    if latest.get("decision") not in ("continue", "retry"):
        return None
    handback_index = _latest_handback_row_index(rows)
    if handback_index is not None and latest_index < handback_index:
        return None
    latest_handback_at = latest.get("handback_at")
    current_handback_at = getattr(session, "handed_back_at", None)
    if (
        latest_handback_at
        and current_handback_at
        and latest_handback_at != current_handback_at
    ):
        return None
    for row in rows[latest_index + 1:]:
        if (
            row.get("type") == "control_event"
            and row.get("event") in ("takeover", "handback", "manager_claim")
        ):
            return None
    latest_ts = _ts(latest.get("ts"))
    if latest_ts is None:
        return None
    if review_for_followup(session, latest_ts) is not None:
        return None
    return latest


def should_followup_review_on_turn_end(session: Session) -> bool:
    """True when a Worker turn end must lead to another Manager review.

    Used by ``WorkerSessionRuntime._finish_turn``. Two cases:
    - the latest review decision was ``continue``/``retry`` and it still owns
      an active automatic loop for the current handback cycle;
    - the child is still in ``manager_review`` under Manager control for the
      current handback (e.g. the first review was deferred because the Worker
      was still running), so a finished turn re-opens the pending review.
    """
    if not getattr(session, "parent_session_id", None):
        return False
    if getattr(session, "controller", "manager") != "manager":
        return False
    rows = child_control.read_session_records(session.path)
    latest = None
    latest_index: int | None = None
    for row_index, row in enumerate(rows):
        if (
            row.get("type") == "control_event"
            and row.get("event") == REVIEW_EVENT
        ):
            latest = row
            latest_index = row_index
    latest_ts = _ts(latest.get("ts")) if latest is not None else None
    if (
        latest is not None
        and latest_index is not None
        and latest.get("decision") in ("continue", "retry")
    ):
        # Old continue/retry decisions from a previous handback cycle, later
        # control changes, or a blocked lifecycle must not re-open that loop.
        # If it is still active, this turn belongs to it. Otherwise fall
        # through: a new handback may have deferred its own first review while
        # the turn was running.
        if active_followup_review(session) is not None:
            return True
    # Deferred / aborted first review for the current handback. Accept/block
    # move lifecycle out of manager_review. Require an actual deferred/aborted
    # review marker for this cycle so a phase-2 manual claim + direct Manager
    # send keeps its historical running -> succeeded transition.
    if session.lifecycle_status == "manager_review" and session.handed_back_at:
        handback_at = session.handed_back_at
        if review_for_handback(session, handback_at) is not None:
            return False
        handback_index = _latest_handback_row_index(rows)
        for row_index, record in enumerate(rows):
            if handback_index is not None and row_index < handback_index:
                continue
            if record.get("type") != "control_event":
                continue
            if record.get("event") not in (
                "manager_review_deferred", "manager_review_aborted",
            ):
                continue
            if record.get("handback_at") == handback_at:
                return True
        return False
    return False


def _review_history(session: Session) -> dict[str, Any]:
    rows = child_control.read_session_records(session.path)
    events = [
        row for row in rows
        if row.get("type") == "control_event"
        and row.get("event") == REVIEW_EVENT
    ]
    latest = events[-1] if events else None
    return {
        "count": len(events),
        "auto_retries": sum(1 for e in events if e.get("decision") == "retry"),
        "auto_continues": _rows_auto_continue_count(rows),
        "latest": review_summary(latest),
        "latest_ts": _ts(latest.get("ts")) if latest else None,
    }


# ---------------------------------------------------------------------------
# Review context (reuses session JSONL + phase 2 handback record)
# ---------------------------------------------------------------------------


def _marker_kind(content: str) -> str:
    lower = content.lower()
    if "stopped by user" in lower or "was stopped before completing" in lower:
        return "cancelled_by_user"
    if "stopped with error" in lower or "could not start" in lower:
        _marker_error_text = content.split(":", 1)[1].strip() if ":" in content else content
        return _classify_error_text(_marker_error_text)
    if "completed." in lower:
        return "completed"
    return "other"


def _classify_error_text(text: str, *, test_command: bool = False) -> str:
    if _ENV_MISSING_RE.search(text):
        return "environment_dependency_missing"
    if _PERMISSION_RE.search(text):
        return "permission_denied"
    if _DENY_RE.search(text) and ("approval" in text.lower() or "denied" in text.lower()):
        return "approval_denied"
    if _CANCEL_RE.search(text):
        return "cancelled_by_user"
    if _INPUT_RE.search(text):
        return "non_retryable_input"
    if _RECOVERABLE_RE.search(text) or (
        test_command and _TEST_FAILURE_SIGNAL_RE.search(text)
    ):
        return "recoverable"
    # Neither an exit code nor the word "failed" establishes retryability.
    return "unknown"


def _classify_tool_error(entry: dict[str, Any]) -> str:
    return _classify_error_text(
        entry["content"], test_command=_is_test_command(entry["tool_name"], entry["command"])
    )


def _tool_input_text(tool_input: Any) -> str:
    if isinstance(tool_input, str):
        return tool_input
    if isinstance(tool_input, dict):
        for key in ("command", "cmd", "script", "query"):
            value = tool_input.get(key)
            if isinstance(value, str) and value.strip():
                return value
        try:
            return json.dumps(tool_input, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(tool_input)
    return str(tool_input or "")


def _split_program(script: str) -> tuple[str, str]:
    script = script.removeprefix("&").lstrip()
    match = _EXECUTABLE_RE.match(script)
    if not match:
        return "", ""
    path = next(group for group in match.groups() if group)
    return ntpath.basename(path).lower().removesuffix(".exe"), script[match.end():]


def _is_test_command(tool_name: str, command: str) -> bool:
    script = (command or tool_name).strip().replace(r'\"', '"')
    if any(c in script for c in (";", "|", "\n", "\r", "`", "$", ">", "<")):
        return False
    program, args = _split_program(script)
    if program in ("powershell", "pwsh"):
        wrapper = _POWERSHELL_ARGS_RE.fullmatch(args)
        if not wrapper:
            return False
        script = wrapper[1].strip()
        if script[:1] in ("'", '"') and script.endswith(script[0]):
            script = script[1:-1].strip()
        program, args = _split_program(script)
    return "&" not in script[1:] and bool(_TEST_CMD_RE.match(f"{program} {args}"))


def _is_test_evidence(
    tool_name: str, command: str, content: str
) -> bool:
    """True only for a test-command result with an explicit passing signal.

    Absence of a failure word is not enough: a command that never ran tests
    (or exited early / collected nothing) must not become acceptance evidence.
    The caller still rejects ``is_error=True`` results before calling this.
    """
    if not _is_test_command(tool_name, command):
        return False
    if _TEST_FAIL_RE.search(content):
        return False
    return bool(_TEST_PASS_RE.search(content))


def build_review_context(
    session: Session,
    handback_data: dict[str, Any],
    *,
    runtime: Any = None,
    trigger: str = "handback",
    followup_of_ts: float | None = None,
) -> dict[str, Any]:
    """Assemble the Manager-facing review context from persisted facts only.

    The handback intervention window is reused verbatim from phase 2; additional
    execution evidence is derived from the existing child JSONL rows
    (messages / worker_event), never from a second log.
    """
    rows = child_control.read_session_records(session.path)
    message_rows: list[dict[str, Any]] = []
    pending_uses: dict[str, dict[str, Any]] = {}
    tool_results: list[dict[str, Any]] = []
    approval_resolved: list[dict[str, Any]] = []
    permission_requests: list[dict[str, Any]] = []

    for row_index, row in enumerate(rows):
        kind = row.get("type")
        ts = _ts(row.get("ts"))
        if kind == "message":
            message = row.get("message")
            if isinstance(message, dict):
                message_rows.append({
                    "role": message.get("role"),
                    "content": message.get("content"),
                    "ts": ts,
                    "row_index": row_index,
                })
        elif kind == "worker_event":
            event = row.get("event")
            if event == "tool_use":
                key = str(row.get("tool_call_id") or "")
                if key:
                    pending_uses[key] = {
                        "tool_input": row.get("tool_input") or {},
                        "ts": ts,
                        "row_index": row_index,
                    }
            elif event == "tool_result":
                # Pair in log order. A future use, a consumed ID or merely a
                # matching tool name must never supply the command for a pass.
                key = str(row.get("tool_call_id") or "")
                tool_results.append({
                    "event": "tool_result",
                    "tool_name": row.get("tool_name") or "",
                    "tool_call_id": key,
                    "use": pending_uses.pop(key, None),
                    "content": _content_text(row.get("content")),
                    "is_error": bool(row.get("is_error", False)),
                    "exit_code": _exit_code_of(row.get("exit_code")),
                    "status": _status_of(row.get("status")),
                    "controller": row.get("controller"),
                    "ts": ts,
                    "row_index": row_index,
                })
            elif event == "permission_request":
                permission_requests.append({
                    "event": "permission_request",
                    "request_id": row.get("request_id") or "",
                    "tool_name": row.get("tool_name") or "",
                    "tool_input": row.get("tool_input") or {},
                    "detail": row.get("detail") or "",
                    "ts": ts,
                    "row_index": row_index,
                })
            elif event == "approval_resolved":
                approval_resolved.append({
                    "event": "approval_resolved",
                    "permission_id": row.get("permission_id") or "",
                    "approved": bool(row.get("approved", False)),
                    "reason": row.get("reason") or "",
                    "ts": ts,
                    "row_index": row_index,
                })

    original_task: str | None = None
    original_task_ts: float | None = None
    original_task_index: int | None = None
    for message in message_rows:
        if message.get("role") == "user":
            content = _content_text(message.get("content")).strip()
            if content:
                original_task = content
                original_task_ts = message.get("ts")
                original_task_index = message.get("row_index")
                break

    # Handback intervention window (phase 2 record, reused as-is).
    record = handback_data.get("record") if isinstance(handback_data, dict) else {}
    record = record if isinstance(record, dict) else {}
    window_messages = record.get("messages") or []
    user_followups: list[dict[str, Any]] = []
    last_user_followup_ts: float | None = None
    for message in window_messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = _content_text(message.get("content")).strip()
        if not content:
            continue
        ts = _iso_to_ts(message.get("timestamp"))
        user_followups.append({"content": _clip(content), "timestamp": message.get("timestamp")})
        if ts is not None and (last_user_followup_ts is None or ts > last_user_followup_ts):
            last_user_followup_ts = ts
    last_user_instruction = (
        _content_text(user_followups[-1].get("content")).strip()
        if user_followups else None
    )

    # Bind review evidence to the current execution window: never accept a
    # stale test pass from an earlier task/retry/follow-up cycle.
    latest_review_ts: float | None = None
    latest_review_index: int | None = None
    latest_continue_retry_ts: float | None = None
    latest_continue_retry_index: int | None = None
    latest_handback_index: int | None = None
    latest_handback_takeover_index: int | None = None
    current_takeover_index: int | None = None
    for row_index, row in enumerate(rows):
        if row.get("type") == "control_event":
            event = row.get("event")
            if event == "takeover":
                current_takeover_index = row_index
            elif event == "handback":
                latest_handback_index = row_index
                latest_handback_takeover_index = current_takeover_index
        if (
            row.get("type") != "control_event"
            or row.get("event") != REVIEW_EVENT
        ):
            continue
        event_ts = _ts(row.get("ts"))
        latest_review_ts = event_ts
        latest_review_index = row_index
        if row.get("decision") in ("continue", "retry"):
            latest_continue_retry_ts = event_ts
            latest_continue_retry_index = row_index

    followup_anchor_index: int | None = None
    if last_user_followup_ts is not None:
        for message in message_rows:
            if (
                message.get("role") == "user"
                and message.get("ts") is not None
                and abs(message["ts"] - last_user_followup_ts) <= 1e-6
            ):
                followup_anchor_index = message.get("row_index")

    if trigger == "followup":
        if (
            isinstance(followup_of_ts, (int, float))
            and not isinstance(followup_of_ts, bool)
        ):
            window_from = float(followup_of_ts)
            window_start_index = None
            for row_index, row in enumerate(rows):
                if (
                    row.get("type") == "control_event"
                    and row.get("event") == REVIEW_EVENT
                ):
                    row_ts = _ts(row.get("ts"))
                    if (
                        row_ts is not None
                        and abs(row_ts - window_from) <= 1e-6
                    ):
                        window_start_index = row_index
        else:
            window_from = latest_review_ts
            window_start_index = latest_review_index
        if window_from is None:
            window_from = (
                last_user_followup_ts
                if last_user_followup_ts is not None
                else original_task_ts
            )
            window_start_index = (
                followup_anchor_index
                if followup_anchor_index is not None
                else original_task_index
            )
        # The continue/retry decision is the instruction boundary for this
        # follow-up turn. Prefer the latest review row (JSONL order) so clock
        # granularity can never pull in evidence from before that decision.
        if latest_review_index is not None and (
            window_start_index is None
            or latest_review_index > window_start_index
        ):
            window_start_index = latest_review_index
            latest_rev_ts = _ts(rows[latest_review_index].get("ts"))
            if latest_rev_ts is not None:
                window_from = latest_rev_ts
        window_to: float | None = None
    else:
        if last_user_followup_ts is not None:
            window_from = last_user_followup_ts
            window_start_index = followup_anchor_index
        elif latest_continue_retry_ts is not None:
            window_from = latest_continue_retry_ts
            window_start_index = latest_continue_retry_index
        else:
            window_from = original_task_ts
            window_start_index = original_task_index
        # Handback does not stop a still-running Worker; if review is deferred
        # until the turn completes, that final execution is part of the work
        # being handed back. Only the lower bound (current instruction/review
        # cycle) scopes evidence; rows present at review time are the upper
        # bound.
        window_to = None

        # A prior manager_review has already consumed the evidence before it.
        # Never let a later handback review reuse that old test pass. A
        # takeover after the prior review is also a cycle boundary when it does
        # not discard fresh message/tool evidence from the current cycle.
        cycle_bound_index: int | None = None
        if (
            latest_handback_index is not None
            and latest_review_index is not None
            and latest_review_index < latest_handback_index
        ):
            cycle_bound_index = latest_review_index
            takeover_index = latest_handback_takeover_index
            if (
                takeover_index is not None
                and takeover_index > latest_review_index
                and not any(
                    row.get("type") in ("message", "worker_event")
                    for row in rows[latest_review_index + 1:takeover_index]
                )
            ):
                cycle_bound_index = takeover_index
        if cycle_bound_index is not None and (
            window_start_index is None
            or cycle_bound_index > window_start_index
        ):
            window_start_index = cycle_bound_index
            bound_ts = _ts(rows[cycle_bound_index].get("ts"))
            if bound_ts is not None:
                window_from = bound_ts

    def _in_window(ts: float | None, row_index: int | None = None) -> bool:
        # JSONL row order is authoritative when both sides have an index.
        # Timestamps on coarse clocks (e.g. Windows ~1ms) can collide across
        # the instruction boundary and must not decide window membership.
        if window_start_index is not None and row_index is not None:
            if row_index < window_start_index:
                return False
            if (
                window_to is not None
                and ts is not None
                and ts > window_to + 1e-6
            ):
                return False
            return True
        if ts is None or window_from is None:
            return False
        if (
            window_start_index is not None
            and row_index is not None
            and row_index < window_start_index
        ):
            return False
        if ts < window_from - 1e-6:
            return False
        if window_to is not None and ts > window_to + 1e-6:
            return False
        return True

    scoped_messages = [
        m for m in message_rows if _in_window(m.get("ts"), m.get("row_index"))
    ]
    scoped_tool_results = [
        r for r in tool_results if _in_window(r.get("ts"), r.get("row_index"))
    ]
    scoped_permission_requests = [
        r for r in permission_requests
        if _in_window(r.get("ts"), r.get("row_index"))
    ]
    scoped_approval_resolved = [
        r for r in approval_resolved
        if _in_window(r.get("ts"), r.get("row_index"))
    ]

    assistant_results = [
        _content_text(m.get("content")).strip()
        for m in scoped_messages
        if m.get("role") == "assistant" and _content_text(m.get("content")).strip()
    ]
    worker_result = assistant_results[-1] if assistant_results else None

    markers = [
        {
            "content": _content_text(m.get("content")).strip(),
            "ts": m.get("ts"),
            "kind": _marker_kind(_content_text(m.get("content"))),
        }
        for m in scoped_messages
        if m.get("role") == "system"
        and _content_text(m.get("content")).strip().startswith("[Sub-agent]")
    ]
    latest_marker = markers[-1] if markers else None

    # Deterministic verification evidence inside the current execution window.
    # A passing test result only counts when the command is a real test runner,
    # the result is not an error, a passing signal is present, no failure signal
    # is present, and no later failure supersedes it.
    passing_tests: list[tuple[int, dict[str, Any]]] = []
    failure_candidates: list[tuple[int, dict[str, Any]]] = []
    tool_failures: list[dict[str, Any]] = []
    for order, result in enumerate(scoped_tool_results):
        content = result["content"]
        name = result["tool_name"]
        exit_code = result.get("exit_code")
        status = result.get("status")
        use = result["use"]
        if use and not _in_window(use["ts"], use["row_index"]):
            use = None
        command = _tool_input_text(use.get("tool_input")) if use else ""
        is_test_cmd = bool(use) and _is_test_command(name, command)
        structured_failure = (
            (exit_code is not None and exit_code != 0)
            or status in _FAILED_TOOL_STATUSES
            or (is_test_cmd and status not in (None, "completed", "success", "succeeded"))
        )
        if result["is_error"] or structured_failure:
            # Structured failure (non-zero exit code / explicit failure status)
            # wins over any passing words in the text.
            entry = {
                "tool_name": name,
                "command": _clip(command, 500),
                "content": _clip(content, 500),
                "exit_code": exit_code,
                "status": status,
                "ts": result["ts"],
            }
            tool_failures.append(entry)
            failure_candidates.append((order, entry))
            continue
        if is_test_cmd:
            if _is_test_evidence(name, command, content):
                passing_tests.append((order, {
                    "tool_name": name,
                    "command": _clip(command, 500),
                    "content": _clip(content, 500),
                    "tool_call_id": result["tool_call_id"],
                    "exit_code": exit_code,
                    "status": status,
                    "ts": result["ts"],
                }))
            else:
                entry = {
                    "tool_name": name,
                    "command": _clip(command, 500),
                    "content": _clip(content, 500),
                    "exit_code": exit_code,
                    "status": status,
                    "ts": result["ts"],
                }
                tool_failures.append(entry)
                failure_candidates.append((order, entry))

    # JSONL row order is the execution order; timestamps can be identical on
    # coarse clocks, so compare order rather than time.
    last_pass_order = passing_tests[-1][0] if passing_tests else None
    last_failure_order = failure_candidates[-1][0] if failure_candidates else None
    active_failures = [
        entry for order, entry in failure_candidates
        if last_pass_order is None or order > last_pass_order
    ]
    verification = [
        entry for order, entry in passing_tests
        if last_failure_order is None or order > last_failure_order
    ]

    post_followup_verification = verification
    if last_user_followup_ts is not None:
        post_followup_verification = [
            entry for entry in verification
            if entry["ts"] is not None and entry["ts"] >= last_user_followup_ts - 1e-6
        ]

    response_floor = (
        last_user_followup_ts
        if last_user_followup_ts is not None
        else window_from
    )
    worker_responded_after_followup = False
    if response_floor is not None:
        for message in scoped_messages:
            if (
                message.get("role") == "assistant"
                and message.get("ts") is not None
                and message["ts"] >= response_floor - 1e-6
                and _content_text(message.get("content")).strip()
            ):
                worker_responded_after_followup = True
                break
        if not worker_responded_after_followup:
            worker_responded_after_followup = any(
                entry["ts"] is not None
                and entry["ts"] >= response_floor - 1e-6
                for entry in scoped_tool_results
            )

    # Approval for another tool does not undo a denial in this same window.
    denied_approval = next((item for item in reversed(scoped_approval_resolved)
                            if not item.get("approved")), None)
    approval_denied = denied_approval is not None
    resolved_ids = {
        str(item.get("permission_id") or "")
        for item in scoped_approval_resolved if item.get("permission_id")
    }
    pending_approval = any(
        item.get("request_id") and str(item.get("request_id")) not in resolved_ids
        for item in scoped_permission_requests
    )

    # Runtime state (explicitly present / missing; restart recovery is out of
    # scope for phase 3, so a missing runtime is a blocked condition).
    runtime_present = runtime is not None
    runtime_status = getattr(runtime, "status", None) if runtime_present else None
    runtime_task = getattr(runtime, "task", None) if runtime_present else None
    task_done = None
    if runtime_present and runtime_task is not None:
        task_done = bool(runtime_task.done())
    worker_running: bool | None = None
    worker_ended: bool | None = None
    if runtime_present:
        worker_running = (
            (runtime_task is not None and not runtime_task.done())
            or runtime_status in ("running", "pending_approval")
        )
        worker_ended = not worker_running
    elif latest_marker is not None:
        worker_ended = latest_marker.get("kind") in (
            "completed", "cancelled_by_user", "permission_denied",
            "approval_denied", "non_retryable_input",
            "environment_dependency_missing", "recoverable", "unknown",
        )

    # Single failure classification for the current execution window.
    if pending_approval or runtime_status == "pending_approval":
        failure_kind = "approval_pending"
        failure_detail = "Worker is waiting for an approval decision"
    elif latest_marker is not None and latest_marker["kind"] == "cancelled_by_user":
        failure_kind = "cancelled_by_user"
        failure_detail = latest_marker["content"]
    elif denied_approval is not None:
        failure_kind = "approval_denied"
        failure_detail = (
            denied_approval.get("reason") or "approval was denied"
        )
    elif latest_marker is not None and latest_marker["kind"] == "completed":
        if active_failures:
            latest_failure = active_failures[-1]
            failure_kind = _classify_tool_error(latest_failure)
            failure_detail = str(latest_failure["content"])
        else:
            failure_kind = "none"
            failure_detail = ""
    elif latest_marker is not None and latest_marker["kind"] in (
        "permission_denied", "approval_denied", "cancelled_by_user",
        "non_retryable_input", "environment_dependency_missing",
        "recoverable", "unknown",
    ):
        failure_kind = latest_marker["kind"]
        failure_detail = latest_marker["content"]
    elif active_failures:
        latest_failure = active_failures[-1]
        failure_kind = _classify_tool_error(latest_failure)
        failure_detail = str(latest_failure["content"])
    else:
        failure_kind = "none"
        failure_detail = ""

    retryable = failure_kind == "recoverable"
    usable_verification = (
        post_followup_verification
        if last_user_followup_ts is not None
        else verification
    )
    self_reported_completion = bool(
        latest_marker is not None and latest_marker["kind"] == "completed"
    )

    evidence = {
        "review_window": {
            "from_ts": window_from,
            "to_ts": window_to,
            "trigger": trigger,
        },
        "original_task": _clip(original_task, 2000) if original_task else None,
        "worker_result": _clip(worker_result, 2000) if worker_result else None,
        "self_reported_completion": self_reported_completion,
        "deterministic_verification": verification,
        "post_followup_verification": post_followup_verification,
        "usable_verification": usable_verification,
        "tool_failures": tool_failures,
        "approval_events": scoped_approval_resolved,
        "permission_requests": scoped_permission_requests,
        "approval_denied": approval_denied,
        "pending_approval": pending_approval,
        "user_intervened": bool(user_followups),
        "user_followups": user_followups,
        "last_user_instruction": last_user_instruction,
        "last_user_followup_ts": last_user_followup_ts,
        "worker_responded_after_followup": worker_responded_after_followup,
        "markers": markers,
        "latest_marker": latest_marker,
        "failure": {
            "kind": failure_kind,
            "retryable": retryable,
            "detail": _clip(failure_detail, 1000),
        },
        "test_evidence_count": len(verification),
    }

    return {
        "session": {
            "session_id": session.session_id,
            "parent_session_id": session.parent_session_id,
            "worker": session.agent,
            "controller": session.controller,
            "lifecycle_status": session.lifecycle_status,
            "takeover_started_at": session.takeover_started_at,
            "handed_back_at": session.handed_back_at,
            "last_controller_change_at": session.last_controller_change_at,
        },
        "original_task": original_task,
        "worker_result": worker_result,
        "handback": handback_data,
        "handback_window": handback_data.get("window") if isinstance(handback_data, dict) else None,
        "handback_counts": handback_data.get("counts") if isinstance(handback_data, dict) else None,
        "worker_runtime": {
            "present": runtime_present,
            "status": runtime_status,
            "task_done": task_done,
        },
        "worker_running": worker_running,
        "worker_ended": worker_ended,
        "evidence": evidence,
        "review_history": _review_history(session),
        "trigger": trigger,
        "followup_of_ts": followup_of_ts,
    }


def compact_evidence(context: dict[str, Any]) -> dict[str, Any]:
    """Persisted evidence summary for the review event (no second full log)."""
    evidence = context.get("evidence") or {}
    return {
        "review_window": evidence.get("review_window"),
        "original_task": evidence.get("original_task"),
        "worker_result": evidence.get("worker_result"),
        "self_reported_completion": bool(evidence.get("self_reported_completion")),
        "deterministic_verification": evidence.get("deterministic_verification") or [],
        "post_followup_verification": evidence.get("post_followup_verification") or [],
        "usable_verification": evidence.get("usable_verification") or [],
        "tool_failures": (evidence.get("tool_failures") or [])[-5:],
        "approval_events": evidence.get("approval_events") or [],
        "approval_denied": bool(evidence.get("approval_denied")),
        "pending_approval": bool(evidence.get("pending_approval")),
        "user_intervened": bool(evidence.get("user_intervened")),
        "last_user_instruction": evidence.get("last_user_instruction"),
        "latest_marker": evidence.get("latest_marker"),
        "failure": evidence.get("failure"),
        "worker_runtime": context.get("worker_runtime"),
        "worker_running": context.get("worker_running"),
        "worker_ended": context.get("worker_ended"),
        "handback_window": context.get("handback_window"),
        "handback_counts": context.get("handback_counts"),
        "review_history": {
            "count": (context.get("review_history") or {}).get("count"),
            "auto_retries": (context.get("review_history") or {}).get("auto_retries"),
            "auto_continues": (context.get("review_history") or {}).get("auto_continues"),
        },
    }


# ---------------------------------------------------------------------------
# Reviewer policy
# ---------------------------------------------------------------------------


def _blocked(reason: str, summary: str, *, context: dict[str, Any],
             retryable: bool | None = None) -> ManagerReviewResult:
    evidence = context.get("evidence") or {}
    failure = evidence.get("failure") or {}
    history = context.get("review_history") or {}
    return ManagerReviewResult(
        decision="blocked",
        reason=reason,
        summary=summary,
        retryable=bool(failure.get("retryable")) if retryable is None else retryable,
        retry_count=int(history.get("auto_retries") or 0),
        reviewed_at=_iso(time.time()),
    )


class DeterministicManagerReviewer:
    """Minimal explainable acceptance loop; no model call, deterministic only.

    The policy separates evidence (tool/test results), self-report completion,
    failure/denial/cancel signals, user follow-ups, and runtime availability.
    """

    def __call__(
        self, context: dict[str, Any], *, manager_runtime: Any = None
    ) -> ManagerReviewResult:
        del manager_runtime
        runtime = context.get("worker_runtime") or {}
        evidence = context.get("evidence") or {}
        failure = evidence.get("failure") or {}
        history = context.get("review_history") or {}
        retries = int(history.get("auto_retries") or 0)
        continues = int(history.get("auto_continues") or 0)
        kind = str(failure.get("kind") or "none")
        detail = str(failure.get("detail") or "")

        if not runtime.get("present"):
            return _blocked(
                "worker_runtime_missing",
                "Worker runtime is not available; restart recovery is not supported.",
                context=context,
            )
        if context.get("worker_running"):
            return _blocked(
                "worker_still_running",
                "Worker is still running; wait for it to finish or stop it before accepting.",
                context=context,
            )
        if kind in NON_RETRYABLE_KINDS:
            return _blocked(
                kind,
                f"Non-retryable condition: {detail or kind}.",
                context=context,
            )
        if kind == "recoverable":
            if retries >= MAX_AUTO_RETRIES:
                return _blocked(
                    "retry_limit_reached",
                    "Worker failed again after the single automatic retry; manual intervention needed.",
                    context=context,
                    retryable=True,
                )
            instruction = context.get("original_task")
            if not instruction:
                return _blocked(
                    "retry_instruction_missing",
                    "No original task instruction is available to retry the Worker.",
                    context=context,
                    retryable=True,
                )
            return ManagerReviewResult(
                decision="retry",
                reason="recoverable_failure",
                summary=f"Recoverable failure ({detail[:160]}); retrying on the same Worker session once.",
                retryable=True,
                retry_count=retries + 1,
                reviewed_at=_iso(time.time()),
                next_instruction=str(instruction),
            )

        usable_verification = evidence.get("usable_verification") or []
        if usable_verification:
            first = usable_verification[-1]
            return ManagerReviewResult(
                decision="accept",
                reason="deterministic_verification_passed",
                summary=(
                    f"Deterministic tool/test evidence passed ({first.get('tool_name') or 'tool'})."
                ),
                retryable=False,
                retry_count=retries,
                reviewed_at=_iso(time.time()),
            )

        if (
            evidence.get("user_intervened")
            and not evidence.get("worker_responded_after_followup")
            and evidence.get("last_user_instruction")
        ):
            if retries >= MAX_AUTO_RETRIES:
                return _blocked(
                    "retry_limit_reached",
                    "A retry was already used; automatic continue cannot bypass the retry limit.",
                    context=context,
                )
            if continues >= MAX_AUTO_CONTINUES:
                return _blocked(
                    "continue_limit_reached",
                    "Automatic continue limit reached for this handback cycle; manual intervention needed.",
                    context=context,
                )
            return ManagerReviewResult(
                decision="continue",
                reason="user_followup_instruction",
                summary="User left a follow-up instruction after the takeover; continuing on the same Worker session.",
                retryable=False,
                retry_count=retries,
                reviewed_at=_iso(time.time()),
                next_instruction=str(evidence["last_user_instruction"]),
            )

        if evidence.get("self_reported_completion") or context.get("worker_result"):
            return _blocked(
                "verification_evidence_missing",
                "Worker reported completion but there is no deterministic tool/test evidence to accept it.",
                context=context,
            )
        return _blocked(
            "insufficient_evidence",
            "Manager cannot verify a completed result from the persisted handback evidence.",
            context=context,
        )


def default_manager_reviewer() -> DeterministicManagerReviewer:
    return DeterministicManagerReviewer()


def coerce_review_result(
    raw: Any, context: dict[str, Any]
) -> ManagerReviewResult:
    """Normalize reviewer output into the single result structure."""
    history = context.get("review_history") or {}
    retries = int(history.get("auto_retries") or 0)
    session = context.get("session") or {}

    def _audit(source: Any, model: Any, called: Any) -> tuple[str, str | None, bool]:
        clean_source = (
            source if source in ("deterministic", "semantic") else "deterministic"
        )
        clean_model = (
            model.strip()[:128]
            if isinstance(model, str) and model.strip()
            else None
        )
        return clean_source, clean_model, bool(called) if isinstance(called, bool) else False

    if isinstance(raw, ManagerReviewResult):
        decision = raw.decision
        reason = raw.reason
        summary = raw.summary
        retryable = bool(raw.retryable)
        retry_count = int(raw.retry_count)
        reviewed_at = raw.reviewed_at or _iso(time.time())
        next_instruction = raw.next_instruction
        review_source, requested_model, llm_called = _audit(
            raw.review_source, raw.requested_model, raw.llm_called
        )
    elif isinstance(raw, dict):
        decision = str(raw.get("decision") or "").strip().lower()
        reason = str(raw.get("reason") or "").strip()
        summary = str(raw.get("summary") or "").strip()
        retryable = bool(raw.get("retryable", False))
        try:
            retry_count = int(raw.get("retry_count", retries))
        except (TypeError, ValueError):
            retry_count = retries
        reviewed_at = str(raw.get("reviewed_at") or "").strip() or _iso(time.time())
        value = raw.get("next_instruction")
        next_instruction = str(value).strip() if isinstance(value, str) and value.strip() else None
        review_source, requested_model, llm_called = _audit(
            raw.get("review_source"), raw.get("requested_model"), raw.get("llm_called")
        )
    else:
        decision = ""
        reason = "invalid_review_response"
        summary = "Manager reviewer returned an unsupported result."
        retryable = False
        retry_count = retries
        reviewed_at = _iso(time.time())
        next_instruction = None
        review_source, requested_model, llm_called = "deterministic", None, False

    if decision not in REVIEW_DECISIONS:
        return _blocked(
            "invalid_review_response",
            "Manager reviewer returned an unsupported decision.",
            context=context,
        )

    result = ManagerReviewResult(
        decision=decision,
        reason=reason or decision,
        summary=summary,
        retryable=retryable,
        retry_count=retry_count,
        reviewed_at=reviewed_at,
        next_instruction=next_instruction,
        handback_at=session.get("handed_back_at"),
        trigger=str(context.get("trigger") or "handback"),
        followup_of_ts=context.get("followup_of_ts"),
        manager_session_id=session.get("parent_session_id"),
        worker=session.get("worker"),
        review_source=review_source,
        requested_model=requested_model,
        llm_called=llm_called,
        verification_index=(raw.verification_index if isinstance(raw, ManagerReviewResult) else None),
    )
    return result


def enforce_review_rules(
    result: ManagerReviewResult, context: dict[str, Any]
) -> ManagerReviewResult:
    """Code-level guards: retry max once, no accept without evidence, etc."""
    runtime = context.get("worker_runtime") or {}
    evidence = context.get("evidence") or {}
    failure = evidence.get("failure") or {}
    history = context.get("review_history") or {}
    retries = int(history.get("auto_retries") or 0)
    continues = int(history.get("auto_continues") or 0)
    kind = str(failure.get("kind") or "none")
    retryable = bool(failure.get("retryable"))

    def as_blocked(reason: str, summary: str) -> ManagerReviewResult:
        result.decision = "blocked"
        result.verification_index = None
        result.reason = reason
        result.summary = summary
        result.retryable = retryable
        result.retry_count = retries
        result.next_instruction = None
        result.reviewed_at = result.reviewed_at or _iso(time.time())
        return result

    if result.decision == "blocked":
        result.verification_index = None
        if not result.reason:
            result.reason = "manager_blocked"
        if not result.summary:
            result.summary = f"Manager blocked the Worker: {result.reason}."
        result.retryable = retryable
        result.retry_count = retries
        result.next_instruction = None
        return result

    if not runtime.get("present"):
        return as_blocked(
            "worker_runtime_missing",
            "Worker runtime is not available; restart recovery is not supported.",
        )
    if context.get("worker_running"):
        return as_blocked(
            "worker_still_running",
            "Worker is still running; Manager review cannot apply a decision yet.",
        )
    if kind == "approval_pending" or evidence.get("pending_approval"):
        return as_blocked(
            "approval_pending",
            "Worker still has a pending approval; review cannot proceed.",
        )
    if evidence.get("approval_denied"):
        return as_blocked("approval_denied", "A current approval was denied.")

    if result.decision == "accept":
        usable = evidence.get("usable_verification") or []
        if not usable:
            return as_blocked(
                "verification_evidence_missing",
                "Worker self-report is not enough; deterministic tool/test evidence is required for accept.",
            )
        if result.review_source == "semantic" and (
            type(result.verification_index) is not int
            or not 0 <= result.verification_index < len(usable)
        ):
            return as_blocked("semantic_review_evidence_ref_invalid", "Invalid evidence reference.")
        if kind != "none":
            return as_blocked(
                f"accept_rejected_{kind}",
                f"Cannot accept while a failure condition remains: {kind}.",
            )
        result.retryable = False
        result.retry_count = retries
        result.next_instruction = None
        result.summary = result.summary or "Manager accepted the Worker result."
        return result

    if result.decision == "continue":
        # ``continue`` is for a completed/non-failed turn that needs another
        # instruction; it must never be usable as an unaccounted retry or an
        # unbounded automatic continuation loop.
        if kind != "none":
            if kind == "recoverable" and retries >= MAX_AUTO_RETRIES:
                return as_blocked(
                    "retry_limit_reached",
                    "Automatic retry limit reached (max 1 per child session); blocking for manual review.",
                )
            return as_blocked(
                f"continue_not_allowed_{kind}",
                f"Cannot continue after failure kind {kind!r}; use the explicit retry policy.",
            )
        if retries >= MAX_AUTO_RETRIES:
            return as_blocked(
                "retry_limit_reached",
                "A retry was already used; automatic continue cannot bypass the retry limit.",
            )
        if continues >= MAX_AUTO_CONTINUES:
            return as_blocked(
                "continue_limit_reached",
                "Automatic continue limit reached for this handback cycle; blocking for manual review.",
            )
        instruction = result.next_instruction or evidence.get("last_user_instruction")
        if not isinstance(instruction, str) or not instruction.strip():
            return as_blocked(
                "continue_instruction_missing",
                "Manager decided to continue but no next instruction is available.",
            )
        result.next_instruction = instruction.strip()
        result.retryable = False
        result.retry_count = retries
        result.summary = result.summary or "Manager requested continuation on the same Worker session."
        return result

    # retry
    if not retryable or kind != "recoverable":
        return as_blocked(
            f"non_retryable_{kind}",
            f"Automatic retry is not allowed for failure kind {kind!r}.",
        )
    if retries >= MAX_AUTO_RETRIES:
        return as_blocked(
            "retry_limit_reached",
            "Automatic retry limit reached (max 1 per child session); blocking for manual review.",
        )
    instruction = result.next_instruction or context.get("original_task")
    if not isinstance(instruction, str) or not instruction.strip():
        return as_blocked(
            "retry_instruction_missing",
            "No instruction is available for the automatic retry.",
        )
    result.next_instruction = instruction.strip()
    result.retryable = True
    result.retry_count = retries + 1
    result.summary = result.summary or "Recoverable failure; retrying once on the same Worker session."
    return result


def record_manager_review(
    session: Session,
    result: ManagerReviewResult,
    *,
    context: dict[str, Any],
    ts: float | None = None,
) -> dict[str, Any]:
    now = float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else time.time()
    reviewed_at = result.reviewed_at or _iso(now)
    result.reviewed_at = reviewed_at
    result.handback_at = result.handback_at or session.handed_back_at
    return session.record_control_event(
        REVIEW_EVENT,
        ts=now,
        at=reviewed_at,
        **{k: v for k, v in result.event_fields().items() if k != "reviewed_at"},
        reviewed_at=reviewed_at,
        handback_window=context.get("handback_window"),
        handback_counts=context.get("handback_counts"),
        evidence=compact_evidence(context),
    )


__all__ = [
    "REVIEW_EVENT",
    "REVIEW_DECISIONS",
    "MAX_AUTO_RETRIES",
    "MAX_AUTO_CONTINUES",
    "ManagerReviewResult",
    "DeterministicManagerReviewer",
    "default_manager_reviewer",
    "review_events",
    "latest_review_event",
    "latest_review_from_path",
    "latest_review_summary_from_path",
    "review_summary",
    "auto_retry_count",
    "auto_continue_count",
    "review_marker_exists",
    "active_followup_review",
    "review_for_handback",
    "review_for_followup",
    "should_followup_review_on_turn_end",
    "build_review_context",
    "compact_evidence",
    "coerce_review_result",
    "enforce_review_rules",
    "record_manager_review",
]
