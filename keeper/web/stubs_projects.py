# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Empty stubs for the project / session panel endpoints.

The SPA calls these endpoints, but keeper does not implement the underlying
features (cost ledgers, file version history, skills, cross-project scope,
...).  Each read route answers with the smallest shape that satisfies its
TypeScript interface; each action route answers ``501 not supported``.

``register_project_stubs(app)`` is the only public entry point.  Stubs never
touch the project registry — a bogus ``project_id`` still gets the empty
shape rather than a 404.
"""

from fastapi import FastAPI, WebSocket
from fastapi.responses import JSONResponse

_NOT_SUPPORTED = {"detail": "not supported in keeper"}


def _not_supported() -> JSONResponse:
    """The uniform 501 body for every action stub."""
    return JSONResponse(status_code=501, content=_NOT_SUPPORTED)


def register_project_stubs(app: FastAPI) -> None:
    """Register the project / session panel stubs on ``app``.

    Static path segments are registered before dynamic ones so that, for
    example, ``POST /projects/reorder`` can never be captured by a
    ``/projects/{project_id}/...`` route.
    """

    # ------------------------------------------------------------------
    # projects: actions on the collection itself (static segments first)
    # ------------------------------------------------------------------

    @app.post("/api/v2/projects/reorder")
    def _stub_reorder_projects() -> JSONResponse:
        return _not_supported()

    @app.delete("/api/v2/projects/{project_id}")
    def _stub_delete_project(project_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # projects: cost / jobs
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
    # listing / content read+write / recent / resolve are real routes in
    # ``keeper/web/files.py``. Upload, reveal, open-in-browser and version
    # history are still deferred and stay here as stubs.
    # ------------------------------------------------------------------

    @app.post("/api/v2/projects/{project_id}/files/reveal")
    def _stub_reveal_files(project_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/projects/{project_id}/files/open-in-browser")
    def _stub_open_in_browser(project_id: str) -> JSONResponse:
        return _not_supported()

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

    @app.post("/api/v2/projects/{project_id}/files/upload")
    def _stub_upload_files(project_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # projects: imported notes / sub-agent memory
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

    @app.get("/api/v2/projects/{project_id}/sub-agent-memory")
    def _stub_sub_agent_memory(project_id: str) -> list:
        # SubAgentMemoryEntry[] @ web/src/components/SubAgentMemoryCard.tsx:13
        return []

    @app.put("/api/v2/projects/{project_id}/sub-agent-memory/{slug}")
    def _stub_write_sub_agent_memory(project_id: str, slug: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # projects: skills
    # ------------------------------------------------------------------

    @app.get("/api/v2/projects/{project_id}/skills")
    def _stub_list_skills(project_id: str) -> list:
        # SkillMeta[] @ web/src/components/SettingsView.tsx:49
        return []

    @app.post("/api/v2/projects/{project_id}/skills")
    def _stub_create_skill(project_id: str) -> JSONResponse:
        return _not_supported()

    @app.delete("/api/v2/projects/{project_id}/skills/{item_id}")
    def _stub_delete_skill(project_id: str, item_id: str) -> JSONResponse:
        return _not_supported()

    @app.get("/api/v2/projects/{project_id}/skill-catalog")
    def _stub_skill_catalog(project_id: str) -> list:
        # SkillCatalogEntry[] @ web/src/lib/skill-catalog.ts:13
        return []

    # ------------------------------------------------------------------
    # projects: triggers / unsandboxed runs
    # ------------------------------------------------------------------

    @app.post("/api/v2/projects/{project_id}/triggers")
    def _stub_create_trigger(project_id: str) -> JSONResponse:
        return _not_supported()

    @app.patch("/api/v2/projects/{project_id}/triggers/{item_id}")
    def _stub_patch_trigger(project_id: str, item_id: str) -> JSONResponse:
        return _not_supported()

    @app.delete("/api/v2/projects/{project_id}/triggers/{item_id}")
    def _stub_delete_trigger(project_id: str, item_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/projects/{project_id}/unsandboxed-runs/{item_id}/resolve")
    def _stub_resolve_unsandboxed_run(project_id: str, item_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # agents / sessions: session lifecycle
    # ------------------------------------------------------------------

    @app.patch("/api/v2/agents/{project_id}/sessions/{session_id}")
    def _stub_patch_session(project_id: str, session_id: str) -> JSONResponse:
        return _not_supported()

    @app.delete("/api/v2/agents/{project_id}/sessions/{session_id}")
    def _stub_delete_session(project_id: str, session_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/fork")
    def _stub_fork_session(project_id: str, session_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/agents/{project_id}/sessions/{session_id}/move")
    def _stub_move_session(project_id: str, session_id: str) -> JSONResponse:
        return _not_supported()

    @app.get("/api/v2/agents/{project_id}/sessions/{session_id}/scope")
    def _stub_session_scope(project_id: str, session_id: str) -> dict:
        # SessionScope @ web/src/types.ts:410
        return {"mode": "off", "selected_project_ids": []}

    @app.put("/api/v2/agents/{project_id}/sessions/{session_id}/scope")
    def _stub_update_session_scope(project_id: str, session_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # agents: pending messages / claudemd warning
    # ------------------------------------------------------------------

    @app.post("/api/v2/agents/{project_id}/pending/cancel")
    def _stub_cancel_pending(project_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/agents/{project_id}/pending/send-now")
    def _stub_send_pending_now(project_id: str) -> JSONResponse:
        return _not_supported()

    @app.post("/api/v2/agents/{project_id}/claudemd-warning/dismiss")
    def _stub_dismiss_claudemd_warning(project_id: str) -> JSONResponse:
        return _not_supported()

    # ------------------------------------------------------------------
    # agents: browser live WebSocket (stub connection)
    # ------------------------------------------------------------------

    @app.websocket("/api/v2/agents/{project_id}/browser/live")
    async def _stub_browser_live(websocket: WebSocket, project_id: str) -> None:
        await websocket.accept()
        await websocket.close()

    # ------------------------------------------------------------------
    # agents: sub-agents
    # ------------------------------------------------------------------

    @app.post("/api/v2/agents/{project_id}/sub-agents/{slug}/stop")
    def _stub_stop_sub_agent(project_id: str, slug: str) -> JSONResponse:
        return _not_supported()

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