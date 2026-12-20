# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""本地 keeper 的云端执行接线。

职责：
- 保存云端地址 / Token（``keeper_home()/cloud.json``，仅本机可读）
- 派发前 Git 前置检查（非仓库 / 无 remote 拦截；未提交改动提醒）
- 代理云端控制面 REST API
- 本地 ``git fetch / diff / checkout / merge`` 验收操作
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import threading
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response

from keeper import cloud_deploy
from keeper.atomic_write import atomic_write_text, read_bytes
from keeper.cloud_client import (
    CloudClient,
    CloudClientError,
    mask_credentials,
    normalize_base_url,
)
from keeper.projects import Project, keeper_home, load_registry
from keeper.worktrees import git_available, repo_info, run_git

SETTINGS_FILE = "cloud.json"
FETCH_TIMEOUT_SECONDS = 120.0
GIT_TIMEOUT_SECONDS = 60.0
DIFF_LIMIT_BYTES = 2_000_000
_TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_SETTINGS_LOCK = threading.Lock()


class CloudSettingsError(ValueError):
    pass


# --------------------------------------------------------------------- settings


def settings_path() -> Path:
    return keeper_home() / SETTINGS_FILE


def _read_unlocked() -> dict:
    try:
        raw = read_bytes(str(settings_path()))
    except FileNotFoundError:
        return {"base_url": "", "token": ""}
    except OSError:
        return {"base_url": "", "token": ""}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"base_url": "", "token": ""}
    if not isinstance(data, dict):
        return {"base_url": "", "token": ""}
    base_url = data.get("base_url") if isinstance(data.get("base_url"), str) else ""
    token = data.get("token") if isinstance(data.get("token"), str) else ""
    return {"base_url": base_url, "token": token}


def load_cloud_settings() -> dict:
    with _SETTINGS_LOCK:
        return _read_unlocked()


def public_cloud_settings() -> dict:
    settings = load_cloud_settings()
    return {
        "base_url": settings["base_url"],
        "token_set": bool(settings["token"]),
        "configured": bool(settings["base_url"]),
    }


def save_cloud_settings(patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise CloudSettingsError("body must be an object")

    with _SETTINGS_LOCK:
        current = _read_unlocked()
        if "base_url" in patch:
            raw = patch["base_url"]
            if not isinstance(raw, str):
                raise CloudSettingsError("base_url must be a string")
            raw = raw.strip()
            if raw:
                try:
                    raw = normalize_base_url(raw)
                except ValueError as exc:
                    raise CloudSettingsError(str(exc)) from exc
            current["base_url"] = raw
        if "token" in patch:
            token = patch["token"]
            if not isinstance(token, str):
                raise CloudSettingsError("token must be a string")
            token = token.strip()
            if len(token) > 4096:
                raise CloudSettingsError("token is too long")
            current["token"] = token

        atomic_write_text(
            str(settings_path()),
            json.dumps(current, ensure_ascii=False, indent=2) + "\n",
        )
        if os.name != "nt":
            try:
                os.chmod(settings_path(), stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
        return current


def _cloud_client() -> CloudClient:
    settings = load_cloud_settings()
    if not settings["base_url"]:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CLOUD_NOT_CONFIGURED",
                "message": "请先在设置中填写云端执行地址与 Token。",
            },
        )
    return CloudClient(settings["base_url"], settings["token"])


def _raise_cloud_error(exc: CloudClientError) -> None:
    status = exc.status_code if exc.status_code and 400 <= exc.status_code <= 599 else 502
    raise HTTPException(
        status_code=status,
        detail={"code": exc.code, "message": exc.message},
    )


def _project(project_id: str) -> Project:
    project = load_registry().projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _task_id_or_400(task_id: str) -> str:
    if not _TASK_ID.fullmatch(task_id or ""):
        raise HTTPException(status_code=400, detail="invalid task id")
    return task_id


# --------------------------------------------------------------------- preflight


def _remote(top: str) -> tuple[str | None, str | None]:
    result = run_git(top, "remote")
    if result is None or result.returncode != 0:
        return None, None
    names = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not names:
        return None, None
    name = "origin" if "origin" in names else names[0]
    url_result = run_git(top, "remote", "get-url", name)
    if url_result is None or url_result.returncode != 0:
        return name, None
    return name, (url_result.stdout.strip() or None)


def _current_branch(top: str) -> str | None:
    result = run_git(top, "symbolic-ref", "--short", "-q", "HEAD")
    if result is not None and result.returncode == 0:
        value = result.stdout.strip()
        if value:
            return value
    result = run_git(top, "branch", "--show-current")
    if result is not None and result.returncode == 0:
        return result.stdout.strip() or None
    return None


def _dirty_files(top: str) -> list[str]:
    result = run_git(top, "status", "--porcelain")
    if result is None or result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def preflight(project: Project, base_branch: str | None = None) -> dict:
    """返回派发前检查结果；不抛异常（git 不可用也按 blocked 处理）。"""

    data = {
        "project_id": project.id,
        "project_root": str(project.root),
        "is_git": False,
        "repo_root": None,
        "remote": None,
        "remote_url": None,
        "branch": None,
        "base_branch": base_branch or None,
        "has_commits": False,
        "uncommitted": False,
        "dirty_count": 0,
        "dirty_files": [],
        "blocked": False,
        "blockers": [],
        "warnings": [],
    }
    if not git_available():
        data["blocked"] = True
        data["blockers"].append(
            {"code": "GIT_UNAVAILABLE", "message": "本机没有找到 git。"}
        )
        return data

    info = repo_info(project.root)
    if info is None:
        data["blocked"] = True
        data["blockers"].append(
            {
                "code": "NOT_A_GIT_REPO",
                "message": "当前项目不是 Git 仓库，无法派发云端任务。",
            }
        )
        return data

    top = info.toplevel
    remote_name, remote_url = _remote(top)
    branch = _current_branch(top)
    dirty = _dirty_files(top)
    data.update(
        {
            "is_git": True,
            "repo_root": top,
            "remote": remote_name,
            "remote_url": mask_credentials(remote_url),
            "branch": branch,
            "base_branch": base_branch or branch,
            "has_commits": info.has_commits,
            "uncommitted": bool(dirty),
            "dirty_count": len(dirty),
            "dirty_files": dirty[:20],
        }
    )

    if not remote_url:
        data["blockers"].append(
            {
                "code": "NO_REMOTE",
                "message": "当前仓库没有配置 remote，云端无法拉取代码。",
            }
        )
    if not info.has_commits:
        data["blockers"].append(
            {
                "code": "NO_COMMITS",
                "message": "当前仓库还没有提交，云端没有可拉取的基准分支。",
            }
        )
    if info.has_commits and not branch:
        data["blockers"].append(
            {
                "code": "DETACHED_HEAD",
                "message": "当前处于 detached HEAD，请先切换到一个分支。",
            }
        )
    if dirty:
        data["warnings"].append(
            {
                "code": "UNCOMMITTED_CHANGES",
                "message": "本地未提交改动不会同步到云端。",
                "count": len(dirty),
                "files": dirty[:20],
            }
        )
    data["blocked"] = bool(data["blockers"])
    return data


# ----------------------------------------------------------------------- git ops


def _git_fail(code: str, result, *, status: int = 409) -> HTTPException:
    detail = ""
    if result is not None:
        detail = (result.stderr or result.stdout or "").strip()[:1000]
    return HTTPException(
        status_code=status,
        detail={"code": code, "message": detail or code},
    )


def _fetch(top: str, branches: list[str]) -> None:
    refspecs = [
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
        for branch in branches
        if branch
    ]
    if not refspecs:
        return
    result = run_git(
        top, "fetch", "--no-tags", "origin", *refspecs,
        timeout=FETCH_TIMEOUT_SECONDS,
    )
    if result is None or result.returncode != 0:
        raise _git_fail("GIT_FETCH_FAILED", result, status=502)


def _require_clean(top: str) -> None:
    dirty = _dirty_files(top)
    if dirty:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "LOCAL_CHANGES",
                "message": "工作区有未提交改动，请先提交或暂存。",
                "count": len(dirty),
                "files": dirty[:20],
            },
        )


def _task_branch(task: dict) -> tuple[str, str]:
    branch = task.get("target_branch")
    base = task.get("base_branch")
    if not isinstance(branch, str) or not branch:
        raise HTTPException(status_code=409, detail="task has no target branch")
    if not isinstance(base, str) or not base:
        base = "main"
    return branch, base


def _repo_top(project: Project) -> str:
    info = repo_info(project.root)
    if info is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "NOT_A_GIT_REPO", "message": "当前项目不是 Git 仓库。"},
        )
    return info.toplevel


def diff_for_task(project: Project, task: dict, base_branch: str | None = None) -> dict:
    branch, base = _task_branch(task)
    base = base_branch or base
    top = _repo_top(project)
    _fetch(top, [base, branch])
    result = run_git(
        top, "diff", "--stat", f"origin/{base}...origin/{branch}",
        timeout=GIT_TIMEOUT_SECONDS,
    )
    if result is None or result.returncode != 0:
        raise _git_fail("GIT_DIFF_FAILED", result)
    full = run_git(
        top, "diff", f"origin/{base}...origin/{branch}",
        timeout=GIT_TIMEOUT_SECONDS,
    )
    if full is None or full.returncode != 0:
        raise _git_fail("GIT_DIFF_FAILED", full)
    diff = full.stdout
    truncated = len(diff.encode("utf-8", "replace")) > DIFF_LIMIT_BYTES
    if truncated:
        diff = diff[:DIFF_LIMIT_BYTES]
    return {
        "project_id": project.id,
        "branch": branch,
        "base_branch": base,
        "commit_sha": task.get("commit_sha"),
        "stat": result.stdout,
        "diff": diff,
        "truncated": truncated,
    }


def checkout_task_branch(project: Project, task: dict) -> dict:
    branch, _base = _task_branch(task)
    top = _repo_top(project)
    _require_clean(top)
    _fetch(top, [branch])
    exists = run_git(top, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if exists is not None and exists.returncode == 0:
        result = run_git(top, "checkout", branch)
        if result is None or result.returncode != 0:
            raise _git_fail("GIT_CHECKOUT_FAILED", result)
        merge = run_git(top, "merge", "--ff-only", f"origin/{branch}")
        if merge is None or merge.returncode != 0:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "BRANCH_DIVERGED",
                    "message": "本地分支与云端分支已分叉，无法快进。",
                },
            )
    else:
        result = run_git(top, "checkout", "-b", branch, "--track", f"origin/{branch}")
        if result is None or result.returncode != 0:
            raise _git_fail("GIT_CHECKOUT_FAILED", result)
    head = run_git(top, "rev-parse", "HEAD")
    return {
        "project_id": project.id,
        "branch": branch,
        "commit_sha": head.stdout.strip() if head is not None and head.returncode == 0 else None,
    }


def merge_task_branch(
    project: Project, task: dict, base_branch: str | None = None
) -> dict:
    branch, base = _task_branch(task)
    base = base_branch or base
    top = _repo_top(project)
    _require_clean(top)
    _fetch(top, [base, branch])
    base_exists = run_git(top, "rev-parse", "--verify", "--quiet", f"refs/heads/{base}")
    if base_exists is not None and base_exists.returncode == 0:
        result = run_git(top, "checkout", base)
    else:
        result = run_git(top, "checkout", "-b", base, "--track", f"origin/{base}")
    if result is None or result.returncode != 0:
        raise _git_fail("GIT_CHECKOUT_FAILED", result)
    merge = run_git(top, "merge", "--ff-only", f"origin/{branch}")
    if merge is None or merge.returncode != 0:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "MERGE_NOT_FAST_FORWARD",
                "message": "无法快进合并（分支可能已分叉或存在冲突）。",
            },
        )
    head = run_git(top, "rev-parse", "HEAD")
    return {
        "project_id": project.id,
        "branch": branch,
        "merged_into": base,
        "commit_sha": head.stdout.strip() if head is not None and head.returncode == 0 else None,
    }


# ------------------------------------------------------------------- dispatch


async def _call_client(method, *args, **kwargs):
    return await asyncio.to_thread(method, *args, **kwargs)


def _mask_task(task: dict) -> dict:
    if not isinstance(task, dict):
        return task
    masked = dict(task)
    masked["repo_url"] = mask_credentials(task.get("repo_url"))
    return masked


def register_cloud_routes(app: FastAPI) -> None:
    router = APIRouter(prefix="/api/v2/cloud")

    @router.get("/settings")
    async def get_cloud_settings() -> dict:
        return public_cloud_settings()

    @router.put("/settings")
    async def put_cloud_settings(request: Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        try:
            save_cloud_settings(body)
        except CloudSettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return public_cloud_settings()

    @router.post("/test")
    async def test_cloud_connection() -> dict:
        try:
            client = _cloud_client()
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            return {
                "ok": False,
                "stage": "config",
                "code": detail.get("code", "CLOUD_NOT_CONFIGURED"),
                "message": detail.get("message", str(exc.detail)),
            }
        return await _call_client(client.check)

    # ------------------------------------------------------------ deploy

    @router.post("/deploy")
    async def start_cloud_deploy(request: Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        try:
            job = cloud_deploy.start_deploy(
                body,
                on_success=lambda base_url, token: save_cloud_settings(
                    {"base_url": base_url, "token": token}
                ),
            )
        except cloud_deploy.DeployError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        return {"job": job}

    @router.get("/deploy/{job_id}")
    async def get_cloud_deploy_job(job_id: str) -> dict:
        job = cloud_deploy.get_deploy_job(job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "DEPLOY_NOT_FOUND", "message": "deployment job not found"},
            )
        return {"job": job}

    @router.get("/model-config")
    async def get_cloud_model_config() -> dict:
        client = _cloud_client()
        try:
            config = await _call_client(client.get_model_config)
        except CloudClientError as exc:
            _raise_cloud_error(exc)
        return {"config": config}

    @router.put("/model-config")
    async def put_cloud_model_config(request: Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        client = _cloud_client()
        try:
            config = await _call_client(client.put_model_config, body)
        except CloudClientError as exc:
            _raise_cloud_error(exc)
        return {"config": config}

    @router.post("/model-config/test")
    async def test_cloud_model_config() -> dict:
        client = _cloud_client()
        try:
            return await _call_client(client.test_model_config)
        except CloudClientError as exc:
            _raise_cloud_error(exc)

    @router.get("/preflight")
    async def cloud_preflight(
        project_id: str, base_branch: str | None = None
    ) -> dict:
        project = _project(project_id)
        return await asyncio.to_thread(preflight, project, base_branch)

    @router.post("/tasks")
    async def create_cloud_task(
        request: Request, response: Response
    ) -> dict:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be an object")
        project = _project(str(body.get("project_id") or ""))
        client_request_id = body.get("client_request_id")
        prompt = body.get("prompt")
        if not isinstance(client_request_id, str) or not client_request_id.strip():
            raise HTTPException(status_code=400, detail="client_request_id is required")
        if not isinstance(prompt, str) or not prompt.strip():
            raise HTTPException(status_code=400, detail="prompt is required")
        acceptance = body.get("acceptance_criteria") or []
        if not isinstance(acceptance, list) or any(
            not isinstance(item, str) for item in acceptance
        ):
            raise HTTPException(status_code=400, detail="acceptance_criteria must be a list of strings")
        worker_type = body.get("worker_type") or "docker"
        if worker_type != "docker":
            raise HTTPException(
                status_code=400,
                detail="only docker worker_type is supported",
            )
        title = body.get("title") or ""
        if not isinstance(title, str):
            raise HTTPException(status_code=400, detail="title must be a string")
        owner_user = body.get("owner_user") or ""
        if not isinstance(owner_user, str):
            raise HTTPException(status_code=400, detail="owner_user must be a string")

        check = await asyncio.to_thread(preflight, project, body.get("base_branch"))
        if check["blocked"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "CLOUD_PREFLIGHT_BLOCKED",
                    "message": check["blockers"][0]["message"],
                    "blockers": check["blockers"],
                },
            )
        _top = check["repo_root"]
        _name, raw_url = await asyncio.to_thread(_remote, _top)
        if not raw_url:
            raise HTTPException(
                status_code=409,
                detail={"code": "NO_REMOTE", "message": "当前仓库没有配置 remote。"},
            )
        base_branch = check["base_branch"]
        if not base_branch:
            raise HTTPException(
                status_code=409,
                detail={"code": "NO_BASE_BRANCH", "message": "无法确定基准分支。"},
            )

        payload = {
            "client_request_id": client_request_id.strip(),
            "owner_user": owner_user.strip(),
            "repo_url": raw_url,
            "base_branch": base_branch,
            "title": title.strip(),
            "prompt": prompt,
            "acceptance_criteria": acceptance,
            "worker_type": worker_type,
        }
        client = _cloud_client()
        try:
            task, created = await _call_client(client.create_task, payload)
        except CloudClientError as exc:
            _raise_cloud_error(exc)
        response.status_code = 201 if created else 200
        return {"task": _mask_task(task), "created": created}

    @router.get("/tasks/{task_id}")
    async def get_cloud_task(task_id: str) -> dict:
        task_id = _task_id_or_400(task_id)
        client = _cloud_client()
        try:
            task = await _call_client(client.get_task, task_id)
        except CloudClientError as exc:
            _raise_cloud_error(exc)
        return {"task": _mask_task(task)}

    @router.get("/tasks/{task_id}/logs")
    async def get_cloud_task_logs(
        task_id: str,
        after_id: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict:
        task_id = _task_id_or_400(task_id)
        client = _cloud_client()
        try:
            return await _call_client(
                client.get_logs, task_id, after_id=after_id, limit=limit
            )
        except CloudClientError as exc:
            _raise_cloud_error(exc)

    @router.post("/tasks/{task_id}/retry")
    async def retry_cloud_task(task_id: str, request: Request) -> dict:
        task_id = _task_id_or_400(task_id)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        extra = body.get("extra_instruction")
        if extra is not None and not isinstance(extra, str):
            raise HTTPException(status_code=400, detail="extra_instruction must be a string")
        client = _cloud_client()
        try:
            task = await _call_client(
                client.retry_task, task_id, extra_instruction=extra
            )
        except CloudClientError as exc:
            _raise_cloud_error(exc)
        return {"task": _mask_task(task)}

    @router.post("/tasks/{task_id}/cancel")
    async def cancel_cloud_task(task_id: str) -> dict:
        task_id = _task_id_or_400(task_id)
        client = _cloud_client()
        try:
            task = await _call_client(client.cancel_task, task_id)
        except CloudClientError as exc:
            _raise_cloud_error(exc)
        return {"task": _mask_task(task)}

    # -------------------------------------------------------- local acceptance

    async def _task_for_acceptance(task_id: str) -> dict:
        task_id = _task_id_or_400(task_id)
        client = _cloud_client()
        try:
            return await _call_client(client.get_task, task_id)
        except CloudClientError as exc:
            _raise_cloud_error(exc)
            raise  # unreachable, keeps type checkers quiet

    @router.get("/tasks/{task_id}/diff")
    async def get_cloud_task_diff(
        task_id: str,
        project_id: str,
        base_branch: str | None = None,
    ) -> dict:
        project = _project(project_id)
        task = await _task_for_acceptance(task_id)
        return await asyncio.to_thread(diff_for_task, project, task, base_branch)

    @router.post("/tasks/{task_id}/checkout")
    async def checkout_cloud_task(task_id: str, request: Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        project = _project(str(body.get("project_id") or ""))
        task = await _task_for_acceptance(task_id)
        return await asyncio.to_thread(checkout_task_branch, project, task)

    @router.post("/tasks/{task_id}/merge")
    async def merge_cloud_task(task_id: str, request: Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        project = _project(str(body.get("project_id") or ""))
        base_branch = body.get("base_branch")
        if base_branch is not None and not isinstance(base_branch, str):
            raise HTTPException(status_code=400, detail="base_branch must be a string")
        task = await _task_for_acceptance(task_id)
        return await asyncio.to_thread(
            merge_task_branch, project, task, base_branch
        )

    app.include_router(router)


__all__ = [
    "diff_for_task",
    "load_cloud_settings",
    "merge_task_branch",
    "preflight",
    "public_cloud_settings",
    "register_cloud_routes",
    "save_cloud_settings",
    "checkout_task_branch",
]
