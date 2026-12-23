# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""受管会话 worktree 的定时清扫。

Keeper 建的 worktree 都在 ``~/.keeper/worktrees/<project>/`` 下。崩溃或
放弃的会话会在那里留下目录与 ``keeper/*`` 分支；这里按保留期清扫，但
只有同时满足全部条件才删：

1. 没有任何会话 meta 还指向这个目录（含 monorepo 的子目录）；
2. 超过保留期（最近活动时间取目录 mtime 与 git 管理目录 index/HEAD 的
   最大值）；
3. 未被别人的 ``git worktree lock`` 占用（keeper 自己的
   ``keeper:<session_id>`` 锁视为可回收）；
4. 分支仍以 ``keeper/`` 开头（换过分支的留给用户处理）；
5. ``removal_verdict == "remove"``（干净、已合并/已推送、子模块无改动）。

任何一项读不到都按「不删」处理（fail-closed）。
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Iterable

from keeper import worktrees
from keeper.projects import load_registry
from keeper.session import SESSIONS_DIR, read_session_meta

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 30.0
DEFAULT_INTERVAL_HOURS = 24.0


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"0", "false", "off", "no"}:
        return False
    if value in {"1", "true", "on", "yes"}:
        return True
    return default


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if not raw or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def cleanup_enabled() -> bool:
    """是否启用后台 worktree 清扫（``KEEPER_WORKTREE_CLEANUP``，默认开）。"""
    return _bool_env("KEEPER_WORKTREE_CLEANUP", True)


def retention_days() -> float:
    """保留天数（``KEEPER_WORKTREE_RETENTION_DAYS``，默认 30）。"""
    return _float_env("KEEPER_WORKTREE_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)


def cleanup_interval_seconds() -> float:
    """两次清扫的间隔（``KEEPER_WORKTREE_CLEANUP_INTERVAL_HOURS``，默认 24h）。"""
    hours = _float_env(
        "KEEPER_WORKTREE_CLEANUP_INTERVAL_HOURS", DEFAULT_INTERVAL_HOURS
    )
    return max(hours * 3600.0, 60.0)


def _key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _session_worktree_paths(root: Path) -> list[str]:
    """该项目的所有会话 meta 里引用的 worktree 路径（realpath 归一化）。"""
    sessions_dir = Path(root).resolve() / SESSIONS_DIR
    try:
        names = os.listdir(sessions_dir)
    except OSError:
        return []
    paths: list[str] = []
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        try:
            meta = read_session_meta(sessions_dir / name)
        except Exception:
            continue
        worktree = meta.get("worktree")
        path = worktree.get("path") if isinstance(worktree, dict) else None
        if isinstance(path, str) and path.strip():
            paths.append(_key(path))
    return paths


def _worktree_entries(anchor: Path) -> list[dict[str, Any]] | None:
    """``git worktree list --porcelain`` 的解析结果；失败返回 None。"""
    result = worktrees.run_git(anchor, "worktree", "list", "--porcelain")
    if result is None or result.returncode != 0:
        return None
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in (result.stdout or "").splitlines() + [""]:
        if not line.strip():
            if current is not None and current.get("path"):
                entries.append(current)
            current = None
            continue
        if current is None:
            current = {}
        key, _, value = line.partition(" ")
        if key == "worktree":
            current["path"] = value
        elif key == "branch":
            current["branch"] = (
                value[len("refs/heads/"):]
                if value.startswith("refs/heads/") else value
            )
        elif key == "locked":
            current["locked"] = value.strip()
        elif key == "prunable":
            current["prunable"] = True
    return entries


def _last_activity(candidate: Path) -> float | None:
    """候选目录最近一次被改动的近似时间；读不到返回 None。"""
    times: list[float] = []
    try:
        times.append(candidate.stat().st_mtime)
    except OSError:
        return None
    git_dir_result = worktrees.run_git(
        candidate, "rev-parse", "--absolute-git-dir"
    )
    if git_dir_result is not None and git_dir_result.returncode == 0:
        git_dir = Path((git_dir_result.stdout or "").strip())
        for relative in ("index", "HEAD", os.path.join("logs", "HEAD")):
            try:
                times.append((git_dir / relative).stat().st_mtime)
            except OSError:
                continue
    return max(times) if times else None


def _anchor_for(candidate: Path) -> Path | None:
    """候选 worktree 所属主仓库的根目录。"""
    result = worktrees.run_git(
        candidate, "rev-parse", "--path-format=absolute", "--git-common-dir"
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
    return Path(anchor) if os.path.isdir(anchor) else None


def _main_branch(anchor: Path) -> str | None:
    result = worktrees.run_git(
        anchor, "symbolic-ref", "--quiet", "--short", "HEAD"
    )
    if result is None or result.returncode != 0:
        return None
    branch = (result.stdout or "").strip()
    return branch or None


def _sweep_project(
    project_id: str,
    root: Path,
    *,
    now: float,
    cutoff_seconds: float,
    dry_run: bool,
    report: dict[str, Any],
) -> None:
    home = worktrees.worktrees_home(project_id)
    try:
        home_key = _key(home)
    except OSError:
        return
    try:
        candidates = sorted(
            (child for child in home.iterdir() if child.is_dir()),
            key=lambda item: item.name,
        )
    except OSError:
        return
    references = _session_worktree_paths(root)

    for candidate in candidates:
        report["scanned"] += 1
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        candidate_key = _key(resolved)
        if not _inside(candidate_key, home_key):
            report["kept"].append(
                {"path": str(candidate), "reason": "outside_managed_root"}
            )
            continue
        if any(
            ref == candidate_key or _inside(ref, candidate_key)
            for ref in references
        ):
            report["kept"].append(
                {"path": str(resolved), "reason": "in_use"}
            )
            continue

        anchor = _anchor_for(resolved)
        if anchor is None:
            report["kept"].append(
                {"path": str(resolved), "reason": "no_repo"}
            )
            continue
        entries = _worktree_entries(anchor)
        if entries is None:
            report["kept"].append(
                {"path": str(resolved), "reason": "git_unavailable"}
            )
            continue
        entry = next(
            (
                item for item in entries
                if item.get("path") and _key(item["path"]) == candidate_key
            ),
            None,
        )
        if entry is None:
            report["kept"].append(
                {"path": str(resolved), "reason": "not_registered"}
            )
            continue
        lock_reason = entry.get("locked")
        if isinstance(lock_reason, str) and not lock_reason.startswith("keeper:"):
            report["kept"].append(
                {"path": str(resolved), "reason": "locked"}
            )
            continue

        branch = worktrees.current_branch({"path": str(resolved)})
        if not isinstance(branch, str) or not branch.startswith(
            worktrees.BRANCH_PREFIX
        ):
            report["kept"].append(
                {"path": str(resolved), "reason": "unmanaged_branch"}
            )
            continue

        last = _last_activity(resolved)
        if last is None:
            report["kept"].append(
                {"path": str(resolved), "reason": "unknown_activity"}
            )
            continue
        if now - last < cutoff_seconds:
            report["kept"].append(
                {"path": str(resolved), "reason": "recent"}
            )
            continue

        meta: dict[str, Any] = {
            "path": str(resolved),
            "branch": branch,
            "keeper": True,
            "repo": str(anchor),
        }
        main_branch = _main_branch(anchor)
        if main_branch:
            meta["base_branch"] = main_branch
        verdict = worktrees.removal_verdict(meta)
        if verdict != "remove":
            report["kept"].append(
                {"path": str(resolved), "reason": verdict}
            )
            continue
        if dry_run:
            report["would_remove"].append(
                {"path": str(resolved), "branch": branch}
            )
            continue
        outcome = worktrees.remove_worktree(meta)
        if outcome == "removed":
            report["removed"].append(
                {"path": str(resolved), "branch": branch}
            )
            logger.info("worktree cleanup: removed %s (%s)", resolved, branch)
        else:
            report["kept"].append(
                {"path": str(resolved), "reason": outcome}
            )


def sweep_worktrees(
    projects: Iterable[Any] | None = None,
    *,
    now: float | None = None,
    retention: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """清扫所有受管 worktree；返回清扫报告（不抛业务异常）。

    ``projects`` 可传入带 ``id`` 与 ``root`` 属性的项目列表；默认读取
    项目注册表。
    """
    current = time.time() if now is None else float(now)
    days = retention_days() if retention is None else float(retention)
    cutoff_seconds = max(0.0, days) * 86400.0
    report: dict[str, Any] = {
        "scanned": 0,
        "removed": [],
        "would_remove": [],
        "kept": [],
        "retention_days": days,
        "dry_run": bool(dry_run),
        "checked_at": current,
    }
    if projects is None:
        try:
            projects = list(load_registry().projects.values())
        except Exception as exc:  # pragma: no cover - registry corruption
            logger.warning("worktree cleanup: cannot load registry: %s", exc)
            report["error"] = f"cannot load registry: {exc}"
            return report
    for project in projects:
        project_id = getattr(project, "id", None)
        project_root = getattr(project, "root", None)
        if not isinstance(project_id, str) or project_root is None:
            continue
        try:
            _sweep_project(
                project_id,
                Path(project_root),
                now=current,
                cutoff_seconds=cutoff_seconds,
                dry_run=dry_run,
                report=report,
            )
        except Exception as exc:  # 单个项目出错不影响其它项目
            logger.warning(
                "worktree cleanup failed for project %s: %s", project_id, exc
            )
            report.setdefault("errors", []).append(
                {"project_id": project_id, "error": f"{type(exc).__name__}: {exc}"}
            )
    return report
