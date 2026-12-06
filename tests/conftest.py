"""测试隔离：每个用例使用独立的 KEEPER_HOME，绝不读写真实 ~/.keeper。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_keeper_home(monkeypatch, tmp_path_factory):
    home = tmp_path_factory.mktemp("keeper-home")
    monkeypatch.setenv("KEEPER_HOME", str(home))
    # Prompts list the user's home skill folders; point them at an empty
    # folder so a developer's own ~/.agents / ~/.claude skills never leak
    # into a test (Orbital's ORBITAL_SKILLS_HOME does the same).
    monkeypatch.setenv("KEEPER_SKILLS_HOME", str(home / "skills-home"))