# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Project-level Skills: the project's own ``keeper/skills`` folder.

Replaces the empty stubs keeper shipped while porting the SPA:

    GET    /api/v2/projects/{pid}/skills          project-only rows
    POST   /api/v2/projects/{pid}/skills          upload a .md / .zip
    DELETE /api/v2/projects/{pid}/skills/{dir}    remove one
    GET    /api/v2/projects/{pid}/skill-catalog   every skill this project can use
    POST   /api/v2/skills/from-project            copy a project skill to global

Settings → Skills lists and deletes through the first three (project-only).
The composer's ``/`` picker reads ``skill-catalog``, which also folds in
workspace-native and shared global/home skills; the inject route re-resolves
a picked path against that same catalog. ``from-project`` is the row's Globe
action: copy the whole folder into ``keeper_home()/skills`` so every project
can use it.

``skill-catalog`` accepts the composer's ``?worker=`` pin but does not fold
in worker-native commands yet (keeper's transports do not report them); the
project's own and shared skills are still returned.
"""

from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from keeper import skills as skills_mod
from keeper.projects import load_registry
from keeper.skill_catalog import SkillCatalog, project_skill_rows
from keeper.skills import (
    SkillInstallError,
    delete_skill_dir,
    install_skill_dir,
    install_skill_upload,
    project_skills_dir,
    sanitize_unicode_dir_name,
    validate_skill_text,
)

# Same limits as the global Skills upload.
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000


class FromProjectRequest(BaseModel):
    """Body of ``POST /api/v2/skills/from-project`` (the Globe row action)."""

    project_id: str
    dir_name: str
    overwrite: bool = False


def _project(project_id: str):
    project = load_registry().projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _raise_install(exc: SkillInstallError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.detail)


def register_project_skills_routes(app: FastAPI) -> None:
    """Register the project-level Skills routes on ``app``."""

    def _limits():
        return (MAX_FILES, MAX_UNPACKED_BYTES)

    def _install(root: str, filename: str, content: bytes, overwrite: bool):
        try:
            return install_skill_upload(
                root, filename, content,
                validate=validate_skill_text, sanitize=sanitize_unicode_dir_name,
                name_from_skill=True, overwrite=overwrite, limits=_limits())
        except SkillInstallError as exc:
            _raise_install(exc)

    @app.get("/api/v2/projects/{project_id}/skills")
    async def list_project_skills(project_id: str):
        project = _project(project_id)
        rows = await asyncio.to_thread(project_skill_rows, project.root)
        return [
            {
                "name": row["name"],
                "description": row["description"],
                "path": row["path"],
                "dir_name": row["dir_name"],
            }
            for row in rows
        ]

    @app.post("/api/v2/projects/{project_id}/skills", status_code=201)
    async def upload_project_skill(
        project_id: str,
        file: UploadFile = File(...),
        overwrite: str = Form(""),
    ):
        project = _project(project_id)
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Skill is too large")
        root = project_skills_dir(project.root)
        return await asyncio.to_thread(
            _install, root, file.filename or "", content,
            overwrite.strip().lower() == "true")

    @app.delete("/api/v2/projects/{project_id}/skills/{dir_name}")
    async def delete_project_skill(project_id: str, dir_name: str):
        project = _project(project_id)
        try:
            return await asyncio.to_thread(
                delete_skill_dir, project_skills_dir(project.root), dir_name)
        except SkillInstallError as exc:
            _raise_install(exc)

    @app.get("/api/v2/projects/{project_id}/skill-catalog")
    async def project_skill_catalog(project_id: str, worker: str | None = None):
        project = _project(project_id)
        return await asyncio.to_thread(SkillCatalog(project.root).scan)

    @app.post("/api/v2/skills/from-project", status_code=201)
    async def copy_skill_from_project(req: FromProjectRequest):
        project = _project(req.project_id)
        base = project_skills_dir(project.root)
        src = os.path.join(base, req.dir_name)
        base_real = os.path.realpath(base).rstrip(os.sep) + os.sep
        if not req.dir_name or not os.path.realpath(src).startswith(base_real):
            raise HTTPException(status_code=400, detail="Invalid skill name")
        if not os.path.isdir(src):
            raise HTTPException(
                status_code=404, detail=f"Skill not found: {req.dir_name}")
        try:
            return await asyncio.to_thread(
                install_skill_dir, src, skills_mod.global_skills_dir(),
                validate=validate_skill_text,
                sanitize=sanitize_unicode_dir_name,
                overwrite=req.overwrite, limits=_limits())
        except SkillInstallError as exc:
            _raise_install(exc)
