# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""回归：`python -m keeper` 启动隔离与项目根 `.env` 加载。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from keeper import cli
from keeper import config as config_mod

REPO_ROOT = Path(__file__).resolve().parents[1]

_ENV_KEYS = (
    "KEEPER_API_KEY",
    "DEEPSEEK_API_KEY",
    "KEEPER_MODEL",
    "KEEPER_BASE_URL",
    "KEEPER_PROVIDER",
)


def _subprocess_env(**overrides: str) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    for key in _ENV_KEYS:
        env.pop(key, None)
    env.update(overrides)
    return env


def _make_shadow_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    memory = project / "keeper"
    memory.mkdir(parents=True)
    (memory / "DECISIONS.md").write_text("# decisions\n", encoding="utf-8")
    return project


@pytest.fixture
def _clean_keeper_env():
    saved = {key: os.environ.get(key) for key in _ENV_KEYS}
    for key in _ENV_KEYS:
        os.environ.pop(key, None)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# ------------------------------------------------------- P0-2 启动遮蔽


def test_python_m_keeper_version_from_project_with_keeper_memory_dir(tmp_path):
    project = _make_shadow_project(tmp_path)
    home = tmp_path / "keeper-home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-m", "keeper", "--version"],
        cwd=str(project),
        env=_subprocess_env(KEEPER_HOME=str(home)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("keeper ")
    assert "ImportError" not in result.stderr


def test_python_m_keeper_help_from_project_with_keeper_memory_dir(tmp_path):
    project = _make_shadow_project(tmp_path)
    home = tmp_path / "keeper-home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-m", "keeper", "--help"],
        cwd=str(project),
        env=_subprocess_env(KEEPER_HOME=str(home)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()
    assert "ImportError" not in result.stderr


def test_shadowing_without_pythonpath_when_editable_install_available(tmp_path):
    """有 editable 安装时，不设 PYTHONPATH 也能从记忆目录启动。"""
    project = _make_shadow_project(tmp_path)
    home = tmp_path / "keeper-home"
    home.mkdir()
    env = _subprocess_env(KEEPER_HOME=str(home))
    env.pop("PYTHONPATH", None)

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import importlib.util; "
            "print(importlib.util.find_spec('keeper.__main__') is not None)",
        ],
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if probe.stdout.strip() != "True":
        pytest.skip("keeper 未以 editable 方式安装，无法复现 finder 遮蔽")

    result = subprocess.run(
        [sys.executable, "-m", "keeper", "--version"],
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("keeper ")
    assert "ImportError" not in result.stderr


# ------------------------------------------------------- P0-3 .env 加载


def test_load_config_reads_project_root_dotenv(tmp_path, monkeypatch, _clean_keeper_env):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text(
        "KEEPER_API_KEY=sk-from-root-env\nKEEPER_MODEL=model-from-env\n",
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    cfg = config_mod.load_config(root=root)

    assert cfg.api_key == "sk-from-root-env"
    assert cfg.model == "model-from-env"
    assert cfg.api_key_source == "environment"


def test_load_config_process_env_beats_project_root_dotenv(
    tmp_path, monkeypatch, _clean_keeper_env
):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text(
        "KEEPER_API_KEY=sk-from-root-env\nKEEPER_MODEL=model-from-env\n",
        encoding="utf-8",
    )
    os.environ["KEEPER_API_KEY"] = "sk-from-process-env"
    os.environ["KEEPER_MODEL"] = "model-from-process-env"

    cfg = config_mod.load_config(root=root)

    assert cfg.api_key == "sk-from-process-env"
    assert cfg.model == "model-from-process-env"


def test_load_config_without_root_reads_cwd_dotenv(
    tmp_path, monkeypatch, _clean_keeper_env
):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("KEEPER_MODEL=model-from-cwd\n", encoding="utf-8")
    monkeypatch.chdir(project)

    cfg = config_mod.load_config()

    assert cfg.model == "model-from-cwd"


def test_api_key_error_mentions_project_root_dotenv_and_web_settings(tmp_path):
    message = cli._api_key_error(tmp_path)

    assert str(tmp_path / ".env") in message
    assert "KEEPER_API_KEY" in message
    assert "DEEPSEEK_API_KEY" in message
    assert "设置 → 模型服务 → 添加模型服务" in message


def test_cli_missing_key_error_mentions_project_dotenv(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text("KEEPER_MODEL=model-from-env\n", encoding="utf-8")
    home = tmp_path / "keeper-home"
    home.mkdir()

    result = subprocess.run(
        [sys.executable, "-m", "keeper", "--root", str(root), "hi"],
        cwd=str(tmp_path),
        env=_subprocess_env(KEEPER_HOME=str(home)),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )

    assert result.returncode == 2
    assert str(root / ".env") in result.stderr
    assert "KEEPER_API_KEY" in result.stderr
    assert "模型服务" in result.stderr
    assert "ImportError" not in result.stderr
