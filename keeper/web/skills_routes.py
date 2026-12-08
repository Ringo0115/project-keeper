# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Global skills: keeper's own folder every project shares, plus the user's
CLI skill folders it reads (Settings → Skills).

    GET    /api/v2/skills                 four groups: global, agents, claude, codex
    POST   /api/v2/skills                 upload a .md / .zip into the global folder
    DELETE /api/v2/skills/{dir_name}      remove one from the global folder only
    PUT    /api/v2/skills/enabled         switch one shared skill on or off

The global folder is ``keeper_home()/skills``, created on the first add. The
home folders (~/.claude/skills, ~/.codex/skills, ~/.agents/skills) are listed
read-only and never written or deleted here. Ported from Orbital
``api/routes/skills_global.py``; ``from-project`` stays a 501 stub until the
project Skills section is implemented.
"""

from __future__ import annotations

import asyncio
import os
import shutil

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from keeper import skills as skills_mod
from keeper.skill_catalog import SHARED_SOURCES, shared_skill_groups
from keeper.skills import (
    SkillInstallError,
    install_skill_upload,
    parse_skill_md,
    sanitize_unicode_dir_name,
    skill_id,
    validate_skill_text,
)

# Same 10 MiB as the Files upload; a zip's contents are capped separately.
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000


class EnabledRequest(BaseModel):
    """Body of ``PUT /api/v2/skills/enabled``.

    Module level on purpose: ``from __future__ import annotations`` turns the
    route's annotation into a string, and FastAPI resolves it against module
    globals — a class local to the register function would be taken for a
    query parameter.
    """

    id: str
    enabled: bool


def register_skills_routes(app: FastAPI) -> None:
    """Register the real Settings → Skills routes on ``app``."""

    def _root() -> str:
        return skills_mod.global_skills_dir()

    def _limits():
        return (MAX_FILES, MAX_UNPACKED_BYTES)

    def _list() -> dict:
        return {"groups": shared_skill_groups()}

    def _out(row: dict) -> dict:
        sid = skill_id("global", row["name"])
        return {**row, "source": "global", "editable": True, "id": sid,
                "enabled": sid not in skills_mod.read_disabled_skills()}

    def _install(fn):
        try:
            return _out(fn())
        except SkillInstallError as e:
            raise HTTPException(status_code=e.status_code, detail=e.detail)

    def _delete(root: str, dir_name: str) -> dict:
        if not dir_name or dir_name.startswith(".") or "/" in dir_name or "\\" in dir_name:
            raise HTTPException(status_code=400, detail="Invalid skill name")
        path = os.path.join(root, dir_name)
        root_real = os.path.realpath(root).rstrip(os.sep) + os.sep
        if os.path.islink(path):
            # A linked skill: remove the link, never what it points at.
            sid = _switch_id(path)
            os.unlink(path)
            _forget_switch(sid)
            return {"deleted": dir_name}
        if not os.path.realpath(path).startswith(root_real):
            raise HTTPException(status_code=400, detail="Invalid skill name")
        if not os.path.isdir(path):
            raise HTTPException(status_code=404, detail=f"Skill not found: {dir_name}")
        sid = _switch_id(path)
        shutil.rmtree(path)
        _forget_switch(sid)
        return {"deleted": dir_name}

    def _switch_id(skill_dir: str) -> str | None:
        """The switch id of the global skill in ``skill_dir`` (read before it goes)."""
        meta = parse_skill_md(os.path.join(skill_dir, "SKILL.md"))
        if not meta:
            return None
        return skill_id("global", meta["name"] or os.path.basename(skill_dir))

    def _forget_switch(sid: str | None) -> None:
        """A deleted global skill takes its switch with it, so a later skill of
        the same name starts switched on."""
        if sid and sid in skills_mod.read_disabled_skills():
            skills_mod.set_skill_enabled(sid, True)

    def _set_enabled(req: EnabledRequest) -> dict:
        source = req.id.split(":", 1)[0]
        if source not in SHARED_SOURCES or ":" not in req.id:
            raise HTTPException(status_code=400, detail="Invalid skill id")
        known = {r["id"] for g in shared_skill_groups() for r in g["skills"]}
        if req.id not in known:
            raise HTTPException(status_code=404, detail=f"Skill not found: {req.id}")
        skills_mod.set_skill_enabled(req.id, req.enabled)
        return {"id": req.id, "enabled": req.enabled}

    @app.get("/api/v2/skills")
    async def list_skills():
        return await asyncio.to_thread(_list)

    @app.post("/api/v2/skills", status_code=201)
    async def add_skill(file: UploadFile = File(...), overwrite: str = Form("")):
        root = _root()
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Skill is too large")
        filename = file.filename or ""
        return await asyncio.to_thread(_install, lambda: install_skill_upload(
            root, filename, content,
            validate=validate_skill_text, sanitize=sanitize_unicode_dir_name,
            name_from_skill=True, overwrite=overwrite.strip().lower() == "true",
            limits=_limits()))

    @app.delete("/api/v2/skills/{dir_name}")
    async def delete_skill(dir_name: str):
        root = _root()
        return await asyncio.to_thread(_delete, root, dir_name)

    @app.put("/api/v2/skills/enabled")
    async def set_enabled(req: EnabledRequest):
        return await asyncio.to_thread(_set_enabled, req)
