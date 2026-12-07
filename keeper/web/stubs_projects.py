# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Empty stubs for the project / session panel endpoints.

The SPA calls these endpoints, but keeper does not implement the underlying
features (cost ledgers, file version history, cross-project scope, ...).
Each read route answers with the smallest shape that satisfies its
TypeScript interface; each action route answers ``501 not supported``.

``register_project_stubs(app)`` is the only public entry point.  Stubs never
touch the project registry — a bogus ``project_id`` still gets the empty
shape rather than a 404.
"""

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from keeper.projects import load_registry
from keeper.web import sub_agent_setup
from keeper.workers import (
    DEFAULT_WORKER_SPECS,
    WorkerError,
    worker_memory_path,
)

_NOT_SUPPORTED = {"detail": "not supported in keeper"}
# Same cap the settings card enforces in the browser (10 KB).
_MEMORY_MAX_BYTES = 10 * 1024


def _not_supported() -> JSONResponse:
    """The uniform 501 body for every action stub."""
    return JSONResponse(status_code=501, content=_NOT_SUPPORTED)


def register_project_stubs(app: FastAPI) -> None:
    """Register the still-deferred project / session panel stubs on ``app``."""

    # ------------------------------------------------------------------
    # projects: cost / jobs
    #
    # Reorder and delete are real routes in ``keeper/web/app.py`` (project
    # order and the Danger-zone delete).
    # ------------------------------------------------------------------

    @app.get("/api/v2/projects/{project_id}/cost")
    def _stub_project_cost(project_id: str) -> dict:
        # CostResponse @ web/src/budget/types.ts:71
        return {
            "window": "daily",
            "by_currency": {},
            "converted_total": {
                "currency": "",
                "amount": 0,
                "estimated": False,
            },
            "breakdown": [],
            "subagents": [],
        }

    @app.get("/api/v2/projects/{project_id}/jobs")
    def _stub_project_jobs(project_id: str) -> dict:
        return {"jobs": []}

    @app.post("/api/v2/projects/{project_id}/jobs/{job_id}/cancel")
    def _stub_cancel_job(project_id: str, job_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # projects: files
    #
    # listing / content read+write / recent / resolve / upload / reveal /
    # open-in-browser are real routes in ``keeper/web/files.py``. Only the
    # file version history remains deferred and stays here as a stub.
    # ------------------------------------------------------------------

    @app.get("/api/v2/projects/{project_id}/files/history")
    def _stub_file_history(project_id: str) -> dict:
        # FileHistoryList @ web/src/types.ts:1739
        return {
            "path": "",
            "status": "unavailable",
            "whole_file_only": False,
            "versions": [],
        }

    @app.get("/api/v2/projects/{project_id}/files/history/view")
    def _stub_history_view(project_id: str) -> dict:
        # HistoryView @ web/src/types.ts:1769
        return {
            "path": "",
            "v": 0,
            "sha": None,
            "from_v": None,
            "from_sha": None,
            "editors": [],
            "whole_file_only": False,
            "size": None,
            "from_size": None,
            "lines": [],
            "first_change": None,
        }

    @app.get("/api/v2/projects/{project_id}/files/history/turn")
    def _stub_history_turn(project_id: str) -> dict:
        # TurnFiles @ web/src/types.ts:1806
        return {
            "status": "unavailable",
            "session_id": "",
            "files": [],
            "no_history": 0,
        }

    @app.post("/api/v2/projects/{project_id}/files/history/restore")
    def _stub_history_restore(project_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/projects/{project_id}/files/history/name")
    def _stub_history_name(project_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # projects: imported notes / sub-agent memory
    #
    # Sub-agent MEMORY.md is real: one entry per installed CLI, read from /
    # written to ``.agent/sub_agents/<slug>/MEMORY.md`` (the same file the
    # dispatcher hands a worker). Imported notes stay deferred.
    # ------------------------------------------------------------------

    @app.get("/api/v2/projects/{project_id}/imported-notes")
    def _stub_imported_notes(project_id: str) -> dict:
        # ImportedNotes @ web/src/utils/onboarding.ts:36
        return {
            "agent": "",
            "count": 0,
            "folded": False,
            "index_path": "",
        }

    def _memory_entry(root: Path, slug: str, name: str, ready: bool) -> dict:
        path = worker_memory_path(root, slug)
        exists = path.is_file()
        content = ""
        last_modified = None
        size_bytes = 0
        if exists:
            try:
                stat = path.stat()
                content = path.read_text(encoding="utf-8", errors="replace")
                last_modified = int(stat.st_mtime)
                size_bytes = stat.st_size
            except OSError:
                exists = False
        return {
            "agent_slug": slug,
            "agent_name": name,
            "exists": exists,
            "content": content,
            "last_modified": last_modified,
            "size_bytes": size_bytes,
            "ready": ready,
        }

    def _project_or_404(project_id: str):
        project = load_registry().projects.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Project not found")
        return project

    @app.get("/api/v2/projects/{project_id}/sub-agent-memory")
    def _sub_agent_memory(project_id: str) -> list:
        # SubAgentMemoryEntry[] @ web/src/components/SubAgentMemoryCard.tsx:13
        project = _project_or_404(project_id)
        detections = sub_agent_setup.detect_all()
        names: dict[str, str] = {
            spec.slug: spec.name
            for spec in DEFAULT_WORKER_SPECS
            if spec.kind != "built-in"
        }
        entries = []
        for slug, detection in detections.items():
            if not detection.installed:
                continue
            entries.append(
                _memory_entry(
                    project.root,
                    slug,
                    names.get(slug, slug),
                    ready=True,
                )
            )
        return entries

    @app.put("/api/v2/projects/{project_id}/sub-agent-memory/{slug}")
    async def _write_sub_agent_memory(
        project_id: str, slug: str, request: Request
    ) -> dict:
        project = _project_or_404(project_id)
        try:
            body: Any = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        content = body.get("content") if isinstance(body, dict) else None
        if not isinstance(content, str):
            raise HTTPException(status_code=400, detail="content must be a string")
        size_bytes = len(content.encode("utf-8"))
        if size_bytes > _MEMORY_MAX_BYTES:
            raise HTTPException(
                status_code=422,
                detail=f"MEMORY.md must be at most {_MEMORY_MAX_BYTES} bytes",
            )
        try:
            path = worker_memory_path(project.root, slug)
        except WorkerError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        name = next(
            (
                spec.name
                for spec in DEFAULT_WORKER_SPECS
                if spec.slug == slug
            ),
            slug,
        )
        entry = _memory_entry(project.root, slug, name, ready=True)
        return {"warning": None, "size_bytes": entry["size_bytes"], "entry": entry}

    # ------------------------------------------------------------------
    # projects: unsandboxed runs
    # ------------------------------------------------------------------

    @app.post("/api/v2/projects/{project_id}/unsandboxed-runs/{item_id}/resolve")
    def _stub_resolve_unsandboxed_run(project_id: str, item_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # agents: claudemd warning
    # ------------------------------------------------------------------

    @app.post("/api/v2/agents/{project_id}/claudemd-warning/dismiss")
    def _stub_dismiss_claudemd_warning(project_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # agents: sub-agents
    #
    # Stop is a real route in ``keeper/web/app.py`` (it needs the live
    # runtime registry, which the stubs do not have). Only the transcript
    # fallback stays here.
    # ------------------------------------------------------------------

    @app.get("/api/v2/agents/{project_id}/sub-agents/{slug}/transcript")
    def _stub_sub_agent_transcript(project_id: str, slug: str) -> dict:
        # SubAgentTranscriptResult @ web/src/types.ts:1035
        return {
            "handle": "",
            "display_name": "",
            "kind": "worker",
            "resumable": False,
            "entries": [],
        }