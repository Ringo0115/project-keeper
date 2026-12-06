# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Global settings persistence for the web UI.

The settings page saves every edit as a partial ``PUT /api/v2/settings``
(About You, quick-task workspace). Those values live in
``keeper_home() / "ui_settings.json"`` so they survive a restart.

About You is read by the agent prompts. The quick-task workspace is the
workspace of the auto-created Quick Tasks project (``keeper/web/scratch.py``):
sessions with no project are stored under it.

Unknown fields are ignored rather than rejected: the page only ever sends the
keys below, and ignoring mirrors ``PUT /projects/{id}`` accepting keeper-only
fields it does not implement.
"""

from __future__ import annotations

import json
import logging
import threading

from keeper.atomic_write import atomic_write_text, read_bytes
from keeper.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from keeper.projects import keeper_home
from keeper.text_io import read_text_lenient

logger = logging.getLogger(__name__)

SETTINGS_FILE = "ui_settings.json"
# "About You" is the same file keeper's manager prompt already injects
# (``prompts._global_preferences``). Editing it here must not create a second
# copy: the setting and the prompt read one source of truth.
PREFERENCES_FILE = "user_preferences.md"

_STRING_FIELDS = (
    "user_preferences_content",
    "scratch_workspace",
)

DEFAULT_SETTINGS: dict = {
    "user_preferences_content": "",
    "scratch_workspace": "",
    # Composer status bar detail, same two modes and default as the reference.
    "performance_usage": "detailed",
    # Permission preset applied to every project runtime (see
    # docs/PERMISSION_MODES.md and keeper/permissions.py).
    "permission_mode": DEFAULT_PERMISSION_MODE.value,
}

_lock = threading.Lock()


class SettingsError(ValueError):
    """A settings patch that cannot be stored (answered as HTTP 400)."""


def settings_path():
    return keeper_home() / SETTINGS_FILE


def preferences_path():
    return keeper_home() / PREFERENCES_FILE


def _load_preferences() -> str:
    return read_text_lenient(str(preferences_path())) or ""


def _write_preferences(content: str) -> None:
    atomic_write_text(str(preferences_path()), content)


def _read_unlocked() -> dict:
    path = settings_path()
    try:
        raw = read_bytes(str(path))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning("cannot read %s: %s", path, exc)
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        # Same posture as the other keeper stores: an unreadable file reads as
        # defaults, and the next save writes a clean one.
        logger.warning("ignoring unreadable %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _validate(key: str, value):
    if key in _STRING_FIELDS:
        if not isinstance(value, str):
            raise SettingsError(f"{key} must be a string")
        return value
    if key == "performance_usage":
        if value not in ("compact", "detailed"):
            raise SettingsError("performance_usage must be 'compact' or 'detailed'")
        return value
    if key == "permission_mode":
        allowed = {mode.value for mode in PermissionMode}
        if value not in allowed:
            raise SettingsError(
                "permission_mode must be one of: " + ", ".join(sorted(allowed))
            )
        return value
    raise SettingsError(f"unknown settings field: {key}")


def _sanitize(stored: dict) -> dict:
    """Stored values with invalid ones replaced by their defaults."""
    clean = {
        key: (list(value) if isinstance(value, list) else value)
        for key, value in DEFAULT_SETTINGS.items()
    }
    for key in DEFAULT_SETTINGS:
        if key not in stored:
            continue
        try:
            clean[key] = _validate(key, stored[key])
        except SettingsError as exc:
            logger.warning("ignoring invalid %s: %s", key, exc)
    return clean


def load_ui_settings() -> dict:
    """The effective settings, defaults filled in for anything absent."""
    with _lock:
        stored = _sanitize(_read_unlocked())
        stored["user_preferences_content"] = _load_preferences()
        return stored


def apply_settings_patch(patch: dict) -> dict:
    """Merge a partial patch into the store and return the result."""
    if not isinstance(patch, dict):
        raise SettingsError("body must be an object")

    preferences: str | None = None
    changes: dict = {}
    for key, value in patch.items():
        if key == "user_preferences_content":
            preferences = _validate(key, value)
        elif key in DEFAULT_SETTINGS:
            changes[key] = _validate(key, value)

    with _lock:
        if preferences is not None:
            _write_preferences(preferences)
        stored = _sanitize(_read_unlocked())
        stored.update(changes)
        # The preferences text lives only in user_preferences.md; keeping a
        # second copy in ui_settings.json would let the two drift apart.
        persisted = {
            key: value
            for key, value in stored.items()
            if key != "user_preferences_content"
        }
        atomic_write_text(
            str(settings_path()),
            json.dumps(persisted, ensure_ascii=False, indent=2) + "\n",
        )
        stored["user_preferences_content"] = (
            preferences if preferences is not None else _load_preferences()
        )
        return stored
