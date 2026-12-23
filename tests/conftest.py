# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""测试隔离：每个用例使用独立的 KEEPER_HOME，绝不读写真实 ~/.keeper。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


def pytest_collection_modifyitems(config, items):
    """Keep live agent tests opt-in (ported from Orbital's conftest).

    They spawn a real claude/codex process and cost live turns. Default
    ``pytest -q`` must stay offline and fast.
    """
    if os.environ.get("KEEPER_LIVE_DAEMON_TESTS") == "1":
        return
    skip_live = pytest.mark.skip(
        reason="live agent test (opt in: "
               "KEEPER_LIVE_DAEMON_TESTS=1 pytest -m live_daemon)")
    for item in items:
        if "live_daemon" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture(autouse=True)
def _isolate_keeper_home(monkeypatch, tmp_path_factory):
    home = tmp_path_factory.mktemp("keeper-home")
    monkeypatch.setenv("KEEPER_HOME", str(home))
    # File history spawns a watchdog observer and threads when the app's
    # lifespan runs. Unit tests drive HistoryService directly instead.
    monkeypatch.setenv("KEEPER_FILE_HISTORY", "0")
    # Periodic worktree cleanup is a background loop; tests call
    # sweep_worktrees directly (or opt back in explicitly).
    monkeypatch.setenv("KEEPER_WORKTREE_CLEANUP", "0")
    # Prompts list the user's home skill folders; point them at an empty
    # folder so a developer's own ~/.agents / ~/.claude skills never leak
    # into a test (Orbital's ORBITAL_SKILLS_HOME does the same).
    monkeypatch.setenv("KEEPER_SKILLS_HOME", str(home / "skills-home"))


@pytest.fixture(autouse=True)
def _stub_external_workers(monkeypatch, request):
    """Never launch a real claude/codex/pi CLI from the default test run.

    Even if a test forgets an override (or a worker thread outlives the test
    and sees the override torn down), resolving an argv that points at the
    real agent binary substitutes an inert Python stub. Overrides pointing
    at ``sys.executable`` (the tests' own fake workers) and live opt-in
    tests are left untouched.
    """
    if os.environ.get("KEEPER_LIVE_DAEMON_TESTS") == "1":
        return
    if request.node.get_closest_marker("live_daemon") is not None:
        return
    import keeper.dispatch as dispatch_mod

    original = dispatch_mod._cli_argv
    python = Path(sys.executable).resolve()
    stub_prefix = [sys.executable, "-c", "import sys; sys.exit(0)"]

    def safe_cli_argv(slug: str, task: str, env: dict[str, str] | None = None) -> list[str]:
        argv = original(slug, task, env=env)
        try:
            resolved = Path(argv[0]).resolve()
        except OSError:
            return argv
        if slug in {"codex", "claude-code", "pi"} and resolved != python:
            return [part.replace("{input}", task) for part in stub_prefix] + [task]
        return argv

    monkeypatch.setattr(dispatch_mod, "_cli_argv", safe_cli_argv)