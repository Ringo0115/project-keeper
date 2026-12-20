# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""会话树：append-only JSONL 上的 id / parent_id 与 leaf 指针。

keeper 原来的会话文件是纯线性的：一行一条消息，加载时按文件顺序回放。
``/tree`` 需要在同一份文件里保留多条分支，并且能回到任意一条消息继续聊。
这里照 pi 的 session-manager 语义做最小实现：

- 每条参与对话的 ``message`` / ``compaction`` 记录带 ``id`` 和
  ``parent_id``，在文件里构成一棵树；
- ``branch`` 记录只保存当前的 ``leaf_id``；leaf 之后的追加记录会自然成为
  该节点的子节点，旧分支原样留在文件里；
- 回放时从 root 走到 leaf，得到有效消息列表；
- 旧文件没有任何 id：按记录顺序补 ``l1``、``l2``……（只读推断，不改写
  文件），父子关系按原线性顺序串起来，行为和以前完全一致。

这个模块只做解析和回放，不打开写句柄；``Session`` 负责落盘。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

SUMMARY_PREFIX = "[历史摘要]\n"
BRANCH_SUMMARY_PREFIX = "[分支摘要]\n"

TREE_RECORD_TYPES = ("message", "compaction", "branch_summary", "branch")


def summary_message(summary: str) -> dict[str, Any]:
    return {"role": "user", "content": SUMMARY_PREFIX + summary}


def branch_summary_message(summary: str) -> dict[str, Any]:
    """被放弃分支的摘要进入模型上下文时的形状（一条 user 消息）。"""
    return {"role": "user", "content": BRANCH_SUMMARY_PREFIX + summary}


def new_node_id(prefix: str = "m") -> str:
    import uuid

    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def message_full_text(message: dict[str, Any]) -> str:
    """一条消息用于回填输入框的完整文本（不截断、不压空白）。"""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text")
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    return ""


def message_text(message: dict[str, Any], limit: int = 200) -> str:
    """一条消息的可读文本；列表 content 只取 text block。"""
    content = message.get("content")
    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                value = block.get("text")
                if isinstance(value, str) and value:
                    parts.append(value)
        text = " ".join(parts)
    if not text:
        calls = message.get("tool_calls")
        if isinstance(calls, list):
            names = [
                call.get("function", {}).get("name")
                if isinstance(call, dict)
                and isinstance(call.get("function"), dict)
                else None
                for call in calls
            ]
            names = [name for name in names if isinstance(name, str) and name]
            if names:
                text = "工具调用：" + ", ".join(names)
        if not text and isinstance(message.get("name"), str):
            text = message["name"]
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text


def _has_text_content(message: dict[str, Any]) -> bool:
    content = message.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                return True
    return False


@dataclass
class TreeNode:
    id: str
    parent_id: str | None
    kind: str  # "message" | "compaction"
    record: dict[str, Any]
    ts: float | None
    message: dict[str, Any] | None = None
    children: list[str] = field(default_factory=list)

    @property
    def role(self) -> str | None:
        if self.kind != "message" or self.message is None:
            return None
        role = self.message.get("role")
        return role if isinstance(role, str) else None

    @property
    def text(self) -> str:
        if self.kind == "message" and self.message is not None:
            return message_text(self.message)
        if self.kind in ("compaction", "branch_summary"):
            summary = self.record.get("summary")
            text = " ".join(summary.split()) if isinstance(summary, str) else ""
            if len(text) > 200:
                text = text[:199] + "…"
            label = "压缩摘要" if self.kind == "compaction" else "分支摘要"
            return f"[{label}] " + text
        return ""

    @property
    def tool_only(self) -> bool:
        """True for tool results and assistant messages that only call tools.

        The branch picker hides these by default: they are steps inside one
        turn, not useful branch points, and a long tool loop otherwise fills
        the tree with noise.
        """
        if self.kind != "message" or self.message is None:
            return False
        if self.role in ("tool", "tool_result"):
            return True
        if self.role != "assistant":
            return False
        return not _has_text_content(self.message)

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "parent_id": self.parent_id,
            "type": self.kind,
            "role": self.role,
            "text": self.text,
            "timestamp": self.ts,
            "tool_only": self.tool_only,
            "children": [],
        }


class SessionTree:
    """一份 JSONL 里的消息/压缩节点树；``leaf_id`` 是当前活跃位置。"""

    def __init__(self) -> None:
        self.nodes: dict[str, TreeNode] = {}
        self.order: list[str] = []
        self.leaf_id: str | None = None

    # ---------- 解析 ----------

    @classmethod
    def from_records(cls, records: Iterable[dict[str, Any]]) -> "SessionTree":
        tree = cls()
        last_id: str | None = None
        legacy_seq = 0
        for record in records:
            kind = record.get("type")
            if kind not in TREE_RECORD_TYPES:
                continue
            if kind == "branch":
                leaf = record.get("leaf_id")
                if leaf is None or (isinstance(leaf, str) and leaf in tree.nodes):
                    tree.leaf_id = leaf if isinstance(leaf, str) else None
                continue

            raw_id = record.get("id")
            if isinstance(raw_id, str) and raw_id.strip():
                node_id = raw_id.strip()
            else:
                legacy_seq += 1
                node_id = f"l{legacy_seq}"
            if node_id in tree.nodes:
                # 损坏/手工文件里的重复 id：保留第一条，跳过后来者。
                continue

            if "parent_id" in record:
                raw_parent = record.get("parent_id")
                parent_id = (
                    raw_parent.strip()
                    if isinstance(raw_parent, str) and raw_parent.strip()
                    else None
                )
            else:
                parent_id = last_id

            ts = record.get("ts")
            message = record.get("message") if kind == "message" else None
            node = TreeNode(
                id=node_id,
                parent_id=parent_id,
                kind=kind,
                record=record,
                ts=ts if isinstance(ts, (int, float)) else None,
                message=message if isinstance(message, dict) else None,
            )
            tree.nodes[node_id] = node
            tree.order.append(node_id)
            if parent_id is not None and parent_id in tree.nodes:
                tree.nodes[parent_id].children.append(node_id)
            last_id = node_id
            # pi 的 leaf 语义：文件里最后追加的节点就是当前位置；
            # 显式 branch 记录可以把指针移回较早的节点。
            tree.leaf_id = node_id
        return tree

    # ---------- 查询 ----------

    def get(self, node_id: str | None) -> TreeNode | None:
        if not node_id:
            return None
        return self.nodes.get(node_id)

    def active_path(self) -> list[TreeNode]:
        """root → leaf 的节点列表；断链/环直接截断。"""
        path: list[TreeNode] = []
        seen: set[str] = set()
        current = self.get(self.leaf_id)
        while current is not None and current.id not in seen:
            seen.add(current.id)
            path.append(current)
            current = self.get(current.parent_id)
        path.reverse()
        return path

    def active_message_nodes(self) -> list[TreeNode]:
        return [
            node for node in self.active_path()
            if node.kind == "message" and node.message is not None
        ]

    def render_messages(self) -> tuple[list[dict[str, Any]], list[str | None]]:
        """返回 (有效消息列表, 与消息平行的节点 id 列表)。

        摘要消息没有节点 id（占位 ``None``）；它的位置只影响请求上下文，
        不参与「回退到某条消息」。
        """
        messages: list[dict[str, Any]] = []
        ids: list[str | None] = []
        for node in self.active_path():
            if node.kind == "message" and node.message is not None:
                messages.append(node.message)
                ids.append(node.id)
                continue
            summary = node.record.get("summary")
            if not isinstance(summary, str) or not summary:
                continue
            if node.kind == "branch_summary":
                # A branch summary is a point-in-context note, not a cut:
                # messages accumulated before it stay (they are the target
                # path), and it is appended in place.
                messages.append(branch_summary_message(summary))
                ids.append(None)
                continue
            if node.kind != "compaction":
                continue
            cut = self._compaction_cut(node, ids)
            messages = [summary_message(summary), *messages[cut:]]
            ids = [None, *ids[cut:]]
        return messages, ids

    @staticmethod
    def _compaction_cut(node: TreeNode, ids: list[str | None]) -> int:
        first_kept = node.record.get("first_kept_id")
        if isinstance(first_kept, str) and first_kept:
            try:
                return ids.index(first_kept)
            except ValueError:
                # 引用不在当前路径上（分支后再压缩的旧记录）：保守地保留
                # 当前全部消息，宁可多带上下文也不丢用户输入。
                return 0
        cut_index = node.record.get("cut_index")
        if type(cut_index) is int and 0 <= cut_index <= len(ids):
            return cut_index
        return 0

    # ---------- 树形输出 ----------

    def roots(self) -> list[str]:
        return [
            node_id for node_id in self.order
            if self.nodes[node_id].parent_id not in self.nodes
        ]

    def payload(self) -> dict[str, Any]:
        """给 Web UI 的嵌套树；子节点按时间排序，未知时间排最后。"""

        def build(node_id: str, seen: set[str]) -> dict[str, Any] | None:
            if node_id in seen:
                return None
            seen.add(node_id)
            node = self.nodes[node_id]
            item = node.payload()
            children = sorted(
                (self.nodes[child] for child in node.children),
                key=lambda item: (
                    item.ts is None,
                    item.ts if item.ts is not None else 0.0,
                    item.id,
                ),
            )
            item["children"] = [
                child
                for child in (build(other.id, seen) for other in children)
                if child is not None
            ]
            return item

        return {
            "leaf_id": self.leaf_id,
            "active_path": [node.id for node in self.active_path()],
            "roots": [
                item
                for item in (build(root, set()) for root in self.roots())
                if item is not None
            ],
        }

    # ---------- 写入侧 ----------

    def add_node(
        self,
        node_id: str,
        parent_id: str | None,
        kind: str,
        record: dict[str, Any],
        message: dict[str, Any] | None = None,
    ) -> TreeNode:
        ts = record.get("ts")
        node = TreeNode(
            id=node_id,
            parent_id=parent_id,
            kind=kind,
            record=record,
            ts=ts if isinstance(ts, (int, float)) else None,
            message=message,
        )
        self.nodes[node_id] = node
        self.order.append(node_id)
        if parent_id is not None and parent_id in self.nodes:
            self.nodes[parent_id].children.append(node_id)
        self.leaf_id = node_id
        return node

    def move_leaf(self, node_id: str | None) -> None:
        self.leaf_id = node_id
