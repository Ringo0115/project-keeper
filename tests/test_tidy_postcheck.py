# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""tidy 后置硬校验：格式、真实 session 引用、token 余量，以及超限回滚。"""

from __future__ import annotations

import asyncio
import json

from keeper.llm import LLMResponse
from keeper.memory import ARCHIVE_NAMES, FILE_NAMES, atomic_write, memory_path
from keeper.tidy import (
    read_run_record,
    read_snapshot,
    run_tidy_pass,
    validate_tidy_result,
)


def _write(root, name: str, text: str) -> None:
    path = root / "keeper" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text)


def _entry(title: str, entry_id: str, detail: str) -> str:
    return (
        f"- {title}\n"
        f"  <!--mem id:{entry_id} created:2026-01-01 touched:2026-01-01-->\n"
        f"  {detail}\n"
    )


def _decisions(*entries: str) -> str:
    return "# DECISIONS\n\n" + "\n".join(entries)


def _seed(root) -> None:
    _write(
        root,
        FILE_NAMES["decisions"],
        _decisions(_entry("Alpha", "alpha", "a"), _entry("Beta", "beta", "b")),
    )


def _tool_call(name: str, args: dict, call_id: str, content: str = "") -> dict:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        ],
    }


def _final(text: str) -> dict:
    return {"role": "assistant", "content": text}


class FakeLLM:
    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    async def chat(
        self,
        messages,
        tools=None,
        temperature=None,
        *,
        cache=False,
        session_id=None,
        max_tokens=None,
        max_retries=None,
        stream=False,
    ):
        self.calls.append(list(messages))
        return LLMResponse(message=self.responses.pop(0), usage={})


def _run(root, llm):
    return asyncio.run(run_tidy_pass(root, llm, trigger="test", today="2026-11-23"))


def _write_session(root, session_id: str) -> None:
    sessions = root / ".agent" / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    records = [
        {"type": "meta", "version": 1, "session_id": session_id,
         "created_at": "2026-11-23T10:00:00"},
        {"type": "message", "ts": 0,
         "message": {"role": "assistant", "content": "已完成"}},
    ]
    (sessions / f"{session_id}.jsonl").write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in records) + "\n",
        encoding="utf-8",
    )


def _valid_archive_writes() -> tuple[str, str]:
    live_after = _decisions(_entry("Alpha", "alpha", "a"))
    archive_after = (
        "# DECISIONS_ARCHIVE\n\n## Superseded\n\n"
        + _entry("Beta", "beta", "b")
    )
    return live_after, archive_after


def test_postcheck_invalid_format_retries_once_then_succeeds(tmp_path) -> None:
    _seed(tmp_path)
    live_after, archive_after = _valid_archive_writes()
    invalid_live = (
        "# DECISIONS\n\n"
        "游离的顶层文本，不是条目。\n"
        + _entry("Alpha", "alpha", "a")
    )
    llm = FakeLLM([
        # 第一次：写出非法格式，后置校验退回重修。
        _tool_call(
            "memory_write",
            {"path": "DECISIONS.md", "content": invalid_live},
            "c1",
        ),
        _final("done"),
        # 第二次：修正后通过。
        _tool_call(
            "memory_write",
            {"path": "DECISIONS.md", "content": live_after},
            "c2",
        ),
        _tool_call(
            "memory_write",
            {"path": "DECISIONS_ARCHIVE.md", "content": archive_after},
            "c3",
        ),
        _final("done"),
    ])

    report = _run(tmp_path, llm)

    assert report.outcome == "edited"
    assert report.calls == 5
    assert report.tool_calls == 3
    feedback = "\n".join(
        str(message.get("content", ""))
        for message in llm.calls[2]
        if message.get("role") == "user"
    )
    assert "后置校验未通过" in feedback
    assert "非条目顶层行" in feedback
    live = memory_path(tmp_path, FILE_NAMES["decisions"]).read_text(encoding="utf-8")
    archive = memory_path(tmp_path, ARCHIVE_NAMES["decisions"]).read_text(
        encoding="utf-8"
    )
    assert "- Alpha" in live and "游离的顶层文本" not in live
    assert "- Beta" in archive
    record = read_run_record(tmp_path)
    assert record is not None and record["outcome"] == "edited"


def test_postcheck_rolls_back_backup_after_retry_limit(tmp_path) -> None:
    _seed(tmp_path)
    original = {
        name: memory_path(tmp_path, name).read_bytes()
        for name in (
            FILE_NAMES["decisions"],
            ARCHIVE_NAMES["decisions"],
            FILE_NAMES["index"],
        )
        if memory_path(tmp_path, name).is_file()
    }
    invalid_live = (
        "# DECISIONS\n\n"
        "又一次非法顶层文本。\n"
        + _entry("Alpha", "alpha", "a")
    )
    responses = []
    for attempt in range(2):
        responses.extend([
            _tool_call(
                "memory_write",
                {"path": "DECISIONS.md", "content": invalid_live},
                f"write-{attempt}",
            ),
            _final("done"),
        ])
    report = _run(tmp_path, FakeLLM(responses))

    assert report.outcome == "failed"
    assert "post-check failed" in report.error
    assert "非条目顶层行" in report.error
    assert report.calls == 4
    assert report.tool_calls == 2
    assert report.backup_dir is not None
    for name, data in original.items():
        assert memory_path(tmp_path, name).read_bytes() == data
    record = read_run_record(tmp_path)
    assert record is not None
    assert record["outcome"] == "failed"
    assert "post-check failed" in record["error"]


def test_postcheck_rejects_fabricated_session_citation(tmp_path) -> None:
    _seed(tmp_path)
    _write_session(tmp_path, "s1")
    live_after, archive_after = _valid_archive_writes()
    responses = []
    for attempt in range(2):
        responses.extend([
            _tool_call(
                "memory_write",
                {"path": "DECISIONS.md", "content": live_after},
                f"live-{attempt}",
                content="依据 session:fake 归档 Beta。",
            ),
            _tool_call(
                "memory_write",
                {"path": "DECISIONS_ARCHIVE.md", "content": archive_after},
                f"archive-{attempt}",
            ),
            _final("完成"),
        ])
    report = _run(tmp_path, FakeLLM(responses))

    assert report.outcome == "failed"
    assert "引用了不存在的 session:fake" in report.error
    assert report.evidence_sessions == ["s1"]
    assert report.cited_sessions == []
    live = memory_path(tmp_path, FILE_NAMES["decisions"]).read_text(encoding="utf-8")
    assert "- Beta" in live


def test_postcheck_accepts_real_session_citation(tmp_path) -> None:
    _seed(tmp_path)
    _write_session(tmp_path, "s1")
    live_after, archive_after = _valid_archive_writes()
    llm = FakeLLM([
        _tool_call(
            "memory_write",
            {"path": "DECISIONS.md", "content": live_after},
            "c1",
            content="依据 session:s1.jsonl 归档 Beta。",
        ),
        _tool_call(
            "memory_write",
            {"path": "DECISIONS_ARCHIVE.md", "content": archive_after},
            "c2",
        ),
        _final("完成"),
    ])

    report = _run(tmp_path, llm)

    assert report.outcome == "edited"
    assert report.cited_sessions == ["s1"]
    assert report.calls == 3


def test_validate_tidy_result_token_margin_allows_small_merge_rejects_growth(
    tmp_path,
) -> None:
    _seed(tmp_path)
    before = read_snapshot(tmp_path)

    # 合并补一句澄清：轻微增长在余量内。
    _write(
        tmp_path,
        FILE_NAMES["decisions"],
        _decisions(
            _entry("Alpha", "alpha", "a（合并时补一句澄清）"),
            _entry("Beta", "beta", "b"),
        ),
    )
    assert validate_tidy_result(
        tmp_path, before, evidence_ids=[], assistant_texts=["done"]
    ) == []

    # 大量新增事实：超出合并余量，必须拦下。
    growth = _decisions(
        _entry("Alpha", "alpha", "a"),
        _entry("Beta", "beta", "b"),
        *[
            _entry(f"新事实 {index}", f"new-{index}", "这是一条不允许新增的事实细节" * 3)
            for index in range(30)
        ],
    )
    _write(tmp_path, FILE_NAMES["decisions"], growth)
    issues = validate_tidy_result(
        tmp_path, before, evidence_ids=[], assistant_texts=["done"]
    )
    assert any("token 增长超出合并余量" in issue for issue in issues)
