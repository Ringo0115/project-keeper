# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""三级权限模式，参照 deepseek harness 的 sandbox/preset 模型。

对外只暴露一个用户可选的 ``PermissionMode``（预设），内部同时收紧两件事：

- **文件系统边界**：能读到哪、能写到哪。
- **审批策略**：边界内的操作要不要再问人。

三个预设（名字与 deepseek harness 一致）：

===============  ==============  =========================================
mode             边界            行为
===============  ==============  =========================================
read-only        只读            写 / 执行直接拒绝，不弹审批
workspace-write  项目根          根内写免审批；根外写和 shell 逐次审批
full-access      全盘            写 / 执行免审批；内部状态目录仍受保护
===============  ==============  =========================================

安全底线不随模式移动：``.git`` / ``.agent`` / ``keeper/`` 的写保护、
shell 命令白名单、``git reset --hard`` 一类高危命令的拒绝，在
full-access 下仍然生效。full-access 放开的是「文件访问范围」和「是否问
用户」，不是把执行护栏整根拆掉。
"""

from __future__ import annotations

import os
import tempfile
from enum import Enum
from pathlib import Path

DEFAULT_PERMISSION_MODE_ENV = "KEEPER_PERMISSION_MODE"
EXTRA_WRITABLE_ROOTS_ENV = "KEEPER_EXTRA_WRITABLE_ROOTS"


class PermissionMode(str, Enum):
    """用户可见的三级权限。"""

    READ_ONLY = "read-only"
    WORKSPACE_WRITE = "workspace-write"
    FULL_ACCESS = "full-access"


DEFAULT_PERMISSION_MODE = PermissionMode.WORKSPACE_WRITE

# 接受 Claw / Codex / dsh 等工具里常见的别名，避免用户写错一个下划线
# 就静默回退到默认值。
_ALIASES: dict[str, PermissionMode] = {
    "readonly": PermissionMode.READ_ONLY,
    "read_only": PermissionMode.READ_ONLY,
    "ro": PermissionMode.READ_ONLY,
    "read only": PermissionMode.READ_ONLY,
    "workspacewrite": PermissionMode.WORKSPACE_WRITE,
    "workspace_write": PermissionMode.WORKSPACE_WRITE,
    "workspace": PermissionMode.WORKSPACE_WRITE,
    "write": PermissionMode.WORKSPACE_WRITE,
    "ask": PermissionMode.WORKSPACE_WRITE,
    "fullaccess": PermissionMode.FULL_ACCESS,
    "full_access": PermissionMode.FULL_ACCESS,
    "full": PermissionMode.FULL_ACCESS,
    "danger-full-access": PermissionMode.FULL_ACCESS,
    "danger": PermissionMode.FULL_ACCESS,
    "yolo": PermissionMode.FULL_ACCESS,
}


def parse_permission_mode(
    value: object, *, default: PermissionMode = DEFAULT_PERMISSION_MODE
) -> PermissionMode:
    """把用户输入解析成模式；无法识别时返回 ``default``。

    非法值不抛异常：配置层和 Web 设置都可能收到脏数据，宁可退回默认
    workspace-write，也不要在启动路径上炸掉。
    """
    if value is None:
        return default
    if isinstance(value, PermissionMode):
        return value
    text = str(value).strip().lower()
    if not text:
        return default
    for mode in PermissionMode:
        if text == mode.value:
            return mode
    return _ALIASES.get(text, default)


def permission_mode_from_env(
    name: str = DEFAULT_PERMISSION_MODE_ENV,
    *,
    default: PermissionMode = DEFAULT_PERMISSION_MODE,
) -> PermissionMode:
    return parse_permission_mode(os.getenv(name), default=default)


def allows_writes(mode: PermissionMode) -> bool:
    """该模式是否允许任何写操作。"""
    return mode is not PermissionMode.READ_ONLY


def allows_outside_workspace(mode: PermissionMode) -> bool:
    """该模式是否允许读写项目根之外的路径。"""
    return mode is PermissionMode.FULL_ACCESS


def extra_writable_roots(mode: PermissionMode) -> tuple[Path, ...]:
    """``workspace-write`` 下除项目根外额外允许写的目录。

    对齐 dsh 的 sandbox 边界：项目内写模式允许写平台临时目录；部署方还可
    通过 ``KEEPER_EXTRA_WRITABLE_ROOTS``（``os.pathsep`` 分隔）追加目录。
    ``read-only`` 与 ``full-access`` 不需要这份清单——前者一律拒绝，后者
    本就全盘放行。
    """
    if mode is not PermissionMode.WORKSPACE_WRITE:
        return ()

    raw_env = os.getenv(EXTRA_WRITABLE_ROOTS_ENV, "")
    roots: list[Path] = [Path(tempfile.gettempdir())]
    roots.extend(Path(part) for part in raw_env.split(os.pathsep) if part.strip())

    resolved: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        try:
            candidate = root.expanduser().resolve()
        except OSError:
            continue
        if candidate not in seen:
            seen.add(candidate)
            resolved.append(candidate)
    return tuple(resolved)


def worktree_isolation_strict() -> bool:
    """隔离会话（worktree）写越界是否直接拒绝而不是逐次审批。

    默认开启：用户选了 worktree 就是为了隔离，越界写多数是 Agent 的错误。
    设 ``KEEPER_WORKTREE_STRICT=0`` 可退回「越界写弹审批」。
    """
    raw = os.getenv("KEEPER_WORKTREE_STRICT", "1")
    return raw.strip().lower() not in {"0", "false", "off", "no"}


def approval_required(mode: PermissionMode) -> bool:
    """边界内的写 / 执行是否还需要逐次人工确认。

    参照 dsh 的 approval 旋钮：项目内写和只读模式仍保留「问人」的能力
    （目前用于跨项目派发等高风险动作），full-access 则明确不问。
    """
    return mode is not PermissionMode.FULL_ACCESS
