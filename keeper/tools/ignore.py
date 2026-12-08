# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""项目遍历的忽略规则：常见产物目录 + 根 ``.gitignore`` 的简化解析。

``SearchTool`` / ``GlobTool`` / ``ListDirTool`` 共用同一套规则，避免三处
各写一份「跳过哪些目录」。

``.gitignore`` 只读项目根一份，支持空行、``#`` 注释、``!`` 取反、尾部
``/``（仅目录）、前导 ``/``（锚定根）、``*`` ``?`` ``[...]`` 和 ``**``。
不支持嵌套 ``.gitignore`` 和全局 ignore；取反不能恢复已被跳过的目录内部
的文件——遍历时目录一旦命中就整棵跳过。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

# 常见产物目录：即使项目没有 .gitignore，也不该让它们淹没搜索和列举。
DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".agent",
        "__pycache__",
        "node_modules",
        "dist",
        "build",
        "target",
        ".venv",
        "venv",
        "env",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
        ".turbo",
        ".cache",
        "coverage",
    }
)


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """把 glob 模式转成分段感知的正则。

    ``*`` 和 ``?`` 不跨 ``/``；``**`` 跨目录，``**/`` 还能匹配零层。
    ``[...]`` 原样保留（``[!a]`` 转成 ``[^a]``）。
    """
    regex: list[str] = []
    index, length = 0, len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if index + 1 < length and pattern[index + 1] == "*":
                index += 2
                if index < length and pattern[index] == "/":
                    regex.append("(?:.*/)?")
                    index += 1
                else:
                    regex.append(".*")
            else:
                regex.append("[^/]*")
                index += 1
        elif char == "?":
            regex.append("[^/]")
            index += 1
        elif char == "[":
            end = pattern.find("]", index + 1)
            if end == -1:
                regex.append(re.escape(char))
                index += 1
            else:
                expr = pattern[index + 1 : end]
                if expr.startswith("!"):
                    expr = "^" + expr[1:]
                regex.append(f"[{expr}]")
                index = end + 1
        else:
            regex.append(re.escape(char))
            index += 1
    return re.compile("^" + "".join(regex) + "$")


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool
    # 不含斜杠的模式按 basename 匹配任意层级（gitignore 语义）。
    name_only: bool


def _rule_from_line(line: str) -> _Rule | None:
    line = line.rstrip()
    if not line or line.startswith("#"):
        return None
    negated = line.startswith("!")
    if negated:
        line = line[1:]
    if not line:
        return None
    dir_only = line.endswith("/")
    if dir_only:
        line = line[:-1]
    anchored = line.startswith("/") or "/" in line
    if line.startswith("/"):
        line = line[1:]
    if not line:
        return None
    return _Rule(
        regex=glob_to_regex(line),
        negated=negated,
        dir_only=dir_only,
        name_only=not anchored,
    )


class IgnoreRules:
    """一组按顺序求值的忽略规则；最后命中的规则决定结果。"""

    def __init__(self, rules: list[_Rule]) -> None:
        self._rules = rules

    @classmethod
    def load(cls, root: Path) -> "IgnoreRules":
        """默认目录规则在前，项目根 ``.gitignore`` 在后（后者可以取反）。"""
        rules = [
            _Rule(
                regex=glob_to_regex(name),
                negated=False,
                dir_only=True,
                name_only=True,
            )
            for name in sorted(DEFAULT_IGNORED_DIRS)
        ]
        try:
            raw = (Path(root) / ".gitignore").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            return cls(rules)
        for line in raw.splitlines():
            rule = _rule_from_line(line)
            if rule is not None:
                rules.append(rule)
        return cls(rules)

    def ignored(self, rel_posix: str, *, is_dir: bool) -> bool:
        rel = rel_posix.strip("/")
        if not rel:
            return False
        name = rel.rsplit("/", 1)[-1]
        result = False
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                continue
            subject = name if rule.name_only else rel
            if rule.regex.match(subject):
                result = not rule.negated
        return result


def _relative(root: Path, path: Path) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def iter_files(root: Path, target: Path, rules: IgnoreRules) -> Iterator[Path]:
    """遍历 ``target`` 下的文件，跳过忽略规则命中的目录与文件。

    显式指定的起点不过滤：``search(path="node_modules")`` 仍然生效。
    """
    root = Path(root).resolve()
    target = Path(target)
    if target.is_file():
        yield target
        return
    for dirpath, dirnames, filenames in os.walk(target):
        directory = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            child = directory / name
            if rules.ignored(_relative(root, child), is_dir=True):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            child = directory / name
            if rules.ignored(_relative(root, child), is_dir=False):
                continue
            yield child
