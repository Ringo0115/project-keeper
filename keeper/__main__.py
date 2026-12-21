# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""``python -m keeper`` 入口。

目标项目根目录下的记忆目录也叫 ``keeper/``（含 DECISIONS.md 等，没有
``__init__.py``）。从该项目目录启动时，Python 会把它当作命名空间包，遮蔽
已安装的 keeper 包，导致 ``keeper.cli`` 导入 ``keeper.__version__`` 失败。
在导入 ``keeper.cli`` 之前移除 cwd（以及 sys.path 中等于 cwd 的条目）、
清掉已缓存的 ``keeper`` 模块，再让真正的 keeper 包被重新找到。
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _drop_cwd_from_sys_path() -> None:
    try:
        cwd = _norm(os.getcwd())
    except OSError:
        return
    sys.path[:] = [
        entry for entry in sys.path if entry and _norm(entry) != cwd
    ]


def _ensure_real_package_root() -> None:
    """本文件所在包的真实父目录始终可导入（源码树直接运行时兜底）。"""
    main_file = globals().get("__file__")
    if not main_file:
        return
    try:
        package_dir = Path(main_file).resolve().parent
    except OSError:
        return
    if package_dir.name != "keeper" or not (package_dir / "__init__.py").is_file():
        return
    root = str(package_dir.parent)
    if not any(entry and _norm(entry) == _norm(root) for entry in sys.path):
        sys.path.append(root)


def _clear_keeper_modules() -> None:
    # 只清 keeper / keeper.*；不要误删正在执行的 __main__ 本身。
    for name in list(sys.modules):
        if name == "keeper" or name.startswith("keeper."):
            sys.modules.pop(name, None)


_drop_cwd_from_sys_path()
_ensure_real_package_root()
_clear_keeper_modules()
importlib.invalidate_caches()

try:
    from keeper.cli import main
except ImportError as exc:
    print(
        "error: 无法导入 keeper.cli。请确认 keeper 已正确安装，"
        "且当前目录的 keeper/（项目记忆目录）没有遮蔽 keeper 包。"
        f"（{exc}）",
        file=sys.stderr,
    )
    raise SystemExit(1) from None

if __name__ == "__main__":
    raise SystemExit(main())
