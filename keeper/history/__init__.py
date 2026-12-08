# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Process-wide file-history service (one per web app)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .service import HistoryService

_ACTIVE: "HistoryService | None" = None


def active() -> "HistoryService | None":
    return _ACTIVE


def set_active(service: "HistoryService | None") -> None:
    global _ACTIVE
    _ACTIVE = service
