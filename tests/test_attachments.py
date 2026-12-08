# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""U6: chat image attachments become model-visible content blocks."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from keeper.attachments import (
    MAX_IMAGE_BYTES,
    build_user_content,
    normalize_attachments,
)
from keeper.compaction import estimate_tokens

# 1x1 transparent PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_normalize_resolves_relative_paths_inside_the_workspace(
    tmp_path: Path,
) -> None:
    image = tmp_path / "uploads" / "shot.png"
    image.parent.mkdir()
    image.write_bytes(PNG)

    cleaned = normalize_attachments(
        [{"path": "uploads/shot.png", "mime": "image/png"}], tmp_path)
    assert cleaned == [{"path": str(image), "mime": "image/png"}]


def test_normalize_guesses_mime_when_absent(tmp_path: Path) -> None:
    image = tmp_path / "shot.png"
    image.write_bytes(PNG)
    cleaned = normalize_attachments([{"path": str(image)}], tmp_path)
    assert cleaned[0]["mime"] == "image/png"


def test_normalize_rejects_paths_escaping_the_workspace(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        normalize_attachments([{"path": "../outside.png"}], tmp_path)


def test_normalize_rejects_malformed_or_oversized_inputs(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        normalize_attachments("nope", tmp_path)
    with pytest.raises(ValueError):
        normalize_attachments([{"mime": "image/png"}], tmp_path)

    huge = tmp_path / "huge.png"
    huge.write_bytes(b"\0" * (MAX_IMAGE_BYTES + 1))
    with pytest.raises(ValueError):
        normalize_attachments([{"path": str(huge)}], tmp_path)


def test_build_user_content_adds_image_blocks(tmp_path: Path) -> None:
    image = tmp_path / "shot.png"
    image.write_bytes(PNG)
    blocks = build_user_content(
        "看图", [{"path": str(image), "mime": "image/png"}], tmp_path)
    assert isinstance(blocks, list)
    assert blocks[0] == {"type": "text", "text": "看图"}
    assert blocks[1]["type"] == "image_url"
    assert blocks[1]["image_url"]["url"].startswith(
        "data:image/png;base64,")


def test_build_user_content_keeps_text_for_non_images_or_missing_files(
    tmp_path: Path,
) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert build_user_content(
        "读一下", [{"path": str(pdf), "mime": "application/pdf"}], tmp_path
    ) == "读一下"
    assert build_user_content(
        "看图", [{"path": str(tmp_path / "gone.png"),
                  "mime": "image/png"}], tmp_path
    ) == "看图"


def test_estimate_tokens_counts_an_image_at_a_fixed_cost(
    tmp_path: Path,
) -> None:
    image = tmp_path / "big.png"
    image.write_bytes(PNG + b"\0" * 2_000_000)
    attachments = [{"path": str(image), "mime": "image/png"}]
    blocks = build_user_content("看图", attachments, tmp_path)
    assert isinstance(blocks, list)

    estimated = estimate_tokens([{"role": "user", "content": blocks}])
    # Base64 bytes must not be counted at the JSON-byte rate.
    assert estimated < 10_000
    assert estimated >= 1024
