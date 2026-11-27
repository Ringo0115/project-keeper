"""keeper project set：部署指令与 worker 名册可修改。"""

from __future__ import annotations

from pathlib import Path

import pytest

from keeper.cli import main
from keeper.projects import (
    RegistryError,
    load_registry,
    register_project,
    set_project,
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "keeper-home"
    monkeypatch.setenv("KEEPER_HOME", str(path))
    return path


def _mkproject(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    root.mkdir()
    return root


def test_set_instructions_strips_and_persists(tmp_path: Path, home: Path) -> None:
    register_project(_mkproject(tmp_path, "alpha"))
    updated = set_project("alpha", instructions="  先读 docs/  ")
    assert updated.instructions == "先读 docs/"
    assert load_registry().projects["alpha"].instructions == "先读 docs/"


def test_set_without_fields_is_a_noop(tmp_path: Path, home: Path) -> None:
    register_project(
        _mkproject(tmp_path, "alpha"),
        workers=("built-in", "codex"),
        default_worker="codex",
        instructions="原始指令",
    )
    updated = set_project("alpha")
    assert updated.workers == ("built-in", "codex")
    assert updated.default_worker == "codex"
    assert updated.instructions == "原始指令"


def test_set_workers_and_default(tmp_path: Path, home: Path) -> None:
    register_project(_mkproject(tmp_path, "alpha"))
    updated = set_project(
        "alpha", workers=(" built-in ", "claude-code"), default_worker="claude-code"
    )
    assert updated.workers == ("built-in", "claude-code")
    assert updated.default_worker == "claude-code"
    assert load_registry().projects["alpha"].workers == ("built-in", "claude-code")


def test_set_workers_keeps_existing_default_when_still_present(
    tmp_path: Path, home: Path
) -> None:
    register_project(
        _mkproject(tmp_path, "alpha"),
        workers=("built-in", "codex"),
        default_worker="codex",
    )
    updated = set_project("alpha", workers=("codex", "claude-code"))
    assert updated.default_worker == "codex"


def test_set_rejects_default_outside_workers(tmp_path: Path, home: Path) -> None:
    register_project(_mkproject(tmp_path, "alpha"))
    with pytest.raises(RegistryError, match="不在启用的 worker 里"):
        set_project("alpha", workers=("built-in",), default_worker="codex")


def test_set_rejects_empty_worker(tmp_path: Path, home: Path) -> None:
    register_project(_mkproject(tmp_path, "alpha"))
    with pytest.raises(RegistryError, match="不能包含空项"):
        set_project("alpha", workers=("built-in", " "))


def test_set_unknown_project(tmp_path: Path, home: Path) -> None:
    with pytest.raises(RegistryError, match="未注册"):
        set_project("nope", instructions="x")


def test_cli_project_set_shows_new_values(tmp_path: Path, home: Path, capsys) -> None:
    root = _mkproject(tmp_path, "demo")
    assert main(["project", "register", str(root)]) == 0
    capsys.readouterr()

    assert main([
        "project", "set", "demo",
        "--instructions", "  先跑 pytest  ",
        "--worker", "built-in",
        "--worker", "claude-code",
        "--default-worker", "claude-code",
    ]) == 0
    assert "updated demo" in capsys.readouterr().out

    assert main(["project", "show", "demo"]) == 0
    shown = capsys.readouterr().out
    assert "workers: built-in, claude-code" in shown
    assert "default_worker: claude-code" in shown
    assert "instructions: 先跑 pytest" in shown


def test_cli_project_set_invalid_value(tmp_path: Path, home: Path, capsys) -> None:
    register_project(_mkproject(tmp_path, "demo"))
    assert main([
        "project", "set", "demo",
        "--worker", "built-in",
        "--default-worker", "codex",
    ]) == 2
    assert "不在启用的 worker 里" in capsys.readouterr().err