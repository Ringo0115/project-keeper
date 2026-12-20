# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M6 R1：全局项目注册表与项目选择。

注册表是 ``KEEPER_HOME/projects.json``（默认 ``~/.keeper``），只记录
``project_id -> 工作区`` 等元数据；项目数据仍落在各自工作区的 ``.agent/``。
读路径不创建任何全局状态；文件损坏时拒绝写入，交给人工修复。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

REGISTRY_VERSION = 1
REGISTRY_FILE = "projects.json"
DEFAULT_WORKER = "built-in"
PROJECT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")


class RegistryError(RuntimeError):
    """注册表读写失败或内容损坏。调用方必须报错，不能覆盖原文件。"""


def keeper_home() -> Path:
    raw = os.getenv("KEEPER_HOME")
    if raw and raw.strip():
        return Path(raw).expanduser()
    return Path.home() / ".keeper"


def registry_path() -> Path:
    return keeper_home() / REGISTRY_FILE


# ``set_project`` uses this to tell "leave card_id alone" from "clear it".
UNSET = object()


def _clean_sub_agent_params(value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        raise RegistryError("sub_agent_params 类型错误")
    cleaned: dict[str, dict[str, str]] = {}
    for slug, entry in value.items():
        if not isinstance(slug, str) or not slug or not isinstance(entry, dict):
            raise RegistryError("sub_agent_params 含非法项")
        params = {
            key: text
            for key in ("model", "effort")
            if isinstance((text := entry.get(key)), str) and text.strip()
        }
        if params:
            cleaned[slug] = params
    return cleaned


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    root: Path
    workers: tuple[str, ...] = (DEFAULT_WORKER,)
    default_worker: str = DEFAULT_WORKER
    # 项目级路由规则：管理 Agent 何时、如何把任务派发给子 agent。
    sub_agent_deployment_instructions: str = ""
    # A credential card chosen for this project; None follows the global
    # default (D-030).
    card_id: str | None = None
    # The auto-created Quick Tasks project: one project-like home for sessions
    # with no project. It keeps its own workspace but no project memory is
    # injected (see keeper/web/scratch.py).
    is_scratch: bool = False
    # MCP connectors enabled for this project (global Settings → Connectors is
    # where they are added/connected; this list is the per-project trust
    # boundary, saved by the project settings form).
    enabled_connectors: tuple[str, ...] = ()
    # 新建会话默认 pin 的 worker slug（D-047）；None = 管理者。
    default_pinned_target: str | None = None
    # 项目级的 worker 模型 / thinking 选择；会话级覆盖优先（spec 149）。
    sub_agent_params: dict[str, dict[str, str]] = field(default_factory=dict)
    # 侧栏里的手动顺序：POST /projects/reorder 写入的位置。None = 从未
    # 拖动过，按注册表插入顺序排在已排序项目之后（列表路由负责稳定排序）。
    sort_key: int | None = None
    # 管理者在 UI 里显示的名字；None 表示跟随项目名（payload 兜底成 name）。
    # 只是显示标签，不做跨项目唯一性校验。
    agent_name: str | None = None
    # Layer-1 记忆的落点；None = 约定位置 ``<root>/keeper/``。仓库本身就叫
    # keeper 的项目（或不想把记忆混进源码的项目）可以指到仓库外的绝对路径。
    memory_root: str | None = None
    # 完成前验收命令：直接存 argv 数组（不经过 shell，与 ShellTool 同构），
    # 避免 Windows 反斜杠 / 引号解析歧义。空元组 = 未配置，行为不变。
    verify_commands: tuple[tuple[str, ...], ...] = ()
    # 连续验收失败时允许的自动修复轮数；0 = 首次失败直接转人工。
    verify_max_retries: int = 2
    # 单条验收命令超时上限（秒）。
    verify_timeout_seconds: int = 120
    # 整轮验收总预算（秒）：多条命令共享，不让每条命令各拿一份超时。
    verify_deadline_seconds: int = 300

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "root": str(self.root),
            "workers": list(self.workers),
            "default_worker": self.default_worker,
            "sub_agent_deployment_instructions": (
                self.sub_agent_deployment_instructions
            ),
            "card_id": self.card_id,
            "is_scratch": self.is_scratch,
            "enabled_connectors": list(self.enabled_connectors),
            "default_pinned_target": self.default_pinned_target,
            "sub_agent_params": self.sub_agent_params,
            "sort_key": self.sort_key,
            "agent_name": self.agent_name,
            "memory_root": self.memory_root,
            "verify_commands": [list(command) for command in self.verify_commands],
            "verify_max_retries": self.verify_max_retries,
            "verify_timeout_seconds": self.verify_timeout_seconds,
            "verify_deadline_seconds": self.verify_deadline_seconds,
        }

    @classmethod
    def from_dict(cls, data: Any, *, key: str) -> "Project":
        where = f"projects.json 损坏：项目 {key}"
        if not isinstance(data, dict):
            raise RegistryError(f"{where} 不是对象")
        for name in ("id", "name", "root", "default_worker"):
            if not isinstance(data.get(name), str) or not data[name]:
                raise RegistryError(f"{where} 的 {name} 缺失或类型错误")
        routing_rules = data.get("sub_agent_deployment_instructions", "")
        if not isinstance(routing_rules, str):
            raise RegistryError(
                f"{where} 的 sub_agent_deployment_instructions 类型错误"
            )
        raw_workers = data.get("workers")
        if not isinstance(raw_workers, list) or not raw_workers:
            raise RegistryError(f"{where} 的 workers 不是非空数组")
        workers = tuple(raw_workers)
        if any(not isinstance(worker, str) or not worker for worker in workers):
            raise RegistryError(f"{where} 的 workers 含非法项")
        project_id = data["id"]
        if project_id != key:
            raise RegistryError(f"{where} 的 id={project_id!r} 与键不一致")
        if not PROJECT_ID_RE.fullmatch(project_id):
            raise RegistryError(f"{where} 的 id 不合法: {project_id!r}")
        default_worker = data["default_worker"]
        if default_worker not in workers:
            raise RegistryError(
                f"{where} 的 default_worker={default_worker!r} 不在 workers 里"
            )
        card_id = data.get("card_id")
        if card_id is not None and not isinstance(card_id, str):
            raise RegistryError(f"{where} 的 card_id 类型错误")
        is_scratch = data.get("is_scratch", False)
        if not isinstance(is_scratch, bool):
            raise RegistryError(f"{where} 的 is_scratch 类型错误")
        raw_connectors = data.get("enabled_connectors", [])
        if not isinstance(raw_connectors, list) or any(
            not isinstance(item, str) or not item for item in raw_connectors
        ):
            raise RegistryError(f"{where} 的 enabled_connectors 类型错误")
        enabled_connectors = tuple(dict.fromkeys(raw_connectors))
        default_pinned_target = data.get("default_pinned_target")
        if default_pinned_target is not None and (
            not isinstance(default_pinned_target, str)
            or not default_pinned_target.strip()
        ):
            raise RegistryError(f"{where} 的 default_pinned_target 类型错误")
        sub_agent_params = _clean_sub_agent_params(
            data.get("sub_agent_params") or {})
        sort_key = data.get("sort_key")
        if sort_key is not None and (
            isinstance(sort_key, bool) or not isinstance(sort_key, int)
        ):
            raise RegistryError(f"{where} 的 sort_key 类型错误")
        agent_name = data.get("agent_name")
        if agent_name is not None:
            if not isinstance(agent_name, str):
                raise RegistryError(f"{where} 的 agent_name 类型错误")
            agent_name = agent_name.strip() or None
        memory_root = data.get("memory_root")
        if memory_root is not None:
            if not isinstance(memory_root, str) or not memory_root.strip():
                raise RegistryError(f"{where} 的 memory_root 类型错误")
            memory_root = memory_root.strip()
            if not os.path.isabs(memory_root):
                raise RegistryError(
                    f"{where} 的 memory_root 必须是绝对路径: {memory_root!r}"
                )
        try:
            verify_commands = _clean_verify_commands(
                data.get("verify_commands", ())
            )
        except RegistryError as exc:
            raise RegistryError(f"{where} 的 {exc}") from exc
        verify_max_retries = _clean_int_option(
            data.get("verify_max_retries", 2),
            "verify_max_retries",
            minimum=0,
        )
        verify_timeout_seconds = _clean_int_option(
            data.get("verify_timeout_seconds", 120),
            "verify_timeout_seconds",
            minimum=1,
        )
        verify_deadline_seconds = _clean_int_option(
            data.get("verify_deadline_seconds", 300),
            "verify_deadline_seconds",
            minimum=1,
        )
        return cls(
            id=project_id,
            name=data["name"],
            root=Path(data["root"]),
            workers=workers,
            default_worker=default_worker,
            sub_agent_deployment_instructions=routing_rules,
            card_id=card_id or None,
            is_scratch=is_scratch,
            enabled_connectors=enabled_connectors,
            default_pinned_target=(
                default_pinned_target.strip() if default_pinned_target else None
            ),
            sub_agent_params=sub_agent_params,
            sort_key=sort_key,
            agent_name=agent_name,
            memory_root=memory_root,
            verify_commands=verify_commands,
            verify_max_retries=verify_max_retries,
            verify_timeout_seconds=verify_timeout_seconds,
            verify_deadline_seconds=verify_deadline_seconds,
        )


@dataclass
class Registry:
    projects: dict[str, Project] = field(default_factory=dict)
    current: str | None = None

    def current_project(self) -> Project | None:
        if self.current is None:
            return None
        return self.projects.get(self.current)


def load_registry(path: Path | None = None) -> Registry:
    """缺失文件视为空注册表；损坏一律抛错，绝不静默重置。"""
    path = registry_path() if path is None else path
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Registry()
    except (OSError, UnicodeDecodeError) as exc:
        raise RegistryError(f"无法读取 {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RegistryError(
            f"projects.json 损坏（{path}）：{exc}。请手工修复；不会覆盖原文件。"
        ) from exc
    if not isinstance(data, dict):
        raise RegistryError(f"projects.json 损坏（{path}）：顶层不是对象")
    if data.get("version") != REGISTRY_VERSION:
        raise RegistryError(
            f"projects.json 版本不支持（{path}）：{data.get('version')!r}，"
            f"期望 {REGISTRY_VERSION}"
        )
    raw_projects = data.get("projects")
    if not isinstance(raw_projects, dict):
        raise RegistryError(f"projects.json 损坏（{path}）：projects 不是对象")
    projects: dict[str, Project] = {}
    for key, item in raw_projects.items():
        if not isinstance(key, str) or not PROJECT_ID_RE.fullmatch(key):
            raise RegistryError(f"projects.json 损坏（{path}）：项目键不合法 {key!r}")
        projects[key] = Project.from_dict(item, key=key)
    current = data.get("current")
    if current is not None:
        if not isinstance(current, str) or current not in projects:
            raise RegistryError(
                f"projects.json 损坏（{path}）：current={current!r} 指向未注册项目"
            )
    return Registry(projects=projects, current=current)


def save_registry(registry: Registry, path: Path | None = None) -> None:
    """原子写；只有调用方已成功加载后才允许走到这里。"""
    path = registry_path() if path is None else path
    data = {
        "version": REGISTRY_VERSION,
        "current": registry.current,
        "projects": {
            project_id: project.to_dict()
            for project_id, project in registry.projects.items()
        },
    }
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
        os.replace(tmp, path)
        # memory_root lookups are cached by registry stamp; a rewrite within
        # the same filesystem timestamp tick would otherwise keep the old
        # answer. Drop it explicitly (lazy import avoids a module cycle).
        try:
            from keeper.memory import clear_memory_root_cache
            clear_memory_root_cache()
        except Exception:
            pass
    except Exception as exc:  # 原文件保持不动
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise RegistryError(
            f"无法写入 {path}: {type(exc).__name__}: {exc}"
        ) from exc


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "project"


def _validate_project_id(project_id: str) -> None:
    if not PROJECT_ID_RE.fullmatch(project_id):
        raise RegistryError(
            f"项目 id 不合法: {project_id!r}（只允许小写字母、数字、- 和 _）"
        )


def _normalize_workers(
    workers: tuple[str, ...] | None, default_worker: str | None
) -> tuple[tuple[str, ...], str]:
    """register_project 与 set_project 共用的名册规则（单一来源）。"""
    normalized = tuple(worker.strip() for worker in (workers or ()))
    if not normalized:
        normalized = ((default_worker or DEFAULT_WORKER),)
    if any(not worker for worker in normalized):
        raise RegistryError("workers 不能包含空项")
    default = default_worker or normalized[0]
    if default not in normalized:
        raise RegistryError(
            f"默认 worker {default!r} 不在启用的 worker 里: {', '.join(normalized)}"
        )
    return normalized, default


def _clean_memory_root(value: Any) -> str | None:
    """``memory_root`` 只接受 ``None`` 或绝对路径（strip 后存）。"""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise RegistryError("memory_root 必须是非空绝对路径或 null")
    text = value.strip()
    if not os.path.isabs(text):
        raise RegistryError(f"memory_root 必须是绝对路径: {text!r}")
    return text


def _clean_verify_commands(value: Any) -> tuple[tuple[str, ...], ...]:
    """``verify_commands``：argv 数组的列表，绝不接受字符串命令。"""
    if isinstance(value, tuple):
        value = list(value)
    if not isinstance(value, list):
        raise RegistryError("verify_commands 必须是 argv 数组的列表")
    cleaned: list[tuple[str, ...]] = []
    for index, command in enumerate(value):
        if isinstance(command, tuple):
            command = list(command)
        if not isinstance(command, list) or not command:
            raise RegistryError(
                f"verify_commands[{index}] 必须是非空 argv 数组"
            )
        if any(
            not isinstance(part, str) or not part
            for part in command
        ):
            raise RegistryError(
                f"verify_commands[{index}] 的 argv 只能包含非空字符串"
            )
        cleaned.append(tuple(command))
    return tuple(cleaned)


def _clean_int_option(value: Any, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RegistryError(f"{name} 必须是整数")
    if value < minimum:
        raise RegistryError(f"{name} 不能小于 {minimum}: {value}")
    return value


def validate_verify_config(**fields: Any) -> dict[str, Any]:
    """校验项目验收配置字段并返回清理后的值（不读写注册表）。

    ``set_project``、Web 设置与 MCP 配置提议共用这里的同一套规则；调用方
    只传需要修改的字段，未知字段直接拒绝，避免拼错字段名被静默忽略。
    """
    cleaners = {
        "verify_commands": lambda value: _clean_verify_commands(value),
        "verify_max_retries": lambda value: _clean_int_option(
            value, "verify_max_retries", minimum=0
        ),
        "verify_timeout_seconds": lambda value: _clean_int_option(
            value, "verify_timeout_seconds", minimum=1
        ),
        "verify_deadline_seconds": lambda value: _clean_int_option(
            value, "verify_deadline_seconds", minimum=1
        ),
    }
    unknown = sorted(set(fields) - set(cleaners))
    if unknown:
        raise RegistryError(f"不支持的验收配置字段: {', '.join(unknown)}")
    return {name: cleaners[name](value) for name, value in fields.items()}


def project_for_root(root: Path) -> Project | None:
    """按工作区路径查已注册项目；注册表损坏时返回 None。"""
    try:
        registry = load_registry()
    except RegistryError:
        return None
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


def register_project(
    root: Path,
    *,
    project_id: str | None = None,
    name: str | None = None,
    workers: tuple[str, ...] | None = None,
    default_worker: str | None = None,
    sub_agent_deployment_instructions: str = "",
    agent_name: str | None = None,
    memory_root: str | None = None,
    default_pinned_target: str | None = None,
    verify_commands: tuple[tuple[str, ...], ...] = (),
    verify_max_retries: int = 2,
    verify_timeout_seconds: int = 120,
    verify_deadline_seconds: int = 300,
) -> Project:
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise RegistryError(f"项目根目录不存在或不是目录: {root}")

    registry = load_registry()  # 损坏时在这里抛错，不进入写路径
    pid = (project_id or _slugify(root.name)).strip()
    _validate_project_id(pid)
    if pid in registry.projects:
        raise RegistryError(
            f"项目 id 已存在: {pid} ({registry.projects[pid].root})"
        )
    for other in registry.projects.values():
        if other.root == root:
            raise RegistryError(f"该目录已注册为项目 {other.id}: {root}")

    normalized, default = _normalize_workers(workers, default_worker)
    if default_pinned_target is not None:
        if not isinstance(default_pinned_target, str) or not default_pinned_target.strip():
            raise RegistryError("default_pinned_target 必须是非空 worker slug 或 null")
        default_pinned_target = default_pinned_target.strip()
        if default_pinned_target.lower() in ("manager", "built-in"):
            raise RegistryError(
                "default_pinned_target 不能是管理者或内置 loop；null 表示管理者"
            )
        if default_pinned_target not in normalized:
            raise RegistryError(
                f"default_pinned_target={default_pinned_target!r} 不在启用的 worker 里: "
                f"{', '.join(normalized)}"
            )
    display_name = (name or pid).strip() or pid
    cleaned_agent_name = (
        agent_name.strip()
        if isinstance(agent_name, str) and agent_name.strip()
        else None
    )
    project = Project(
        id=pid,
        name=display_name,
        root=root,
        workers=normalized,
        default_worker=default,
        sub_agent_deployment_instructions=(
            sub_agent_deployment_instructions or ""
        ),
        agent_name=cleaned_agent_name,
        memory_root=_clean_memory_root(memory_root),
        default_pinned_target=default_pinned_target,
        verify_commands=_clean_verify_commands(verify_commands),
        verify_max_retries=_clean_int_option(
            verify_max_retries, "verify_max_retries", minimum=0
        ),
        verify_timeout_seconds=_clean_int_option(
            verify_timeout_seconds, "verify_timeout_seconds", minimum=1
        ),
        verify_deadline_seconds=_clean_int_option(
            verify_deadline_seconds, "verify_deadline_seconds", minimum=1
        ),
    )
    registry.projects[pid] = project
    save_registry(registry)
    return project


def set_project(
    project_id: str,
    *,
    sub_agent_deployment_instructions: str | None = None,
    workers: tuple[str, ...] | None = None,
    default_worker: str | None = None,
    card_id: str | None | object = UNSET,
    enabled_connectors: tuple[str, ...] | None = None,
    default_pinned_target: str | None | object = UNSET,
    sub_agent_params: dict[str, dict[str, str]] | object = UNSET,
    agent_name: str | None | object = UNSET,
    memory_root: str | None | object = UNSET,
    verify_commands: tuple[tuple[str, ...], ...] | list[list[str]] | None = None,
    verify_max_retries: int | None = None,
    verify_timeout_seconds: int | None = None,
    verify_deadline_seconds: int | None = None,
) -> Project:
    """修改已注册项目的路由规则或名册；``None`` 表示该字段保持原值。

    校验复用 register_project 的同一条名册规则（``_normalize_workers``）；
    ``sub_agent_deployment_instructions`` strip 后存
    （api/routes/agents_v2.py:864-866、1065-1067）。

    ``card_id`` 用 ``UNSET`` 表示保持原值：项目设置页显式传 ``null`` 时
    改回跟随全局默认卡片。``enabled_connectors`` 传空元组表示清空。
    ``default_pinned_target`` 同样用 ``UNSET`` 区分「不动」与显式取消 pin。
    ``agent_name`` 也照这个写法：不传保持原值，显式 ``None`` 或空串表示
    清空并跟随项目名。
    """
    registry = load_registry()
    project = registry.projects.get(project_id)
    if project is None:
        known = ", ".join(sorted(registry.projects)) or "(none)"
        raise RegistryError(f"未注册的项目: {project_id}；已注册: {known}")
    updated_routing_rules = project.sub_agent_deployment_instructions
    if sub_agent_deployment_instructions is not None:
        updated_routing_rules = sub_agent_deployment_instructions.strip()
    normalized, default = _normalize_workers(
        workers if workers is not None else project.workers,
        default_worker if default_worker is not None else project.default_worker,
    )
    updated_card_id = project.card_id if card_id is UNSET else card_id
    if enabled_connectors is None:
        updated_connectors = project.enabled_connectors
    else:
        updated_connectors = tuple(dict.fromkeys(
            cid.strip() for cid in enabled_connectors if isinstance(cid, str) and cid.strip()
        ))
    if default_pinned_target is UNSET:
        updated_pinned = project.default_pinned_target
    else:
        updated_pinned = (
            default_pinned_target.strip()
            if isinstance(default_pinned_target, str) and default_pinned_target.strip()
            else None
        )
    updated_params = (
        project.sub_agent_params
        if sub_agent_params is UNSET
        else _clean_sub_agent_params(sub_agent_params)
    )
    if agent_name is UNSET:
        updated_agent_name = project.agent_name
    elif isinstance(agent_name, str) and agent_name.strip():
        updated_agent_name = agent_name.strip()
    else:
        updated_agent_name = None
    updated_memory_root = (
        project.memory_root
        if memory_root is UNSET
        else _clean_memory_root(memory_root)
    )
    verify_updates = validate_verify_config(**{
        key: value
        for key, value in (
            ("verify_commands", verify_commands),
            ("verify_max_retries", verify_max_retries),
            ("verify_timeout_seconds", verify_timeout_seconds),
            ("verify_deadline_seconds", verify_deadline_seconds),
        )
        if value is not None
    })
    updated_verify_commands = verify_updates.get(
        "verify_commands", project.verify_commands
    )
    updated_verify_max_retries = verify_updates.get(
        "verify_max_retries", project.verify_max_retries
    )
    updated_verify_timeout = verify_updates.get(
        "verify_timeout_seconds", project.verify_timeout_seconds
    )
    updated_verify_deadline = verify_updates.get(
        "verify_deadline_seconds", project.verify_deadline_seconds
    )
    updated = Project(
        id=project.id,
        name=project.name,
        root=project.root,
        workers=normalized,
        default_worker=default,
        sub_agent_deployment_instructions=updated_routing_rules,
        card_id=updated_card_id,
        is_scratch=project.is_scratch,
        enabled_connectors=updated_connectors,
        default_pinned_target=updated_pinned,
        sub_agent_params=updated_params,
        # 设置页的每次自动保存都会重建 Project；手动顺序必须一起带过去，
        # 否则改一次设置侧栏顺序就归零。
        sort_key=project.sort_key,
        agent_name=updated_agent_name,
        memory_root=updated_memory_root,
        verify_commands=updated_verify_commands,
        verify_max_retries=updated_verify_max_retries,
        verify_timeout_seconds=updated_verify_timeout,
        verify_deadline_seconds=updated_verify_deadline,
    )
    registry.projects[project_id] = updated
    save_registry(registry)
    return updated


def reorder_projects(ordered_ids: list[str]) -> Registry:
    """把 ``ordered_ids`` 的位置写成 ``sort_key``（一次性落盘）。

    语义与 Orbital spec 056 一致：调用方传它正在排序的那一整块 id；
    没列出的项目保持原 key（或保持无序），列表路由让它们按注册顺序排后。
    未知 id 由调用方先拦（路由层回 404），这里再兜一次。
    """
    registry = load_registry()
    unknown = [pid for pid in ordered_ids if pid not in registry.projects]
    if unknown:
        raise RegistryError(f"未注册的项目: {', '.join(unknown)}")
    for position, project_id in enumerate(ordered_ids):
        registry.projects[project_id] = replace(
            registry.projects[project_id], sort_key=position,
        )
    save_registry(registry)
    return registry


def delete_project(project_id: str) -> Project:
    """从注册表移除一个项目；快速工作区不允许删除。

    只动 ``projects.json``——工作区里的文件与项目记忆由调用方决定，见
    ``keeper/web/app.py`` 的删除路由（只清 keeper 自己的 ``.agent/``）。
    """
    registry = load_registry()
    project = registry.projects.get(project_id)
    if project is None:
        raise RegistryError(f"未注册的项目: {project_id}")
    if project.is_scratch:
        raise RegistryError("快速工作区不能删除")
    del registry.projects[project_id]
    if registry.current == project_id:
        registry.current = None
    save_registry(registry)
    return project


def is_scratch_root(root: Path) -> bool:
    """Is ``root`` the Quick Tasks workspace?

    Read-only lookup used by prompt construction (no project memory for Quick
    Tasks) in callers that only have a root, not a project id. A broken
    registry answers False rather than blocking the run.
    """
    try:
        registry = load_registry()
    except RegistryError:
        return False
    real = Path(root).expanduser().resolve()
    return any(
        project.is_scratch and project.root.expanduser().resolve() == real
        for project in registry.projects.values()
    )


def use_project(project_id: str) -> Project:
    registry = load_registry()
    project = registry.projects.get(project_id)
    if project is None:
        known = ", ".join(sorted(registry.projects)) or "(none)"
        raise RegistryError(f"未注册的项目: {project_id}；已注册: {known}")
    registry.current = project_id
    save_registry(registry)
    return project


def current_project() -> Project | None:
    return load_registry().current_project()