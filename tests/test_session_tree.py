# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""/tree：append-only 会话树、leaf 指针与分支回放。"""

from __future__ import annotations

import json

from keeper.session import SESSIONS_DIR, Session
from keeper.session_tree import SessionTree
from keeper.web.history import read_messages


def _append_pair(session: Session, index: int) -> None:
    session.append({"role": "user", "content": f"u{index}"})
    session.append({"role": "assistant", "content": f"a{index}"})


def test_legacy_linear_file_keeps_order_and_stable_ids(tmp_path):
    root = tmp_path
    session = Session.create(root, "m")
    session.close()
    path = root / SESSIONS_DIR / f"{session.session_id}.jsonl"
    meta = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    rows = [meta]
    for role, content in (
        ("user", "first"),
        ("assistant", "answer"),
        ("user", "second"),
    ):
        rows.append({"type": "message", "ts": 1000.0,
                     "message": {"role": role, "content": content}})
    path.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    loaded = Session.load(path, root)
    try:
        assert [m["content"] for m in loaded.messages] == [
            "first", "answer", "second"]
        assert list(loaded.tree.nodes) == ["l1", "l2", "l3"]
        assert loaded.tree.leaf_id == "l3"
        assert loaded.active_path() == ["l1", "l2", "l3"]
    finally:
        loaded.close()

    # 二次加载仍得到同一组 id（只读推断，不重写文件）。
    again = Session.load(path, root)
    try:
        assert list(again.tree.nodes) == ["l1", "l2", "l3"]
    finally:
        again.close()


def test_branch_from_user_message_reopens_its_text(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        _append_pair(session, 1)
        _append_pair(session, 2)
        target = session._message_ids[2]  # u2

        editor_text = session.branch(target)

        assert editor_text == "u2"
        assert [m["content"] for m in session.messages] == ["u1", "a1"]
        assert session.tree.leaf_id == session.tree.get(target).parent_id
    finally:
        session.close()


def test_branch_then_append_is_parallel_and_survives_reload(tmp_path):
    session = Session.create(tmp_path, "m")
    _append_pair(session, 1)
    _append_pair(session, 2)
    old_leaf = session.tree.leaf_id
    target = session._message_ids[2]
    session.branch(target)
    session.append({"role": "user", "content": "u2-edited"})
    session.append({"role": "assistant", "content": "a2-edited"})
    new_leaf = session.tree.leaf_id
    path = session.path
    session.close()

    reloaded = Session.load(path, tmp_path)
    try:
        assert [m["content"] for m in reloaded.messages] == [
            "u1", "a1", "u2-edited", "a2-edited"]
        assert reloaded.tree.leaf_id == new_leaf
        # 旧分支仍在树上，切回去能看到原来的两轮。
        assert reloaded.branch(old_leaf) is None
        assert [m["content"] for m in reloaded.messages] == [
            "u1", "a1", "u2", "a2"]
        # 切回新分支同样可以。
        reloaded.branch(new_leaf)
        assert [m["content"] for m in reloaded.messages] == [
            "u1", "a1", "u2-edited", "a2-edited"]
    finally:
        reloaded.close()


def test_branch_to_first_user_message_resets_to_root(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        _append_pair(session, 1)
        target = session._message_ids[0]
        assert session.branch(target) == "u1"
        assert session.tree.leaf_id is None
        assert session.messages == []
        session.append({"role": "user", "content": "u1-edited"})
        assert [m["content"] for m in session.messages] == ["u1-edited"]
        # 新分支和旧分支并列为根，树里有两个 root。
        assert len(session.tree.roots()) == 2
    finally:
        session.close()


def test_branch_unknown_target_raises(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        _append_pair(session, 1)
        try:
            session.branch("missing")
        except ValueError:
            pass
        else:  # pragma: no cover - the assertion above is the test
            raise AssertionError("expected ValueError")
    finally:
        session.close()


def test_compaction_replays_along_the_leaf_path(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        _append_pair(session, 1)
        _append_pair(session, 2)
        a1_id = session._message_ids[1]
        session.compact("summary", 2)
        assert [m["content"] for m in session.messages] == [
            "[历史摘要]\nsummary", "u2", "a2"]
        # 在压缩之前的分支点继续：压缩记录不在新路径上，原消息回来。
        session.branch(a1_id)
        assert [m["content"] for m in session.messages] == ["u1", "a1"]
    finally:
        session.close()


def test_tree_payload_has_branch_and_active_path(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        _append_pair(session, 1)
        _append_pair(session, 2)
        session.branch(session._message_ids[2])
        session.append({"role": "user", "content": "u2-edited"})
        payload = session.tree_payload()
        assert payload["leaf_id"] == session.tree.leaf_id
        assert payload["active_path"] == session.active_path()
        assert len(payload["roots"]) == 1
        root = payload["roots"][0]
        assert root["role"] == "user"
        # u1 有两条子路径：a1→u2... 与 a1→u2-edited。找 a1 的 children。
        a1 = root["children"][0]
        assert a1["role"] == "assistant"
        assert len(a1["children"]) == 2
    finally:
        session.close()


def test_web_history_follows_the_current_leaf(tmp_path):
    session = Session.create(tmp_path, "m")
    _append_pair(session, 1)
    _append_pair(session, 2)
    session.branch(session._message_ids[2])
    session.append({"role": "user", "content": "u2-edited"})
    session.close()

    rows, total = read_messages(tmp_path, None, 0, 0)
    assert total == 3
    assert [row["content"] for row in rows] == ["u1", "a1", "u2-edited"]


def test_branch_summary_is_appended_at_the_branch_point(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        _append_pair(session, 1)
        _append_pair(session, 2)
        old_leaf = session.tree.leaf_id
        # 被放弃的分支 = 从旧 leaf 回溯到目标共同祖先之间的节点。
        assert [node.id for node in session.collect_abandoned(
            session._message_ids[2])] == [old_leaf]
        assert "a2" in session.abandoned_text(session._message_ids[2])

        target = session._message_ids[0]  # u1
        editor = session.branch(target, summary="总结内容", from_id=old_leaf)

        assert editor == "u1"
        assert session.messages[-1] == {
            "role": "user", "content": "[分支摘要]\n总结内容"}
        summary_node = session.tree.get(session.tree.leaf_id)
        assert summary_node is not None
        assert summary_node.kind == "branch_summary"
        assert summary_node.parent_id is None
        # 回到旧分支：摘要不在那条路径上。
        session.branch(old_leaf)
        assert [m["content"] for m in session.messages] == [
            "u1", "a1", "u2", "a2"]
    finally:
        session.close()


def test_branch_summary_survives_reload_and_is_on_the_new_branch(tmp_path):
    session = Session.create(tmp_path, "m")
    _append_pair(session, 1)
    old_leaf = session.tree.leaf_id
    session.branch(session._message_ids[0], summary="旧分支摘要",
                   from_id=old_leaf)
    session.append({"role": "user", "content": "u1-edited"})
    path = session.path
    session.close()

    reloaded = Session.load(path, tmp_path)
    try:
        assert [m["content"] for m in reloaded.messages] == [
            "[分支摘要]\n旧分支摘要", "u1-edited"]
        payload = reloaded.tree_payload()
        kinds = []

        def walk(nodes):
            for node in nodes:
                kinds.append(node["type"])
                walk(node["children"])

        walk(payload["roots"])
        assert "branch_summary" in kinds
    finally:
        reloaded.close()


def test_tree_from_records_ignores_orphans_and_cycles():
    records = [
        {"type": "message", "id": "a", "parent_id": None,
         "message": {"role": "user", "content": "a"}},
        {"type": "message", "id": "b", "parent_id": "missing",
         "message": {"role": "user", "content": "b"}},
        {"type": "branch", "leaf_id": "a"},
        {"type": "branch", "leaf_id": "missing"},
    ]
    tree = SessionTree.from_records(records)
    assert tree.leaf_id == "a"
    assert tree.nodes["b"].parent_id == "missing"
    assert set(tree.roots()) == {"a", "b"}
    assert [node.id for node in tree.active_path()] == ["a"]


def test_tree_payload_marks_tool_only_nodes(tmp_path):
    session = Session.create(tmp_path, "m")
    try:
        session.append({"role": "user", "content": "查一下"})
        session.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }],
        })
        session.append({"role": "tool", "tool_call_id": "c1", "content": "文件内容"})
        session.append({"role": "assistant", "content": "看完了"})
        payload = session.tree_payload()
        nodes = []

        def walk(items):
            for item in items:
                nodes.append(item)
                walk(item["children"])

        walk(payload["roots"])
        assert [node["role"] for node in nodes] == [
            "user", "assistant", "tool", "assistant"]
        assert [node["tool_only"] for node in nodes] == [False, True, True, False]
    finally:
        session.close()
