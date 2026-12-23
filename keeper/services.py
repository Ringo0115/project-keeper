# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""跨入口共享的项目工位服务层。

Web API、CLI 和 ``keeper mcp`` 都通过这里读写项目记忆、任务队列、验收
结果与会话 worktree，避免各入口各写一份校验。本模块只依赖核心存储
模块（memory / projects / tasks / verification / session / worktrees /
proposals），不依赖 Web、CLI 或 tools，便于被任一端安全导入。

写操作分两类：

- 可直接执行的：任务终态标记（``complete_task`` 必须经过阶段 1 的
  ``evaluate_task_verification``，失败回传干净报错并持久化计数）；
- 外部 Agent 只能 ``propose_*`` 的：修改项目记忆、修改项目验收配置、
  回滚会话 worktree。提议持久化在 ``.agent/proposals.json``，由用户在
  CLI / Web 明确批准后调用 ``approve_proposal`` 才真正执行。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from keeper import proposals, worktrees
from keeper.memory import (
    FILE_NAMES,
    MemoryOpError,
    apply_plan,
    format_plan,
    memory_path,
    plan_update,
    read_memory_text,
)
from keeper.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from keeper.projects import (
    Project,
    RegistryError,
    load_registry,
    project_for_root,
    set_project,
    validate_verify_config,
)
from keeper.session import SESSION_ID_MAX_LEN, SESSION_ID_RE, SESSIONS_DIR, Session, read_session_meta
from keeper.tasks import (
    STATUSES,
    Task,
    TaskStore,
    TaskStoreError,
    now_iso,
)
from keeper.verification import (
    VerificationDecision,
    build_retry_message,
    clean_failure_output,
    evaluate_task_verification,
    run_local_verification,
)

MEMORY_KEYS = ("decisions", "lessons", "project_state", "index")
VERIFY_CONFIG_FIELDS = (
    "verify_commands",
    "verify_max_retries",
    "verify_timeout_seconds",
    "verify_deadline_seconds",
)


class ServiceError(RuntimeError):
    """共享服务层的预期错误；各入口把它转成自己的错误格式。"""

    def __init__(self, message: str, *, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Project
# ---------------------------------------------------------------------------


def _registered_project_strict(root: Path) -> Project | None:
    """按 root 查注册项目；注册表损坏必须报错，不能当成「未注册」跳过验收。"""
    try:
        registry = load_registry()
    except RegistryError as exc:
        raise ServiceError(f"cannot load project registry: {exc}") from exc
    try:
        resolved = Path(root).expanduser().resolve()
    except OSError:
        return None
    for project in registry.projects.values():
        try:
            if project.root.expanduser().resolve() == resolved:
                return project
        except OSError:
            continue
    return None


def project_info(root: Path) -> dict[str, Any]:
    """当前 root 的注册信息与验收配置概览（只读）。"""
    root = Path(root).resolve()
    project = project_for_root(root)
    commands = (
        [list(command) for command in project.verify_commands]
        if project is not None
        else []
    )
    return {
        "root": str(root),
        "registered": project is not None,
        "project": (
            {
                "id": project.id,
                "name": project.name,
                "root": str(project.root),
                "memory_root": project.memory_root,
                "workers": list(project.workers),
                "default_worker": project.default_worker,
            }
            if project is not None
            else None
        ),
        "project_id": project.id if project is not None else None,
        "memory_dir": str(memory_path(root, FILE_NAMES["index"]).parent),
        "verify_configured": bool(commands),
        "verify_commands": commands,
        "verify_max_retries": (
            project.verify_max_retries if project is not None else None
        ),
        "verify_timeout_seconds": (
            project.verify_timeout_seconds if project is not None else None
        ),
        "verify_deadline_seconds": (
            project.verify_deadline_seconds if project is not None else None
        ),
    }


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------


def _memory_key(file: Any) -> str:
    if not isinstance(file, str) or not file.strip():
        raise ServiceError("file is required: decisions, lessons, project_state, or index")
    key = file.strip().lower()
    if key.endswith(".md"):
        key = key[:-3]
    if key not in MEMORY_KEYS:
        raise ServiceError(
            f"unknown memory file {file!r}; expected one of: "
            + ", ".join(MEMORY_KEYS)
        )
    return key


def read_project_memory(root: Path, file: str) -> dict[str, Any]:
    """读取一份记忆文件（四份之一，包含自动生成的 INDEX）。"""
    root = Path(root).resolve()
    key = _memory_key(file)
    name = FILE_NAMES[key]
    try:
        text = read_memory_text(root, name)
    except MemoryOpError as exc:
        raise ServiceError(str(exc)) from exc
    target = memory_path(root, name)
    legacy = root / ".agent" / "memory" / name
    actual = target if target.exists() else (legacy if legacy.exists() else target)
    return {
        "file": key,
        "name": name,
        "path": str(actual),
        "exists": text is not None,
        "content": text or "",
    }


@dataclass(frozen=True)
class MemoryUpdateResult:
    ok: bool
    changed: bool
    message: str
    written: tuple[str, ...] = field(default_factory=tuple)


def apply_memory_update(root: Path, args: dict[str, Any]) -> MemoryUpdateResult:
    """校验并应用一次记忆更新（同一份 plan_update + TidyLock 逻辑）。

    UpdateMemoryTool、提议批准与 MCP 都走这里；失败返回 ``ok=False`` 和
    原有错误文本，不抛异常。
    """
    root = Path(root).resolve()
    try:
        plan = plan_update(root, args)
    except MemoryOpError as exc:
        return MemoryUpdateResult(False, False, str(exc))
    except Exception as exc:  # 兜底：规划阶段的 bug 也不能弄死 loop
        return MemoryUpdateResult(
            False, False,
            f"cannot plan memory update: {type(exc).__name__}: {exc}",
        )

    if not plan.changes:
        return MemoryUpdateResult(True, False, "memory unchanged")

    # 局部导入：切断 keeper.tidy -> keeper.tools 包初始化 的循环导入。
    try:
        from keeper.tidy import TidyLock
    except Exception as exc:
        return MemoryUpdateResult(
            False, False,
            f"cannot initialize memory lock: {type(exc).__name__}: {exc}",
        )
    lock = TidyLock(root)
    if not lock.acquire():
        return MemoryUpdateResult(
            False, False,
            "memory is being tidied; retry after it finishes "
            "(the tidy pass holds the same lock)",
        )
    try:
        result = apply_plan(plan)
    except Exception as exc:
        return MemoryUpdateResult(
            False, False,
            f"memory write crashed: {type(exc).__name__}: {exc}",
        )
    finally:
        lock.release()

    if result.failed is not None:
        written = ", ".join(f"keeper/{c.path.name}" for c in result.written) or "(none)"
        not_written = (
            ", ".join(f"keeper/{c.path.name}" for c in result.not_written) or "(none)"
        )
        if result.failed.path.name == "INDEX.md":
            message = (
                "memory 已更新，INDEX 刷新失败: "
                f"{result.error}. 已写: {written}; 未写: {not_written}. "
                "请重试 update_memory 刷新 INDEX。"
            )
        else:
            message = (
                f"memory write failed at keeper/{result.failed.path.name}: "
                f"{result.error}. 已写: {written}; 未写: {not_written}."
            )
        return MemoryUpdateResult(False, False, message)

    written_names = tuple(f"keeper/{c.path.name}" for c in result.written)
    return MemoryUpdateResult(
        True, True, f"memory updated: {', '.join(written_names)}", written_names
    )


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def _attempt_payload(attempt) -> dict[str, Any]:
    return {
        "session_id": attempt.session_id,
        "started_at": attempt.started_at,
        "ended_at": attempt.ended_at,
        "outcome": attempt.outcome,
        "block_reason": attempt.block_reason,
        "worker": attempt.worker,
        "result": attempt.result,
        "summary": attempt.summary,
        "transcript": attempt.transcript,
    }


def task_payload(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "status": task.status,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "block_reason": task.block_reason,
        "worker": task.worker,
        "priority": task.priority,
        "review_before_advance": task.review_before_advance,
        "file_refs": list(task.file_refs),
        "verify_failures": task.verify_failures,
        "last_session_id": task.last_session_id,
        "latest_outcome": task.latest_outcome,
        "attempts": [_attempt_payload(attempt) for attempt in task.attempts],
    }


def _load_store(root: Path) -> TaskStore:
    try:
        return TaskStore.load(Path(root))
    except TaskStoreError as exc:
        raise ServiceError(str(exc)) from exc


def list_tasks(root: Path, status: str | None = None) -> list[dict[str, Any]]:
    if status is not None and status not in STATUSES:
        raise ServiceError(
            f"unknown task status {status!r}; expected one of: "
            + ", ".join(sorted(STATUSES))
        )
    store = _load_store(root)
    tasks = store.tasks
    if status is not None:
        tasks = [task for task in tasks if task.status == status]
    return [task_payload(task) for task in tasks]


def get_task(root: Path, task_id: str) -> dict[str, Any]:
    store = _load_store(root)
    task = store.get(task_id)
    if task is None:
        raise ServiceError(f"任务不存在: {task_id}", code="not_found")
    return task_payload(task)


def active_tasks_snapshot(root: Path) -> dict[str, Any]:
    root = Path(root).resolve()
    store = _load_store(root)
    project = project_for_root(root)
    active = [
        task_payload(task)
        for task in store.tasks
        if task.status in {"running", "queued"}
    ]
    return {
        "project_id": project.id if project is not None else None,
        "root": str(root),
        "count": len(active),
        "tasks": active,
    }


def recent_failures_snapshot(
    root: Path, limit: int = 10
) -> dict[str, Any]:
    root = Path(root).resolve()
    store = _load_store(root)
    project = project_for_root(root)
    failures: list[tuple[str, str, dict[str, Any]]] = []
    for task in store.tasks:
        last = task.attempts[-1] if task.attempts else None
        failed = (
            task.status == "blocked"
            or task.verify_failures > 0
            or (
                last is not None
                and last.outcome in {"failed", "blocked", "interrupted"}
            )
        )
        if not failed:
            continue
        payload = task_payload(task)
        payload["last_attempt"] = _attempt_payload(last) if last is not None else None
        failures.append((task.updated_at, task.id, payload))
    failures.sort(key=lambda item: (item[0], item[1]), reverse=True)
    selected = [payload for _, _, payload in failures[: max(0, int(limit))]]
    return {
        "project_id": project.id if project is not None else None,
        "root": str(root),
        "count": len(selected),
        "failures": selected,
    }


def _session_file(root: Path, session_id: str) -> Path:
    return Path(root).resolve() / SESSIONS_DIR / f"{session_id}.jsonl"


def _valid_session_id(session_id: Any) -> str:
    if (
        not isinstance(session_id, str)
        or not session_id
        or len(session_id) > SESSION_ID_MAX_LEN
        or not SESSION_ID_RE.fullmatch(session_id)
    ):
        raise ServiceError(f"invalid session id: {session_id!r}", code="invalid")
    return session_id


def _path_key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(path))


def _same_path(
    left: str | os.PathLike[str], right: str | os.PathLike[str]
) -> bool:
    return _path_key(left) == _path_key(right)


def _path_within(
    child: str | os.PathLike[str], parent: str | os.PathLike[str]
) -> bool:
    child_key = _path_key(child)
    parent_key = _path_key(parent).rstrip(os.sep)
    return child_key == parent_key or child_key.startswith(
        parent_key + os.sep
    )


def _worktree_path_problem(
    root: Path, worktree: dict[str, Any]
) -> tuple[Path | None, str]:
    """校验会话 meta 的 ``worktree``；返回 ``(解析路径, 问题)``。

    合法路径位于项目根内，或位于受管 worktree 根目录且确实是本项目仓库
    ``git worktree list`` 登记的工作树；声明了 ``repo`` 时必须与项目仓库
    toplevel 一致（monorepo 时是仓库根，而不是项目子目录）。
    """
    raw = worktree.get("path")
    if not isinstance(raw, str) or not raw.strip():
        return None, "worktree path is empty"
    try:
        candidate = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return None, f"cannot resolve worktree path: {exc}"

    managed_root = worktrees.managed_worktrees_root()
    try:
        managed = managed_root.resolve()
    except (OSError, RuntimeError, ValueError):
        managed = managed_root
    inside_project = _path_within(candidate, root)
    inside_managed = (
        not _same_path(candidate, managed)
        and _path_within(candidate, managed)
    )
    if not inside_project and not inside_managed:
        return None, (
            "worktree path is outside the project root and managed "
            f"worktrees: {raw}"
        )

    repo = worktrees.repo_info(root)
    declared_repo = worktree.get("repo")
    if isinstance(declared_repo, str) and declared_repo.strip():
        if repo is None:
            return None, (
                "worktree declares a repo but the project is not a git repository"
            )
        if not _same_path(declared_repo, repo.toplevel):
            return None, (
                f"worktree repo {declared_repo!r} does not match the project "
                f"repository {repo.toplevel!r}"
            )
    if inside_managed and repo is None:
        return None, (
            "managed worktree requires the project to be a git repository"
        )

    if repo is not None and candidate.is_dir():
        result = worktrees.run_git(candidate, "rev-parse", "--show-toplevel")
        toplevel = (
            (result.stdout or "").strip()
            if result is not None and result.returncode == 0
            else ""
        )
        if not toplevel:
            return None, f"worktree path is not inside a git checkout: {raw}"
        if not _path_within(candidate, toplevel):
            return None, f"worktree path is outside its checkout: {raw}"
        registered = {
            _path_key(item["root"])
            for item in worktrees.list_worktrees(repo.toplevel)
            if item.get("root")
        }
        if _path_key(toplevel) not in registered:
            return None, (
                f"worktree checkout {toplevel!r} is not registered in the "
                "project repository"
            )
    return candidate, ""


def _working_root_from_meta(
    root: Path, meta: dict[str, Any], *, strict: bool = False
) -> Path:
    root = Path(root).resolve()
    worktree = meta.get("worktree")
    if not isinstance(worktree, dict):
        return root
    try:
        candidate, problem = _worktree_path_problem(root, worktree)
    except Exception as exc:
        if strict:
            raise ServiceError(
                f"invalid worktree: {type(exc).__name__}: {exc}",
                code="invalid_worktree",
            ) from exc
        return root
    if problem:
        if strict:
            raise ServiceError(
                f"invalid worktree: {problem}", code="invalid_worktree"
            )
        return root
    if candidate is not None and candidate.is_dir():
        return candidate
    return root


def session_working_root(
    root: Path, session_id: str, *, strict: bool = False
) -> Path:
    """会话实际改代码的目录：worktree 存在时是它，否则项目根。

    ``strict=True`` 时，越界 / 未登记 / repo 不一致的 worktree meta 直接
    抛 :class:`ServiceError`，绝不回退或在伪造目录里跑验收；非严格模式
    回退项目根。
    """
    session_id = _valid_session_id(session_id)
    path = _session_file(root, session_id)
    if not path.is_file():
        if strict:
            raise ServiceError(
                f"session not found: {session_id}", code="session_not_found"
            )
        return Path(root).resolve()
    try:
        meta = read_session_meta(path)
    except Exception:
        if strict:
            raise ServiceError(
                f"cannot read session meta: {session_id}", code="invalid"
            ) from None
        return Path(root).resolve()
    return _working_root_from_meta(root, meta, strict=strict)


def task_working_root(root: Path, task: Task) -> Path:
    session_id = task.last_session_id
    if isinstance(session_id, str) and session_id:
        return session_working_root(root, session_id)
    return Path(root).resolve()


@dataclass(frozen=True)
class TaskCompletion:
    ok: bool
    action: str  # completed | retry | blocked | error
    message: str
    note: str = ""
    decision: VerificationDecision | None = None


def complete_task_verified(
    project: Project | None,
    store: TaskStore,
    task_id: str,
    *,
    working_root: Path,
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
    transcript: str | None = None,
) -> TaskCompletion:
    """共享的「标记完成」路径：先过验收钩子，再 complete。

    CompleteTaskTool 与 MCP ``complete_task`` 都调用这里；验收失败时不会
    写 done，而是按阶段 1 的判定返回 retry / blocked。
    """
    try:
        task = store.get(task_id)
    except TaskStoreError as exc:
        return TaskCompletion(False, "error", str(exc))
    if task is None:
        return TaskCompletion(False, "error", f"任务不存在: {task_id}")
    if task.status != "running":
        return TaskCompletion(
            False,
            "error",
            f"任务 {task_id} 当前状态为 {task.status}，只有 running 任务可以标记完成",
        )

    note = ""
    if project is not None:
        try:
            decision = evaluate_task_verification(
                project,
                store,
                task_id,
                working_root=working_root,
                permission_mode=permission_mode,
            )
        except TaskStoreError as exc:
            return TaskCompletion(False, "error", str(exc))
        except Exception as exc:
            return TaskCompletion(
                False, "error",
                f"cannot verify task completion: {type(exc).__name__}: {exc}",
            )
        if decision.action == "block":
            try:
                store.block(
                    task_id,
                    decision.block_reason or decision.message,
                    transcript=transcript,
                )
            except TaskStoreError as exc:
                return TaskCompletion(False, "error", str(exc), decision=decision)
            except Exception as exc:
                return TaskCompletion(
                    False, "error",
                    f"cannot block task after verification: "
                    f"{type(exc).__name__}: {exc}",
                    decision=decision,
                )
            return TaskCompletion(
                False, "blocked",
                decision.block_reason or decision.message,
                decision=decision,
            )
        if decision.action == "retry":
            return TaskCompletion(
                False, "retry", build_retry_message(decision), decision=decision
            )
        if decision.action == "skip" and decision.note:
            note = f"\n{decision.note}"
    try:
        store.complete(task_id, transcript=transcript)
    except TaskStoreError as exc:
        return TaskCompletion(False, "error", str(exc))
    except Exception as exc:  # 兜底：工具 bug 不能弄死 loop
        return TaskCompletion(
            False, "error", f"cannot complete task: {type(exc).__name__}: {exc}"
        )
    return TaskCompletion(
        True, "completed", f"task {task_id} marked done{note}",
        note=note.lstrip("\n"),
    )


def complete_task(
    root: Path,
    task_id: str,
    *,
    transcript: str | None = None,
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
) -> dict[str, Any]:
    """MCP 等外部入口的完成入口：解析工作区并走验收钩子。"""
    root = Path(root).resolve()
    store = _load_store(root)
    task = store.get(task_id)
    if task is None:
        raise ServiceError(f"任务不存在: {task_id}", code="not_found")
    if task.status != "running":
        raise ServiceError(
            f"任务 {task_id} 当前状态为 {task.status}，只有 running 任务可以标记完成",
            code="invalid",
        )
    project = _registered_project_strict(root)
    if project is None:
        raise ServiceError(
            f"项目未注册：{root}；请先运行 keeper project register {root}"
            "（project is not registered）",
            code="not_registered",
        )
    working_root = task_working_root(root, task)
    result = complete_task_verified(
        project,
        store,
        task_id,
        working_root=working_root,
        permission_mode=permission_mode,
        transcript=transcript,
    )
    if not result.ok:
        raise ServiceError(result.message, code=result.action)
    reloaded = _load_store(root)
    updated = reloaded.get(task_id)
    return {
        "ok": True,
        "action": result.action,
        "status": "done",
        "message": result.message,
        "task": task_payload(updated) if updated is not None else None,
    }


def block_task_in_store(
    store: TaskStore,
    task_id: str,
    reason: Any,
    *,
    transcript: str | None = None,
) -> str:
    if not isinstance(reason, str) or not reason.strip():
        raise ServiceError("block_task 需要非空 reason；任务状态未改变")
    try:
        store.block(task_id, reason, transcript=transcript)
    except TaskStoreError as exc:
        raise ServiceError(str(exc)) from exc
    return reason.strip()


def block_task(
    root: Path,
    task_id: str,
    reason: Any,
    *,
    transcript: str | None = None,
) -> dict[str, Any]:
    store = _load_store(root)
    cleaned = block_task_in_store(
        store, task_id, reason, transcript=transcript
    )
    reloaded = _load_store(root)
    updated = reloaded.get(task_id)
    return {
        "ok": True,
        "action": "blocked",
        "status": "blocked",
        "reason": cleaned,
        "message": f"task {task_id} marked blocked: {cleaned}",
        "task": task_payload(updated) if updated is not None else None,
    }


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def run_project_verification(
    root: Path,
    *,
    session_id: str | None = None,
    permission_mode: PermissionMode = PermissionMode.WORKSPACE_WRITE,
) -> dict[str, Any]:
    """触发一次项目验收（不改变任务状态）。"""
    root = Path(root).resolve()
    project = _registered_project_strict(root)
    commands = tuple(getattr(project, "verify_commands", ()) or ())
    working_root = (
        session_working_root(root, session_id, strict=True)
        if session_id
        else root
    )
    if not commands:
        return {
            "configured": False,
            "passed": True,
            "command": None,
            "exit_code": None,
            "output": "no verify_commands configured for this project",
            "timed_out": False,
            "cancelled": False,
            "skipped": False,
            "skip_reason": "",
            "config_error": False,
            "working_root": str(working_root),
            "permission_mode": getattr(
                permission_mode, "value", str(permission_mode)
            ),
        }
    outcome = run_local_verification(
        commands,
        working_root=working_root,
        permission_mode=permission_mode,
        timeout_seconds=getattr(project, "verify_timeout_seconds", 120),
        deadline_seconds=getattr(project, "verify_deadline_seconds", 300),
    )
    return {
        "configured": True,
        "passed": outcome.passed,
        "command": outcome.command,
        "exit_code": outcome.exit_code,
        "output": outcome.output,
        "timed_out": outcome.timed_out,
        "cancelled": outcome.cancelled,
        "skipped": outcome.skipped,
        "skip_reason": outcome.skip_reason,
        "config_error": outcome.config_error,
        "working_root": str(working_root),
        "permission_mode": getattr(
            permission_mode, "value", str(permission_mode)
        ),
    }


# ---------------------------------------------------------------------------
# Session worktrees
# ---------------------------------------------------------------------------


def _worktree_path_in_use(
    root: Path, path: str, *, except_session: str | None = None
) -> str | None:
    """另一个会话正在使用 ``path`` 时返回它的 session id。"""
    sessions_dir = Path(root).resolve() / SESSIONS_DIR
    try:
        names = os.listdir(sessions_dir)
    except OSError:
        return None
    want = os.path.normcase(os.path.realpath(path))
    for name in names:
        if not name.endswith(".jsonl") or name[:-6] == except_session:
            continue
        try:
            meta = read_session_meta(sessions_dir / name)
        except Exception:
            continue
        worktree = meta.get("worktree")
        other = worktree.get("path") if isinstance(worktree, dict) else None
        if (
            isinstance(other, str)
            and os.path.normcase(os.path.realpath(other)) == want
        ):
            return name[:-6]
    return None


def _session_meta(root: Path, session_id: str) -> dict[str, Any]:
    session_id = _valid_session_id(session_id)
    path = _session_file(root, session_id)
    if not path.is_file():
        raise ServiceError(
            f"session not found: {session_id}", code="session_not_found"
        )
    try:
        return read_session_meta(path)
    except Exception as exc:
        raise ServiceError(
            f"cannot read session meta: {session_id}: {exc}", code="invalid"
        ) from exc


def session_worktree(root: Path, session_id: str) -> dict[str, Any] | None:
    meta = _session_meta(root, session_id)
    worktree = meta.get("worktree")
    return worktree if isinstance(worktree, dict) else None


def list_session_worktrees(root: Path) -> dict[str, Any]:
    """会话 worktree 列表 + 仓库可选的其它 checkout。"""
    root = Path(root).resolve()
    sessions_dir = root / SESSIONS_DIR
    entries: list[dict[str, Any]] = []
    try:
        files = sorted(
            sessions_dir.glob("*.jsonl"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        files = []
    for path in files:
        try:
            meta = read_session_meta(path)
        except Exception:
            continue
        worktree = meta.get("worktree")
        if not isinstance(worktree, dict):
            continue
        path_value = worktree.get("path")
        entries.append({
            "session_id": path.stem,
            "name": meta.get("name"),
            "path": path_value,
            "branch": worktrees.current_branch(worktree),
            "keeper": worktree.get("keeper") is True,
            "exists": (
                isinstance(path_value, str)
                and bool(path_value)
                and os.path.isdir(path_value)
            ),
        })
    return {
        "root": str(root),
        "options": worktrees.worktree_options(root),
        "session_worktrees": entries,
    }


def _restorable_worktree(root: Path, session_id: str) -> dict[str, Any]:
    worktree = session_worktree(root, session_id)
    if not isinstance(worktree, dict) or worktree.get("keeper") is not True:
        raise ServiceError(
            "no keeper worktree for this session", code="no_worktree"
        )
    # 提议 / 实际删除前都先校验 meta：伪造的 worktree.path 不能进入
    # discard_worktree，更不能删项目外目录。
    try:
        _, problem = _worktree_path_problem(root.resolve(), worktree)
    except Exception as exc:
        raise ServiceError(
            f"invalid worktree: {type(exc).__name__}: {exc}",
            code="invalid_worktree",
        ) from exc
    if problem:
        raise ServiceError(
            f"invalid worktree: {problem}", code="invalid_worktree"
        )
    path = worktree.get("path")
    if isinstance(path, str):
        other = _worktree_path_in_use(root, path, except_session=session_id)
        if other is not None:
            raise ServiceError(
                f"worktree is in use by session {other}", code="in_use"
            )
    return worktree


def restore_session_worktree(root: Path, session_id: str) -> dict[str, Any]:
    """丢弃会话的 keeper worktree，并把会话 meta 清空。

    只接受 ``keeper: true`` 的记录；这是显式放弃这次运行，不检查
    dirty / unmerged。Web 的运行时对象需要调用方在返回后再清自己的内存副本。
    """
    root = Path(root).resolve()
    session_id = _valid_session_id(session_id)
    worktree = _restorable_worktree(root, session_id)
    verdict = worktrees.discard_worktree(worktree)
    if verdict not in {"discarded", "missing"}:
        raise ServiceError(
            f"cannot discard worktree: {verdict}", code="discard_failed"
        )
    try:
        session = Session.load(_session_file(root, session_id), root)
    except Exception as exc:
        raise ServiceError(
            f"cannot clear session worktree meta: {type(exc).__name__}: {exc}"
        ) from exc
    try:
        session.set_worktree(None)
    finally:
        session.close()
    return {
        "status": "restored",
        "session_id": session_id,
        "discard": verdict,
        "worktree": worktree,
    }


# ---------------------------------------------------------------------------
# Pre-merge check
# ---------------------------------------------------------------------------


def _repo_anchor_from_checkout(checkout: Path) -> str | None:
    """从任一 checkout 求主仓库根目录；不信任 meta 里可伪造的 repo。"""
    result = worktrees.run_git(
        checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    if result is None or result.returncode != 0:
        return None
    common = (result.stdout or "").strip()
    if not common:
        return None
    anchor = (
        os.path.dirname(common)
        if os.path.basename(common) == ".git" else common
    )
    return anchor if os.path.isdir(anchor) else None


def _record_merge_check(
    root: Path, session_id: str, result: dict[str, Any]
) -> dict[str, Any]:
    """把合并检查结果挂到会话 worktree meta 下；记录失败不丢检查结果。"""
    try:
        session = Session.load(_session_file(root, session_id), root)
    except Exception as exc:
        result["recorded"] = False
        result["record_error"] = f"{type(exc).__name__}: {exc}"
        return result
    try:
        result["recorded"] = bool(session.set_worktree_check(result))
    except Exception as exc:
        result["recorded"] = False
        result["record_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        session.close()
    return result


def _merge_check_verification(
    project: Project | None,
    working_root: Path,
    permission_mode: PermissionMode,
) -> dict[str, Any]:
    """在合并后的临时 checkout 上跑项目验收命令（不经 shell）。"""
    commands = tuple(getattr(project, "verify_commands", ()) or ())
    if not commands:
        return {
            "configured": False,
            "passed": True,
            "skipped": True,
            "skip_reason": "no verify_commands configured for this project",
            "command": None,
            "exit_code": None,
            "output": "",
            "timed_out": False,
            "cancelled": False,
            "config_error": False,
        }
    outcome = run_local_verification(
        commands,
        working_root=working_root,
        permission_mode=permission_mode,
        timeout_seconds=getattr(project, "verify_timeout_seconds", 120),
        deadline_seconds=getattr(project, "verify_deadline_seconds", 300),
    )
    return {
        "configured": True,
        "passed": outcome.passed,
        "skipped": outcome.skipped,
        "skip_reason": outcome.skip_reason,
        "command": outcome.command,
        "exit_code": outcome.exit_code,
        "output": outcome.output,
        "timed_out": outcome.timed_out,
        "cancelled": outcome.cancelled,
        "config_error": outcome.config_error,
    }


def check_session_merge(
    root: Path,
    session_id: str,
    *,
    target_branch: str | None = None,
    permission_mode: PermissionMode = PermissionMode.WORKSPACE_WRITE,
) -> dict[str, Any]:
    """合并前集成检查：临时把候选分支合入目标分支并跑验收，结果写回会话 meta。

    不修改主工作区、不移动任何分支：在系统临时目录建一个 --detach 的
    临时 worktree 指向目标分支，把候选 HEAD 合进去，跑项目 verify_commands，
    然后删掉临时 worktree。候选 worktree 有未提交改动时直接判 ``dirty``。
    """
    root = Path(root).resolve()
    session_id = _valid_session_id(session_id)
    meta = _session_meta(root, session_id)
    worktree = meta.get("worktree")
    if not isinstance(worktree, dict):
        raise ServiceError("no worktree for this session", code="no_worktree")
    try:
        _, problem = _worktree_path_problem(root, worktree)
    except Exception as exc:
        raise ServiceError(
            f"invalid worktree: {type(exc).__name__}: {exc}",
            code="invalid_worktree",
        ) from exc
    if problem:
        raise ServiceError(
            f"invalid worktree: {problem}", code="invalid_worktree"
        )

    checkout = Path(str(worktree.get("path")))
    top_result = worktrees.run_git(checkout, "rev-parse", "--show-toplevel")
    if (
        top_result is None
        or top_result.returncode != 0
        or not (top_result.stdout or "").strip()
    ):
        raise ServiceError(
            "worktree checkout is not available", code="missing_worktree"
        )
    top = Path(top_result.stdout.strip())
    anchor = _repo_anchor_from_checkout(top)
    if anchor is None:
        raise ServiceError(
            "cannot locate the project repository", code="no_repo"
        )
    anchor_path = Path(anchor)

    source_branch = (
        worktrees.current_branch(worktree)
        or worktree.get("branch")
        or "HEAD"
    )
    head_result = worktrees.run_git(top, "rev-parse", "HEAD")
    if (
        head_result is None
        or head_result.returncode != 0
        or not (head_result.stdout or "").strip()
    ):
        raise ServiceError("cannot resolve the worktree HEAD", code="no_repo")
    source_head = head_result.stdout.strip()

    explicit = target_branch.strip() if isinstance(target_branch, str) else ""
    if explicit.startswith("-"):
        raise ServiceError(
            f"invalid target branch: {explicit}", code="invalid_target"
        )
    saved = worktree.get("base_branch")
    saved = saved.strip() if isinstance(saved, str) else ""
    options: list[str] = []
    if explicit:
        options.append(explicit)
    else:
        if saved and not saved.startswith("-"):
            options.append(saved)
        main_result = worktrees.run_git(
            anchor_path, "symbolic-ref", "--quiet", "--short", "HEAD"
        )
        if main_result is not None and main_result.returncode == 0:
            main_branch = (main_result.stdout or "").strip()
            if main_branch and main_branch not in options:
                options.append(main_branch)
        if not options:
            options.append("HEAD")
    target_label: str | None = None
    target_head = ""
    for option in options:
        verify = worktrees.run_git(
            anchor_path, "rev-parse", "--verify", "--quiet",
            f"{option}^{{commit}}",
        )
        if (
            verify is not None
            and verify.returncode == 0
            and (verify.stdout or "").strip()
        ):
            target_label = option
            target_head = verify.stdout.strip()
            break
    if target_label is None:
        raise ServiceError(
            f"target branch not found: {options[0]}", code="invalid_target"
        )

    result: dict[str, Any] = {
        "ok": False,
        "reason": "",
        "message": "",
        "session_id": session_id,
        "source_branch": source_branch,
        "source_head": source_head,
        "target_branch": target_label,
        "target_head": target_head,
        "base": worktree.get("base"),
        "changed_files": [],
        "suspicious_files": [],
        "merge": {"clean": False, "conflicts": [], "output": ""},
        "verification": None,
        "checked_at": now_iso(),
    }

    status = worktrees.run_git(
        top, "status", "--porcelain", "--untracked-files=all"
    )
    if status is None or status.returncode != 0:
        raise ServiceError(
            "cannot read worktree status", code="no_repo"
        )
    if (status.stdout or "").strip():
        result["reason"] = "dirty"
        result["message"] = (
            "worktree has uncommitted changes; commit before merging"
        )
        return _record_merge_check(root, session_id, result)

    diff = worktrees.run_git(
        anchor_path, "diff", "--name-only",
        f"{target_head}...{source_head}",
    )
    if diff is None or diff.returncode != 0:
        result["reason"] = "diff_failed"
        result["message"] = "cannot compute the diff against the target branch"
        return _record_merge_check(root, session_id, result)
    changed_files = [
        line.strip()
        for line in (diff.stdout or "").splitlines()
        if line.strip()
    ]
    result["changed_files"] = changed_files
    result["suspicious_files"] = [
        item for item in changed_files
        if item == ".agent"
        or item.startswith(".agent/")
        or item.startswith(".git/")
    ]

    tmp_dir = tempfile.mkdtemp(prefix="keeper-mergecheck-")
    os.rmdir(tmp_dir)
    added = False
    try:
        add = worktrees.run_git(
            anchor_path, "worktree", "add", "--detach", tmp_dir,
            target_head, timeout=120.0,
        )
        if add is None or add.returncode != 0:
            result["reason"] = "worktree_add_failed"
            result["message"] = clean_failure_output(
                add.stdout if add is not None else "",
                add.stderr if add is not None else "",
            )
            return _record_merge_check(root, session_id, result)
        added = True
        merge = worktrees.run_git(
            tmp_dir,
            "-c", "user.name=Keeper Merge Check",
            "-c", "user.email=keeper@localhost",
            "-c", "commit.gpgsign=false",
            "merge", "--no-edit", source_head,
            timeout=120.0,
        )
        merge_output = clean_failure_output(
            merge.stdout if merge is not None else "",
            merge.stderr if merge is not None else "",
        )
        if merge is None or merge.returncode != 0:
            conflicts_result = worktrees.run_git(
                tmp_dir, "diff", "--name-only", "--diff-filter=U"
            )
            conflicts = [
                line.strip()
                for line in (
                    (conflicts_result.stdout if conflicts_result else "") or ""
                ).splitlines()
                if line.strip()
            ]
            result["merge"] = {
                "clean": False,
                "conflicts": conflicts,
                "output": merge_output,
            }
            result["reason"] = "conflict" if conflicts else "merge_failed"
            result["message"] = (
                merge_output or "merge into the target branch failed"
            )
            return _record_merge_check(root, session_id, result)

        result["merge"] = {
            "clean": True,
            "conflicts": [],
            "output": merge_output,
        }
        project = _registered_project_strict(root)
        verification = _merge_check_verification(
            project, Path(tmp_dir), permission_mode
        )
        result["verification"] = verification
        if not verification["passed"]:
            result["reason"] = "verification_failed"
            result["message"] = (
                verification.get("output") or "verification failed after merge"
            )
            return _record_merge_check(root, session_id, result)
        result["ok"] = True
        result["reason"] = "ok"
        result["message"] = (
            "merged cleanly and passed verification"
            if verification.get("configured")
            else "merged cleanly; no verify_commands configured"
        )
        return _record_merge_check(root, session_id, result)
    finally:
        if added or os.path.lexists(tmp_dir):
            removed = worktrees.run_git(
                anchor_path, "worktree", "remove", "--force", tmp_dir,
                timeout=120.0,
            )
            if removed is None or removed.returncode != 0:
                worktrees.run_git(anchor_path, "worktree", "prune")
                shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Proposals (approval-gated writes)
# ---------------------------------------------------------------------------


def _proposal_error_message(exc: Exception) -> str:
    if isinstance(exc, (ServiceError, MemoryOpError, RegistryError, TaskStoreError)):
        return str(exc)
    if isinstance(exc, proposals.ProposalError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def propose_memory_update(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    """校验并登记一条记忆更新提议；不写记忆文件。"""
    root = Path(root).resolve()
    if not isinstance(args, dict):
        raise ServiceError("arguments must be a JSON object")
    try:
        plan = plan_update(root, args)
    except MemoryOpError as exc:
        raise ServiceError(f"invalid memory update: {exc}") from exc
    except Exception as exc:
        raise ServiceError(
            f"memory preview failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not plan.changes:
        raise ServiceError("no changes to propose: memory unchanged")
    preview = format_plan(plan)
    clean_args = {
        key: args.get(key)
        for key in ("file", "action", "entry", "detail", "section", "supersedes")
        if key in args
    }
    summary = (
        f"memory update: {clean_args.get('file', '?')} "
        f"{clean_args.get('action', '?')}"
    )
    try:
        return proposals.create_proposal(
            root,
            kind="memory_update",
            args=clean_args,
            summary=summary,
            preview=preview,
            source="mcp",
        )
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc


def propose_project_config_update(
    root: Path, changes: dict[str, Any]
) -> dict[str, Any]:
    """登记一条项目验收配置修改提议；不修改注册表。"""
    root = Path(root).resolve()
    project = _registered_project_strict(root)
    if project is None:
        raise ServiceError("project is not registered; cannot modify project config")
    if not isinstance(changes, dict):
        raise ServiceError("changes must be an object")
    unknown = sorted(set(changes) - set(VERIFY_CONFIG_FIELDS))
    if unknown:
        raise ServiceError(
            "unsupported project config fields: " + ", ".join(unknown)
        )
    present = {
        key: value for key, value in changes.items() if value is not None
    }
    if not present:
        raise ServiceError("no project config changes provided")
    try:
        cleaned = validate_verify_config(**present)
    except RegistryError as exc:
        raise ServiceError(str(exc)) from exc

    args: dict[str, Any] = {}
    for key, value in cleaned.items():
        if key == "verify_commands":
            args[key] = [list(command) for command in value]
        else:
            args[key] = value

    before: dict[str, Any] = {}
    for key in args:
        current = getattr(project, key)
        before[key] = (
            [list(command) for command in current]
            if key == "verify_commands"
            else current
        )
    preview = json.dumps(
        {"before": before, "after": args},
        ensure_ascii=False,
        indent=2,
    )
    summary = "project config update: " + ", ".join(sorted(args))
    try:
        return proposals.create_proposal(
            root,
            kind="project_config",
            args=args,
            summary=summary,
            preview=preview,
            source="mcp",
        )
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc


def propose_worktree_restore(root: Path, session_id: str) -> dict[str, Any]:
    """登记一条回滚会话 worktree 的提议；不删除任何文件。"""
    root = Path(root).resolve()
    session_id = _valid_session_id(session_id)
    worktree = _restorable_worktree(root, session_id)
    preview = json.dumps(
        {"session_id": session_id, "worktree": worktree},
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    summary = f"restore session worktree: {session_id}"
    try:
        return proposals.create_proposal(
            root,
            kind="worktree_restore",
            args={"session_id": session_id},
            summary=summary,
            preview=preview,
            source="mcp",
        )
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc


def list_proposals(
    root: Path, status: str | None = None
) -> list[dict[str, Any]]:
    try:
        return proposals.list_proposals(Path(root), status=status)
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc


def get_proposal(root: Path, proposal_id: str) -> dict[str, Any]:
    try:
        proposal = proposals.get_proposal(Path(root), proposal_id)
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc
    if proposal is None:
        raise ServiceError(
            f"proposal not found: {proposal_id}", code="not_found"
        )
    return proposal


def _execute_proposal(root: Path, proposal: dict[str, Any]) -> dict[str, Any]:
    kind = proposal.get("kind")
    args = proposal["args"]
    if kind == "memory_update":
        result = apply_memory_update(root, args)
        if not result.ok:
            raise ServiceError(result.message)
        return {
            "changed": result.changed,
            "message": result.message,
            "written": list(result.written),
        }
    if kind == "project_config":
        project = _registered_project_strict(root)
        if project is None:
            raise ServiceError("project is not registered")
        present = {
            key: value for key, value in args.items() if value is not None
        }
        try:
            cleaned = validate_verify_config(**present)
            updated = set_project(project.id, **cleaned)
        except RegistryError as exc:
            raise ServiceError(str(exc)) from exc
        return {
            "project_id": updated.id,
            "verify_commands": [list(command) for command in updated.verify_commands],
            "verify_max_retries": updated.verify_max_retries,
            "verify_timeout_seconds": updated.verify_timeout_seconds,
            "verify_deadline_seconds": updated.verify_deadline_seconds,
        }
    if kind == "worktree_restore":
        return restore_session_worktree(root, args.get("session_id"))
    raise ServiceError(f"unsupported proposal kind: {kind}")


def approve_proposal(root: Path, proposal_id: str) -> dict[str, Any]:
    """批准并执行一条 pending 提议；执行失败会标 failed 并抛 ServiceError。"""
    root = Path(root).resolve()
    try:
        with proposals.locked(root):
            items = proposals.load_proposals(root)
            proposal = next(
                (item for item in items if item.get("id") == proposal_id), None
            )
            if proposal is None:
                raise ServiceError(
                    f"proposal not found: {proposal_id}", code="not_found"
                )
            if proposal.get("status") != "pending":
                raise ServiceError(
                    f"proposal {proposal_id} is {proposal.get('status')}; "
                    "only pending proposals can be approved"
                )
            try:
                result = _execute_proposal(root, proposal)
            except Exception as exc:  # 失败也要落状态，避免重试绕过多轮
                proposal["status"] = "failed"
                proposal["decided_at"] = now_iso()
                proposal["error"] = _proposal_error_message(exc)
                proposals.save_proposals(root, items)
                raise ServiceError(proposal["error"]) from exc
            proposal["status"] = "approved"
            proposal["decided_at"] = now_iso()
            proposal["result"] = result
            proposal["error"] = None
            proposals.save_proposals(root, items)
            return proposal
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc


def reject_proposal(
    root: Path, proposal_id: str, reason: str = ""
) -> dict[str, Any]:
    root = Path(root).resolve()
    try:
        with proposals.locked(root):
            items = proposals.load_proposals(root)
            proposal = next(
                (item for item in items if item.get("id") == proposal_id), None
            )
            if proposal is None:
                raise ServiceError(
                    f"proposal not found: {proposal_id}", code="not_found"
                )
            if proposal.get("status") != "pending":
                raise ServiceError(
                    f"proposal {proposal_id} is {proposal.get('status')}; "
                    "only pending proposals can be rejected"
                )
            proposal["status"] = "rejected"
            proposal["decided_at"] = now_iso()
            proposal["result"] = {"reason": reason} if reason else None
            proposal["error"] = None
            proposals.save_proposals(root, items)
            return proposal
    except proposals.ProposalError as exc:
        raise ServiceError(str(exc)) from exc


__all__ = [
    "MEMORY_KEYS",
    "ServiceError",
    "TaskCompletion",
    "active_tasks_snapshot",
    "apply_memory_update",
    "approve_proposal",
    "block_task",
    "block_task_in_store",
    "complete_task",
    "complete_task_verified",
    "get_proposal",
    "get_task",
    "list_proposals",
    "list_session_worktrees",
    "list_tasks",
    "project_info",
    "propose_memory_update",
    "propose_project_config_update",
    "propose_worktree_restore",
    "read_project_memory",
    "recent_failures_snapshot",
    "reject_proposal",
    "restore_session_worktree",
    "run_project_verification",
    "session_worktree",
    "session_working_root",
    "task_payload",
    "task_working_root",
]
