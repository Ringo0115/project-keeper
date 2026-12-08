# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Project-level Skills: project folder, catalog, prompt listing and copy."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from keeper import skills as skills_mod
from keeper.prompts import _skills_section
from keeper.projects import register_project
from keeper.skill_catalog import SkillCatalog, project_skill_rows
from keeper.skill_prefix import format_skill_prefix, inside_root, read_skill_body
from keeper.web.app import create_app


def _client() -> TestClient:
    return TestClient(create_app())


def _md(name: str, description: str = "does a thing", body: str = "Body") -> str:
    return (
        f"---\nname: {name}\ndescription: {description}\n---\n\n"
        f"# {name}\n\n{body}\n"
    )


def _project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    register_project(root, project_id="p1", name="P1")
    return root


def _write_skill(folder, name: str, description: str = "does a thing",
                 body: str = "Body", extra: str | None = None) -> None:
    target = Path(folder) / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(_md(name, description, body), encoding="utf-8")
    if extra is not None:
        (target / extra).write_text("sibling", encoding="utf-8")


# ---------------------------------------------------------------------------
# Settings section: project-only routes
# ---------------------------------------------------------------------------


def test_project_skills_start_empty_and_upload_list_delete(tmp_path):
    root = _project(tmp_path)
    client = _client()

    assert client.get("/api/v2/projects/p1/skills").json() == []

    response = client.post(
        "/api/v2/projects/p1/skills",
        files={"file": ("alpha.md", _md("alpha"), "text/markdown")},
    )
    assert response.status_code == 201
    assert response.json()["name"] == "alpha"
    skill_dir = root / "keeper" / "skills" / "alpha"
    assert (skill_dir / "SKILL.md").is_file()

    listed = client.get("/api/v2/projects/p1/skills").json()
    assert [(r["name"], r["dir_name"]) for r in listed] == [("alpha", "alpha")]
    assert listed[0]["path"] == str(skill_dir / "SKILL.md")

    # A project skill is not a global one.
    assert not os.path.isdir(os.path.join(skills_mod.global_skills_dir(), "alpha"))

    assert client.delete("/api/v2/projects/p1/skills/alpha").status_code == 200
    assert not skill_dir.exists()
    assert client.delete("/api/v2/projects/p1/skills/alpha").status_code == 404


def test_project_skills_reject_unknown_project_and_bad_upload(tmp_path):
    _project(tmp_path)
    client = _client()
    assert client.get("/api/v2/projects/nope/skills").status_code == 404
    response = client.post(
        "/api/v2/projects/p1/skills",
        files={"file": ("x.txt", b"not a skill", "text/plain")},
    )
    assert response.status_code == 400


def test_list_only_shows_project_folder_not_global_or_workspace(tmp_path):
    root = _project(tmp_path)
    _write_skill(root / "keeper" / "skills", "project-one")
    _write_skill(root / ".claude" / "skills", "workspace-one")
    _write_skill(skills_mod.global_skills_dir(), "global-one")

    rows = _client().get("/api/v2/projects/p1/skills").json()
    assert [r["name"] for r in rows] == ["project-one"]


# ---------------------------------------------------------------------------
# Composer catalog: project > workspace > shared
# ---------------------------------------------------------------------------


def test_catalog_folds_project_workspace_and_shared_with_precedence(tmp_path):
    root = _project(tmp_path)
    _write_skill(root / "keeper" / "skills", "alpha", "project wins")
    _write_skill(root / ".claude" / "skills", "beta", "workspace native")
    _write_skill(skills_mod.global_skills_dir(), "alpha", "global loses")
    _write_skill(skills_mod.global_skills_dir(), "gamma", "global only")

    entries = _client().get("/api/v2/projects/p1/skill-catalog").json()
    by_name = {e["name"]: e for e in entries}
    assert by_name["alpha"]["source"] == "project"
    assert by_name["alpha"]["description"] == "project wins"
    assert by_name["beta"]["source"] == "workspace"
    assert by_name["gamma"]["source"] == "global"
    assert [e["name"] for e in entries] == ["alpha", "beta", "gamma"]

    resolved = SkillCatalog(root).resolve(by_name["beta"]["path"])
    assert resolved is not None and resolved["name"] == "beta"
    assert SkillCatalog(root).resolve("/not/in/the/catalog") is None


def test_shared_skill_switched_off_is_not_in_the_catalog(tmp_path):
    root = _project(tmp_path)
    global_dir = skills_mod.global_skills_dir()
    _write_skill(global_dir, "gamma")
    sid = skills_mod.skill_id("global", "gamma")
    skills_mod.set_skill_enabled(sid, False)

    names = [e["name"] for e in SkillCatalog(root).scan()]
    assert "gamma" not in names


# ---------------------------------------------------------------------------
# Manager prompt
# ---------------------------------------------------------------------------


def test_prompt_lists_project_skills_first_and_shadows_shared(tmp_path):
    root = _project(tmp_path)
    _write_skill(root / "keeper" / "skills", "alpha", "project description")
    _write_skill(root / "keeper" / "skills", "local-only", "local description")
    _write_skill(root / ".claude" / "skills", "workspace-only", "workspace description")
    _write_skill(skills_mod.global_skills_dir(), "alpha", "shadowed global")
    _write_skill(skills_mod.global_skills_dir(), "gamma", "shared global")

    section = _skills_section(root)

    assert "alpha: project description" in section
    assert "shadowed global" not in section
    assert "local-only: local description" in section
    assert "gamma: shared global" in section
    # Workspace-native skills belong to the composer catalog, not this listing.
    assert "workspace-only" not in section

    # Quick Tasks sessions get only the shared list.
    scratch_section = _skills_section(root, include_project=False)
    assert "local-only" not in scratch_section
    assert "gamma: shared global" in scratch_section


def test_project_skill_rows_require_description_for_the_prompt(tmp_path):
    root = _project(tmp_path)
    folder = root / "keeper" / "skills"
    _write_skill(folder, "with-desc", "ok")
    folder.joinpath("no-desc").mkdir()
    folder.joinpath("no-desc", "SKILL.md").write_text("# no-desc\n", encoding="utf-8")

    assert {r["name"] for r in project_skill_rows(root)} == {"with-desc", "no-desc"}
    assert {r["name"] for r in project_skill_rows(root, require_description=True)} == {
        "with-desc"
    }


# ---------------------------------------------------------------------------
# from-project (the row's Globe action)
# ---------------------------------------------------------------------------


def test_from_project_copies_the_whole_folder_and_respects_overwrite(tmp_path):
    root = _project(tmp_path)
    _write_skill(root / "keeper" / "skills", "alpha", extra="notes.txt")
    client = _client()

    response = client.post(
        "/api/v2/skills/from-project",
        json={"project_id": "p1", "dir_name": "alpha"},
    )
    assert response.status_code == 201
    copied = os.path.join(skills_mod.global_skills_dir(), "alpha")
    assert os.path.isfile(os.path.join(copied, "SKILL.md"))
    assert os.path.isfile(os.path.join(copied, "notes.txt"))

    assert client.post(
        "/api/v2/skills/from-project",
        json={"project_id": "p1", "dir_name": "alpha"},
    ).status_code == 409

    assert client.post(
        "/api/v2/skills/from-project",
        json={"project_id": "p1", "dir_name": "alpha", "overwrite": True},
    ).status_code == 201


def test_from_project_rejects_a_missing_or_unknown_project(tmp_path):
    _project(tmp_path)
    client = _client()
    assert client.post(
        "/api/v2/skills/from-project",
        json={"project_id": "p1", "dir_name": "missing"},
    ).status_code == 404
    assert client.post(
        "/api/v2/skills/from-project",
        json={"project_id": "nope", "dir_name": "alpha"},
    ).status_code == 404


# ---------------------------------------------------------------------------
# The `<use_skill>` prefix the inject route builds
# ---------------------------------------------------------------------------


def test_skill_prefix_is_a_pointer_inside_the_project(tmp_path):
    root = _project(tmp_path)
    _write_skill(root / "keeper" / "skills", "alpha", body="Project steps")
    entry = SkillCatalog(root).resolve(
        str(root / "keeper" / "skills" / "alpha" / "SKILL.md"))

    assert inside_root(root, entry["path"]) is True
    prefix = format_skill_prefix(entry["name"], entry["path"])
    assert prefix.startswith('<use_skill name="alpha"')
    assert 'inline="true"' not in prefix
    assert "Read the file at `path`" in prefix
    assert prefix.endswith("\n\n")


def test_skill_prefix_inlines_a_shared_skill_outside_the_project(tmp_path):
    root = _project(tmp_path)
    global_dir = skills_mod.global_skills_dir()
    _write_skill(global_dir, "gamma", body="Shared steps")
    path = os.path.join(global_dir, "gamma", "SKILL.md")

    assert inside_root(root, path) is False
    prefix = format_skill_prefix(
        "gamma", path, inline_body=read_skill_body(path))
    assert 'inline="true"' in prefix
    assert "<skill_content>" in prefix
    assert "Shared steps" in prefix


def test_inject_refuses_a_skill_path_outside_the_catalog(tmp_path):
    _project(tmp_path)
    client = _client()
    response = client.post(
        "/api/v2/agents/p1/inject",
        json={"content": "hi", "skill": {"path": "C:/not/a/skill/SKILL.md"}},
    )
    assert response.status_code == 422
    assert "skill catalog" in response.json()["detail"]
