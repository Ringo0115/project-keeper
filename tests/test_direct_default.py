# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""新建项目默认直连单个已安装强 Agent；显式 null / slug 是切换开关。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from keeper.projects import RegistryError, load_registry, register_project
from keeper.web import sub_agent_setup
from keeper.web.app import create_app


def _detections(**installed: bool):
    return {
        slug: sub_agent_setup.Detection(installed=installed.get(slug, False))
        for slug in ("claude-code", "codex", "pi")
    }


def _patch_detection(monkeypatch, **installed: bool) -> None:
    detections = _detections(**installed)
    monkeypatch.setattr(
        sub_agent_setup, "detect_all", lambda refresh=False: detections
    )


def _workspace(tmp_path: Path, name: str = "demo") -> Path:
    root = tmp_path / name
    root.mkdir()
    return root


def _create(client: TestClient, workspace: Path, **extra) -> dict:
    response = client.post(
        "/api/v2/projects",
        json={"name": workspace.name, "workspace": str(workspace), **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_new_project_defaults_to_single_installed_strong_agent_direct(
    tmp_path: Path, monkeypatch
) -> None:
    # claude-code 与 codex 都安装时按偏好顺序选 claude-code。
    _patch_detection(monkeypatch, **{"claude-code": True, "codex": True})
    workspace = _workspace(tmp_path)
    with TestClient(create_app()) as client:
        payload = _create(client, workspace)
        assert payload["default_pinned_target"] == "claude-code"
        assert payload["effective_pinned_target"] == "claude-code"
        assert payload["available_workers"] == ["claude-code"]

        project = load_registry().projects[workspace.name]
        assert project.workers == ("built-in", "claude-code")
        assert project.default_pinned_target == "claude-code"

        created = client.post(
            f"/api/v2/agents/{project.id}/new-session"
        ).json()
        assert created["pinned_target"] == "claude-code"


def test_new_project_falls_back_to_next_installed_strong_agent(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_detection(monkeypatch, **{"codex": True})
    workspace = _workspace(tmp_path)
    with TestClient(create_app()) as client:
        payload = _create(client, workspace)
        assert payload["default_pinned_target"] == "codex"
        assert payload["effective_pinned_target"] == "codex"
        assert payload["available_workers"] == ["codex"]


def test_explicit_null_on_create_is_the_manager_switch(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_detection(monkeypatch, **{"claude-code": True})
    workspace = _workspace(tmp_path)
    with TestClient(create_app()) as client:
        payload = _create(
            client, workspace, default_pinned_target=None
        )
        assert payload["default_pinned_target"] is None
        assert payload["effective_pinned_target"] is None
        assert payload["available_workers"] == []
        project = load_registry().projects[workspace.name]
        assert project.workers == ("built-in",)

        created = client.post(
            f"/api/v2/agents/{project.id}/new-session"
        ).json()
        assert created["pinned_target"] is None


def test_explicit_slug_on_create_overrides_detection(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_detection(monkeypatch, **{"claude-code": True, "codex": True})
    workspace = _workspace(tmp_path)
    with TestClient(create_app()) as client:
        payload = _create(
            client, workspace, default_pinned_target="codex"
        )
        assert payload["default_pinned_target"] == "codex"
        assert payload["effective_pinned_target"] == "codex"
        project = load_registry().projects[workspace.name]
        assert project.workers == ("built-in", "codex")


def test_no_installed_strong_agent_falls_back_to_manager(
    tmp_path: Path, monkeypatch
) -> None:
    _patch_detection(monkeypatch)
    workspace = _workspace(tmp_path)
    with TestClient(create_app()) as client:
        payload = _create(client, workspace)
        assert payload["default_pinned_target"] is None
        assert payload["effective_pinned_target"] is None
        project = load_registry().projects[workspace.name]
        assert project.workers == ("built-in",)


def test_register_project_validates_explicit_default_pin(tmp_path: Path) -> None:
    project = register_project(
        tmp_path,
        project_id="demo",
        workers=("built-in", "codex"),
        default_pinned_target="codex",
    )
    assert project.default_pinned_target == "codex"
    assert load_registry().projects["demo"].default_pinned_target == "codex"

    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(RegistryError, match="default_pinned_target"):
        register_project(
            other,
            project_id="other",
            workers=("built-in",),
            default_pinned_target="codex",
        )
