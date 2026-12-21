# keeper — 项目级持久化 Agent（桌面 / Web / CLI）
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`user_pinned` 回合结束后的记忆记录（D-048）。

照 Orbital ``agent_os/daemon_v2/pinned_consolidation.py`` 的两个触发点：

1. **静默期**：每个 pinned 回合的终止事件（成功 / 出错 / 停止 / 中断）
   重置一个 600 秒计时器；新的 pinned 派发取消它。到期且期间没有新派发
   时跑一次记录回合。不是每个回合跑一次——每条 pinned 消息都是一次派发，
   逐条记录会变成一次对话一次 LLM 整理。
2. **取消 pin / 改 pin**：会话 PATCH 移开当前 worker 时立即触发一次。

记录回合本身复用 keeper 现有 ``run_record_round``（`keeper/tidy.py`）：
同一套工具白名单、备份、id 守恒与 run record，``trigger="user_pinned"``。
单飞 + dirty 合并：一次记录进行中再次触发，只会在结束后补跑一次。失败
只告警，不影响已完成的对话。后台整理不做（D-024）。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

# spec 074：静默 10 分钟后再整理一次。
DEFAULT_QUIESCENCE_S = 600.0


def _default_record(project_id: str, root: Path, session_id: str) -> None:
    """Run keeper's record round for one project (blocking; call in a thread)."""
    from keeper.cli import _make_llm
    from keeper.config import load_config
    from keeper.projects import load_registry
    from keeper.tidy import run_record_round_sync

    card_id = None
    try:
        project = load_registry().projects.get(project_id)
        card_id = project.card_id if project is not None else None
    except Exception:
        card_id = None
    config = load_config(card_id=card_id, root=root)
    if not getattr(config, "memory_auto", True):
        return
    llm = _make_llm(config)
    try:
        report = run_record_round_sync(
            root, llm, trigger="user_pinned", session_id=session_id)
        logger.info(
            "pinned memory record: %s (project=%s session=%s%s)",
            report.outcome, project_id, session_id,
            f", {report.error}" if getattr(report, "error", None) else "",
        )
    except Exception:
        logger.warning(
            "pinned memory record failed (project=%s session=%s)",
            project_id, session_id, exc_info=True)
    finally:
        close = getattr(llm, "close", None)
        if callable(close):
            try:
                result = close()
                if asyncio.iscoroutine(result):
                    asyncio.run(result)
            except Exception:
                logger.debug("record llm close failed", exc_info=True)


class PinnedMemoryCoordinator:
    """Quiescence timer + immediate trigger, single-flight with one re-run."""

    def __init__(
        self,
        *,
        quiescence_s: float = DEFAULT_QUIESCENCE_S,
        record_fn: Callable[[str, Path, str], None] | None = None,
    ) -> None:
        self._quiescence_s = quiescence_s
        self._record_fn = record_fn or _default_record
        self._timers: dict[tuple[str, str], asyncio.Task] = {}
        self._running: set[tuple[str, str]] = set()
        self._dirty: set[tuple[str, str]] = set()
        self._tasks: set[asyncio.Task] = set()

    # ---------- triggers ----------

    def note_dispatch(self, project_id: str, session_id: str) -> None:
        """A new pinned dispatch starts: cancel the pending quiet timer."""
        key = (project_id, session_id)
        timer = self._timers.pop(key, None)
        if timer is not None and not timer.done():
            timer.cancel()

    def note_terminal(
        self, project_id: str, root: Path, session_id: str
    ) -> None:
        """A pinned turn ended: (re)start the quiet-period timer."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._schedule(project_id, Path(root), session_id, self._quiescence_s)

    def trigger(
        self, project_id: str, root: Path, session_id: str,
        reason: str = "retarget",
    ) -> None:
        """Unpin / retarget: consolidate now (detached, never awaited)."""
        logger.info(
            "pinned memory trigger (%s) project=%s session=%s",
            reason, project_id, session_id)
        self._start(project_id, Path(root), session_id)

    # ---------- internals ----------

    def _schedule(
        self, project_id: str, root: Path, session_id: str, delay: float
    ) -> None:
        key = (project_id, session_id)
        timer = self._timers.pop(key, None)
        if timer is not None and not timer.done():
            timer.cancel()

        async def _wait() -> None:
            await asyncio.sleep(max(0.0, delay))
            self._timers.pop(key, None)
            await self._run_once(project_id, root, session_id)

        try:
            timer = asyncio.get_running_loop().create_task(
                _wait(), name=f"pinned-quiet-{session_id}")
        except RuntimeError:
            return
        self._timers[key] = timer
        self._tasks.add(timer)
        timer.add_done_callback(self._tasks.discard)

    def _start(self, project_id: str, root: Path, session_id: str) -> None:
        key = (project_id, session_id)
        if key in self._running:
            self._dirty.add(key)
            return
        try:
            task = asyncio.get_running_loop().create_task(
                self._run_once(project_id, root, session_id),
                name=f"pinned-record-{session_id}")
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_once(
        self, project_id: str, root: Path, session_id: str
    ) -> None:
        key = (project_id, session_id)
        if key in self._running:
            self._dirty.add(key)
            return
        self._running.add(key)
        try:
            await asyncio.to_thread(
                self._record_fn, project_id, root, session_id)
        finally:
            self._running.discard(key)
            dirty = key in self._dirty
            self._dirty.discard(key)
            if dirty:
                # Exactly one re-run after a pass that observed a trigger.
                self._start(project_id, root, session_id)

    async def flush(self) -> None:
        """Test seam: wait until no timer or pass is outstanding."""
        while True:
            tasks = [task for task in self._tasks if not task.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    def close(self) -> None:
        for timer in list(self._timers.values()):
            if not timer.done():
                timer.cancel()
        self._timers.clear()


__all__ = ["DEFAULT_QUIESCENCE_S", "PinnedMemoryCoordinator"]
