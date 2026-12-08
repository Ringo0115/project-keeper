# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The ``<use_skill>`` block a composer-picked skill adds to a message.

FastAPI-free, like Orbital's ``_skill_formatter``. The inject route builds it
after the attachment block and before the user's text, before the manager /
worker split, so every backend gets the same text:

    <use_skill name="task-planning" path="/abs/ws/keeper/skills/task-planning/SKILL.md">
    The user chose this skill for this message. Read the file at `path` before acting and follow it.
    </use_skill>

A pointer, not the body: skills may reference sibling files by relative path,
and the agent reads SKILL.md itself. The exception is a skill outside the
project root (a shared global/home skill): the manager's read tools cannot
open it in workspace-write mode, so the body travels inline (capped), marked
``inline="true"``.

Keep in sync: web/src/lib/skill-parsing.ts (buildSkillBlock / parseSkillBlock).
"""

from __future__ import annotations

import os

SKILL_INLINE_CAP_BYTES = 32 * 1024

_POINTER_LINE = (
    "The user chose this skill for this message. "
    "Read the file at `path` before acting and follow it."
)
_INLINE_LINE = (
    "The user chose this skill for this message. Its SKILL.md is below "
    "(the path is outside what you can read); follow it."
)
_CLOSE = "</use_skill>"


def _attr(value: str) -> str:
    return (value.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _cap(body: str) -> str:
    raw = body.encode("utf-8")
    if len(raw) <= SKILL_INLINE_CAP_BYTES:
        return body
    head = raw[:SKILL_INLINE_CAP_BYTES].decode("utf-8", errors="ignore")
    return (head + f"\n[… truncated: SKILL.md is {len(raw)} bytes, "
            f"only the first {SKILL_INLINE_CAP_BYTES} are shown]")


def format_skill_prefix(name: str, path: str, *, inline_body: str | None = None) -> str:
    """Build the block; always ends with ``\\n\\n`` so the user's text follows
    on its own paragraph."""
    attrs = f'name="{_attr(name)}" path="{_attr(path)}"'
    if inline_body is None:
        return f"<use_skill {attrs}>\n{_POINTER_LINE}\n{_CLOSE}\n\n"
    # A closing tag inside the body would end the block early for every
    # parser downstream (title strip, FE chip); neutralize it.
    body = _cap(inline_body).replace(_CLOSE, "&lt;/use_skill&gt;").rstrip("\n")
    return (f'<use_skill {attrs} inline="true">\n{_INLINE_LINE}\n'
            f"<skill_content>\n{body}\n</skill_content>\n{_CLOSE}\n\n")


def read_skill_body(path: str) -> str | None:
    """The SKILL.md text, or None when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def inside_root(root, path: str) -> bool:
    """True when ``path`` resolves inside the project root (readable by the
    manager's workspace-scoped tools)."""
    try:
        root_real = os.path.realpath(root)
        return os.path.commonpath(
            (os.path.realpath(path), root_real)) == root_real
    except (OSError, ValueError):
        return False
