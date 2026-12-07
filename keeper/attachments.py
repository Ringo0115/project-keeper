# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Chat attachments turned into model-visible content.

The composer uploads files and sends ``attachments: [{path, mime, ...}]`` on
``/inject``; the same files also appear in the ``<attached_files>`` text
block. Text-only paths let a *worker* CLI open a file itself, but a manager
call to a text+vision model cannot see an image unless it travels as an
image block. This module validates the list and builds OpenAI-style content
blocks (``image_url`` with a data URL), which all four protocol adapters
already translate.

Only images become blocks; everything else stays as the text pointer.
"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any

# The four protocol adapters accept these; other types stay text-only.
IMAGE_MIME_TYPES = frozenset({
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
})
# One image is ~1k tokens on the wire; keep a single file bounded.
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS = 10

_MIME_ALIASES = {"image/jpg": "image/jpeg"}


def _clean_mime(value: Any, path: Path) -> str:
    if isinstance(value, str) and value.strip():
        mime = value.strip().lower()
    else:
        mime = (mimetypes.guess_type(str(path))[0] or "").lower()
    return _MIME_ALIASES.get(mime, mime)


def normalize_attachments(raw: Any, root: Path) -> list[dict[str, Any]]:
    """Validate the inject body's ``attachments`` and resolve paths.

    Relative paths resolve against the project root and may not escape it
    (an upload lives in the workspace). Absolute paths are the composer's
    "local file" mode — the user picked that file, so they are allowed.
    Raises ``ValueError`` on a malformed list (the route turns it into 422).
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("attachments must be a list")
    if len(raw) > MAX_ATTACHMENTS:
        raise ValueError(
            f"at most {MAX_ATTACHMENTS} attachments per message")
    root = Path(root).resolve()
    cleaned: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each attachment must be an object")
        path = item.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("each attachment needs a path")
        candidate = Path(path.strip())
        if not candidate.is_absolute():
            candidate = (root / candidate).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                raise ValueError(
                    "attachment path escapes the project workspace") from None
        else:
            candidate = candidate.resolve()
        mime = _clean_mime(item.get("mime"), candidate)
        if mime in IMAGE_MIME_TYPES and candidate.is_file():
            try:
                size = candidate.stat().st_size
            except OSError:
                size = 0
            if size > MAX_IMAGE_BYTES:
                raise ValueError(
                    f"{candidate.name} is larger than "
                    f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB")
        cleaned.append({"path": str(candidate), "mime": mime})
    return cleaned


def _resolve(path: str, root: Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path(root) / candidate
    return candidate


def build_user_content(
    text: str, attachments: list[dict[str, Any]] | None, root: Path
) -> str | list[dict[str, Any]]:
    """Return a string, or ``[text, image_url, ...]`` when images exist."""
    if not attachments:
        return text
    blocks: list[dict[str, Any]] = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        path_value = attachment.get("path")
        if not isinstance(path_value, str) or not path_value:
            continue
        path = _resolve(path_value, root)
        mime = _clean_mime(attachment.get("mime"), path)
        if mime not in IMAGE_MIME_TYPES:
            continue
        try:
            if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
                continue
            data = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError:
            continue
        blocks.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{data}"},
        })
    if not blocks:
        return text
    return [{"type": "text", "text": text}, *blocks]


__all__ = [
    "IMAGE_MIME_TYPES",
    "MAX_ATTACHMENTS",
    "MAX_IMAGE_BYTES",
    "build_user_content",
    "normalize_attachments",
]
