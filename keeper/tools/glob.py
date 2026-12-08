# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""按文件名模式查找文件（只读）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, ClassVar

from keeper.tools.base import Tool, ToolResult, error
from keeper.tools.fs import relative_path, resolve_path
from keeper.tools.ignore import IgnoreRules, glob_to_regex, iter_files

DEFAULT_MAX_RESULTS = 200
HARD_MAX_RESULTS = 2000


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _relative_to(base: Path, path: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return os.path.relpath(path, base).replace(os.sep, "/")


class GlobTool(Tool):
    name: ClassVar[str] = "glob"
    description: ClassVar[str] = (
        "按文件名模式查找项目里的文件（不搜内容）。pattern 相对 path 起点，"
        "支持 * ? [...] 和 **（跨目录），例如 '**/*.py'、'src/*.ts'。"
        "只返回文件；自动跳过忽略目录和 .gitignore 命中的文件。"
    )
    snippet: ClassVar[str] = "按文件名模式查找文件（支持 ** 递归）"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "文件名模式；递归用 '**/*.py'，单层用 '*.py'",
            },
            "path": {
                "type": "string",
                "description": "相对项目根目录的搜索起点（文件或目录），默认 '.'",
            },
            "max_results": {
                "type": "integer",
                "description": (
                    f"最多返回多少条，默认 {DEFAULT_MAX_RESULTS}，"
                    f"上限 {HARD_MAX_RESULTS}"
                ),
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
        extra_roots: tuple[Path, ...] | list[Path] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.allow_outside = allow_outside
        self.extra_roots = tuple(
            Path(extra).expanduser().resolve() for extra in extra_roots
        )

    def execute(self, args: dict[str, Any]) -> ToolResult:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return error("pattern is required")
        pattern = pattern.strip().lstrip("/")

        raw_path = args.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raw_path = "."
        try:
            target = resolve_path(
                self.root,
                raw_path,
                allow_outside=self.allow_outside,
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
        regex = glob_to_regex(pattern)
        rules = IgnoreRules.load(self.root)

        results: list[Path] = []
        truncated = False
        single = target.is_file()
        for file_path in iter_files(self.root, target, rules):
            subject = target.name if single else _relative_to(target, file_path)
            if not regex.match(subject):
                continue
            results.append(file_path)
            if len(results) >= max_results:
                truncated = True
                break

        label = relative_path(self.root, target)
        if not results:
            return ToolResult(
                ok=True, content=f"no files matching {pattern!r} under {label}"
            )

        header = f"{len(results)} file(s) matching {pattern!r} under {label}"
        if truncated:
            header += (
                f"\n[truncated: stopped at {max_results}; "
                "narrow the pattern or path for more]"
            )
        body = "\n".join(relative_path(self.root, path) for path in results)
        return ToolResult(ok=True, content=header + "\n" + body)
