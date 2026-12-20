# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""待审批提议的持久存储（外部 MCP Agent 的写操作入口）。

外部 Coding Agent 通过 MCP 只能「提议」写项目记忆、改项目验收配置或
回滚会话 worktree：提议落到项目工作区 ``.agent/proposals.json``，由用户
在 CLI / Web API 明确批准后才真正执行。本模块只负责存储与锁，校验和
执行在 ``keeper.services`` 里，保证与 Web / CLI 共用同一套逻辑。

损坏的提议文件拒绝写入（抛 ``ProposalError``），不会静默覆盖。
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from keeper.atomic_write import atomic_write_text
from keeper.file_lock import FileLock
from keeper.tasks import now_iso

PROPOSALS_FILE = Path(".agent") / "proposals.json"
LOCK_FILE = Path(".agent") / "proposals.lock"
VERSION = 1

KINDS = ("memory_update", "project_config", "worktree_restore")
STATUSES = ("pending", "approved", "rejected", "failed")


class ProposalError(RuntimeError):
    """提议存储读写或状态转换失败。"""


def _path(root: Path) -> Path:
    return Path(root).resolve() / PROPOSALS_FILE


def _lock_path(root: Path) -> Path:
    return Path(root).resolve() / LOCK_FILE


def new_proposal_id(now: str | None = None) -> str:
    stamp = (now or now_iso())[:19].replace("-", "").replace(":", "").replace("T", "-")
    return f"p-{stamp}-{uuid.uuid4().hex[:6]}"


def load_proposals(root: Path) -> list[dict[str, Any]]:
    """读取项目里的提议列表；文件不存在返回空列表。"""
    path = _path(root)
    if not path.exists():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProposalError(f"无法读取 {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProposalError(
            f"proposals.json 损坏（{path}）：{exc}。请手工修复；不会覆盖原文件。"
        ) from exc
    if not isinstance(data, dict) or data.get("version") != VERSION:
        found = data.get("version") if isinstance(data, dict) else None
        raise ProposalError(
            f"proposals.json 版本不支持（{path}）：{found!r}"
        )
    items = data.get("proposals")
    if not isinstance(items, list):
        raise ProposalError(f"proposals.json 损坏（{path}）：proposals 不是数组")
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ProposalError(
                f"proposals.json 损坏（{path}）：proposals[{index}] 不是对象"
            )
        pid = item.get("id")
        if not isinstance(pid, str) or not pid or pid in seen:
            raise ProposalError(
                f"proposals.json 损坏（{path}）：proposals[{index}].id 不合法"
            )
        if item.get("kind") not in KINDS:
            raise ProposalError(
                f"proposals.json 损坏（{path}）：proposals[{index}].kind 不合法"
            )
        if item.get("status") not in STATUSES:
            raise ProposalError(
                f"proposals.json 损坏（{path}）：proposals[{index}].status 不合法"
            )
        if not isinstance(item.get("args"), dict):
            raise ProposalError(
                f"proposals.json 损坏（{path}）：proposals[{index}].args 不是对象"
            )
        seen.add(pid)
        cleaned.append(dict(item))
    return cleaned


def save_proposals(root: Path, proposals: list[dict[str, Any]]) -> None:
    payload = {
        "version": VERSION,
        "proposals": proposals,
    }
    path = _path(root)
    try:
        atomic_write_text(
            path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )
    except Exception as exc:
        raise ProposalError(f"无法写入 {path}: {type(exc).__name__}: {exc}") from exc


@contextmanager
def locked(root: Path) -> Iterator[None]:
    """跨进程互斥：锁内重载 → 修改 → 落盘。"""
    lock = FileLock(_lock_path(root))
    if not lock.acquire():
        raise ProposalError(
            f"该项目提议文件正被另一个进程写入；锁文件: {_lock_path(root)}"
        )
    try:
        yield
    finally:
        lock.release()


def create_proposal(
    root: Path,
    *,
    kind: str,
    args: dict[str, Any],
    summary: str,
    preview: str = "",
    source: str = "mcp",
) -> dict[str, Any]:
    if kind not in KINDS:
        raise ProposalError(f"unsupported proposal kind: {kind}")
    if not isinstance(args, dict):
        raise ProposalError("proposal args must be an object")
    if not isinstance(summary, str) or not summary.strip():
        raise ProposalError("proposal summary 不能为空")
    with locked(root):
        items = load_proposals(root)
        now = now_iso()
        proposal = {
            "id": new_proposal_id(now),
            "kind": kind,
            "status": "pending",
            "summary": summary.strip(),
            "preview": preview,
            "args": args,
            "source": source,
            "created_at": now,
            "decided_at": None,
            "result": None,
            "error": None,
        }
        items.append(proposal)
        save_proposals(root, items)
        return proposal


def list_proposals(
    root: Path, status: str | None = None
) -> list[dict[str, Any]]:
    if status is not None and status not in STATUSES:
        raise ProposalError(f"unknown proposal status: {status}")
    items = load_proposals(root)
    if status is not None:
        items = [item for item in items if item["status"] == status]
    return items


def get_proposal(root: Path, proposal_id: str) -> dict[str, Any] | None:
    for item in load_proposals(root):
        if item["id"] == proposal_id:
            return item
    return None


__all__ = [
    "KINDS",
    "PROPOSALS_FILE",
    "STATUSES",
    "ProposalError",
    "create_proposal",
    "get_proposal",
    "list_proposals",
    "load_proposals",
    "locked",
    "new_proposal_id",
    "save_proposals",
]
