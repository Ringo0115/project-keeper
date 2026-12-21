# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""回归：导入 CLI / provider 路由 / MCP 模块不应加载模型 SDK。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_import(module: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    code = (
        "import sys; "
        f"import {module}; "
        "roots = ('anthropic', 'openai', 'google.genai', 'claude_agent_sdk'); "
        "mods = [name for name in sys.modules "
        "if name in roots or any(name.startswith(root + '.') for root in roots)]; "
        "print(mods); "
        "assert not mods, mods"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    home = tmp_path / "keeper-home"
    home.mkdir()
    env["KEEPER_HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


@pytest.mark.parametrize(
    "module",
    [
        "keeper.llm",
        "keeper.gemini_adapter",
        "keeper.cli",
        "keeper.web.provider_routes",
        "keeper.mcp_server",
    ],
)
def test_import_does_not_load_model_sdks(module: str, tmp_path: Path) -> None:
    result = _run_import(module, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"
