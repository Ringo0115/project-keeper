# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Project a session JSONL into the chat's trajectory ledger.

The session file is already an append-only event log. ``message`` rows carry
user / assistant / tool messages; ``stat_event`` rows carry turn and step
boundaries, normalized usage buckets and tool call/result timestamps; and
``compaction`` rows mark context replacements. This module folds those rows
into ordered sections ("第 N 轮" plus the rows that fall outside any turn) for
the 轨迹 tab.

Read-only by design: it never touches a live runtime and adds no persistence.
Every value is derived from what ``keeper/session.py`` already writes.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from pathlib import Path
from typing import Any, Iterable

from keeper.web.history import resolve_session_path

# One row can hold a whole file read; cap what goes over the wire. The
# frontend shows the clipped text and can still tell it was cut.
_MAX_TEXT = 20_000
_MAX_SUMMARY = 2_000
# A bounded tail page. The UI asks for 50 sections at a time; the ceiling is
# only a safety valve for a hand-crafted request.
_MAX_SECTIONS = 500

_USAGE_KEYS = (
    "uncachedInputTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "outputTokens",
)

# The chat sends attachments as a leading `<attached_files>` block; the
# trajectory shows them as chips instead of part of the user's text. Same
# grammar as web/src/lib/attachment-parsing.ts.
_ATTACHMENTS_RE = re.compile(
    r"^<attached_files>\n(.*?)\n</attached_files>\n\n?",
    re.DOTALL,
)
_LOCAL_FILE_MARKER = "the user's local file, not copied"


def _split_attachments(text: str) -> tuple[str, list[dict[str, Any]]]:
    match = _ATTACHMENTS_RE.match(text)
    if match is None:
        return text, []
    attachments: list[dict[str, Any]] = []
    for raw_line in match.group(1).split("\n"):
        line = raw_line.strip()
        if not line.startswith("-"):
            continue
        body = line[1:].strip()
        last_open = body.rfind("(")
        last_close = body.rfind(")")
        if last_open < 0 or last_close <= last_open:
            continue
        path = body[:last_open].strip()
        inside = body[last_open + 1:last_close].strip()
        mime, sep, size_label = inside.partition(",")
        if not path or not sep:
            continue
        mime = mime.strip()
        size_label = size_label.strip()
        if not mime or not size_label:
            continue
        local = False
        suffix = f", {_LOCAL_FILE_MARKER}"
        if size_label.endswith(suffix):
            size_label = size_label[: -len(suffix)].strip()
            local = True
        item: dict[str, Any] = {
            "path": path,
            "mime": mime,
            "size_label": size_label,
        }
        if local:
            item["local"] = True
        attachments.append(item)
    return text[match.end():], attachments


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _clip(text: str, limit: int = _MAX_TEXT) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + "…", True


def _content_text(content: Any) -> str:
    """Flatten a message content into display text.

    keeper writes strings, but protocol adapters may keep a content-block
    list for images. The trajectory is a text ledger; images become a marker.
    """
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif part.get("type") in ("image", "image_url", "input_image"):
                    parts.append("[image]")
        return "\n".join(parts)
    try:
        return json.dumps(content, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(content)


def _line_diff(old: str, new: str, limit: int = 200) -> tuple[list[str], list[str]]:
    """Added then removed lines between two prompts, clipped for transport."""
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    added: list[str] = []
    removed: list[str] = []
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed.extend(old_lines[i1:i2])
        if tag in ("replace", "insert"):
            added.extend(new_lines[j1:j2])
    def clip(lines: list[str]) -> list[str]:
        return [line[:400] for line in lines[:limit]]
    return clip(added), clip(removed)


def _parse_args(raw: Any) -> tuple[dict[str, Any], str]:
    """Return ``(display_args, raw_text)`` for a recorded tool call."""
    if isinstance(raw, dict):
        return raw, json.dumps(raw, ensure_ascii=False)
    if not isinstance(raw, str):
        return {}, ""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}, raw
    if isinstance(parsed, dict):
        return parsed, raw
    return {"value": parsed}, raw


def _usage_tokens(event: dict[str, Any]) -> dict[str, int]:
    buckets = {key: int(event.get(key) or 0) for key in _USAGE_KEYS}
    return {
        "input": (
            buckets["uncachedInputTokens"]
            + buckets["cacheReadTokens"]
            + buckets["cacheWriteTokens"]
        ),
        "output": buckets["outputTokens"],
        "cache_read": buckets["cacheReadTokens"],
        "cache_write": buckets["cacheWriteTokens"],
        "uncached": buckets["uncachedInputTokens"],
    }


class _Builder:
    """Fold one session's records into ordered sections."""

    def __init__(self) -> None:
        self.sections: list[dict[str, Any]] = []
        self.pending_users: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.current_step: int | None = None
        self.row_seq = 0
        self.revision = 0
        self.last_at: float | None = None
        # callId -> row + start timestamp
        self.calls: dict[str, dict[str, Any]] = {}
        # (turn, step) -> row/duration bookkeeping
        self.steps: dict[tuple[int, int], dict[str, Any]] = {}
        self.step_usage: dict[tuple[int, int], dict[str, int]] = {}
        self.last_assistant: dict[tuple[int, int], dict[str, Any]] = {}
        # The previous system prompt + tool catalog, for the change diff.
        self.previous_system: dict[str, Any] | None = None

    # ---------- sections ----------

    def _row_id(self, kind: str) -> str:
        self.row_seq += 1
        return f"{kind}-{self.row_seq}"

    def _new_turn(self, turn: int, at: float | None) -> dict[str, Any]:
        section = {
            "kind": "turn",
            "turn": turn,
            "started_at": at,
            "ended_at": None,
            "open": True,
            "rows": [],
        }
        self.sections.append(section)
        return section

    def _loose(self) -> dict[str, Any]:
        """The section for rows outside any turn.

        Consecutive rows reuse the last loose section; a turn boundary closes
        it, so order in the file is preserved.
        """
        if self.sections and self.sections[-1]["kind"] == "loose":
            return self.sections[-1]
        section = {"kind": "loose", "started_at": None, "ended_at": None, "rows": []}
        self.sections.append(section)
        return section

    def _flush_pending(self) -> None:
        if not self.pending_users:
            return
        target = self.current if self.current is not None else self._loose()
        target["rows"].extend(self.pending_users)
        self.pending_users.clear()

    def _target(self) -> dict[str, Any]:
        self._flush_pending()
        if self.current is not None:
            return self.current
        return self._loose()

    def _append(self, row: dict[str, Any]) -> dict[str, Any]:
        self._target()["rows"].append(row)
        return row

    # ---------- row helpers ----------

    def _user_row(
        self,
        text: str,
        at: float | None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clipped, truncated = _clip(text)
        return {
            "id": self._row_id("user"),
            "kind": "user",
            "at": at,
            "text": clipped,
            "truncated": truncated,
            "steering": self.current is not None,
            "attachments": attachments or [],
        }

    def _tool_row(
        self,
        call_id: str,
        at: float | None,
        step: int | None,
    ) -> dict[str, Any]:
        info = self.calls.get(call_id, {})
        row = {
            "id": self._row_id("tool"),
            "kind": "tool",
            "at": at,
            "step": step,
            "call_id": call_id,
            "name": info.get("name") or "",
            "args": info.get("args") or {},
            "args_raw": info.get("args_raw") or "",
            "ok": None,
            "result": "",
            "truncated": False,
            "duration_ms": None,
            "status": "running",
        }
        self.calls.setdefault(call_id, {})["row"] = row
        return row

    # ---------- folding ----------

    def feed(self, record: dict[str, Any]) -> None:
        kind = record.get("type")
        at = _number(record.get("ts"))
        if at is not None:
            self.last_at = at if self.last_at is None else max(self.last_at, at)

        if kind == "stat_event":
            seq = record.get("seq")
            if isinstance(seq, int) and not isinstance(seq, bool):
                self.revision = max(self.revision, seq)
            event = record.get("event")
            if isinstance(event, dict):
                self._stat_event(event, at)
            return

        if kind == "message":
            message = record.get("message")
            if isinstance(message, dict):
                self._message(message, at)
            return

        if kind == "compaction":
            self._compaction(record, at)
            return

        if kind == "system_prompt":
            text = record.get("text")
            if isinstance(text, str) and text:
                raw_tools = record.get("tools")
                tools = (
                    [tool for tool in raw_tools if isinstance(tool, str)]
                    if isinstance(raw_tools, list)
                    else []
                )
                diff = None
                if self.previous_system is not None:
                    added, removed = _line_diff(self.previous_system["text"], text)
                    added_tools = [
                        tool for tool in tools
                        if tool not in self.previous_system["tools"]
                    ]
                    removed_tools = [
                        tool for tool in self.previous_system["tools"]
                        if tool not in tools
                    ]
                    if added or removed or added_tools or removed_tools:
                        diff = {
                            "added": added,
                            "removed": removed,
                            "added_tools": added_tools,
                            "removed_tools": removed_tools,
                        }
                self.previous_system = {"text": text, "tools": tools}
                clipped, truncated = _clip(text)
                self._append({
                    "id": self._row_id("system"),
                    "kind": "system",
                    "at": at,
                    "text": clipped,
                    "truncated": truncated,
                    "tools": tools,
                    "diff": diff,
                })
            return

        if kind == "context":
            text = record.get("text")
            if isinstance(text, str) and text:
                clipped, truncated = _clip(text)
                self._append({
                    "id": self._row_id("context"),
                    "kind": "context",
                    "at": at,
                    "text": clipped,
                    "truncated": truncated,
                    "update": bool(record.get("update")),
                })
            return

        if kind == "note":
            text = record.get("text")
            if isinstance(text, str) and text:
                self._append({
                    "id": self._row_id("note"),
                    "kind": "note",
                    "at": at,
                    "text": text,
                })

    def _stat_event(self, event: dict[str, Any], at: float | None) -> None:
        etype = event.get("type")

        if etype == "turn_start":
            turn = event.get("turn")
            if isinstance(turn, int) and not isinstance(turn, bool):
                self.current = self._new_turn(turn, at)
                self.current_step = None
                self._flush_pending()
            return

        if etype == "turn_end":
            if self.current is not None:
                self.current["ended_at"] = at
                self.current["open"] = False
                self.current = None
                self.current_step = None
            return

        if etype == "step_start":
            turn = event.get("turn")
            step = event.get("step")
            if (
                isinstance(turn, int)
                and not isinstance(turn, bool)
                and isinstance(step, int)
                and not isinstance(step, bool)
            ):
                self.current_step = step
                self.steps[(turn, step)] = {"started_at": at, "ended_at": None}
            return

        if etype == "usage":
            turn = event.get("turn")
            step = event.get("step")
            if isinstance(turn, int) and isinstance(step, int):
                self.step_usage[(turn, step)] = _usage_tokens(event)
            return

        if etype == "step_end":
            self._step_end(event, at)
            return

        if etype == "tool_call":
            call_id = event.get("callId")
            if not isinstance(call_id, str) or not call_id:
                return
            entry = self.calls.setdefault(call_id, {})
            entry["started_at"] = at
            if "row" not in entry:
                self._append(self._tool_row(call_id, at, self.current_step))
            return

        if etype == "tool_result":
            call_id = event.get("callId")
            if not isinstance(call_id, str) or not call_id:
                return
            entry = self.calls.get(call_id)
            if entry is None:
                return
            row = entry.get("row")
            started = entry.get("started_at")
            if isinstance(row, dict) and started is not None and at is not None:
                row["duration_ms"] = max(0, round((at - started) * 1000))
                if row.get("status") == "running":
                    row["status"] = "done"
            return

        if etype == "retry_started":
            self._append({
                "id": self._row_id("note"),
                "kind": "note",
                "at": at,
                "text": "retry",
            })
            return

        # surface_* / context_window / stats-only events are not rows.

    def _step_end(self, event: dict[str, Any], at: float | None) -> None:
        turn = event.get("turn")
        step = event.get("step")
        if not isinstance(turn, int) or not isinstance(step, int):
            return
        info = self.steps.setdefault((turn, step), {"started_at": None, "ended_at": None})
        info["ended_at"] = at
        llm_ms = event.get("llmMs")
        if isinstance(llm_ms, int) and not isinstance(llm_ms, bool):
            info["llm_ms"] = llm_ms
        ttft_ms = event.get("ttftMs")
        if isinstance(ttft_ms, int) and not isinstance(ttft_ms, bool):
            info["ttft_ms"] = ttft_ms
        status = event.get("status")
        if isinstance(status, str) and status:
            info["status"] = status

        assistant = self.last_assistant.get((turn, step))
        if assistant is not None:
            if isinstance(llm_ms, int) and not isinstance(llm_ms, bool):
                assistant["duration_ms"] = llm_ms
            if isinstance(ttft_ms, int) and not isinstance(ttft_ms, bool):
                assistant["ttft_ms"] = ttft_ms
            if isinstance(status, str) and status in ("cancelled", "failed", "truncated"):
                assistant["status"] = status

    def _message(self, message: dict[str, Any], at: float | None) -> None:
        role = message.get("role")

        if role == "user":
            text, attachments = _split_attachments(_content_text(message.get("content")))
            row = self._user_row(text, at, attachments)
            if self.current is not None:
                self.current["rows"].append(row)
            else:
                self.pending_users.append(row)
            return

        if role == "system":
            text = _content_text(message.get("content"))
            if text:
                self._append({
                    "id": self._row_id("note"),
                    "kind": "note",
                    "at": at,
                    "text": text,
                })
            return

        if role == "assistant":
            self._assistant(message, at)
            return

        if role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                return
            entry = self.calls.get(call_id)
            if entry is None or not isinstance(entry.get("row"), dict):
                row = self._append(self._tool_row(call_id, at, self.current_step))
            else:
                row = entry["row"]
            content = _content_text(message.get("content"))
            clipped, truncated = _clip(content)
            row["result"] = clipped
            row["truncated"] = truncated
            row["ok"] = not content.startswith("ERROR:")
            if row.get("status") == "running":
                # A truncated/failed call can skip the tool_result stat row;
                # the recorded message is itself proof the call finished.
                row["status"] = "done"
            return

    def _assistant(self, message: dict[str, Any], at: float | None) -> None:
        turn = self.current.get("turn") if self.current is not None else None
        step = self.current_step
        usage = None
        if isinstance(turn, int) and isinstance(step, int):
            usage = self.step_usage.get((turn, step))
        reasoning = message.get("reasoning_content")
        text = _content_text(message.get("content"))
        clipped, truncated = _clip(text)
        row = {
            "id": self._row_id("assistant"),
            "kind": "assistant",
            "at": at,
            "step": step,
            "text": clipped,
            "truncated": truncated,
            "reasoning": _clip(reasoning)[0] if isinstance(reasoning, str) else "",
            "tokens": usage,
            "duration_ms": None,
            "ttft_ms": None,
            "status": "ok",
        }
        self._append(row)
        if isinstance(turn, int) and isinstance(step, int):
            self.last_assistant[(turn, step)] = row

        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id")
            if not isinstance(call_id, str) or not call_id:
                continue
            function = call.get("function") or {}
            if not isinstance(function, dict):
                function = {}
            args, args_raw = _parse_args(function.get("arguments"))
            entry = self.calls.setdefault(call_id, {})
            entry["name"] = function.get("name") or ""
            entry["args"] = args
            entry["args_raw"] = args_raw

    def _compaction(self, record: dict[str, Any], at: float | None) -> None:
        summary = record.get("summary")
        summary_text, truncated = _clip(
            summary if isinstance(summary, str) else "", _MAX_SUMMARY
        )
        row = {
            "id": self._row_id("compaction"),
            "kind": "compaction",
            "at": at,
            "summary": summary_text,
            "truncated": truncated,
            "tokens_before": record.get("tokens_before"),
            "tokens_after": record.get("tokens_after"),
            "messages_before": record.get("messages_before"),
            "degraded": bool(record.get("degraded")),
        }
        self._append(row)

    # ---------- finish ----------

    def _open_request_row(self) -> None:
        """Mark the in-flight model request as a running row.

        dsh shows the current request while it streams without inventing an
        elapsed time. The assistant message is only appended once a response
        lands, so without this the live tail looked empty during a call.
        """
        turn = self.current.get("turn") if self.current is not None else None
        step = self.current_step
        if not isinstance(turn, int) or not isinstance(step, int):
            return
        if (turn, step) in self.last_assistant:
            return
        info = self.steps.get((turn, step))
        if info is None or info.get("ended_at") is not None:
            return
        self.current["rows"].append({
            "id": self._row_id("assistant"),
            "kind": "assistant",
            "at": info.get("started_at"),
            "step": step,
            "text": "",
            "truncated": False,
            "reasoning": "",
            "tokens": self.step_usage.get((turn, step)),
            "duration_ms": None,
            "ttft_ms": None,
            "status": "running",
        })

    def finish(self, now: float) -> dict[str, Any]:
        self._flush_pending()

        # A session that crashed right after a user message still shows it.
        if self.current is not None:
            self.current["open"] = True
            self._open_request_row()

        domain_start = None
        domain_end = None
        for section in self.sections:
            rows = section["rows"]
            times = [row["at"] for row in rows if _number(row.get("at")) is not None]
            started = section.get("started_at")
            ended = section.get("ended_at")
            if started is not None:
                times.append(started)
            if ended is not None:
                times.append(ended)
            if times:
                section["started_at"] = min(times)
                section["ended_at"] = max(times)
            if section["kind"] == "turn":
                model_ms = 0
                tool_ms = 0
                wall_end = section.get("ended_at")
                if section.get("open") and wall_end is not None:
                    wall_end = max(wall_end, now)
                for row in rows:
                    if row["kind"] == "assistant" and isinstance(row.get("duration_ms"), int):
                        model_ms += row["duration_ms"]
                    if row["kind"] == "tool" and isinstance(row.get("duration_ms"), int):
                        tool_ms += row["duration_ms"]
                if section.get("started_at") is not None and wall_end is not None:
                    wall_ms = max(0, round((wall_end - section["started_at"]) * 1000))
                else:
                    wall_ms = None
                section["model_ms"] = model_ms
                section["tool_ms"] = tool_ms
                section["wall_ms"] = wall_ms
                section["input_ms"] = (
                    max(0, wall_ms - model_ms - tool_ms) if wall_ms is not None else None
                )
                section["step_count"] = sum(
                    1
                    for turn, _ in self.steps
                    if isinstance(turn, int) and turn == section.get("turn")
                )
            if section.get("started_at") is not None:
                domain_start = (
                    section["started_at"]
                    if domain_start is None
                    else min(domain_start, section["started_at"])
                )
            if section.get("ended_at") is not None:
                domain_end = (
                    section["ended_at"]
                    if domain_end is None
                    else max(domain_end, section["ended_at"])
                )

        open_turn = self.current is not None
        if open_turn:
            domain_end = now if domain_end is None else max(domain_end, now)

        return {
            "revision": self.revision,
            "open_turn": open_turn,
            "now": now,
            "domain": {"start": domain_start, "end": domain_end},
            "sections": self.sections,
        }


def project_trajectory(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Fold parsed JSONL records into the trajectory payload."""
    builder = _Builder()
    for record in records:
        if isinstance(record, dict):
            builder.feed(record)
    return builder.finish(time.time())


def _iter_records(path: Path) -> Iterable[dict[str, Any]]:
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
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _window_domain(sections: Iterable[dict[str, Any]]) -> dict[str, float | None]:
    """The overview domain of the loaded window (not the whole session)."""
    starts: list[float] = []
    ends: list[float] = []
    for section in sections:
        start = _number(section.get("started_at"))
        end = _number(section.get("ended_at"))
        if start is not None:
            starts.append(start)
        if end is not None:
            ends.append(end)
    return {
        "start": min(starts) if starts else None,
        "end": max(ends) if ends else None,
    }


def read_trajectory(
    root: Path,
    session_id: str | None = None,
    limit: int = 0,
) -> dict[str, Any] | None:
    """Read and project *session_id* (latest when None); None if absent.

    ``limit`` > 0 returns only that many trailing sections and reports
    ``has_more`` so the client can load older pages. The overview domain is
    recomputed for the loaded window, so the timing bar describes what is on
    screen rather than an off-screen prefix.
    """
    path = resolve_session_path(root, session_id)
    if path is None:
        return None
    payload = project_trajectory(_iter_records(path))
    sections = payload["sections"]
    payload["total_sections"] = len(sections)
    payload["has_more"] = False
    if limit and limit > 0:
        cap = min(int(limit), _MAX_SECTIONS)
        if len(sections) > cap:
            payload["sections"] = sections[-cap:]
            payload["has_more"] = True
            domain = _window_domain(payload["sections"])
            if payload.get("open_turn") and domain["end"] is not None:
                domain["end"] = max(float(domain["end"]), float(payload["now"]))
            payload["domain"] = domain
    payload["session_id"] = path.stem
    return payload
