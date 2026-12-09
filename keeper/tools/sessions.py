# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""跨会话检索：列出项目里的历史会话、按对话内容 grep，并打开其中一个继续读。

跟着 Orbital v0.27.0 的 ``agent_os/agent/tools/sessions_tool.py`` 设计走，
数据形状换成 keeper 自己的 JSONL：``type=message`` 记录里的
``message.role`` / ``message.content``；会话树只回放当前叶子路径，被放弃的
分支不参与搜索。

``list_sessions`` 发现会话（可带 grep），``read_session`` 打开命中项；
前者默认排除调用者自己，避免把当前对话再搜一遍。
"""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, ClassVar, Iterator

from keeper.session import (
    SESSION_ID_MAX_LEN,
    SESSION_ID_RE,
    SESSIONS_DIR,
    list_sessions,
    read_session_meta,
    session_title,
)
from keeper.session_tree import SessionTree
from keeper.tools.base import Tool, ToolResult, error

_LIST_DEFAULT_LIMIT = 20
_LIST_MAX_LIMIT = 100
_GREP_DEFAULT_LIMIT = 10
_GREP_MAX_LIMIT = 20
_SNIPPET_CHARS = 160
_SNIPPETS_PER_SESSION = 2
_GREP_BUDGET = 5_000
_FIRST_MESSAGE_CHARS = 100
_FIRST_MESSAGE_MAX_LINES = 200
_READ_DEFAULT_LIMIT = 100
_READ_MAX_LIMIT = 200
_MAX_CONTENT_CHARS = 4_000
# 一次 read_session 结果的上限（字符）；超了从最旧的一条开始丢，
# next_offset 仍然按“跳过的条数”算，下一页不会出现缺口或重复。
_READ_BUDGET = 50_000
_ELLIPSIS = "…"


def _compact_json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _bounded_int(
    value: Any, *, default: int, minimum: int, maximum: int | None
) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError("expected an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("expected an integer") from exc
    if parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _timestamp(ts: Any) -> str | None:
    """会话记录里的 epoch 秒 → 本地 ISO 时间；坏值返回 None。"""
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    try:
        return datetime.fromtimestamp(ts).astimezone().isoformat(
            timespec="seconds")
    except (OSError, OverflowError, ValueError):
        return None


def _read_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    record = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(record, dict):
                    records.append(record)
    except OSError:
        return []
    return records


def _active_nodes(path: Path) -> list[Any]:
    """当前叶子路径上的消息节点；分支文件里被放弃的消息不会出现。"""
    tree = SessionTree.from_records(_read_records(path))
    return tree.active_message_nodes()


def _message_text(message: dict[str, Any]) -> str:
    """一条消息里的文字：字符串 content，或多模态 content 里的 text 块。"""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _conversation_text(message: dict[str, Any]) -> tuple[str, str] | None:
    """``(role, text)``：只收用户与助手说过的话，不收工具输出。"""
    role = message.get("role")
    if role not in ("user", "assistant"):
        return None
    text = _message_text(message)
    return (role, text) if text.strip() else None


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _find_folded(text: str, needle: str) -> tuple[int, int] | None:
    """大小写不敏感命中在原文里的区间；casefold 可能改变字符长度。"""
    owners: list[int] = []
    folded: list[str] = []
    for index, char in enumerate(text):
        piece = char.casefold()
        folded.append(piece)
        owners.extend([index] * len(piece))
    position = "".join(folded).find(needle)
    if position < 0 or not needle:
        return None
    return owners[position], owners[position + len(needle) - 1] + 1


def _window(text: str, start: int, end: int) -> str:
    size = _SNIPPET_CHARS
    if len(text) <= size:
        return text
    if end - start >= size:
        low = start
    else:
        low = max(0, start - (size - (end - start)) // 2)
    high = min(len(text), low + size)
    low = max(0, high - size)
    return (
        (_ELLIPSIS if low > 0 else "")
        + text[low:high]
        + (_ELLIPSIS if high < len(text) else "")
    )


def _snippet(role: str, ts: Any, text: str, needle: str) -> dict[str, Any]:
    collapsed = _collapse(text)
    span = _find_folded(collapsed, needle)
    if span is not None:
        body = _window(collapsed, *span)
    else:
        # 关键词跨过了被压掉的空白：退回原文切。
        span = _find_folded(text, needle) or (0, 0)
        body = _window(text, *span)
        prefix = _ELLIPSIS if body.startswith(_ELLIPSIS) else ""
        suffix = _ELLIPSIS if body.endswith(_ELLIPSIS) and len(body) > 1 else ""
        body = prefix + _collapse(body.strip(_ELLIPSIS)) + suffix
    return {"by": role, "timestamp": _timestamp(ts), "text": body}


def _scan_conversation(path: Path, needle: str) -> tuple[int, list[Any]]:
    count = 0
    newest: deque[Any] = deque(maxlen=_SNIPPETS_PER_SESSION)
    for node in _active_nodes(path):
        said = _conversation_text(node.message)
        if said is None or needle not in said[1].casefold():
            continue
        count += 1
        newest.append((said[0], node.ts, said[1]))
    return count, list(newest)


def _first_user_message(path: Path) -> str | None:
    """文件里第一条可读的用户消息；只读到前 _FIRST_MESSAGE_MAX_LINES 行。"""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for line_no, raw in enumerate(stream):
                if line_no >= _FIRST_MESSAGE_MAX_LINES:
                    return None
                raw = raw.strip()
                if not raw or '"user"' not in raw:
                    continue
                try:
                    record = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(record, dict) or record.get("type") != "message":
                    continue
                message = record.get("message")
                if not isinstance(message, dict) or message.get("role") != "user":
                    continue
                text = _collapse(_message_text(message))
                if text:
                    return (
                        text
                        if len(text) <= _FIRST_MESSAGE_CHARS
                        else text[:_FIRST_MESSAGE_CHARS].rstrip() + _ELLIPSIS
                    )
    except OSError:
        return None
    return None


def _truncate_content(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _MAX_CONTENT_CHARS:
        marker = f"...[TRUNCATED — original {len(value)} chars]"
        return value[: _MAX_CONTENT_CHARS - len(marker)] + marker
    if isinstance(value, list):
        return [_truncate_content(item) for item in value]
    if isinstance(value, dict):
        return {key: _truncate_content(item) for key, item in value.items()}
    return value


class ListSessionsTool(Tool):
    name: ClassVar[str] = "list_sessions"
    description: ClassVar[str] = (
        "列出当前项目的历史会话（谁主持的、最近活动、首条用户消息）。带 grep "
        "时只返回对话内容命中的会话，附命中次数和最新片段；再用 read_session "
        "打开命中的会话。默认排除当前会话，include_self=true 可包含。"
    )
    snippet: ClassVar[str] = "列出历史会话，带 grep 可按对话内容跨会话检索"
    guidelines: ClassVar[tuple[str, ...]] = (
        "查过去的会话里说过什么、怎么决定的，用 list_sessions（带 grep），"
        "不要用 read_file 去翻 .agent/sessions 里的日志。",
        "list_sessions 命中后用 read_session 打开看原文，不要凭片段猜结论。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "grep": {
                "type": "string",
                "description": "可选，大小写不敏感的字面文本，在会话对话里查找",
            },
            "since": {
                "type": "string",
                "description": "可选，ISO-8601 时间下界，只看这之后仍有活动的会话",
            },
            "limit": {
                "type": "integer",
                "description": (
                    f"最多返回多少条；默认 {_LIST_DEFAULT_LIMIT}，"
                    f"带 grep 时默认 {_GREP_DEFAULT_LIMIT}（上限 "
                    f"{_GREP_MAX_LIMIT}）"
                ),
            },
            "sort": {
                "type": "string",
                "enum": ["last_activity", "name"],
                "description": "排序方式，默认按最近活动",
            },
            "include_self": {
                "type": "boolean",
                "description": "是否包含当前会话，默认 false",
            },
        },
        "additionalProperties": False,
    }
    danger: ClassVar[str] = "read"

    def __init__(
        self,
        root: Path,
        *,
        current_session_id: str | Callable[[], str | None] | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        # Web runtime 会切换 / 新建会话；绑定 callable 才能在切会话后继续
        # 正确排除“当前这一条”，不需要重建工具。
        if callable(current_session_id):
            self._current_session_id = current_session_id
        else:
            self._current_session_id = lambda: current_session_id

    def execute(self, args: dict[str, Any]) -> ToolResult:
        try:
            grep = args.get("grep")
            if grep is not None and (
                not isinstance(grep, str) or not grep.strip()
            ):
                return error("grep must be a non-empty string")
            if grep is None:
                limit = _bounded_int(
                    args.get("limit"),
                    default=_LIST_DEFAULT_LIMIT,
                    minimum=1,
                    maximum=_LIST_MAX_LIMIT,
                )
            else:
                limit = _bounded_int(
                    args.get("limit"),
                    default=_GREP_DEFAULT_LIMIT,
                    minimum=1,
                    maximum=_GREP_MAX_LIMIT,
                )
            sort = args.get("sort", "last_activity")
            if sort not in {"last_activity", "name"}:
                return error("sort must be 'last_activity' or 'name'")
            include_self = args.get("include_self", False)
            if not isinstance(include_self, bool):
                return error("include_self must be a boolean")

            since = None
            if args.get("since") is not None:
                since = _parse_iso_timestamp(args["since"])
                if since is None:
                    return error("since must be a valid ISO-8601 timestamp")

            rows = self._collect_rows(include_self, since)
            if sort == "name" and grep is None:
                rows.sort(key=lambda row: (
                    row["name"] is None,
                    str(row["name"] or "").casefold(),
                    row["session_id"],
                ))
            else:
                rows.sort(key=lambda row: row["session_id"])
                oldest = datetime.min.replace(tzinfo=timezone.utc)
                rows.sort(
                    key=lambda row: (
                        _parse_iso_timestamp(row["last_activity_at"]) or oldest
                    ),
                    reverse=True,
                )

            if grep is not None:
                return ToolResult(ok=True, content=self._search(rows, grep.strip(), limit))

            returned = rows[:limit]
            for row in returned:
                row["first_message"] = _first_user_message(
                    self.root / SESSIONS_DIR / f"{row['session_id']}.jsonl"
                )
            return ToolResult(ok=True, content=_compact_json({
                "sessions": returned,
                "total_available": len(rows),
                "returned": len(returned),
            }))
        except Exception as exc:
            return error(f"unable to list sessions: {exc}")

    def _collect_rows(
        self, include_self: bool, since: datetime | None
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        current = self._current_session_id()
        for info in list_sessions(self.root):
            if not include_self and current and info.session_id == current:
                continue
            try:
                activity = datetime.fromtimestamp(info.mtime).astimezone(
                    timezone.utc)
            except (OSError, OverflowError, ValueError):
                activity = None
            if since is not None and (activity is None or activity < since):
                continue
            meta = read_session_meta(info.path)
            rows.append({
                "session_id": info.session_id,
                "session_uuid": info.session_id,
                "name": meta.get("name") or session_title(info.path),
                "agent": meta.get("agent"),
                "pinned_target": meta.get("pinned_target"),
                "pinned": bool(meta.get("pinned")),
                "last_activity_at": (
                    activity.isoformat(timespec="seconds")
                    if activity is not None else None
                ),
            })
        return rows

    def _search(
        self, rows: list[dict[str, Any]], grep: str, limit: int
    ) -> str:
        needle = grep.casefold()
        matched: list[dict[str, Any]] = []
        for row in rows:
            path = self.root / SESSIONS_DIR / f"{row['session_id']}.jsonl"
            count, newest = _scan_conversation(path, needle)
            if count:
                matched.append({
                    **row,
                    "match_count": count,
                    "snippets": [
                        _snippet(role, ts, text, needle)
                        for role, ts, text in newest
                    ],
                })
        if not matched:
            return _compact_json({
                "sessions": [],
                "matched": 0,
                "searched": len(rows),
                "note": (
                    f"No conversation in the {len(rows)} sessions searched "
                    f"contains {json.dumps(grep, ensure_ascii=False)}."
                ),
            })

        def render(returned: list[dict[str, Any]]) -> str:
            result = {
                "sessions": returned,
                "matched": len(matched),
                "returned": len(returned),
            }
            rest = len(matched) - len(returned)
            if rest > 0:
                result["more"] = (
                    f"{rest} more session{'s' if rest != 1 else ''} matched; "
                    "narrow the term or add since"
                )
            return _compact_json(result)

        returned = matched[:limit]
        content = render(returned)
        while len(content) > _GREP_BUDGET and len(returned) > 1:
            returned = returned[:-1]
            content = render(returned)
        return content


class ReadSessionTool(Tool):
    name: ClassVar[str] = "read_session"
    description: ClassVar[str] = (
        "读取当前项目里一个历史会话的当前分支消息，用 list_sessions 返回的 "
        "session_id 指定。offset 从最新一条往前跳过，grep 只保留内容命中 "
        "的消息（包含工具输出），since 按时间过滤。"
    )
    snippet: ClassVar[str] = "按 session_id 打开历史会话，分页读取消息原文"
    guidelines: ClassVar[tuple[str, ...]] = (
        "read_session 从最新消息往前分页；要看更早的内容，用返回的 next_offset。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "session_id": {
                "type": "string",
                "description": "list_sessions 返回的 session_id",
            },
            "offset": {
                "type": "integer",
                "description": "从最新消息往前跳过多少条，默认 0",
                "minimum": 0,
            },
            "limit": {
                "type": "integer",
                "description": (
                    f"最多返回多少条，默认 {_READ_DEFAULT_LIMIT}，"
                    f"上限 {_READ_MAX_LIMIT}"
                ),
            },
            "grep": {
                "type": "string",
                "description": "可选，大小写不敏感的文本过滤",
            },
            "since": {
                "type": "string",
                "description": "可选，ISO-8601 时间下界；无时间戳的消息会被略过",
            },
        },
        "required": ["session_id"],
        "additionalProperties": False,
    }
    danger: ClassVar[str] = "read"

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def execute(self, args: dict[str, Any]) -> ToolResult:
        try:
            session_id = args.get("session_id")
            if (
                not isinstance(session_id, str)
                or not session_id
                or len(session_id) > SESSION_ID_MAX_LEN
                or ".." in session_id
                or not SESSION_ID_RE.fullmatch(session_id)
            ):
                return error("invalid session_id")

            raw_offset = args.get("offset", 0)
            if isinstance(raw_offset, bool):
                return error("offset must be a non-negative integer")
            try:
                offset = int(raw_offset)
            except (TypeError, ValueError):
                return error("offset must be a non-negative integer")
            if offset < 0:
                return error("offset must be a non-negative integer")
            limit = _bounded_int(
                args.get("limit"),
                default=_READ_DEFAULT_LIMIT,
                minimum=1,
                maximum=_READ_MAX_LIMIT,
            )
            grep = args.get("grep")
            if grep is not None and not isinstance(grep, str):
                return error("grep must be a string")
            needle = grep.casefold() if grep is not None else None
            since = None
            if args.get("since") is not None:
                since = _parse_iso_timestamp(args["since"])
                if since is None:
                    return error("since must be a valid ISO-8601 timestamp")

            info = next(
                (
                    item for item in list_sessions(self.root)
                    if item.session_id == session_id
                ),
                None,
            )
            if info is None:
                return error("session is not available in the current project")

            messages = list(_iter_messages(info.path, needle, since))
            total = len(messages)
            end = max(0, total - offset)
            start = max(0, end - limit)
            page = [_compact_message(message) for message in messages[start:end]]

            def render() -> str:
                response: dict[str, Any] = {
                    "session_id": session_id,
                    "messages": page,
                    "total_matches": total,
                    "returned": len(page),
                    "offset": offset,
                }
                if total > offset + len(page):
                    response["next_offset"] = offset + len(page)
                return _compact_json(response)

            content = render()
            while len(content) > _READ_BUDGET and len(page) > 1:
                page.pop(0)
                content = render()
            return ToolResult(ok=True, content=content)
        except Exception as exc:
            return error(f"unable to read session: {exc}")


def _iter_messages(
    path: Path, needle: str | None, since: datetime | None
) -> Iterator[dict[str, Any]]:
    for node in _active_nodes(path):
        message = node.message
        if not isinstance(message, dict):
            continue
        if since is not None:
            try:
                stamp = (
                    datetime.fromtimestamp(node.ts, timezone.utc)
                    if isinstance(node.ts, (int, float))
                    and not isinstance(node.ts, bool)
                    else None
                )
            except (OSError, OverflowError, ValueError):
                stamp = None
            if stamp is None or stamp < since:
                continue
        if needle is not None and needle not in _message_text(message).casefold():
            continue
        yield {"message": message, "ts": node.ts}


def _compact_message(row: dict[str, Any]) -> dict[str, Any]:
    message = row["message"]
    compact: dict[str, Any] = {
        "role": message.get("role"),
        "timestamp": _timestamp(row["ts"]),
        "content": _truncate_content(message.get("content")),
    }
    if "tool_calls" in message:
        compact["tool_calls"] = _truncate_content(message.get("tool_calls"))
    if "tool_call_id" in message:
        compact["tool_call_id"] = message.get("tool_call_id")
    return compact
