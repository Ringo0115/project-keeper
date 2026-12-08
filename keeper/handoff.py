# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""交接 recap：把 worker 没见过的对话补给它。

一个 keeper 会话可能先后交给 Claude Code、Codex 执行（D-052 的 pin 路由）。
每个执行体有自己的原生线程，切换后新执行体看不到另一个执行体期间的对话。
派发前把「该 agent 上一次派发之后、发生在会话里、但它没看过」的用户可见
内容拼成一块 recap 附在消息前面，用户就不必重新交代背景。

规则（参照 Orbital ``agent_os/daemon_v2/recap.py`` 的设计，独立实现）：

* **水位线是该 agent 上一次派发标记**，不是它的完成记录——回合运行期间
  落进来的消息，用完成记录做水位会永远漏掉。
* **续跑的线程跳过原生已有的行**：发给它的用户消息、它自己的回复都已经
  在它自己的 provider 会话里。**新起的线程给全量**，因为线程是空的。
* **只放用户可见的对话**：用户发言、管理者文字、其他 agent 的回复。
  系统标记、生命周期行一律不进。
* **匿名化**：历史回复统一标成 ``assistant``，不暴露是哪个 agent 说的。
* **预算**：整块按 UTF-8 字节计，固定上限再按接收线程的剩余空间收缩；
  装不下从旧到新淘汰，保留会话第一条用户消息，并注明删了几条。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

# 整块（页眉、正文、页脚）最多这么重。用字节而不是字符：一个中文字符
# 约 3 字节，和 token 的量级更接近。
RECAP_CAP_BYTES = 60_000

# 预算里的「剩余空间」项：接收线程还剩多少。窗口/用量只认 transport 自己
# 上报的值；未知时按这个窗口且认为没用过，交回固定上限决定。
DEFAULT_CONTEXT_WINDOW = 256_000
_MIN_RESERVE_TOKENS = 16_000

_HEADER = (
    "## 交接上下文\n\n"
    "以下是这个对话里你上一次被派发之后发生的内容（其他 agent 的发言），"
    "作为背景；历史回复统一标为 assistant。\n"
)
_FOOTER = "\n--- 交接上下文结束 ---\n"


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _peer_memory_paths(root: Path, agent: str) -> list[Path]:
    """同项目其他 worker 的私有记忆（只列已存在的）。"""
    base = Path(root) / ".agent" / "sub_agents"
    if not base.is_dir():
        return []
    return [
        path for path in sorted(base.glob("*/MEMORY.md"))
        if path.parent.name != agent
    ]


def build_memory_block(root: Path, agent: str) -> str:
    """继承提示：把项目记忆与 worker 私有记忆的**路径**交给执行体。

    对齐 Orbital 的子 agent 继承提示：只给地址，不内联正文，执行体按需
    用 ``read_file`` 读取。共享记忆只读，私有记忆只写自己的。
    """
    from keeper.memory import FILE_NAMES, INJECTION_ORDER, memory_path
    from keeper.workers import WorkerError, worker_memory_path

    root_path = Path(root).resolve()
    lines = [
        "## 项目记忆",
        "",
        "项目共享记忆（只读；需要时自行读取，不要整段复制；禁止写这几个文件）：",
    ]
    for key in INJECTION_ORDER:
        lines.append(f"- {memory_path(root_path, FILE_NAMES[key])}")
    try:
        own = worker_memory_path(root_path, agent)
    except WorkerError:
        own = None
    if own is not None:
        lines.extend(["", f"你的私有记忆（可写，只能写这个文件）：{own}"])
    peers = _peer_memory_paths(root_path, agent)
    if peers:
        lines.extend(["", "同项目其他 worker 的私有记忆（只读参考）："])
        lines.extend(f"- {path}" for path in peers)
    return "\n".join(lines)


def recent_completions(root: Path, *, limit: int = 5) -> list[dict]:
    """项目里最近完成的队列任务（按结束时间倒序，最多 ``limit`` 条）。"""
    try:
        from keeper.tasks import TaskStore

        store = TaskStore.load(Path(root))
    except Exception:  # noqa: BLE001 — 没有任务文件 / 文件损坏都当作没有
        return []
    rows: list[dict] = []
    for task in store.tasks:
        for attempt in task.attempts:
            if attempt.result != "done":
                continue
            rows.append({
                "task": task.title,
                "worker": attempt.worker or "",
                "summary": _clean_text(attempt.summary),
                "ended_at": attempt.ended_at or attempt.started_at or "",
            })
    rows.sort(key=lambda row: row["ended_at"], reverse=True)
    return rows[:limit]


def build_completed_block(rows: Iterable[dict]) -> str:
    """最近完成记录；没有完成过的任务时返回 ""。"""
    entries = list(rows)
    if not entries:
        return ""
    lines = ["## 最近完成记录", ""]
    for row in entries:
        worker = (
            f"worker={row['worker']}" if row.get("worker") else "worker=?"
        )
        summary = row.get("summary") or "（无摘要）"
        lines.append(
            f"- {row.get('task') or '（未命名任务）'} · {worker} · {summary}")
    return "\n".join(lines)


def _is_dispatch_marker(row: dict, handle: str) -> bool:
    """这一行是不是 ``handle`` 的一次派发标记。

    新行带 ``_meta``；旧会话只有稳定的展示文本，按前缀识别。
    """
    if row.get("role") != "system":
        return False
    meta = row.get("_meta")
    if (
        isinstance(meta, dict)
        and meta.get("event") == "sub_agent_dispatch"
        and meta.get("handle") == handle
    ):
        return True
    content = row.get("content")
    return isinstance(content, str) and content.startswith(
        f"[Sub-agent] {handle} started")


def recap_scope(
    messages: Iterable[dict], handle: str, *, fresh: bool
) -> list[dict]:
    """``handle`` 还没看过的行：上次派发标记之后；新线程给全量。"""
    rows = list(messages)
    if fresh:
        return rows
    last = -1
    for index, row in enumerate(rows):
        if _is_dispatch_marker(row, handle):
            last = index
    return rows[last + 1:]


def _visible_line(
    row: dict, handle: str, *, fresh: bool
) -> tuple[str, str] | None:
    """``(role, 渲染行)``；不该进 recap 的行返回 None。"""
    role = row.get("role")
    content = _clean_text(row.get("content"))
    if role == "user":
        if not fresh and row.get("target") == handle:
            return None  # 原生已有：这条就是发给它的
        return ("user", f"user: {content}") if content else None
    if role == "assistant":
        if not fresh and row.get("sub_agent_handle") == handle:
            return None  # 原生已有：它自己的回复
        return ("assistant", f"assistant: {content}") if content else None
    return None


def handoff_budget_bytes(
    *, message_bytes: int = 0, reported: tuple | None = None
) -> int:
    """一块 recap 的字节预算：固定上限，按接收线程剩余空间收缩（不变大）。

    ``reported`` 是 transport 自己上报的 ``(window, used)``（token），
    None = 未知。用户本条消息也占接收方的空间，从不截断。
    """
    window, used = DEFAULT_CONTEXT_WINDOW, 0
    if (
        isinstance(reported, tuple)
        and len(reported) == 2
        and all(isinstance(value, int) and not isinstance(value, bool) and value >= 0
                for value in reported)
        and reported[0] > 0
    ):
        window, used = reported
    reserve = max(_MIN_RESERVE_TOKENS, window // 4)
    room = window - used - max(0, int(message_bytes)) - reserve
    return max(0, min(RECAP_CAP_BYTES, room))


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _header(chat_log_path: str | None) -> str:
    if not chat_log_path:
        return _HEADER
    return f"{_HEADER}完整对话记录（只读）：{chat_log_path}\n"


def _left_out_note(count: int) -> str:
    if count == 1:
        return "（本对话还有 1 条较早的消息未显示。）"
    return f"（本对话还有 {count} 条较早的消息未显示。）"


def build_handoff_recap(
    messages: Iterable[dict],
    handle: str,
    *,
    fresh: bool,
    chat_log_path: str | None = None,
    budget_bytes: int | None = None,
) -> str:
    """为 ``handle`` 渲染 recap；没有它错过的内容时返回 ""。"""
    budget = RECAP_CAP_BYTES if budget_bytes is None else max(0, budget_bytes)
    lines: list[tuple[str, str]] = []
    for row in recap_scope(messages, handle, fresh=fresh):
        item = _visible_line(row, handle, fresh=fresh)
        if item is not None:
            lines.append(item)
    if not lines:
        return ""

    header = _header(chat_log_path)
    frame = _utf8_len(header) + _utf8_len(_FOOTER)
    sizes = [_utf8_len(line) for _, line in lines]
    if frame + sum(sizes) + 2 * (len(lines) - 1) <= budget:
        body = "\n\n".join(line for _, line in lines)
        return header + body + _FOOTER

    # 装不下：保留会话的第一条用户消息（开场需求），从旧到新淘汰，
    # 末尾注明漏了几条。
    note = _left_out_note(len(lines))
    left = budget - frame - _utf8_len(note)
    first = next(
        (index for index, (role, _) in enumerate(lines) if role == "user"),
        None,
    )
    if first is not None and (
        sizes[first] + 2 > budget / 4 or sizes[first] + 2 > left
    ):
        first = None
    if first is not None:
        left -= sizes[first] + 2

    kept: list[int] = []
    for index in range(len(lines) - 1, -1, -1):
        if index == first:
            continue
        if sizes[index] + 2 > left:
            break
        kept.append(index)
        left -= sizes[index] + 2
    kept.reverse()
    if first is not None and kept and kept[0] < first:
        # 填充已经越过第一条用户消息（它前面是 agent 的开场白），
        # 让它回到原来的位置。
        kept = sorted(kept + [first])
        first = None

    parts = [lines[first][1]] if first is not None else []
    parts.append(note)
    parts.extend(lines[index][1] for index in kept)
    return header + "\n\n".join(parts) + _FOOTER


__all__ = [
    "RECAP_CAP_BYTES",
    "build_completed_block",
    "build_handoff_recap",
    "build_memory_block",
    "handoff_budget_bytes",
    "recap_scope",
    "recent_completions",
]
