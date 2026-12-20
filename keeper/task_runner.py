# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M3 编排：选 session → 修 dangling tool_call → 落盘 running → 跑一次 attempt。

这里不写死 CLI 细节：prepare_task_run / run_task_once 都可以注入 FakeLLM、
Registry、Approver，便于测试。session 的生命周期由调用方关闭。
"""

from __future__ import annotations

import asyncio
import mimetypes
from dataclasses import dataclass, replace
from pathlib import Path
from typing import AsyncGenerator, Callable, Iterator

from keeper.approval import Approver
from keeper.config import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_KEEP_TOKENS,
    DEFAULT_RESERVE_TOKENS,
)
from keeper.context import WorkerBrief
from keeper.dispatch import DEFAULT_TIMEOUT, CompletionRecord, dispatch_one
from keeper.events import Event, FinalAnswer, TaskEvent, ToolResultEvent
from keeper.loop import AgentLoop, ChatLLM
from keeper.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from keeper.prompts import TaskContext
from keeper.projects import Project, is_scratch_root, project_for_root
from keeper.session import (
    SESSIONS_DIR,
    SESSION_TITLE_MAX_CHARS,
    Session,
    read_session_meta,
)
from keeper.tasks import Task, TaskStore, TaskStoreError
from keeper.tools.fs import ListDirTool, ReadFileTool, SearchTool
from keeper.tools.glob import GlobTool
from keeper.tools.registry import Registry
from keeper.tools.tasks import BlockTaskTool, CompleteTaskTool
from keeper.verification import (
    build_fix_prompt,
    evaluate_task_verification,
)


class TaskRunError(RuntimeError):
    """任务无法运行或启动前失败；CLI 直接展示给用户。"""


@dataclass
class PreparedTaskRun:
    store: TaskStore
    task_id: str
    root: Path
    session: Session
    attempt_number: int
    message: str
    resumed: bool
    repaired: int = 0


def _human_size(size: int) -> str:
    """Same units/labels as the chat composer's ``humanSize``."""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    return f"{size / (1024 * 1024 * 1024):.1f} GB"


def _attached_files_block(file_refs: list[str], root: Path) -> str:
    """Render queued attachments the way chat does: ``- path (mime, size)``.

    Refs are workspace-relative paths written by the queue composer. When a
    file no longer exists (or its type cannot be guessed) fall back to the
    bare path line, so the agent at least knows what was attached.
    """
    if not file_refs:
        return ""
    lines = ["<attached_files>"]
    for ref in file_refs:
        path = Path(ref)
        candidate = path if path.is_absolute() else root / path
        mime = mimetypes.guess_type(str(candidate))[0]
        try:
            size = candidate.stat().st_size if candidate.is_file() else None
        except OSError:
            size = None
        if mime and size is not None:
            lines.append(f"- {ref} ({mime}, {_human_size(size)})")
        else:
            lines.append(f"- {ref}")
    lines.append("</attached_files>")
    return "\n".join(lines) + "\n\n"


def _worktree_root_from_meta(root: Path, meta: object) -> Path:
    """从会话 meta 的 worktree 记录解析实际工作目录；不可用时回落 root。"""
    resolved = Path(root).resolve()
    if isinstance(meta, dict):
        worktree = meta.get("worktree")
    else:
        worktree = None
    path = worktree.get("path") if isinstance(worktree, dict) else None
    if isinstance(path, str) and path:
        try:
            candidate = Path(path).resolve()
        except OSError:
            candidate = None
        if candidate is not None and candidate.is_dir():
            return candidate
    return resolved


def session_working_root(root: Path, session: Session | None) -> Path:
    """会话级 git worktree 下返回 worktree 路径，否则项目根。"""
    if session is None:
        return Path(root).resolve()
    return _worktree_root_from_meta(
        root, {"worktree": getattr(session, "worktree", None)}
    )


def _working_root_for_session_file(root: Path, session_path: Path | None) -> Path:
    if session_path is None:
        return Path(root).resolve()
    try:
        meta = read_session_meta(Path(session_path))
    except Exception:
        return Path(root).resolve()
    return _worktree_root_from_meta(root, meta)


def _task_session_name(title: str) -> str:
    """队列会话的侧栏名：任务标题，按会话自动标题的同一上限截断。

    侧栏会先显示一个「队列任务」chip，再显示这个名字；不把它拼进
    ``[task …]`` 前缀，任务卡本身已经是入口。
    """
    text = " ".join(title.split())
    if len(text) <= SESSION_TITLE_MAX_CHARS:
        return text
    head = text[:SESSION_TITLE_MAX_CHARS]
    cut = head.rfind(" ")
    if cut > 0:
        head = head[:cut]
    return head.rstrip() + "…"


def prepare_task_run(
    store: TaskStore,
    task_id: str,
    root: Path,
    model: str,
) -> PreparedTaskRun:
    """按顺序：解析 session → 修 dangling tool_call → start_attempt → 返回。

    - 无历史 session_id：新建 session；排队期间被 kill 等于还没开始，仍是 queued。
    - 有历史但文件丢失：queued → blocked（启动前失败），不产生假 attempt。
    - 有历史且存在：精确加载该 session，不用“最近 session”。
    """
    root = Path(root).resolve()
    task = store.get(task_id)
    if task is None:
        raise TaskRunError(f"任务不存在: {task_id}")
    if task.status != "queued":
        raise TaskRunError(
            f"任务 {task.id} 当前状态为 {task.status}，只有 queued 可以运行"
        )
    running = store.running()
    if running is not None:
        raise TaskRunError(
            f"已有 running 任务 {running.id}；同一项目同时只能有一个"
        )

    session_id = task.last_session_id
    resumed = session_id is not None
    if session_id is None:
        session = Session.create(
            root,
            model,
            origin="queue",
            name=_task_session_name(task.title),
        )
    else:
        path = root / SESSIONS_DIR / f"{session_id}.jsonl"
        if not path.exists():
            reason = f"session 文件丢失: {path}"
            store.block_before_start(task.id, reason)
            raise TaskRunError(reason)
        session = Session.load(path, root)
        # 旧任务会话没有来源/名字：续跑时补上，侧栏才能认出它是队列任务。
        session.set_origin("queue")
        if session.name is None:
            session.set_name(_task_session_name(task.title))

    try:
        repaired = session.repair_dangling_tool_calls()
        store.start_attempt(task.id, session.session_id)
    except Exception:
        session.close()
        raise

    # start_attempt 在锁内重载了队列，旧对象已过期；attempt_number 要用新对象数。
    task = store.get(task.id) or task

    message = f"[task {task.id}] {task.title}"
    if resumed:
        message += (
            "\n上一个 attempt 没有显式完成，继续该任务；"
            "完成时必须调用 complete_task。"
        )
    attached = _attached_files_block(task.file_refs, root)
    if attached:
        message = f"{attached}{message}"

    return PreparedTaskRun(
        store=store,
        task_id=task.id,
        root=root,
        session=session,
        attempt_number=len(task.attempts),
        message=message,
        resumed=resumed,
        repaired=repaired,
    )


def _async_events(events: AsyncGenerator[Event, None]) -> Iterator[Event]:
    """把异步事件流桥接给同步 CLI：逐条驱动，拿到事件立刻交给调用方。

    非交互入口（``render`` 的消费者）仍是同步函数。每条事件用同一个临时
    事件循环驱动 ``__anext__``，事件一到就 yield，所以打印与审批的时序和
    改造前一致（审批 ``_confirm`` 仍在本线程读键盘）。结束时取消未完成的
    task 并关闭循环——等价 ``asyncio.run`` 的生命周期，只是拆成逐步执行。
    """
    loop = asyncio.new_event_loop()
    try:
        while True:
            try:
                event = loop.run_until_complete(events.__anext__())
            except StopAsyncIteration:
                return
            yield event
    finally:
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            try:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            except Exception:
                pass
        try:
            loop.run_until_complete(events.aclose())
        except Exception:
            pass
        loop.close()


def run_task_once(
    prepared: PreparedTaskRun,
    *,
    llm: ChatLLM,
    registry: Registry,
    approver: Approver | None,
    max_steps: int = 30,
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
    reserve_tokens: int = DEFAULT_RESERVE_TOKENS,
    keep_tokens: int = DEFAULT_KEEP_TOKENS,
) -> Iterator[Event]:
    """跑一次 attempt，并在 loop 正常结束后按结束方式收尾。

    - 显式 complete / block：工具执行时已落盘，这里只补 TaskEvent。
    - 纯文本 final answer：attempt=incomplete，任务回 queued（不挪位置）。
    - LLM 错误 / max_steps / 异常 / Ctrl+C：不收尾，保持 running 等下次恢复。
    """
    store = prepared.store
    task = store.get(prepared.task_id)
    if task is None:
        raise TaskRunError(f"任务不存在: {prepared.task_id}")

    tools = [registry.get(name) for name in registry.names()]
    # 管理者自己跑完时也留下日志路径，供下一次交接引用（只引用，不复制）。
    transcript = str(prepared.session.path)
    project = project_for_root(prepared.root)
    working_root = session_working_root(prepared.root, prepared.session)
    tools.extend(
        [
            CompleteTaskTool(
                store,
                task.id,
                transcript=transcript,
                project=project,
                working_root=working_root,
                permission_mode=permission_mode,
            ),
            BlockTaskTool(store, task.id, transcript=transcript),
        ]
    )
    run_registry = Registry(tools)  # type: ignore[arg-type]
    loop = AgentLoop(
        llm=llm,
        registry=run_registry,
        session=prepared.session,
        root=prepared.root,
        max_steps=max_steps,
        approver=approver,
        permission_mode=permission_mode,
        context_window=context_window,
        reserve_tokens=reserve_tokens,
        keep_tokens=keep_tokens,
        # Quick Tasks: global preferences in, project memory out.
        include_project_memory=not is_scratch_root(prepared.root),
        task=TaskContext(
            id=task.id,
            title=task.title,
            attempt_number=prepared.attempt_number,
            session_id=prepared.session.session_id,
        ),
        working_root=working_root,
    )

    yield TaskEvent(
        action="start",
        task_id=task.id,
        status="running",
        detail=(
            f"attempt #{prepared.attempt_number} · "
            f"session={prepared.session.session_id}"
        ),
    )

    final_answer = False
    for event in _async_events(loop.run(prepared.message)):
        yield event
        if isinstance(event, FinalAnswer):
            final_answer = True
        elif isinstance(event, ToolResultEvent) and event.ok:
            if event.name == "complete_task":
                yield TaskEvent(
                    action="complete",
                    task_id=task.id,
                    status="done",
                    detail=f"attempt #{prepared.attempt_number} 显式完成",
                )
            elif event.name == "block_task":
                current = store.get(task.id)
                reason = current.block_reason if current else ""
                yield TaskEvent(
                    action="block",
                    task_id=task.id,
                    status="blocked",
                    detail=reason or "",
                )

    if final_answer:
        current = store.get(task.id)
        if current is not None and current.status == "running":
            store.mark_incomplete(task.id)
            yield TaskEvent(
                action="incomplete",
                task_id=task.id,
                status="queued",
                detail=(
                    f"attempt #{prepared.attempt_number} 未显式完成；"
                    "任务回到 queued"
                ),
            )
    else:
        current = store.get(task.id)
        if current is not None and current.status == "running":
            yield TaskEvent(
                action="left-open",
                task_id=task.id,
                status="running",
                detail=(
                    f"attempt #{prepared.attempt_number} 保持打开；"
                    "下次启动会标记 interrupted"
                ),
            )


# ---------------------------------------------------------------------------
# M6 R7/R8：队列项交给 worker 执行与交接
# ---------------------------------------------------------------------------


def _completed_records(task: Task) -> list[CompletionRecord]:
    """把已结束的 attempt 转成完成记录；transcript 只引用路径，不复制内容。

    管理者自己跑完的 attempt 没有 worker，记录为 manager，便于下一轮知道
    上一轮是谁、为什么阻塞。
    """
    records: list[CompletionRecord] = []
    for attempt in task.attempts:
        if attempt.ended_at is None or not attempt.result:
            continue
        records.append(
            CompletionRecord(
                worker=attempt.worker or "manager",
                result=attempt.result,
                summary=attempt.summary or "",
                reply="",
                transcript=attempt.transcript,
                started_at=attempt.started_at,
                ended_at=attempt.ended_at,
            )
        )
    return records


def _since_for_worker(task: Task, worker_slug: str) -> str | None:
    """recap 起点：同一 worker 续跑只看增量，换 worker 或首次则给整段。

    R5 的原意是「新 worker 首次给整段，之后只补上次派发之后」；since 描述
    的是该 worker 上次拿到上下文的时间，不是上次 attempt 的结束时间。
    """
    if not task.attempts:
        return None
    last = task.attempts[-1]
    if last.ended_at and last.worker == worker_slug:
        return last.ended_at
    return None


def _finish_from_record(
    store: TaskStore, task_id: str, record: CompletionRecord, session_id: str | None = None
) -> None:
    """沿用 R4 的完成判定，只决定队列状态；不新增判定规则。

    session_id 必须显式传下去：收尾在锁内重载队列，锁外挂着的旧 attempt
    对象已经过期，靠它补 session_id 会被重载冲掉。
    """
    if record.result == "done":
        store.complete(task_id, summary=record.summary, transcript=record.transcript,
                       session_id=session_id)
    elif record.result == "blocked":
        store.block(task_id, record.summary, transcript=record.transcript,
                    session_id=session_id)
    else:
        store.fail(
            task_id,
            record.summary,
            result=record.result,
            transcript=record.transcript,
            session_id=session_id,
        )


def _previous_session_path(task: Task, root: Path) -> Path | None:
    """上一次 attempt 的会话文件；没有可用文件时返回 None（退回最新会话）。

    优先按 attempt.session_id 解析；外部 CLI 的 transcript 可能落在别的
    目录，只有确实位于本项目 sessions/ 下才采用。任何异常都当作没有。
    """
    sessions = Path(root).resolve() / SESSIONS_DIR
    for attempt in reversed(task.attempts):
        candidates: list[Path] = []
        if attempt.session_id:
            candidates.append(sessions / f"{attempt.session_id}.jsonl")
        if attempt.transcript:
            candidates.append(Path(attempt.transcript))
        for candidate in candidates:
            try:
                path = candidate.resolve()
                if path.parent == sessions and path.is_file():
                    return path
            except (OSError, ValueError):
                continue
    return None


def run_manager_verdict(
    project: Project,
    store: TaskStore,
    task_id: str,
    record: CompletionRecord,
    *,
    llm: ChatLLM,
    approver: Approver | None,
    model: str,
    max_steps: int = 30,
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
    reserve_tokens: int = DEFAULT_RESERVE_TOKENS,
    keep_tokens: int = DEFAULT_KEEP_TOKENS,
) -> Iterator[Event]:
    """``review_before_advance``：worker 跑完后由管理者复核并给出终态。

    对应 Orbital `on_worker_terminal` 的「把判定留给管理者唤醒回合」：worker
    的终态不直接落成 done/blocked，管理者在新会话里读完成记录，再调用
    ``complete_task`` / ``block_task``。复核失败或没有给判定时 fail-closed
    成 blocked，避免任务永远停在 running。
    """
    task = store.get(task_id)
    if task is None:
        raise TaskRunError(f"任务不存在: {task_id}")
    root = Path(project.root).resolve()
    working_root = _working_root_for_session_file(
        root, _previous_session_path(task, root)
    )
    session = Session.create(root, model)
    tools = [
        ReadFileTool(root),
        ListDirTool(root),
        SearchTool(root),
        GlobTool(root),
        CompleteTaskTool(
            store,
            task.id,
            transcript=record.transcript,
            project=project,
            working_root=working_root,
            permission_mode=permission_mode,
        ),
        BlockTaskTool(store, task.id, transcript=record.transcript),
    ]
    loop = AgentLoop(
        llm=llm,
        registry=Registry(tools),
        session=session,
        root=root,
        max_steps=max_steps,
        approver=approver,
        permission_mode=permission_mode,
        context_window=context_window,
        reserve_tokens=reserve_tokens,
        keep_tokens=keep_tokens,
        include_project_memory=not is_scratch_root(root),
        task=TaskContext(
            id=task.id,
            title=task.title,
            attempt_number=len(task.attempts),
            session_id=session.session_id,
        ),
    )
    prompt = (
        f"[review] 任务 {task.id}「{task.title}」已由 worker "
        f"{record.worker} 执行完毕。\n"
        f"worker 结果：{record.result}\n"
        f"摘要：{record.summary or '(空)'}\n"
        f"回复：{record.reply or '(空)'}\n"
        f"日志：{record.transcript or '(无)'}\n\n"
        "请复核这次执行。任务确实完成时调用 complete_task；没有完成或需要"
        "人工处理时调用 block_task 并写清原因。不要重复执行 worker 已经"
        "完成的工作。"
    )

    error: Exception | None = None
    try:
        for event in _async_events(loop.run(prompt)):
            yield event
    except Exception as exc:  # 复核回合自身失败也要收尾
        error = exc
    finally:
        try:
            session.close()
        except Exception:
            pass

    current = store.get(task_id)
    if current is not None and current.status == "running":
        reason = (
            f"review_before_advance: 管理者复核失败（{type(error).__name__}: {error}）"
            if error is not None
            else "review_before_advance: 管理者复核未给出 complete_task / block_task"
        )
        try:
            store.block(task_id, reason, transcript=record.transcript)
        except TaskStoreError:
            pass
        yield TaskEvent(
            action="block", task_id=task_id, status="blocked", detail=reason
        )
    if error is not None:
        raise TaskRunError(f"管理者复核失败: {error}") from error


def _append_note(summary: str, note: str) -> str:
    summary = (summary or "").rstrip()
    if not note:
        return summary
    if not summary:
        return note
    if note in summary:
        return summary
    return f"{summary}；{note}"


def _verify_worker_completion(
    project: Project,
    store: TaskStore,
    task_id: str,
    record: CompletionRecord,
    worker_slug: str,
    brief: WorkerBrief,
    *,
    approver: Approver | None,
    llm: ChatLLM | None,
    max_steps: int,
    timeout: float,
    completed: list[CompletionRecord],
    since: str | None,
    session_path: Path | None,
    permission_mode: PermissionMode,
    working_root: Path,
) -> tuple[CompletionRecord, bool]:
    """外部 worker 完成后的验收 + 失败重派闭环。

    返回 ``(record, blocked_by_verification)``。验收失败时递增
    ``Task.verify_failures``（跨进程持久化），并把干净的失败输出拼进
    下一次派发的上下文前缀；超过 ``verify_max_retries`` 或配置错误时
    返回 blocked 记录。重复派发复用第一次派发的审批（派发即审批）。
    """
    if not getattr(project, "verify_commands", ()) or record.result != "done":
        return record, False

    current = record
    while True:
        decision = evaluate_task_verification(
            project,
            store,
            task_id,
            working_root=working_root,
            permission_mode=permission_mode,
        )
        if decision.action == "pass":
            return current, False
        if decision.action == "skip":
            if decision.note:
                current = replace(
                    current,
                    summary=_append_note(current.summary, decision.note),
                )
            return current, False
        if decision.action == "block":
            reason = decision.block_reason or decision.message
            return (
                replace(current, result="blocked", summary=reason),
                True,
            )

        assert decision.outcome is not None
        fix_prompt = build_fix_prompt(
            task_prompt=brief.task,
            acceptance_criteria=(),
            failure_number=decision.failure_number,
            max_retries=decision.max_retries,
            outcome=decision.outcome,
            closing_note=(
                "注意：只修复上面报告的问题，修好后停止；不要修改 .agent/ 目录。"
            ),
        )
        current = dispatch_one(
            project,
            brief,
            worker_slug,
            approver,
            llm=llm,
            max_steps=max_steps,
            timeout=timeout,
            completed=completed,
            since=since,
            session_path=session_path,
            context_prefix=fix_prompt,
            skip_approval=True,
        )
        if current.result != "done":
            return current, False


def run_task_worker(
    project: Project,
    store: TaskStore,
    task_id: str,
    worker_slug: str,
    *,
    retry: bool,
    approver: Approver | None,
    llm: ChatLLM | None = None,
    max_steps: int = 30,
    timeout: float = DEFAULT_TIMEOUT,
    review: bool = False,
    verdict: Callable[[CompletionRecord], None] | None = None,
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
) -> CompletionRecord:
    """把一条队列项交给指定 worker，在新会话里跑一次并记录 attempt。

    - retry=False：queued → running（`keeper task run` 的指派执行）。
    - retry=True：blocked → running（`keeper task retry`），可换 worker。
    - 交接上下文：共享记忆 + recap（上次尝试之后）+ 日志路径 + 此前完成记录。
    - worker 结果按 R4 判定写入 attempt；done 才算完成，其余都回 blocked。
    """
    task = store.get(task_id)
    if task is None:
        raise TaskRunError(f"任务不存在: {task_id}")
    completed = _completed_records(task)
    since = _since_for_worker(task, worker_slug)
    session_path = _previous_session_path(task, project.root)
    if retry:
        attempt = store.retry_attempt(task_id, worker=worker_slug)
    else:
        attempt = store.start_attempt(task_id, None, worker=worker_slug)

    brief = WorkerBrief(label=f"task {task.id}", task=task.title)
    working_root = _working_root_for_session_file(
        Path(project.root), session_path
    )
    record = dispatch_one(
        project,
        brief,
        worker_slug,
        approver,
        llm=llm,
        max_steps=max_steps,
        timeout=timeout,
        completed=completed,
        since=since,
        session_path=session_path,
    )
    record, blocked_by_verification = _verify_worker_completion(
        project,
        store,
        task_id,
        record,
        worker_slug,
        brief,
        approver=approver,
        llm=llm,
        max_steps=max_steps,
        timeout=timeout,
        completed=completed,
        since=since,
        session_path=session_path,
        permission_mode=permission_mode,
        working_root=working_root,
    )
    resolved_session = attempt.session_id
    if resolved_session is None and record.transcript:
        candidate = Path(record.transcript)
        if candidate.parent == Path(project.root).resolve() / SESSIONS_DIR:
            resolved_session = candidate.stem
    if blocked_by_verification:
        # 验收重试耗尽 / 配置错误：直接转人工，不再让管理者复核改写终态。
        _finish_from_record(store, task_id, record, session_id=resolved_session)
        return record
    if review:
        if verdict is None:
            raise TaskRunError(
                "review_before_advance 需要管理者复核回调；任务保持 running"
            )
        # Orbital parity: the worker's terminal outcome does NOT settle the
        # item; the manager reviews the record and calls complete/block.
        verdict(record)
    else:
        _finish_from_record(store, task_id, record, session_id=resolved_session)
    return record
