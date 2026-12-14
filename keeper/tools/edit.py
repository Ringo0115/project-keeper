# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""精确替换文件里的一段文本（只写目标段落，不重写整个文件）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from keeper.atomic_write import atomic_write_text
from keeper.tools.base import Tool, ToolResult, error
from keeper.tools.fs import (
    MAX_BYTES,
    OUTSIDE_WRITE_GRANTED,
    ensure_writable,
    relative_path,
    resolve_path,
)


class EditTool(Tool):
    name: ClassVar[str] = "edit"
    description: ClassVar[str] = (
        "精确替换文件里的一段文本。old_string 必须在文件中唯一出现；"
        "出现多次时加更多上下文，或设 replace_all=true。"
        "比 write_file 更适合小改动，不会重写整个文件。"
    )
    snippet: ClassVar[str] = "精确替换文件里的一段文本"
    guidelines: ClassVar[tuple[str, ...]] = (
        "小改动优先用 edit，不要用 write_file 重写整个文件。",
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对项目根目录的文件路径"},
            "old_string": {
                "type": "string",
                "description": "要替换的原文，必须在文件中唯一出现",
            },
            "new_string": {"type": "string", "description": "替换后的文本"},
            "replace_all": {
                "type": "boolean",
                "description": "允许替换全部出现，默认 false",
            },
        },
        "required": ["path", "old_string", "new_string"],
    }
    danger: ClassVar[str] = "write"

    def __init__(
        self,
        root: Path,
        *,
        allow_outside: bool = False,
        extra_roots: tuple[Path, ...] | list[Path] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_outside = allow_outside
        self.extra_roots = tuple(
            Path(extra).expanduser().resolve() for extra in extra_roots
        )

    def execute(self, args: dict[str, Any]) -> ToolResult:
        raw_path = args.get("path")
        old_string = args.get("old_string")
        new_string = args.get("new_string")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return error("path is required")
        if not isinstance(old_string, str) or not isinstance(new_string, str):
            return error("old_string and new_string are required")
        if not old_string:
            return error("old_string must not be empty")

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
        if size > MAX_BYTES:
            return error(
                f"file too large ({size} bytes, limit {MAX_BYTES}): {raw_path}"
            )

        try:
            raw = path.read_bytes()
        except OSError as exc:
            return error(f"cannot read '{raw_path}': {exc}")
        if b"\x00" in raw[:4096]:
            return error(f"'{raw_path}' looks like a binary file")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return error(f"'{raw_path}' is not a UTF-8 text file")

        # 统一按 LF 匹配；写回时恢复原文件的换行风格，避免整文件 diff。
        crlf = "\r\n" in text
        content = text.replace("\r\n", "\n") if crlf else text
        count = content.count(old_string)
        if count == 0:
            return error(f"old_string not found in {raw_path}")
        replace_all = args.get("replace_all") is True
        if count > 1 and not replace_all:
            return error(
                f"old_string appears {count} times in {raw_path}; "
                "add surrounding context or set replace_all=true"
            )

        protected = ensure_writable(self.root, path, raw_path)
        if protected:
            return error(protected)

        new_content = content.replace(
            old_string, new_string, -1 if replace_all else 1
        )
        replacements = count if replace_all else 1
        try:
            atomic_write_text(
                str(path),
                new_content,
                newline="\r\n" if crlf else "\n",
            )
        except Exception as exc:  # 工具不能把异常抛给 agent
            return error(f"cannot write '{raw_path}': {exc}")

        return ToolResult(
            ok=True,
            content=(
                f"edited {relative_path(self.root, path)} "
                f"({replacements} replacement(s))"
            ),
        )
