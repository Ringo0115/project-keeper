# keeper — persistent project memory for AI agents
# Copyright (C) 2025 Mario Zechner (pi-agent, MIT)
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: MIT AND GPL-3.0-or-later

"""文件系统工具：读、列目录、写、文本搜索。所有路径限制在项目根目录内。"""

from __future__ import annotations

import contextvars
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar, Iterable, Iterator

from keeper.atomic_write import atomic_write_text
from keeper.tools.base import Tool, ToolResult, error
from keeper.tools.ignore import DEFAULT_IGNORED_DIRS, IgnoreRules, iter_files

MAX_BYTES = 1_000_000
# read_file 超过这个大小改用流式分段读，不再把整个文件载入内存；
# MAX_BYTES 仍用于 search 的跳过判断和 edit 的整文件替换上限。
STREAM_READ_THRESHOLD = 4 * 1024 * 1024
DEFAULT_MAX_LINES = 200
HARD_MAX_LINES = 1000
# 单次 read_file 结果的字节上限（移植自 pi-agent 的 50KB 工具输出上限）。
MAX_OUTPUT_BYTES = 50 * 1024

IGNORED_DIRS = DEFAULT_IGNORED_DIRS
PROTECTED_WRITE_DIRS = {".git", ".agent", "keeper"}
_PROTECTED_WRITE_DIRS_NORM = frozenset(
    os.path.normcase(name) for name in PROTECTED_WRITE_DIRS
)
_GIT_DIR_NORM = os.path.normcase(".git")

DEFAULT_MAX_ENTRIES = 200
HARD_MAX_ENTRIES = 1000

DEFAULT_MAX_RESULTS = 100
HARD_MAX_RESULTS = 500
MAX_SEARCH_LINE_CHARS = 200

# 单次工具调用越界写的授权标记：``approval.review`` 在 workspace-write
# 下对根外写返回 ASK，loop 在用户批准后用它包住这次执行。工具本身仍然
# 默认限制在项目根与额外可写根内，授权只对当前调用（同一线程上下文）生效。
OUTSIDE_WRITE_GRANTED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "keeper_outside_write_granted", default=False
)


@contextmanager
def granted_outside_write() -> Iterator[None]:
    """临时放行一次越界写；退出时恢复原值。"""
    token = OUTSIDE_WRITE_GRANTED.set(True)
    try:
        yield
    finally:
        OUTSIDE_WRITE_GRANTED.reset(token)


def _resolved_roots(roots: Iterable[Path | str]) -> tuple[Path, ...]:
    return tuple(Path(root).expanduser().resolve() for root in roots)


def resolve_path(
    root: Path,
    raw: str,
    *,
    allow_outside: bool = False,
    extra_roots: Iterable[Path | str] = (),
) -> Path:
    """解析路径；默认限制在项目根与额外可写根内，越界抛 ValueError。

    ``allow_outside`` 只在 full-access 模式下由工具注入；``extra_roots``
    是 workspace-write 下额外放行的目录（平台临时目录、部署方配置的根）。
    相对路径仍然相对项目根解析，绝对路径则原样使用。
    """
    root = Path(root).resolve()
    candidate = Path(raw)
    path = candidate if candidate.is_absolute() else root / candidate
    path = path.resolve()
    if allow_outside:
        return path
    roots = (root, *_resolved_roots(extra_roots))
    if not any(path.is_relative_to(allowed) for allowed in roots):
        raise ValueError(f"path escapes project root: {raw}")
    return path


def relative_path(root: Path, path: Path) -> str:
    try:
        return path.relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _relative_posix(root: Path, path: Path) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def ensure_writable(root: Path, path: Path, raw_path: str) -> str | None:
    """受保护目录内的目标返回错误文本，否则 ``None``。

    目录名按 ``os.path.normcase`` 规范化比较：Windows 的大小写变体
    （``.AGENT`` / ``Keeper`` / ``.GIT``）同样受保护；任意嵌套层级的
    ``.git`` 段也拒绝写入。``full-access`` / 额外可写根下的根外路径不受
    根内保护目录约束（与旧 ``write_file`` 的行为一致）。
    """
    try:
        rel = path.relative_to(Path(root).resolve())
    except ValueError:
        return None
    parts = rel.parts
    if parts and os.path.normcase(parts[0]) in _PROTECTED_WRITE_DIRS_NORM:
        return f"refusing to write inside '{parts[0]}': {raw_path}"
    for part in parts:
        if os.path.normcase(part) == _GIT_DIR_NORM:
            return f"refusing to write inside '.git': {raw_path}"
    return None


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _cap_output_bytes(text: str, max_bytes: int, start: int) -> str:
    """按完整行截断到字节上限，并给下一次读取的 start_line。

    第一行（含表头）自己就超限时不返回半行，只给提示。
    """
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    cut = raw[:max_bytes].rfind(b"\n")
    kept = raw[: max(cut, 0)].decode("utf-8", "ignore")
    # 内容 = 表头一行 + 正文若干行；正文行数等于保留部分里的换行数。
    kept_lines = kept.count("\n")
    if kept_lines == 0:
        # 表头之后的第一行自己就超过上限：不返回半行，也不建议从同一行重读。
        return (
            f"[line {start} is longer than {max_bytes} bytes and was omitted; "
            "use a narrower range with start_line/max_lines]"
        )
    omitted = len(raw) - len(kept.encode("utf-8"))
    next_start = start + kept_lines
    return (
        f"{kept}\n[truncated: {omitted} more bytes; "
        f"continue with start_line={next_start}]"
    )


def _stream_window(
    path: Path, start: int, max_lines: int
) -> tuple[list[str], int, bool]:
    """从 ``start`` 行起最多取 ``max_lines`` 行，不把整个文件读进内存。

    返回 ``(chunk, 实际读到的行数, 后面是否还有行)``。触发 ``max_lines`` 时
    读到的行数是 ``start + len(chunk)``；到 EOF 时是文件总行数。
    """
    chunk: list[str] = []
    index = 0
    has_more = False
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        for raw_line in handle:
            index += 1
            if index < start:
                continue
            if len(chunk) < max_lines:
                chunk.append(raw_line.rstrip("\r\n"))
            else:
                has_more = True
                break
    return chunk, index, has_more


class ReadFileTool(Tool):
    name: ClassVar[str] = "read_file"
    description: ClassVar[str] = (
        "读取项目里的一个文本文件，返回带行号的内容。"
        "路径相对于项目根目录；大文件用 start_line / max_lines 分段读。"
    )
    snippet: ClassVar[str] = "读取项目里的文本文件，返回带行号的内容"
    guidelines: ClassVar[tuple[str, ...]] = (
        "读文件用 read_file。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对项目根目录的文件路径"},
            "start_line": {
                "type": "integer",
                "description": "从第几行开始读（1 起），默认 1",
            },
            "max_lines": {
                "type": "integer",
                "description": f"最多返回多少行，默认 {DEFAULT_MAX_LINES}，上限 {HARD_MAX_LINES}",
            },
        },
        "required": ["path"],
    }
    danger: ClassVar[str] = "read"

    def __init__(
        self,
        root: Path,
        *,
        allow_outside: bool = False,
        extra_roots: Iterable[Path | str] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_outside = allow_outside
        self.extra_roots = _resolved_roots(extra_roots)

    def execute(self, args: dict[str, Any]) -> ToolResult:
        raw_path = args.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return error("path is required")

        try:
            path = resolve_path(
                self.root,
                raw_path,
                allow_outside=self.allow_outside or OUTSIDE_WRITE_GRANTED.get(),
                extra_roots=self.extra_roots,
            )
        except ValueError as exc:
            return error(str(exc))

        if not path.exists():
            return error(f"file not found: {raw_path}")
        if path.is_dir():
            return error(f"'{raw_path}' is a directory, not a file")

        try:
            size = path.stat().st_size
        except OSError as exc:
            return error(f"cannot stat '{raw_path}': {exc}")

        # 先读文件头部判断二进制，避免把超大二进制整个载入内存。
        try:
            with path.open("rb") as handle:
                head = handle.read(4096)
        except OSError as exc:
            return error(f"cannot read '{raw_path}': {exc}")
        if b"\x00" in head:
            return error(f"'{raw_path}' looks like a binary file")

        label = relative_path(self.root, path)
        if size == 0:
            return ToolResult(ok=True, content=f"{label} is empty")

        start = max(1, _as_int(args.get("start_line"), 1))
        max_lines = min(
            HARD_MAX_LINES,
            max(1, _as_int(args.get("max_lines"), DEFAULT_MAX_LINES)),
        )

        if size <= STREAM_READ_THRESHOLD:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return error(f"cannot read '{raw_path}': {exc}")
            lines = text.splitlines()
            total = len(lines)
            if total == 0:
                return ToolResult(ok=True, content=f"{label} is empty")
            start = min(start, total)
            end = min(total, start + max_lines - 1)
            chunk = lines[start - 1 : end]
            header = f"{label} (lines {start}-{end} of {total})"
            if end < total:
                header += (
                    f"\n[truncated: {total - end} more lines; "
                    f"continue with start_line={end + 1}]"
                )
        else:
            chunk, total_seen, has_more = _stream_window(path, start, max_lines)
            if not chunk:
                return ToolResult(
                    ok=True,
                    content=(
                        f"{label} has {total_seen} line(s); "
                        f"start_line={start} is beyond the end"
                    ),
                )
            end = start + len(chunk) - 1
            if has_more:
                header = (
                    f"{label} (lines {start}-{end})\n"
                    f"[truncated: more lines; "
                    f"continue with start_line={end + 1}]"
                )
            else:
                header = f"{label} (lines {start}-{end}, end of file)"

        numbered = "\n".join(
            f"{start + offset:>5}\t{line}" for offset, line in enumerate(chunk)
        )
        content = _cap_output_bytes(
            f"{header}\n{numbered}", MAX_OUTPUT_BYTES, start
        )
        return ToolResult(ok=True, content=content)


class ListDirTool(Tool):
    name: ClassVar[str] = "list_dir"
    description: ClassVar[str] = (
        "列出项目里一个目录的直接内容（不递归）。目录以 / 结尾；"
        "自动跳过依赖目录、构建产物和 .gitignore 命中的条目。"
    )
    snippet: ClassVar[str] = "列出目录的直接内容（不递归）"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "相对项目根目录的目录路径，默认 '.'",
            },
            "max_entries": {
                "type": "integer",
                "description": f"最多返回多少条，默认 {DEFAULT_MAX_ENTRIES}，上限 {HARD_MAX_ENTRIES}",
            },
        },
        "required": [],
    }
    danger: ClassVar[str] = "read"

    def __init__(
        self,
        root: Path,
        *,
        allow_outside: bool = False,
        extra_roots: Iterable[Path | str] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_outside = allow_outside
        self.extra_roots = _resolved_roots(extra_roots)

    def execute(self, args: dict[str, Any]) -> ToolResult:
        raw_path = _as_str(args.get("path")) or "."
        if not raw_path.strip():
            raw_path = "."

        try:
            path = resolve_path(
                self.root,
                raw_path,
                allow_outside=self.allow_outside or OUTSIDE_WRITE_GRANTED.get(),
                extra_roots=self.extra_roots,
            )
        except ValueError as exc:
            return error(str(exc))
        if not path.exists():
            return error(f"directory not found: {raw_path}")
        if not path.is_dir():
            return error(f"'{raw_path}' is a file, not a directory")

        try:
            rules = IgnoreRules.load(self.root)
            entries = [
                entry
                for entry in path.iterdir()
                if not rules.ignored(
                    _relative_posix(self.root, entry), is_dir=entry.is_dir()
                )
            ]
        except OSError as exc:
            return error(f"cannot list '{raw_path}': {exc}")

        entries.sort(key=lambda entry: (not entry.is_dir(), entry.name.lower()))
        total = len(entries)
        max_entries = min(
            HARD_MAX_ENTRIES,
            max(1, _as_int(args.get("max_entries"), DEFAULT_MAX_ENTRIES)),
        )
        shown = entries[:max_entries]
        label = relative_path(self.root, path)
        if total == 0:
            return ToolResult(ok=True, content=f"{label} is empty")

        lines = [
            f"{entry.name}/" if entry.is_dir() else entry.name for entry in shown
        ]
        header = f"{label} ({len(shown)} of {total} entries)"
        if len(shown) < total:
            header += f"\n[truncated: {total - len(shown)} more entries]"
        return ToolResult(ok=True, content=header + "\n" + "\n".join(lines))


class WriteFileTool(Tool):
    name: ClassVar[str] = "write_file"
    description: ClassVar[str] = (
        "新建或覆盖项目里的一个文本文件。路径相对于项目根目录；"
        "父目录会自动创建。覆盖已有文件前会请求用户确认（展示 diff）。"
    )
    snippet: ClassVar[str] = "新建或覆盖项目文件"
    guidelines: ClassVar[tuple[str, ...]] = (
        "整文件重写用 write_file。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对项目根目录的文件路径"},
            "content": {"type": "string", "description": "要写入的完整文件内容"},
        },
        "required": ["path", "content"],
    }
    danger: ClassVar[str] = "write"

    def __init__(
        self,
        root: Path,
        *,
        allow_outside: bool = False,
        extra_roots: Iterable[Path | str] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_outside = allow_outside
        self.extra_roots = _resolved_roots(extra_roots)

    def execute(self, args: dict[str, Any]) -> ToolResult:
        raw_path = args.get("path")
        content = args.get("content")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return error("path is required")
        if not isinstance(content, str):
            return error("content is required (use an empty string to empty a file)")

        try:
            path = resolve_path(
                self.root,
                raw_path,
                allow_outside=self.allow_outside or OUTSIDE_WRITE_GRANTED.get(),
                extra_roots=self.extra_roots,
            )
        except ValueError as exc:
            return error(str(exc))

        protected = ensure_writable(self.root, path, raw_path)
        if protected:
            return error(protected)
        if path.exists() and path.is_dir():
            return error(f"'{raw_path}' is a directory, not a file")

        existed = path.exists()
        try:
            atomic_write_text(str(path), content, newline="\n")
        except OSError as exc:
            return error(f"cannot write '{raw_path}': {exc}")

        action = "overwrote" if existed else "created"
        size = len(content.encode("utf-8"))
        lines = len(content.splitlines())
        return ToolResult(
            ok=True,
            content=f"{action} {relative_path(self.root, path)} ({size} bytes, {lines} lines)",
        )


class SearchTool(Tool):
    name: ClassVar[str] = "search"
    description: ClassVar[str] = (
        "在项目里做纯文本搜索（区分大小写的子串匹配），返回 file:line: 匹配行。"
        "自动跳过二进制文件、超大文件、依赖/构建目录和 .gitignore 命中的文件。"
    )
    snippet: ClassVar[str] = "搜索文件内容（纯文本子串匹配）"
    guidelines: ClassVar[tuple[str, ...]] = (
        "搜内容用 search；按文件名找文件用 glob。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "要查找的文本（不按正则解析）"},
            "path": {
                "type": "string",
                "description": "相对项目根目录的搜索起点（文件或目录），默认 '.'",
            },
            "max_results": {
                "type": "integer",
                "description": f"最多返回多少条，默认 {DEFAULT_MAX_RESULTS}，上限 {HARD_MAX_RESULTS}",
            },
        },
        "required": ["pattern"],
    }
    danger: ClassVar[str] = "read"

    def __init__(
        self,
        root: Path,
        *,
        allow_outside: bool = False,
        extra_roots: Iterable[Path | str] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_outside = allow_outside
        self.extra_roots = _resolved_roots(extra_roots)

    def execute(self, args: dict[str, Any]) -> ToolResult:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return error("pattern is required")

        raw_path = _as_str(args.get("path")) or "."
        if not raw_path.strip():
            raw_path = "."

        try:
            target = resolve_path(
                self.root,
                raw_path,
                allow_outside=self.allow_outside or OUTSIDE_WRITE_GRANTED.get(),
                extra_roots=self.extra_roots,
            )
        except ValueError as exc:
            return error(str(exc))
        if not target.exists():
            return error(f"path not found: {raw_path}")

        max_results = min(
            HARD_MAX_RESULTS,
            max(1, _as_int(args.get("max_results"), DEFAULT_MAX_RESULTS)),
        )
        results: list[str] = []
        truncated = False
        rules = IgnoreRules.load(self.root)

        for file_path in iter_files(self.root, target, rules):
            if len(results) >= max_results:
                truncated = True
                break
            for match in self._search_file(file_path, pattern):
                results.append(match)
                if len(results) >= max_results:
                    truncated = True
                    break

        label = relative_path(self.root, target)
        if not results:
            return ToolResult(
                ok=True,
                content=f"no matches for {pattern!r} under {label}",
            )

        header = f"{len(results)} match(es) for {pattern!r} under {label}"
        if truncated:
            header += (
                f"\n[truncated: stopped at {max_results}; "
                "narrow the pattern or path for more]"
            )
        return ToolResult(ok=True, content=header + "\n" + "\n".join(results))

    # ---------- 内部 ----------

    def _search_file(self, path: Path, pattern: str) -> Iterator[str]:
        try:
            if path.stat().st_size > MAX_BYTES:
                return
            data = path.read_bytes()
        except OSError:
            return
        if b"\x00" in data[:4096]:
            return

        text = data.decode("utf-8", errors="replace")
        rel = relative_path(self.root, path)
        for lineno, line in enumerate(text.splitlines(), 1):
            if pattern not in line:
                continue
            snippet = line.strip()
            if len(snippet) > MAX_SEARCH_LINE_CHARS:
                snippet = snippet[: MAX_SEARCH_LINE_CHARS - 1] + "…"
            yield f"{rel}:{lineno}: {snippet}"