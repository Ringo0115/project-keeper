# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""会话持久化：JSONL 只追加，支持加载续跑。"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from keeper.session_stats import (
    STATE_VERSION,
    fold,
    initial_state,
    validate_state,
    view as stats_view,
)
from keeper.session_tree import (
    SUMMARY_PREFIX,
    SessionTree,
    message_full_text,
    message_text,
    new_node_id,
    summary_message as _summary_message,
)

SESSIONS_DIR = Path(".agent") / "sessions"

# 会话归属（D-046 / D-047）：管理者会话记 "manager"，worker 会话记 worker
# 的 slug。旧会话没有这个字段时按下面的规则推断，不做文件迁移。
DEFAULT_AGENT = "manager"
LEGACY_WORKER_AGENT = "built-in"

# 阶段二：Manager 派发的 Worker 子会话的控制权与生命周期（append-only meta）。
# controller 是唯一控制者；lifecycle_status 是监督视图（运行态另见 runtime.status）。
CONTROLLERS = ("manager", "user", "handoff_pending")
LIFECYCLE_STATUSES = (
    "queued",
    "running",
    "awaiting_approval",
    "user_takeover",
    "manager_review",
    "succeeded",
    "failed",
    "blocked",
    "cancelled",
)
DEFAULT_CONTROLLER = "manager"
DEFAULT_LIFECYCLE_STATUS = "queued"
_UNSET = object()

# 每写这么多条 stat_event 落一个 checkpoint；turn_end 也会强制落一个。
_STATS_CHECKPOINT_EVERY = 32

# 压缩后放进有效消息列表的第一条；定义在 session_tree，这里 re-export，
# 避免 compaction / loop 的既有导入失效。

# M5.1a 会话证据的边界。session id 只允许这些字符，避免把任意路径交给
# 读取函数；真实 id 形如 20261122-191353-094559-6f0ff6。
SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
SESSION_ID_MAX_LEN = 128
SESSION_EVIDENCE_LIMIT = 3
SESSION_EVIDENCE_CHARS = 1000
SESSION_EVIDENCE_TOTAL_CHARS = 3000
SESSION_READ_MAX_BYTES = 1_000_000
# 会话列表显示名的长度上限，与前端 provisionalSessionName / Orbital 的
# `_NAME_MAX_LEN` 一致。前端按首条用户消息归类机器来源前缀，所以这里保留
# 原文（只压空白），不做其它清洗。
SESSION_TITLE_MAX_CHARS = 50
# meta.created_at 是外部 JSONL 里的不可信字段：只接受 ISO 风格字符，
# 并限制长度；换行 / 伪造段落一律丢弃。
TIMESTAMP_RE = re.compile(r"[0-9T:+\-.Z ]+")
TIMESTAMP_MAX_LEN = 64


def _summary_message(summary: str) -> dict[str, Any]:
    return {"role": "user", "content": SUMMARY_PREFIX + summary}


def _clean_agent(value: Any, default: str = DEFAULT_AGENT) -> str:
    """归一化会话归属：非空字符串去空白；其它一律回落到管理者。"""
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return default


def _clean_pinned_target(value: Any) -> str | None:
    """归一化 pin；空串 / 非字符串 / null 都表示「回到管理者」。"""
    if isinstance(value, str):
        return value.strip() or None
    return None


def _clean_parent_session_id(value: Any) -> str | None:
    """父会话 id（Manager 派发给 Worker 的独立子会话）。旧会话缺省为 None。"""
    if isinstance(value, str):
        text = value.strip()
        if (
            text
            and len(text) <= SESSION_ID_MAX_LEN
            and SESSION_ID_RE.fullmatch(text)
        ):
            return text
    return None


def _clean_controller(
    value: Any, default: str = DEFAULT_CONTROLLER
) -> str:
    return value if isinstance(value, str) and value in CONTROLLERS else default


def _clean_lifecycle_status(
    value: Any, default: str = DEFAULT_LIFECYCLE_STATUS
) -> str:
    if isinstance(value, str) and value in LIFECYCLE_STATUSES:
        return value
    return default


def _clean_optional_timestamp(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text and len(text) <= TIMESTAMP_MAX_LEN and "\n" not in text:
            return text
    return None


def _clean_native_id(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    return None


def _clean_uuid_list(value: Any) -> frozenset[str]:
    if not isinstance(value, list):
        return frozenset()
    return frozenset(
        item for item in value if isinstance(item, str) and item)


def _clean_native_sessions(value: Any) -> dict[str, dict[str, Any]]:
    """``{slug: {session_id, seen}}``：每个 agent 自己的原生线程。

    管理者会话被 pin 时，同一个会话会先后交给多个 agent；原生线程 id 必须
    按 agent 分开存，否则换执行体时会拿另一个 agent 的 id 去 resume。
    """
    if not isinstance(value, dict):
        return {}
    sessions: dict[str, dict[str, Any]] = {}
    for slug, record in value.items():
        if not isinstance(slug, str) or not slug or not isinstance(record, dict):
            continue
        session_id = _clean_native_id(record.get("session_id"))
        seen = _clean_uuid_list(record.get("seen"))
        if session_id is None and not seen:
            continue
        sessions[slug] = {"session_id": session_id, "seen": sorted(seen)}
    return sessions


def _read_meta_native_sessions(
    record: dict[str, Any], current: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    if "native_sessions" in record:
        return _clean_native_sessions(record.get("native_sessions"))
    return current


def _clean_params(value: Any) -> dict[str, dict[str, str]]:
    """``{slug: {model, effort}}``；只保留非空字符串值。"""
    if not isinstance(value, dict):
        return {}
    params: dict[str, dict[str, str]] = {}
    for slug, entry in value.items():
        if not isinstance(slug, str) or not slug or not isinstance(entry, dict):
            continue
        cleaned = {
            key: text
            for key in ("model", "effort")
            if isinstance((text := entry.get(key)), str) and text.strip()
        }
        if cleaned:
            params[slug] = cleaned
    return params


def _read_meta_params(
    record: dict[str, Any], current: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    if "sub_agent_params" in record:
        return _clean_params(record.get("sub_agent_params"))
    return current


def _clean_scope(value: Any) -> dict[str, Any] | None:
    """Quick Tasks 的跨项目只读范围；非法值按「未设置」处理。

    形状与前端 ``SessionScope`` 一致：``mode`` 是 ``all`` / ``selected`` /
    ``off``，``selected_project_ids`` 是字符串数组。范围只影响读，写永远
    留在 Quick Tasks 自己的工作区。
    """
    if not isinstance(value, dict):
        return None
    mode = value.get("mode")
    if mode not in ("all", "selected", "off"):
        return None
    raw_ids = value.get("selected_project_ids", [])
    if not isinstance(raw_ids, list):
        return None
    selected = [item for item in raw_ids if isinstance(item, str) and item]
    return {"mode": mode, "selected_project_ids": selected}


def _read_meta_scope(
    record: dict[str, Any], current: dict[str, Any] | None
) -> dict[str, Any] | None:
    if "scope" in record:
        return _clean_scope(record.get("scope"))
    return current


def _clean_merge_check(value: Any) -> dict[str, Any] | None:
    """合并前检查结果的浅拷贝；只接受可 JSON 序列化的对象。"""
    if not isinstance(value, dict):
        return None
    try:
        cleaned = json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        return None
    return cleaned if isinstance(cleaned, dict) else None


def _clean_worktree(value: Any) -> dict[str, Any] | None:
    """归一化会话的 worktree meta；没有可用的 ``path`` 时视为未设置。

    字段只保留已知键，``path`` 原样保存（worktree 目录被删后记录仍然
    存在，方便界面显示“已丢失”而不是假装从未有过）。``merge_check``
    是最近一次合并前检查的证据，挂在 worktree 下随会话持久化。
    """
    if not isinstance(value, dict):
        return None
    path = value.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    branch = value.get("branch")
    result: dict[str, Any] = {
        "path": path.strip(),
        "branch": branch.strip() if isinstance(branch, str) and branch.strip() else None,
        "keeper": value.get("keeper") is True,
    }
    for key in ("base", "base_branch", "repo"):
        item = value.get(key)
        if isinstance(item, str) and item.strip():
            result[key] = item.strip()
    merge_check = _clean_merge_check(value.get("merge_check"))
    if merge_check is not None:
        result["merge_check"] = merge_check
    return result


def _read_meta_worktree(
    record: dict[str, Any], current: dict[str, Any] | None
) -> dict[str, Any] | None:
    if "worktree" in record:
        return _clean_worktree(record.get("worktree"))
    return current


def new_session_id() -> str:
    """生成与 ``Session.create`` 相同格式的会话 id。"""
    now = datetime.now()
    return f"{now:%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:6]}"


def _read_meta_native(
    record: dict[str, Any],
    native_id: str | None,
    seen: frozenset[str],
) -> tuple[str | None, frozenset[str]]:
    if "native_session_id" in record:
        native_id = _clean_native_id(record.get("native_session_id"))
    if "seen_native_uuids" in record:
        seen = _clean_uuid_list(record.get("seen_native_uuids"))
    return native_id, seen


def _read_meta_agent(record: dict[str, Any], current: str | None) -> str | None:
    """只在该记录带 ``agent`` 时更新；用键是否存在判断，null 可清空。"""
    if "agent" in record:
        return _clean_agent(record.get("agent"))
    return current


def _read_meta_pinned(record: dict[str, Any], current: str | None) -> str | None:
    """``pinned_target`` 的显式 null 是「取消 pin」，必须能被读到。"""
    if "pinned_target" in record:
        return _clean_pinned_target(record.get("pinned_target"))
    return current


def _read_meta_parent(record: dict[str, Any], current: str | None) -> str | None:
    """``parent_session_id``：只在记录带该键时更新；旧会话缺省为 None。"""
    if "parent_session_id" in record:
        return _clean_parent_session_id(record.get("parent_session_id"))
    return current


def _read_meta_controller(record: dict[str, Any], current: str) -> str:
    if "controller" in record:
        return _clean_controller(record.get("controller"))
    return current


def _read_meta_lifecycle_status(record: dict[str, Any], current: str) -> str:
    if "lifecycle_status" in record:
        return _clean_lifecycle_status(record.get("lifecycle_status"))
    return current


def _read_meta_time(
    record: dict[str, Any], key: str, current: str | None
) -> str | None:
    if key in record:
        return _clean_optional_timestamp(record.get(key))
    return current


def _legacy_agent(meta: dict[str, Any]) -> str:
    """旧会话没有 ``agent`` 字段：dispatch 用 model="worker" 建的是内置
    worker 会话，其余都按管理者处理。只影响读取，不重写文件。"""
    return LEGACY_WORKER_AGENT if meta.get("model") == "worker" else DEFAULT_AGENT


def _clean_name(value: Any) -> str | None:
    if isinstance(value, str):
        text = " ".join(value.split())
        return text or None
    return None


def _read_meta_name(record: dict[str, Any], current: str | None) -> str | None:
    """显示名只做追加覆盖；显式 null / 空串表示回到自动标题。"""
    if "name" in record:
        return _clean_name(record.get("name"))
    return current


# 会话来源：只有队列会话需要「不是普通聊天」这个标记（侧栏 chip、列表
# 语义）。未知值按普通聊天处理，旧会话没有该字段时同样是 chat。
ORIGINS = ("chat", "queue", "cold_start", "imported", "memory")


def _clean_origin(value: Any) -> str:
    return value if isinstance(value, str) and value in ORIGINS else "chat"


def _read_meta_origin(record: dict[str, Any], current: str) -> str:
    if "origin" in record:
        return _clean_origin(record.get("origin"))
    return current


def _read_meta_pinned_flag(record: dict[str, Any], current: bool) -> bool:
    if "pinned" in record:
        return bool(record.get("pinned"))
    return current


def read_session_meta(path: Path) -> dict[str, Any]:
    """低成本读取一个会话的展示/路由元数据（不建 append 句柄）。

    返回 ``agent`` / ``pinned_target`` / ``name`` / ``pinned`` /
    ``native_session_id`` / ``native_sessions``；旧文件缺字段时按 ``meta``
    行的 model 推断 ``agent``。会话列表与 PATCH 都用它，避免为了几个字段
    整份回放。
    """
    path = Path(path)
    meta: dict[str, Any] = {}
    agent: str | None = None
    pinned_target: str | None = None
    parent_session_id: str | None = None
    controller = DEFAULT_CONTROLLER
    lifecycle_status = DEFAULT_LIFECYCLE_STATUS
    takeover_started_at: str | None = None
    handed_back_at: str | None = None
    last_controller_change_at: str | None = None
    name: str | None = None
    pinned = False
    native_session_id: str | None = None
    native_sessions: dict[str, dict[str, Any]] = {}
    sub_agent_params: dict[str, dict[str, str]] = {}
    worktree: dict[str, Any] | None = None
    origin = "chat"
    has_messages = False
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                kind = record.get("type")
                if kind == "message":
                    has_messages = True
                if kind == "meta":
                    meta = record
                    agent = _read_meta_agent(record, agent)
                    pinned_target = _read_meta_pinned(record, pinned_target)
                    parent_session_id = _read_meta_parent(
                        record, parent_session_id)
                    controller = _read_meta_controller(record, controller)
                    lifecycle_status = _read_meta_lifecycle_status(
                        record, lifecycle_status)
                    takeover_started_at = _read_meta_time(
                        record, "takeover_started_at", takeover_started_at)
                    handed_back_at = _read_meta_time(
                        record, "handed_back_at", handed_back_at)
                    last_controller_change_at = _read_meta_time(
                        record, "last_controller_change_at",
                        last_controller_change_at)
                    name = _read_meta_name(record, name)
                    pinned = _read_meta_pinned_flag(record, pinned)
                    native_session_id = _read_meta_native(
                        record, native_session_id, frozenset())[0]
                    native_sessions = _read_meta_native_sessions(
                        record, native_sessions)
                    sub_agent_params = _read_meta_params(
                        record, sub_agent_params)
                    worktree = _read_meta_worktree(record, worktree)
                    origin = _read_meta_origin(record, origin)
                elif kind == "meta_update":
                    agent = _read_meta_agent(record, agent)
                    pinned_target = _read_meta_pinned(record, pinned_target)
                    parent_session_id = _read_meta_parent(
                        record, parent_session_id)
                    controller = _read_meta_controller(record, controller)
                    lifecycle_status = _read_meta_lifecycle_status(
                        record, lifecycle_status)
                    takeover_started_at = _read_meta_time(
                        record, "takeover_started_at", takeover_started_at)
                    handed_back_at = _read_meta_time(
                        record, "handed_back_at", handed_back_at)
                    last_controller_change_at = _read_meta_time(
                        record, "last_controller_change_at",
                        last_controller_change_at)
                    name = _read_meta_name(record, name)
                    pinned = _read_meta_pinned_flag(record, pinned)
                    native_session_id = _read_meta_native(
                        record, native_session_id, frozenset())[0]
                    native_sessions = _read_meta_native_sessions(
                        record, native_sessions)
                    sub_agent_params = _read_meta_params(
                        record, sub_agent_params)
                    worktree = _read_meta_worktree(record, worktree)
                    origin = _read_meta_origin(record, origin)
    except OSError:
        pass
    return {
        "agent": agent if agent is not None else _legacy_agent(meta),
        "pinned_target": pinned_target,
        "parent_session_id": parent_session_id,
        "controller": controller,
        "lifecycle_status": lifecycle_status,
        "takeover_started_at": takeover_started_at,
        "handed_back_at": handed_back_at,
        "last_controller_change_at": last_controller_change_at,
        "name": name,
        "pinned": pinned,
        "native_session_id": native_session_id,
        "native_sessions": native_sessions,
        "sub_agent_params": sub_agent_params,
        "worktree": worktree,
        "origin": origin,
        "has_messages": has_messages,
    }


class Session:
    """一个项目下的一段对话。文件只追加，不重写。"""

    def __init__(
        self,
        path: Path,
        root: Path,
        session_id: str,
        messages: list[dict[str, Any]],
        stats_state: dict[str, Any] | None = None,
        *,
        last_system_prompt: str | None = None,
        last_system_tools: list[str] | None = None,
        last_context_text: str | None = None,
        last_context_update: bool | None = None,
        agent: str = DEFAULT_AGENT,
        pinned_target: str | None = None,
        parent_session_id: str | None = None,
        controller: str = DEFAULT_CONTROLLER,
        lifecycle_status: str = DEFAULT_LIFECYCLE_STATUS,
        takeover_started_at: str | None = None,
        handed_back_at: str | None = None,
        last_controller_change_at: str | None = None,
        native_session_id: str | None = None,
        seen_native_uuids: frozenset[str] | None = None,
        native_sessions: dict[str, dict[str, Any]] | None = None,
        name: str | None = None,
        pinned: bool = False,
        sub_agent_params: dict[str, dict[str, str]] | None = None,
        scope: dict[str, Any] | None = None,
        worktree: dict[str, Any] | None = None,
        origin: str = "chat",
        tree: SessionTree | None = None,
        message_ids: list[str | None] | None = None,
    ):
        self.path = path
        self.root = root
        self.session_id = session_id
        self.messages = messages
        # 会话树（/tree）：节点按 id/parent_id 组成分支；leaf 之前的消息
        # 才是有效上下文。旧会话没有这些字段，加载时由 SessionTree 按
        # 文件顺序补齐，不改写文件。
        self.tree = tree if tree is not None else SessionTree()
        self._message_ids = (
            list(message_ids)
            if message_ids is not None and len(message_ids) == len(messages)
            else [None] * len(messages)
        )
        # 会话归属与 pin（D-046 / D-047）：agent="manager" 是管理者会话，
        # worker slug 是 worker 会话；pinned_target 是管理者会话「正在和谁
        # 说话」的粘性选择，None = 管理者自己。字段只做追加，旧会话缺省。
        self.agent = _clean_agent(agent)
        self.pinned_target = _clean_pinned_target(pinned_target)
        # Manager 派发的 Worker 独立子会话归属的父会话；旧会话与普通会话
        # 缺省为 None（侧栏按顶层会话处理，不做文件迁移）。
        self.parent_session_id = _clean_parent_session_id(parent_session_id)
        # 阶段二：控制权与生命周期（append-only meta；旧会话缺省 manager/queued）。
        self.controller = _clean_controller(controller)
        self.lifecycle_status = _clean_lifecycle_status(lifecycle_status)
        self.takeover_started_at = _clean_optional_timestamp(takeover_started_at)
        self.handed_back_at = _clean_optional_timestamp(handed_back_at)
        self.last_controller_change_at = _clean_optional_timestamp(
            last_controller_change_at)
        # 侧栏的显示名与置顶（spec 067）；都只影响展示，不参与路由。
        self.name = _clean_name(name)
        self.pinned = bool(pinned)
        # 会话来源：队列执行的会话标 queue，侧栏据此显示 chip；普通聊天 chat。
        self.origin = _clean_origin(origin)
        # Quick Tasks 的跨项目只读范围；普通项目恒为 None（不生效）。
        self.scope = _clean_scope(scope)
        # 会话级 git worktree（固定于会话创建时）；path 是工作目录，
        # 会话 JSONL 与项目记忆仍在项目目录。
        self.worktree = _clean_worktree(worktree)
        # 本会话对某个 worker 的模型 / thinking 覆盖（spec 149）。
        self.sub_agent_params = _clean_params(sub_agent_params)
        # worker 的原生线程 id 与已消费的原生行 uuid（Batch 1 的 resume /
        # 去重）。管理者会话保持 None / 空集合。
        self.native_session_id = _clean_native_id(native_session_id)
        self.seen_native_uuids = frozenset(
            uuid for uuid in (seen_native_uuids or ())
            if isinstance(uuid, str) and uuid
        )
        # 按 agent 分开的原生线程（管理者会话被 pin 时，同一会话会先后
        # 交给多个执行体；D-052）。上面两个单值字段保留给 worker 自己的
        # 会话与旧文件。
        self.native_sessions = _clean_native_sessions(native_sessions)
        # 状态栏的折叠状态：纯 JSON、O(1) 大小，和消息日志写在同一个文件里。
        self.stats_state = stats_state if stats_state is not None else initial_state()
        self._stat_events_since_checkpoint = 0
        # 轨迹用的提示词快照：只用于去重，不参与消息回放。值来自文件里最后
        # 一条 system_prompt / context 记录。
        self.last_system_prompt: str | None = last_system_prompt
        self.last_system_tools: list[str] | None = last_system_tools
        self.last_context_text: str | None = last_context_text
        self.last_context_update: bool | None = last_context_update
        self._fh = path.open("a", encoding="utf-8")

    # ---------- 创建 / 加载 ----------

    @classmethod
    def create(
        cls,
        root: Path,
        model: str,
        *,
        agent: str = DEFAULT_AGENT,
        pinned_target: str | None = None,
        parent_session_id: str | None = None,
        controller: str = DEFAULT_CONTROLLER,
        lifecycle_status: str = DEFAULT_LIFECYCLE_STATUS,
        takeover_started_at: str | None = None,
        handed_back_at: str | None = None,
        last_controller_change_at: str | None = None,
        native_session_id: str | None = None,
        name: str | None = None,
        pinned: bool = False,
        sub_agent_params: dict[str, dict[str, str]] | None = None,
        scope: dict[str, Any] | None = None,
        worktree: dict[str, Any] | None = None,
        origin: str = "chat",
    ) -> "Session":
        root = root.resolve()
        sessions_dir = root / SESSIONS_DIR
        sessions_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        session_id = f"{now:%Y%m%d-%H%M%S-%f}-{uuid.uuid4().hex[:6]}"
        path = sessions_dir / f"{session_id}.jsonl"
        agent = _clean_agent(agent)
        pinned_target = _clean_pinned_target(pinned_target)
        parent_session_id = _clean_parent_session_id(parent_session_id)
        controller = _clean_controller(controller)
        lifecycle_status = _clean_lifecycle_status(lifecycle_status)
        takeover_started_at = _clean_optional_timestamp(takeover_started_at)
        handed_back_at = _clean_optional_timestamp(handed_back_at)
        last_controller_change_at = _clean_optional_timestamp(
            last_controller_change_at)
        native_session_id = _clean_native_id(native_session_id)
        name = _clean_name(name)
        sub_agent_params = _clean_params(sub_agent_params)
        scope = _clean_scope(scope)
        worktree = _clean_worktree(worktree)
        origin = _clean_origin(origin)
        session = cls(
            path,
            root,
            session_id,
            [],
            initial_state(),
            agent=agent,
            pinned_target=pinned_target,
            parent_session_id=parent_session_id,
            controller=controller,
            lifecycle_status=lifecycle_status,
            takeover_started_at=takeover_started_at,
            handed_back_at=handed_back_at,
            last_controller_change_at=last_controller_change_at,
            native_session_id=native_session_id,
            name=name,
            pinned=bool(pinned),
            sub_agent_params=sub_agent_params,
            scope=scope,
            worktree=worktree,
            origin=origin,
        )
        session._write(
            {
                "type": "meta",
                "version": 1,
                "session_id": session_id,
                "created_at": now.isoformat(timespec="seconds"),
                "cwd": str(root),
                "model": model,
                # 追加字段（D-046 / D-047）：旧文件没有这些也能加载。
                "agent": agent,
                "pinned_target": pinned_target,
                "parent_session_id": parent_session_id,
                "controller": controller,
                "lifecycle_status": lifecycle_status,
                "takeover_started_at": takeover_started_at,
                "handed_back_at": handed_back_at,
                "last_controller_change_at": last_controller_change_at,
                "native_session_id": native_session_id,
                "seen_native_uuids": [],
                "name": name,
                "pinned": bool(pinned),
                "sub_agent_params": sub_agent_params,
                "scope": scope,
                "worktree": worktree,
                "origin": origin,
            }
        )
        return session

    @classmethod
    def load(cls, path: Path, root: Path) -> "Session":
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(path)
        meta: dict[str, Any] = {}
        records: list[dict[str, Any]] = []
        stats_state = initial_state()
        last_event_seq = 0
        last_system_prompt: str | None = None
        last_system_tools: list[str] | None = None
        last_context_text: str | None = None
        last_context_update: bool | None = None
        agent: str | None = None
        pinned_target: str | None = None
        parent_session_id: str | None = None
        controller = DEFAULT_CONTROLLER
        lifecycle_status = DEFAULT_LIFECYCLE_STATUS
        takeover_started_at: str | None = None
        handed_back_at: str | None = None
        last_controller_change_at: str | None = None
        native_session_id: str | None = None
        seen_native_uuids: frozenset[str] = frozenset()
        native_sessions: dict[str, dict[str, Any]] = {}
        name: str | None = None
        pinned = False
        sub_agent_params: dict[str, dict[str, str]] = {}
        scope: dict[str, Any] | None = None
        worktree: dict[str, Any] | None = None
        origin = "chat"
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    # 进程被杀时可能留下半行，忽略即可
                    continue
                if isinstance(record, dict):
                    records.append(record)

        for record in records:
            kind = record.get("type")
            if kind == "meta":
                meta = record
                agent = _read_meta_agent(record, agent)
                pinned_target = _read_meta_pinned(record, pinned_target)
                parent_session_id = _read_meta_parent(
                    record, parent_session_id)
                controller = _read_meta_controller(record, controller)
                lifecycle_status = _read_meta_lifecycle_status(
                    record, lifecycle_status)
                takeover_started_at = _read_meta_time(
                    record, "takeover_started_at", takeover_started_at)
                handed_back_at = _read_meta_time(
                    record, "handed_back_at", handed_back_at)
                last_controller_change_at = _read_meta_time(
                    record, "last_controller_change_at",
                    last_controller_change_at)
                native_session_id, seen_native_uuids = _read_meta_native(
                    record, native_session_id, seen_native_uuids)
                native_sessions = _read_meta_native_sessions(
                    record, native_sessions)
                name = _read_meta_name(record, name)
                pinned = _read_meta_pinned_flag(record, pinned)
                sub_agent_params = _read_meta_params(
                    record, sub_agent_params)
                scope = _read_meta_scope(record, scope)
                worktree = _read_meta_worktree(record, worktree)
                origin = _read_meta_origin(record, origin)
            elif kind == "meta_update":
                # 追加式元数据更新（set_pinned_target 等）。只带被改的
                # 字段；显式 null 表示清空 pin，所以按「键是否存在」判断。
                agent = _read_meta_agent(record, agent)
                pinned_target = _read_meta_pinned(record, pinned_target)
                parent_session_id = _read_meta_parent(
                    record, parent_session_id)
                controller = _read_meta_controller(record, controller)
                lifecycle_status = _read_meta_lifecycle_status(
                    record, lifecycle_status)
                takeover_started_at = _read_meta_time(
                    record, "takeover_started_at", takeover_started_at)
                handed_back_at = _read_meta_time(
                    record, "handed_back_at", handed_back_at)
                last_controller_change_at = _read_meta_time(
                    record, "last_controller_change_at",
                    last_controller_change_at)
                native_session_id, seen_native_uuids = _read_meta_native(
                    record, native_session_id, seen_native_uuids)
                native_sessions = _read_meta_native_sessions(
                    record, native_sessions)
                name = _read_meta_name(record, name)
                pinned = _read_meta_pinned_flag(record, pinned)
                sub_agent_params = _read_meta_params(
                    record, sub_agent_params)
                scope = _read_meta_scope(record, scope)
                worktree = _read_meta_worktree(record, worktree)
                origin = _read_meta_origin(record, origin)
            elif kind == "system_prompt":
                text = record.get("text")
                if isinstance(text, str) and text:
                    last_system_prompt = text
                    tools = record.get("tools")
                    last_system_tools = (
                        [tool for tool in tools if isinstance(tool, str)]
                        if isinstance(tools, list)
                        else []
                    )
            elif kind == "context":
                text = record.get("text")
                if isinstance(text, str) and text:
                    last_context_text = text
                    last_context_update = bool(record.get("update"))
            elif kind == "stat_state":
                candidate = validate_state(record.get("state"))
                # A checkpoint is written immediately after its last event,
                # so a seq beyond anything we have seen is corrupt and must
                # not be allowed to shadow the real event log.
                if (
                    candidate is not None
                    and candidate["seq"] <= last_event_seq
                    and candidate["seq"] >= stats_state["seq"]
                ):
                    stats_state = candidate
            elif kind == "stat_event":
                seq = record.get("seq")
                event = record.get("event")
                if isinstance(seq, int) and not isinstance(seq, bool):
                    last_event_seq = max(last_event_seq, seq)
                if (
                    isinstance(seq, int)
                    and not isinstance(seq, bool)
                    and seq > stats_state["seq"]
                    and isinstance(event, dict)
                ):
                    stats_state = fold(stats_state, seq, event)

        # message / compaction / branch 记录由树统一回放：沿 leaf 路径
        # 组装有效消息，旧文件（无 id）按线性顺序补齐。
        tree = SessionTree.from_records(records)
        messages, message_ids = tree.render_messages()
        return cls(
            path,
            Path(root).resolve(),
            meta.get("session_id") or path.stem,
            messages,
            stats_state,
            last_system_prompt=last_system_prompt,
            last_system_tools=last_system_tools,
            last_context_text=last_context_text,
            last_context_update=last_context_update,
            agent=agent if agent is not None else _legacy_agent(meta),
            pinned_target=pinned_target,
            parent_session_id=parent_session_id,
            controller=controller,
            lifecycle_status=lifecycle_status,
            takeover_started_at=takeover_started_at,
            handed_back_at=handed_back_at,
            last_controller_change_at=last_controller_change_at,
            native_session_id=native_session_id,
            seen_native_uuids=seen_native_uuids,
            native_sessions=native_sessions,
            name=name,
            pinned=pinned,
            sub_agent_params=sub_agent_params,
            scope=scope,
            worktree=worktree,
            origin=origin,
            tree=tree,
            message_ids=message_ids,
        )

    @staticmethod
    def _apply_compaction(
        record: dict[str, Any], messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """按 JSONL 顺序回放一条 compaction 记录。

        cut_index 是「记录写入时有效消息列表」的下标，因此连续压缩时
        第二条记录仍然指向回放后的列表，不需要额外换算。
        """
        summary = record.get("summary")
        cut_index = record.get("cut_index")
        if (
            not isinstance(summary, str)
            or type(cut_index) is not int
            or not 0 <= cut_index <= len(messages)
        ):
            # 损坏的记录不能删（只追加），但也不该破坏加载；跳过它。
            return messages
        return [_summary_message(summary), *messages[cut_index:]]

    @staticmethod
    def latest(root: Path) -> Path | None:
        sessions_dir = Path(root).resolve() / SESSIONS_DIR
        files = sorted(sessions_dir.glob("*.jsonl"))
        return files[-1] if files else None

    # ---------- 写入 ----------

    def append(self, message: dict[str, Any]) -> None:
        node_id = new_node_id("m")
        parent_id = self.tree.leaf_id
        ts = time.time()
        record = {
            "type": "message",
            "id": node_id,
            "parent_id": parent_id,
            "ts": ts,
            "message": message,
        }
        self._write(record)
        self.tree.add_node(node_id, parent_id, "message", record, message)
        self.messages.append(message)
        self._message_ids.append(node_id)
        # 状态栏的 surface 只在 baseline 建立之后按增量记；legacy session 由
        # AgentLoop 在启动时一次性 baseline，避免重复计数。
        if self.stats_state.get("baseline"):
            self._record_surface_append(message)

    def note(self, text: str) -> None:
        self._write({"type": "note", "ts": time.time(), "text": text})

    def set_native_session(
        self,
        native_session_id: str | None,
        seen_native_uuids: frozenset[str] | None = None,
        *,
        agent: str | None = None,
    ) -> None:
        """记录 worker 的原生线程 id 与已消费行（append-only meta_update）。

        ``agent`` 给定时写进该 agent 自己的槽位（``native_sessions``）；
        单值字段只在会话归属就是该 agent 时同步，给旧代码与旧文件读取。
        ``seen_native_uuids=None`` 表示本次不改 uuid 集合；只有内容真的
        变化才落盘，避免每个回合追加一条大记录。
        """
        native_session_id = _clean_native_id(native_session_id)
        if agent is not None:
            slug = _clean_agent(agent)
            current = self.native_sessions.get(slug) or {}
            seen = (
                _clean_uuid_list(current.get("seen"))
                if seen_native_uuids is None
                else frozenset(
                    uuid for uuid in seen_native_uuids
                    if isinstance(uuid, str) and uuid
                )
            )
            if (
                native_session_id == _clean_native_id(current.get("session_id"))
                and sorted(seen) == list(current.get("seen") or [])
            ):
                return
            self.native_sessions[slug] = {
                "session_id": native_session_id,
                "seen": sorted(seen),
            }
            if self.agent == slug:
                self.native_session_id = native_session_id
                self.seen_native_uuids = seen
            self._write({
                "type": "meta_update",
                "ts": time.time(),
                "native_sessions": self.native_sessions,
            })
            return
        seen = (
            self.seen_native_uuids
            if seen_native_uuids is None
            else frozenset(
                uuid for uuid in seen_native_uuids
                if isinstance(uuid, str) and uuid
            )
        )
        if native_session_id == self.native_session_id and seen == self.seen_native_uuids:
            return
        self.native_session_id = native_session_id
        self.seen_native_uuids = seen
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "native_session_id": native_session_id,
            "seen_native_uuids": sorted(seen),
        })

    def native_session_for(
        self, agent: str
    ) -> tuple[str | None, frozenset[str]]:
        """``agent`` 自己的原生线程：``(id, 已消费 uuid)``。

        管理员会话被 pin 时，每个执行体各有一条线程；旧文件只有单值
        字段，那种情况下只有在会话归属就是该 agent 时才采用。
        """
        slug = _clean_agent(agent)
        record = self.native_sessions.get(slug)
        if record is not None:
            return (
                _clean_native_id(record.get("session_id")),
                _clean_uuid_list(record.get("seen")),
            )
        if self.agent == slug:
            return self.native_session_id, self.seen_native_uuids
        return None, frozenset()

    def clear_native_threads(self) -> None:
        """丢弃所有 agent 的原生线程记录（换项目后不能续旧项目的线程）。"""
        if (
            self.native_session_id is None
            and not self.seen_native_uuids
            and not self.native_sessions
        ):
            return
        self.native_session_id = None
        self.seen_native_uuids = frozenset()
        self.native_sessions = {}
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "native_session_id": None,
            "seen_native_uuids": [],
            "native_sessions": {},
        })

    def set_control_state(
        self,
        *,
        controller: Any = _UNSET,
        lifecycle_status: Any = _UNSET,
        takeover_started_at: Any = _UNSET,
        handed_back_at: Any = _UNSET,
        last_controller_change_at: Any = _UNSET,
    ) -> bool:
        """更新阶段二控制权/生命周期字段（append-only meta_update）。

        只有当前值与目标值不同的字段才写入；时间戳可显式传 None 清空。
        """
        changes: dict[str, Any] = {}
        if controller is not _UNSET:
            cleaned = _clean_controller(controller)
            if cleaned != self.controller:
                self.controller = cleaned
                changes["controller"] = cleaned
        if lifecycle_status is not _UNSET:
            cleaned = _clean_lifecycle_status(lifecycle_status)
            if cleaned != self.lifecycle_status:
                self.lifecycle_status = cleaned
                changes["lifecycle_status"] = cleaned
        if takeover_started_at is not _UNSET:
            cleaned = _clean_optional_timestamp(takeover_started_at)
            if cleaned != self.takeover_started_at:
                self.takeover_started_at = cleaned
                changes["takeover_started_at"] = cleaned
        if handed_back_at is not _UNSET:
            cleaned = _clean_optional_timestamp(handed_back_at)
            if cleaned != self.handed_back_at:
                self.handed_back_at = cleaned
                changes["handed_back_at"] = cleaned
        if last_controller_change_at is not _UNSET:
            cleaned = _clean_optional_timestamp(last_controller_change_at)
            if cleaned != self.last_controller_change_at:
                self.last_controller_change_at = cleaned
                changes["last_controller_change_at"] = cleaned
        if not changes:
            return False
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            **changes,
        })
        return True

    def record_control_event(
        self,
        event: str,
        *,
        ts: float | None = None,
        at: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """追加一条控制权事件（takeover / handback / manager_claim 等）。"""
        record: dict[str, Any] = {
            "type": "control_event",
            "event": event,
            "ts": (
                float(ts)
                if isinstance(ts, (int, float)) and not isinstance(ts, bool)
                else time.time()
            ),
        }
        if at is not None:
            record["at"] = at
        record.update(fields)
        self._write(record)
        return record

    def record_worker_event(self, event: str, **fields: Any) -> dict[str, Any]:
        """追加一条 Worker 事件（tool_use / tool_result / 审批等），供介入记录读取。"""
        ts = fields.pop("ts", None)
        record: dict[str, Any] = {
            "type": "worker_event",
            "event": event,
            "ts": (
                float(ts)
                if isinstance(ts, (int, float)) and not isinstance(ts, bool)
                else time.time()
            ),
            "controller": self.controller,
        }
        record.update(fields)
        self._write(record)
        return record

    def set_pinned_target(self, target: str | None) -> None:
        """把会话 pin 到某个 worker slug（None = 回到管理者）并落盘。

        JSONL 只追加：写一条 ``meta_update`` 记录，加载时按出现顺序覆盖。
        显式 ``null`` 是取消 pin 的持久化形式；旧会话没有这个字段时读为
        None，不需要迁移。直连回合的 ``agent`` 归属不变——pin 只是路由，
        不改变会话历史属于谁（D-047）。
        """
        target = _clean_pinned_target(target)
        if target == self.pinned_target:
            return
        self.pinned_target = target
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "pinned_target": target,
        })

    def set_name(self, name: str | None) -> None:
        """侧栏显示名（None / 空串 = 回到首条用户消息派生的自动标题）。"""
        name = _clean_name(name)
        if name == self.name:
            return
        self.name = name
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "name": name,
        })

    def set_origin(self, origin: str) -> None:
        """会话来源（chat / queue / …），侧栏据此显示来源 chip。"""
        origin = _clean_origin(origin)
        if origin == self.origin:
            return
        self.origin = origin
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "origin": origin,
        })

    def set_scope(self, scope: dict[str, Any] | None) -> dict[str, Any] | None:
        """设置 Quick Tasks 的跨项目只读范围（追加式 meta_update）。"""
        cleaned = _clean_scope(scope)
        if cleaned == self.scope:
            return self.scope
        self.scope = cleaned
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "scope": cleaned,
        })
        return cleaned

    def set_worktree(self, worktree: dict[str, Any] | None) -> None:
        """固定会话的工作目录（追加式 meta_update）。

        只应在会话还没有消息时调用：worktree 一旦开始写就跟着会话走，
        中途换目录会让磁盘上的改动失去归属。
        """
        cleaned = _clean_worktree(worktree)
        if cleaned == self.worktree:
            return
        self.worktree = cleaned
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "worktree": cleaned,
        })

    def set_worktree_check(self, check: dict[str, Any] | None) -> bool:
        """记录最近一次合并前检查的证据（挂在 worktree meta 下，追加式）。

        会话没有 worktree 时返回 False；与上次记录相同也不重复写。
        """
        if not isinstance(self.worktree, dict):
            return False
        cleaned = _clean_merge_check(check)
        if cleaned == self.worktree.get("merge_check"):
            return False
        updated = dict(self.worktree)
        if cleaned is None:
            updated.pop("merge_check", None)
        else:
            updated["merge_check"] = cleaned
        next_worktree = _clean_worktree(updated)
        if next_worktree is None:
            return False
        self.worktree = next_worktree
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "worktree": self.worktree,
        })
        return True

    def set_pinned(self, pinned: bool) -> None:
        """侧栏置顶；只影响列表排序，不参与路由。"""
        pinned = bool(pinned)
        if pinned == self.pinned:
            return
        self.pinned = pinned
        self._write({
            "type": "meta_update",
            "ts": time.time(),
            "pinned": pinned,
        })

    def set_sub_agent_params(
        self, slug: str, *, model: Any = ..., effort: Any = ...
    ) -> dict[str, str]:
        """设置 / 清空本会话对一个 worker 的模型 / thinking 覆盖。

        ``model`` / ``effort`` 用省略号哨兵表示「不动」；``None`` 或空串
        表示回到项目的选择。返回该 slug 保存后的覆盖（可能为空）。
        """
        current = dict(self.sub_agent_params.get(slug) or {})
        changed = False
        for key, value in (("model", model), ("effort", effort)):
            if value is ...:
                continue
            text = value.strip() if isinstance(value, str) else None
            if text:
                if current.get(key) != text:
                    current[key] = text
                    changed = True
            elif key in current:
                current.pop(key)
                changed = True
        if changed:
            updated = dict(self.sub_agent_params)
            if current:
                updated[slug] = current
            else:
                updated.pop(slug, None)
            self.sub_agent_params = _clean_params(updated)
            self._write({
                "type": "meta_update",
                "ts": time.time(),
                "sub_agent_params": self.sub_agent_params,
            })
        return dict(self.sub_agent_params.get(slug) or {})

    def note_system_prompt(self, text: str, tools: list[str] | None = None) -> bool:
        """追加一条系统提示词 + 工具目录快照；与最后一条相同则跳过。

        轨迹用它显示「系统 / 初始系统提示词」和提示词/工具变更。记录不参与
        消息回放，也不改变请求内容——请求里的 system 仍由 ``AgentLoop``
        自己持有。
        """
        if not text:
            return False
        normalized_tools = [tool for tool in tools if isinstance(tool, str)] if tools else []
        if (
            text == self.last_system_prompt
            and normalized_tools == (self.last_system_tools or [])
        ):
            return False
        self._write({
            "type": "system_prompt",
            "ts": time.time(),
            "text": text,
            "tools": normalized_tools,
        })
        self.last_system_prompt = text
        self.last_system_tools = normalized_tools
        return True

    def note_context(self, text: str, *, update: bool = False) -> bool:
        """追加一条动态上下文快照（初始或尾部补丁）；连续相同则跳过。

        和 ``_context_updates`` 不同：那些只存在于内存、只进请求；这条写入
        JSONL，供轨迹回看上下文在什么时候变过。
        """
        if not text:
            return False
        update = bool(update)
        if text == self.last_context_text and update == self.last_context_update:
            return False
        self._write({
            "type": "context",
            "ts": time.time(),
            "text": text,
            "update": update,
        })
        self.last_context_text = text
        self.last_context_update = update
        return True

    def compact(
        self,
        summary: str,
        cut_index: int,
        *,
        tokens_before: int = 0,
        tokens_after: int | None = None,
        degraded: bool = False,
    ) -> None:
        """追加一条 compaction 记录，并把内存消息换成「摘要 + 切点之后」。

        旧 message 记录原样留在 JSONL 里；加载时沿 leaf 路径回放
        compaction。新记录带 ``first_kept_id``（切点处消息的节点 id），
        分支回放不再依赖当时的下标。
        ``degraded`` 记录这次摘要是否由确定性兜底生成。
        """
        if type(cut_index) is not int or not 0 <= cut_index <= len(self.messages):
            raise ValueError(f"invalid cut_index: {cut_index!r}")

        messages_before = len(self.messages)
        node_id = new_node_id("c")
        parent_id = self.tree.leaf_id
        first_kept_id = (
            self._message_ids[cut_index]
            if cut_index < len(self._message_ids) else None
        )
        record = {
            "type": "compaction",
            "id": node_id,
            "parent_id": parent_id,
            "ts": time.time(),
            "summary": summary,
            "cut_index": cut_index,
            "first_kept_id": first_kept_id,
            "messages_before": messages_before,
            "tokens_before": tokens_before,
        }
        if tokens_after is not None:
            record["tokens_after"] = tokens_after
        if degraded:
            record["degraded"] = True
        prefix = self.messages[:cut_index]
        self._write(record)
        self.tree.add_node(node_id, parent_id, "compaction", record)
        self.messages = [_summary_message(summary), *self.messages[cut_index:]]
        self._message_ids = [None, *self._message_ids[cut_index:]]
        if self.stats_state.get("baseline"):
            try:
                # 同一个固定估算器给被替换区间和摘要定价，增量才是可比的。
                from keeper.compaction import estimate_tokens

                delta = estimate_tokens([_summary_message(summary)]) - estimate_tokens(prefix)
            except Exception:
                delta = 0
            self.record_stat({
                "type": "surface_replace",
                "deltaTokens": delta,
                "tokensBefore": int(tokens_before),
                **({"tokensAfter": int(tokens_after)} if tokens_after is not None else {}),
            })

    # ---------- 会话树（/tree） ----------

    def branch(
        self,
        target_id: str,
        *,
        summary: str | None = None,
        from_id: str | None = None,
    ) -> str | None:
        """回到树上的某个节点，后续消息从这里分出新的分支。

        与 pi 一致：选中 user 消息 = 回到它之前、把它的文本放回输入框
        （重新编辑）；选中其它节点 = leaf 直接停在该节点。旧分支的记录
        原样留在 JSONL 里，``/tree`` 随时可以切回去。

        ``summary``（由调用方先用 LLM 生成）会作为 branch_summary 节点
        挂在目标位置，进入之后的模型上下文；``from_id`` 记录被放弃的
        旧 leaf，供后续树视图/再摘要使用。
        返回需要回填到输入框的文本（没有则为 None）。
        """
        node = self.tree.get(target_id)
        if node is None:
            raise ValueError(f"unknown tree node: {target_id!r}")
        if node.kind == "message" and node.role == "user":
            new_leaf = node.parent_id
            editor_text = message_full_text(node.message or {})
        else:
            new_leaf = node.id
            editor_text = None
        self.tree.move_leaf(new_leaf)
        self._write({
            "type": "branch",
            "ts": time.time(),
            "leaf_id": new_leaf,
        })
        if summary:
            summary_id = new_node_id("s")
            summary_record = {
                "type": "branch_summary",
                "id": summary_id,
                "parent_id": new_leaf,
                "ts": time.time(),
                "summary": summary,
                "from_id": from_id,
            }
            self._write(summary_record)
            self.tree.add_node(
                summary_id, new_leaf, "branch_summary", summary_record)
        self.messages, self._message_ids = self.tree.render_messages()
        return editor_text

    def collect_abandoned(self, target_id: str) -> list[dict[str, Any]]:
        """旧 leaf 到目标节点公共祖先之间的树节点（时间顺序）。

        这些是「被放弃的分支」，供调用方生成 branch summary。与 pi 的
        ``collectEntriesForBranchSummary`` 相同：包含 message、compaction
        与已有 branch_summary，不含目标路径上的节点。
        """
        old_leaf = self.tree.leaf_id
        if not old_leaf:
            return []
        old_path = [node.id for node in self.tree.active_path()]
        old_set = set(old_path)
        target = self.tree.get(target_id)
        if target is None:
            raise ValueError(f"unknown tree node: {target_id!r}")
        target_path: list[str] = []
        current: str | None = target_id
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            target_path.append(current)
            current = self.tree.get(current).parent_id if self.tree.get(current) else None
        # target_path 是 leaf-first；第一个也在旧路径上的节点就是最深的
        # 公共祖先（pi 那边是 root-first，所以从末尾找）。
        common: str | None = None
        for node_id in target_path:
            if node_id in old_set:
                common = node_id
                break
        collected: list[dict[str, Any]] = []
        current = old_leaf
        while current and current != common:
            node = self.tree.get(current)
            if node is None:
                break
            collected.append(node)
            current = node.parent_id
        collected.reverse()
        return collected

    def abandoned_text(self, target_id: str, *, limit: int = 24000) -> str:
        """把被放弃分支压成一段适合放进 summarization prompt 的文本。"""
        lines: list[str] = []
        for node in self.collect_abandoned(target_id):
            if node.kind == "message" and node.message is not None:
                role = node.role or "user"
                if role == "tool":
                    continue
                text = message_full_text(node.message)
                if not text:
                    text = message_text(node.message)
                if not text:
                    continue
                lines.append(f"{role}: {text}")
            elif node.kind in ("compaction", "branch_summary"):
                summary = node.record.get("summary")
                if isinstance(summary, str) and summary.strip():
                    label = "compaction summary" if node.kind == "compaction" else "branch summary"
                    lines.append(f"{label}: {summary.strip()}")
        text = "\n\n".join(lines)
        if len(text) > limit:
            text = "…" + text[-limit:]
        return text

    def active_path(self) -> list[str]:
        return [node.id for node in self.tree.active_path()]

    def tree_payload(self) -> dict[str, Any]:
        return self.tree.payload()

    def _write(self, record: dict[str, Any]) -> None:
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()

    # ---------- 状态栏事件日志 ----------

    def record_stat(self, event: dict[str, Any]) -> bool:
        """追加一条 stat_event 并折叠；返回状态是否变化。

        事件带 ``seq``，加载时遇到 ``seq <= state.seq`` 会跳过，所以同一段
        日志重放两次不会重复计数。``turn_end`` 和每 32 条事件会落一个
        checkpoint，把重放范围限制在有界区间。
        """
        if not isinstance(event, dict) or not event.get("type"):
            return False
        seq = int(self.stats_state.get("seq", 0)) + 1
        next_state = fold(self.stats_state, seq, event)
        if next_state is self.stats_state:
            return False
        self.stats_state = next_state
        self._write({
            "type": "stat_event",
            "seq": seq,
            "ts": time.time(),
            "event": event,
        })
        self._stat_events_since_checkpoint += 1
        if event.get("type") == "turn_end" or (
            self._stat_events_since_checkpoint >= _STATS_CHECKPOINT_EVERY
        ):
            self.write_stats_checkpoint()
        return True

    def write_stats_checkpoint(self) -> None:
        """把当前折叠状态写成一行 checkpoint；O(1) 大小。"""
        self._write({
            "type": "stat_state",
            "state_version": STATE_VERSION,
            "seq": int(self.stats_state.get("seq", 0)),
            "state": self.stats_state,
        })
        self._stat_events_since_checkpoint = 0

    def stats_view(self) -> dict[str, Any]:
        return stats_view(self.stats_state)

    def ensure_stats_baseline(
        self,
        *,
        system_tokens: int,
        tools_tokens: int,
        message_tokens: int,
    ) -> None:
        """为 legacy / 新会话建立 surface 基线。

        - 没有 stat 事件（legacy）：基线 = system + tools + 当前消息。
        - 已有 surface 增量（mid-version）：只标记 baseline，不重复加。
        """
        if self.stats_state.get("baseline"):
            return
        system_tokens = max(0, int(system_tokens))
        tools_tokens = max(0, int(tools_tokens))
        message_tokens = max(0, int(message_tokens))
        current_surface = max(0, int(self.stats_state.get("surfaceTokens", 0)))
        if current_surface > 0:
            self.record_stat({
                "type": "surface_baseline",
                "tokens": current_surface,
                "systemTokens": system_tokens,
                "toolsTokens": tools_tokens,
                "messageTokens": max(
                    message_tokens,
                    int(self.stats_state.get("messageTokens", 0)),
                ),
            })
            return
        self.record_stat({
            "type": "surface_baseline",
            "tokens": system_tokens + tools_tokens + message_tokens,
            "systemTokens": system_tokens,
            "toolsTokens": tools_tokens,
            "messageTokens": message_tokens,
        })

    def _record_surface_append(self, message: dict[str, Any]) -> None:
        try:
            # 延迟 import：compaction 反向 import 本模块，不能在顶层互相引用。
            from keeper.compaction import estimate_tokens

            tokens = estimate_tokens([message])
        except Exception:
            return
        if tokens > 0:
            self.record_stat({"type": "surface_append", "tokens": tokens})

    # ---------- 续跑修复 ----------

    def repair_dangling_tool_calls(self) -> int:
        """中断可能留下「有 tool_call 没有 tool 结果」的尾巴。

        resume 时补一条 tool 消息，否则模型 API 会拒收这段历史。
        返回补了几条。
        """
        last_assistant: int | None = None
        for index, message in enumerate(self.messages):
            if message.get("role") == "assistant" and message.get("tool_calls"):
                last_assistant = index
        if last_assistant is None:
            return 0

        call_ids = [
            call.get("id", "")
            for call in self.messages[last_assistant].get("tool_calls", [])
        ]
        answered = {
            message.get("tool_call_id")
            for message in self.messages[last_assistant + 1 :]
            if message.get("role") == "tool"
        }
        missing = [call_id for call_id in call_ids if call_id not in answered]
        for call_id in missing:
            self.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": "[interrupted] 工具未执行完成，需要的话请重新调用。",
                }
            )
        return len(missing)

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()


# ---------------------------------------------------------------------------
# M5.1a 只读会话列表 / 读取 / 证据抽取
# ---------------------------------------------------------------------------
#
# 这里刻意不复用 ``Session.load``：后者会打开 append 句柄，并把 compaction
# 记录回放成有效消息列表；证据只需要原始记录里的事实，不能产生写句柄。


@dataclass(frozen=True)
class SessionInfo:
    """``.agent/sessions/`` 下的一个平铺 JSONL 文件。"""

    session_id: str
    path: Path
    mtime: float
    size: int


@dataclass(frozen=True)
class SessionRead:
    """一份会话的只读抽取结果；文本都已截断，适合进入证据。"""

    session_id: str
    path: Path
    created_at: str | None
    last_active: str | None
    user_texts: tuple[str, ...]
    assistant_texts: tuple[str, ...]
    summaries: tuple[str, ...]
    truncated: bool = False


@dataclass(frozen=True)
class SessionEvidence:
    """给整理员的一条会话证据；字段是摘录，不是完整会话。"""

    session_id: str
    created_at: str | None
    last_active: str | None
    summary: str = ""
    last_user: str = ""
    conclusions: tuple[str, ...] = ()

    @property
    def has_text(self) -> bool:
        return bool(self.summary or self.last_user or self.conclusions)


def _sessions_dir(root: Path) -> Path:
    return Path(root).resolve() / SESSIONS_DIR


def _normalise_session_id(raw: Any) -> str | None:
    """把用户/调用方给的 id 收敛成白名单内的 id；非法返回 None。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.lower().endswith(".jsonl"):
        text = text[: -len(".jsonl")]
    if not text or text in {".", ".."}:
        return None
    if len(text) > SESSION_ID_MAX_LEN:
        return None
    if not SESSION_ID_RE.fullmatch(text):
        return None
    return text


def _clean_created_at(value: Any) -> str | None:
    """只保留短、单行、ISO 风格的 created_at；否则丢弃。"""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or len(text) > TIMESTAMP_MAX_LEN:
        return None
    if not TIMESTAMP_RE.fullmatch(text):
        return None
    return text


def _safe_session_path(root: Path, session_id: str) -> Path:
    """由已验证 id 构造路径，并确认它没有越出 ``.agent/sessions/``。"""
    sessions_dir = _sessions_dir(root)
    path = sessions_dir / f"{session_id}.jsonl"
    resolved = path.resolve()
    if not resolved.is_relative_to(sessions_dir):
        raise ValueError("session path must stay inside .agent/sessions/")
    if resolved.parent != sessions_dir:
        raise ValueError("session files are flat; no subdirectories")
    return resolved


def session_title(path: Path) -> str | None:
    """会话的第一条 user 文本，压成一行并按 ``SESSION_TITLE_MAX_CHARS`` 截断。

    会话列表用它作为自动派生的显示名；保留原文（包括机器来源前缀），
    只压空白，前端据此区分 queue / schedule / attachment 等来源。
    没有 user 文本、文件读不了或不是 UTF-8 时返回 None。
    """
    try:
        with Path(path).open("r", encoding="utf-8", newline="") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    # 进程被杀时可能留下半行，跳过。
                    continue
                if not isinstance(record, dict) or record.get("type") != "message":
                    continue
                message = record.get("message")
                if not isinstance(message, dict) or message.get("role") != "user":
                    continue
                content = message.get("content")
                if not isinstance(content, str):
                    continue
                text = " ".join(content.split())
                if not text:
                    return None
                if len(text) <= SESSION_TITLE_MAX_CHARS:
                    return text
                # 与前端 provisionalSessionName 一致：超长时在词边界回退，
                # 再补省略号；没有空格（例如中文）就按字符数截断。
                head = text[:SESSION_TITLE_MAX_CHARS]
                cut = head.rfind(" ")
                if cut > 0:
                    head = head[:cut]
                return head.rstrip() + "…"
    except (OSError, UnicodeDecodeError):
        return None
    return None


def list_sessions(root: Path) -> list[SessionInfo]:
    """只列 ``.agent/sessions/`` 下平铺的 ``<id>.jsonl``，按最近活动倒序。"""
    sessions_dir = _sessions_dir(root)
    try:
        candidates = list(sessions_dir.iterdir())
    except OSError:
        return []

    found: list[SessionInfo] = []
    for path in candidates:
        session_id = _normalise_session_id(path.name)
        if session_id is None or path.name != f"{session_id}.jsonl":
            continue
        try:
            if not path.is_file():
                continue
            resolved = path.resolve()
            if resolved.parent != sessions_dir:
                continue
            stat = resolved.stat()
        except (OSError, ValueError):
            continue
        found.append(
            SessionInfo(
                session_id=session_id,
                path=resolved,
                mtime=stat.st_mtime,
                size=stat.st_size,
            )
        )
    # mtime 倒序；同一时刻按 id 倒序，保证结果确定。
    return sorted(found, key=lambda info: (info.mtime, info.session_id), reverse=True)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _read_session_bytes(path: Path) -> tuple[bytes, bool]:
    """读取整个文件；超过上限时读尾部并丢掉第一条半行。"""
    stat = path.stat()
    with path.open("rb") as fh:
        if stat.st_size > SESSION_READ_MAX_BYTES:
            fh.seek(stat.st_size - SESSION_READ_MAX_BYTES)
            data = fh.read()
            newline = data.find(b"\n")
            data = data[newline + 1 :] if newline != -1 else b""
            return data, True
        return fh.read(), False


def read_session(root: Path, name: Any) -> SessionRead:
    """只读解析一份会话；坏行、半行、非法 UTF-8 都跳过。

    只接受 session id 或 ``<id>.jsonl``，不接受任意路径。文件不存在时
    抛 ``FileNotFoundError``，名字非法时抛 ``ValueError``。
    """
    session_id = _normalise_session_id(name)
    if session_id is None:
        raise ValueError("invalid session id")
    path = _safe_session_path(root, session_id)
    if not path.is_file():
        raise FileNotFoundError(path)

    try:
        data, truncated = _read_session_bytes(path)
        mtime = path.stat().st_mtime
    except OSError:
        raise

    meta_id: str | None = None
    created_at: str | None = None
    user_texts: list[str] = []
    assistant_texts: list[str] = []
    summaries: list[str] = []

    for raw in data.split(b"\n"):
        raw = raw.rstrip(b"\r")
        if not raw.strip():
            continue
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue

        kind = record.get("type")
        if kind == "meta":
            raw_id = record.get("session_id")
            normalised = (
                _normalise_session_id(raw_id)
                if isinstance(raw_id, str)
                else None
            )
            if normalised:
                meta_id = normalised
            cleaned_created = _clean_created_at(record.get("created_at"))
            if cleaned_created:
                created_at = cleaned_created
        elif kind == "compaction":
            summary = record.get("summary")
            if isinstance(summary, str) and summary.strip():
                summaries.append(_clip(summary, 4000))
                summaries = summaries[-3:]
        elif kind == "message":
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            role = message.get("role")
            if role == "user":
                user_texts.append(_clip(content, 4000))
                user_texts = user_texts[-3:]
            elif role == "assistant":
                assistant_texts.append(_clip(content, 4000))
                assistant_texts = assistant_texts[-5:]

    try:
        last_active = datetime.fromtimestamp(mtime).astimezone().isoformat(
            timespec="seconds"
        )
    except (OSError, OverflowError, ValueError):
        # 极端 mtime（例如伪造的 1970 年前时间）在部分平台会失败；
        # 证据只需要一个可读时间，退回本地 naive 值，再不行就留空。
        try:
            last_active = datetime.fromtimestamp(mtime).isoformat(
                timespec="seconds"
            )
        except (OSError, OverflowError, ValueError):
            last_active = None
    return SessionRead(
        session_id=meta_id or session_id,
        path=path,
        created_at=created_at,
        last_active=last_active,
        user_texts=tuple(user_texts),
        assistant_texts=tuple(assistant_texts),
        summaries=tuple(summaries),
        truncated=truncated,
    )


def _evidence_from_read(read: SessionRead, *, max_chars: int) -> SessionEvidence:
    # 四个字段各占四分之一，保证一条证据不超过 max_chars。
    share = max(1, max_chars // 4)
    summary = _clip(read.summaries[-1], share) if read.summaries else ""
    last_user = _clip(read.user_texts[-1], share) if read.user_texts else ""
    conclusions = tuple(
        _clip(text, share) for text in read.assistant_texts[-2:]
    )
    return SessionEvidence(
        session_id=read.session_id,
        created_at=read.created_at,
        last_active=read.last_active,
        summary=summary,
        last_user=last_user,
        conclusions=conclusions,
    )


def _evidence_chars(evidence: SessionEvidence) -> int:
    return (
        len(evidence.summary)
        + len(evidence.last_user)
        + sum(len(text) for text in evidence.conclusions)
    )


def collect_session_evidence(
    root: Path,
    *,
    prefer_session_id: str | None = None,
    limit: int = SESSION_EVIDENCE_LIMIT,
    max_chars: int = SESSION_EVIDENCE_CHARS,
    total_chars: int = SESSION_EVIDENCE_TOTAL_CHARS,
) -> list[SessionEvidence]:
    """取最近会话的证据；只读，任何文件级失败都退化为“没有证据”。

    ``prefer_session_id`` 是刚结束的会话（由 CLI 传入），始终优先；其余按
    mtime 倒序补足 ``limit`` 条。没有实际文本的会话不占名额。
    """
    try:
        infos = list_sessions(root)
    except (OSError, ValueError):
        return []

    preferred = _normalise_session_id(prefer_session_id) if prefer_session_id else None
    ordered: list[SessionInfo] = []
    if preferred:
        ordered.extend(info for info in infos if info.session_id == preferred)
    ordered.extend(info for info in infos if info.session_id != preferred)

    result: list[SessionEvidence] = []
    seen: set[str] = set()
    seen_evidence: set[str] = set()
    remaining = max(0, total_chars)
    for info in ordered:
        if len(result) >= limit or remaining <= 0:
            break
        if info.session_id in seen:
            continue
        seen.add(info.session_id)
        try:
            read = read_session(root, info.session_id)
        except (OSError, ValueError, FileNotFoundError):
            continue
        evidence = _evidence_from_read(
            read, max_chars=min(max_chars, remaining)
        )
        if not evidence.has_text or evidence.session_id in seen_evidence:
            continue
        seen_evidence.add(evidence.session_id)
        result.append(evidence)
        remaining -= _evidence_chars(evidence)
    return result