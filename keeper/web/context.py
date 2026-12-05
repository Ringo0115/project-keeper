"""项目上下文面板的数据：把 keeper 的磁盘状态翻译成前端的 ProjectPageData。

为什么单独成模块：``web/app.py`` 只负责路由和线程切换，真正阻塞的磁盘读
（记忆 Markdown、会话 JSONL、配置）集中在这里，路由层用 ``asyncio.to_thread``
调用即可。页面是只读视图，任何单个文件读失败都降级为「文件不存在/跳过」，
不让一个坏文件把整个面板打成 500。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from keeper.config import load_config
from keeper.memory import (
    FILE_NAMES,
    MemoryOpError,
    _entry_content,
    file_budget,
    inject_view,
    is_pinned,
    memory_path,
    memory_tokens,
    over_soft_budget,
    parse_entries,
    read_memory_text,
)
from keeper.projects import Project
from keeper.session import SESSIONS_DIR

# 前端只认 goals/state/decisions/lessons 四个键。keeper 没有 goals 文件，
# 其余三项映射到项目 keeper/ 下的真实文件。
# 每项：(前端 key, 文件名, keeper 内部 key；goals 为 None)。
_MEMORY_FILES: tuple[tuple[str, str, str | None], ...] = (
    ("goals", "PROJECT_GOALS.md", None),
    ("state", FILE_NAMES["project_state"], "project_state"),
    ("decisions", FILE_NAMES["decisions"], "decisions"),
    ("lessons", FILE_NAMES["lessons"], "lessons"),
)

_TITLE_MAX_CHARS = 60


def _read_memory(root: Path, name: str) -> str | None:
    """读取记忆文件；读失败一律当作不存在。"""
    try:
        return read_memory_text(root, name)
    except (OSError, UnicodeDecodeError, MemoryOpError):
        return None


def _relative_memory_path(root: Path, name: str) -> str:
    """记忆文件相对项目根的 POSIX 路径（页面这样打印）。"""
    return memory_path(root, name).relative_to(Path(root).resolve()).as_posix()


def _memory_entry(entry) -> dict[str, Any]:
    mem = entry.mem or {}
    text = _entry_content(entry)
    return {
        "id": mem.get("id"),
        "text": text,
        "section": entry.section,
        "created": mem.get("created"),
        "touched": mem.get("touched"),
        "by": None,
        "edited": None,
        "pinned": is_pinned(entry),
        "tokens": memory_tokens(text),
    }


def _memory_file(
    root: Path,
    frontend_key: str,
    file_name: str,
    internal_key: str | None,
    context_window: int,
) -> dict[str, Any]:
    path = _relative_memory_path(root, file_name)
    # goals 在 keeper 里没有对应文件，恒为不存在、无条目、无预算。
    if internal_key is None:
        return {
            "key": frontend_key,
            "path": path,
            "exists": False,
            "tokens": 0,
            "loads": 0,
            "budget": None,
            "budget_tokens": None,
            "over_soft": False,
            "count": None,
            "entries": [],
        }

    text = _read_memory(root, file_name)
    exists = text is not None
    budget = file_budget(internal_key, context_window)
    hard = budget["hard"] if budget else 0
    entries = parse_entries(text)
    return {
        "key": frontend_key,
        "path": path,
        "exists": exists,
        "tokens": memory_tokens(text),
        "loads": memory_tokens(inject_view(text, internal_key, hard)),
        "budget": budget,
        "budget_tokens": budget["hard"] if budget else None,
        "over_soft": over_soft_budget(text, internal_key, context_window),
        "count": len(entries),
        "entries": [_memory_entry(entry) for entry in entries],
    }


def _session_title(path: Path) -> str | None:
    """会话文件里第一条 user 字符串内容，压成一行截 60 字。"""
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    # 进程被杀时可能留下半行，跳过。
                    continue
                if not isinstance(record, dict) or record.get("type") != "message":
                    continue
                message = record.get("message")
                if not isinstance(message, dict) or message.get("role") != "user":
                    continue
                content = message.get("content")
                if not isinstance(content, str):
                    continue
                title = " ".join(content.split())
                return title[:_TITLE_MAX_CHARS] or None
    except (OSError, UnicodeDecodeError):
        return None
    return None


def _sessions(root: Path) -> list[dict[str, Any]]:
    sessions_dir = Path(root).resolve() / SESSIONS_DIR
    try:
        files = list(sessions_dir.glob("*.jsonl"))
    except OSError:
        return []

    stamped: list[tuple[float, Path]] = []
    for path in files:
        try:
            stamped.append((path.stat().st_mtime, path))
        except OSError:
            continue
    stamped.sort(key=lambda item: item[0], reverse=True)

    return [
        {
            "id": path.stem,
            "agent": "keeper",
            "title": _session_title(path),
            "at": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
            "tokens": None,
            "artifacts": 0,
            "unfinished": False,
        }
        for mtime, path in stamped
    ]


def project_context_payload(project: Project) -> dict[str, Any]:
    """组装项目页的上下文数据；阻塞 IO，调用方放到线程里跑。"""
    root = Path(project.root)
    context_window = load_config().context_window
    files = [
        _memory_file(root, key, file_name, internal_key, context_window)
        for key, file_name, internal_key in _MEMORY_FILES
    ]
    counts = {item["key"]: (item["count"] or 0) for item in files}
    return {
        "project": {
            "id": project.id,
            "name": project.name,
            "workspace": str(project.root),
            "path": str(project.root),
            "exists": root.is_dir(),
        },
        "now": datetime.now().isoformat(timespec="seconds"),
        "sessions": _sessions(root),
        "artifacts": [],
        "by_agent": {},
        "tokens": None,
        "memory": {
            "exists": any(item["exists"] for item in files),
            "loads": sum(item["loads"] for item in files),
            "files": files,
        },
        "learnings": counts["decisions"] + counts["lessons"],
        "stale": False,
    }