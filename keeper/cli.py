# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""CLI 入口：解析参数、渲染事件、交互模式、M3 任务子命令。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:
    from keeper.llm import ChatClient
    from keeper.loop import AgentLoop

from keeper import __version__
from keeper import worktrees
from keeper.approval import StdioApprover, SyncApproverAdapter
from keeper.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
    allows_outside_workspace,
    extra_writable_roots,
)
from keeper.config import Config, load_config
from keeper.events import (
    ApprovalRequest,
    ApprovalResult,
    AssistantText,
    CompactionDone,
    CompactionFailed,
    CompactionStart,
    ErrorEvent,
    Event,
    FinalAnswer,
    SessionStart,
    StepStart,
    Stop,
    TaskEvent,
    ToolCallEvent,
    ToolResultEvent,
)
from keeper.locate_answer import LocateAnswerError, parse_locate_answer
from keeper.projects import (
    UNSET,
    RegistryError,
    current_project,
    keeper_home,
    load_registry,
    register_project,
    set_project,
    use_project,
)
from keeper.prompts import manager_system_prompt
from keeper.sub_agent_config import SubAgentConfigError, SubAgentConfigStore
from keeper.workers import WorkerError, default_workers, roster_for
from keeper.session import SESSIONS_DIR, Session
from keeper.task_runner import (
    TaskRunError,
    prepare_task_run,
    run_task_once,
    run_task_worker,
    session_working_root,
)
from keeper.tasks import Task, TaskStore, TaskStoreError
from keeper.tidy import (
    check_due,
    format_check,
    read_run_record,
    run_record_round_sync,
    run_tidy_sync,
)
from keeper.tools.checkpoint import RequestCheckpointTool
from keeper.tools.dispatch import manager_dispatch_tools
from keeper.tools.edit import EditTool
from keeper.tools.fs import ListDirTool, ReadFileTool, SearchTool, WriteFileTool
from keeper.tools.glob import GlobTool
from keeper.tools.memory import UpdateMemoryTool
from keeper.tools.registry import Registry
from keeper.tools.sessions import ListSessionsTool, ReadSessionTool
from keeper.tools.shell import ShellTool


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _short(text: str, limit: int) -> str:
    text = text.replace("\r", "").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(events: Iterable[Event]) -> None:
    for event in events:
        if isinstance(event, SessionStart):
            tag = " (resumed)" if event.resumed else ""
            print(f"keeper {__version__} · model={event.model} · session={event.session_id}{tag}")
            print(f"session file: {event.path}\n")
        elif isinstance(event, StepStart):
            print(f"[step {event.step}]", file=sys.stderr)
        elif isinstance(event, ToolCallEvent):
            args = json.dumps(event.args, ensure_ascii=False)
            print(f"  -> {event.name} {_short(args, 160)}", file=sys.stderr)
        elif isinstance(event, ToolResultEvent):
            mark = "ok" if event.ok else "ERR"
            first = event.output.splitlines()[0] if event.output else ""
            print(f"  <- {mark} {_short(first, 110)} ({event.duration_ms}ms)", file=sys.stderr)
        elif isinstance(event, ApprovalRequest):
            print(f"\n[approval] {event.summary}", file=sys.stderr)
            for line in event.detail.splitlines():
                print(f"    {line}", file=sys.stderr)
        elif isinstance(event, ApprovalResult):
            state = "approved" if event.approved else "denied"
            reason = f" ({event.reason})" if event.reason else ""
            print(f"[approval] {state}{reason}", file=sys.stderr)
        elif isinstance(event, AssistantText):
            if event.text.strip():
                print(event.text)
                print()
        elif isinstance(event, FinalAnswer):
            print(event.text if event.text.strip() else "(模型没有输出文本)")
        elif isinstance(event, ErrorEvent):
            print(f"error: {event.message}", file=sys.stderr)
        elif isinstance(event, Stop):
            print(f"[stopped: {event.reason}]", file=sys.stderr)
        elif isinstance(event, CompactionStart):
            print(
                f"[compaction] start · {event.tokens_before} tokens · "
                f"cut={event.cut_index}",
                file=sys.stderr,
            )
        elif isinstance(event, CompactionDone):
            suffix = " · degraded" if event.degraded else ""
            print(
                f"[compaction] done · {event.tokens_before} -> "
                f"{event.tokens_after} tokens{suffix}",
                file=sys.stderr,
            )
        elif isinstance(event, CompactionFailed):
            detail = event.error or event.reason
            print(f"[compaction] failed: {_short(detail, 160)}", file=sys.stderr)
        elif isinstance(event, TaskEvent):
            line = f"[task] {event.action} {event.task_id} status={event.status}"
            if event.detail:
                line += f" · {event.detail}"
            print(line, file=sys.stderr)


async def render_async(events) -> bool:
    """Render events; return True when the turn ended with an ErrorEvent.

    One-shot callers use this to exit non-zero, so a cloud Worker does not
    mistake a failed LLM call for a successful no-op task.
    """

    had_error = False
    async for event in events:
        if isinstance(event, ErrorEvent):
            had_error = True
        render([event])
    return had_error


def _close_llm(llm: ChatClient) -> None:
    """Close an async client at a synchronous CLI boundary.

    Async SDK clients (notably Anthropic's httpx transport) bind their
    connections to the event loop that created them. ``asyncio.run`` above
    has already closed that loop, so closing the client in a fresh loop can
    raise ``RuntimeError: Event loop is closed`` after a successful turn.
    There is nothing left to release at that point and the process is about
    to exit; letting the error escape would turn a successful run into a
    non-zero exit (and a cloud task into a false failure).
    """
    try:
        asyncio.run(llm.close())
    except RuntimeError as exc:
        if "Event loop is closed" not in str(exc):
            raise


def _resolve_root(explicit: Path | None) -> Path:
    """--root 优先；否则已选项目根目录；再否则当前目录。

    显式 --root 与已选项目不同时只提示，不静默改写：数据仍只写入实际
    使用的根目录。注册表损坏时回退当前目录并提示，不覆盖原文件。
    """
    if explicit is not None:
        root = explicit.expanduser().resolve()
        try:
            selected = current_project()
        except RegistryError:
            selected = None
        if selected is not None and selected.root != root:
            print(
                f"note: --root {root} 覆盖已选项目 {selected.id}"
                f"（{selected.root}）；数据只写入 --root",
                file=sys.stderr,
            )
        return root

    try:
        selected = current_project()
    except RegistryError as exc:
        cwd = Path.cwd().resolve()
        print(
            f"warning: {exc}；回退到当前目录 {cwd}",
            file=sys.stderr,
        )
        return cwd
    if selected is not None:
        return selected.root
    return Path.cwd().resolve()


def _build_registry(
    root: Path,
    permission_mode: PermissionMode | None = None,
    read_roots: tuple[Path, ...] | list[Path] = (),
    *,
    current_session_id: str | Callable[[], str | None] | None = None,
    working_root: Path | None = None,
    extra_tools: Iterable[Any] = (),
) -> Registry:
    root = Path(root).resolve()
    # 会话级 worktree：文件 / shell 工具以 working_root 为工作目录；项目记忆、
    # 任务与会话工具仍然以项目根（root）为准。
    work = Path(working_root).resolve() if working_root is not None else root
    mode = permission_mode or DEFAULT_PERMISSION_MODE
    allow_outside = allows_outside_workspace(mode)
    extra_roots = extra_writable_roots(mode)
    # Quick Tasks cross-project scope: read-only roots are passed only to
    # read tools. Write tools keep the workspace-write boundary, so scope can
    # never widen writes. (Shell still runs inside its whitelist and cwd; the
    # file tools are the enforced read boundary.)
    read_extra = (*extra_roots, *read_roots)
    # A worktree session still reads the project folder (chat uploads land
    # there, and the project's memory files live there); writes stay in the
    # worktree.
    if work != root:
        read_extra = (*read_extra, root)
    # Per-project MCP connectors: cached tool metadata only (no network here);
    # the call itself opens a session when the model invokes the tool.
    from keeper.mcp_connectors import tools_for_root

    tools = [
        ReadFileTool(work, allow_outside=allow_outside, extra_roots=read_extra),
        ListDirTool(work, allow_outside=allow_outside, extra_roots=read_extra),
        WriteFileTool(work, allow_outside=allow_outside, extra_roots=extra_roots),
        SearchTool(work, allow_outside=allow_outside, extra_roots=read_extra),
        GlobTool(work, allow_outside=allow_outside, extra_roots=read_extra),
        EditTool(work, allow_outside=allow_outside, extra_roots=extra_roots),
        # 项目记忆 / 任务 / 会话列表都在项目根，不在 worktree 里。
        UpdateMemoryTool(root),
        RequestCheckpointTool(root),
        ShellTool(work, permission_mode=mode),
        *tools_for_root(root),
    ]
    # 跨会话检索：只有知道“当前会话是谁”时才注册，避免把调用者自己也搜进来
    # 的默认语义落空。没有会话上下文的调用方（例如纯文件工具测试）不传，
    # 工具集保持原样。
    if current_session_id is not None:
        tools.extend([
            ListSessionsTool(root, current_session_id=current_session_id),
            ReadSessionTool(root),
        ])
    # 调用方注入的上下文专用工具（例如 Web 管理者的子会话派发工具）。
    tools.extend(extra_tools)
    return Registry(tools)


def _manager_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="keeper manager", description="项目管理 agent（M6）")
    parser.add_argument("message", nargs="*", help="给管理者的任务；省略则进入交互模式")
    parser.add_argument("--root", type=Path, default=None, help="项目根目录；默认已选项目，否则当前目录")
    parser.add_argument("--model", help="覆盖模型名")
    parser.add_argument("--max-steps", type=int, help="单次运行最大步数")
    parser.add_argument("--no-tidy", action="store_true", help="本次运行不自动记录/整理记忆")
    args = parser.parse_args(argv)
    root = _resolve_root(args.root)
    try:
        registry_data = load_registry()
    except RegistryError as exc:
        print(f"error: 无法读取项目注册表：{exc}", file=sys.stderr)
        return 2
    project = next((p for p in registry_data.projects.values() if p.root.resolve() == root), None)
    if project is None:
        print(f"error: 管理者需要已注册项目；请先运行 keeper project register {root}", file=sys.stderr)
        return 2
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2
    config = load_config(model=args.model, max_steps=args.max_steps, root=root)
    if not config.api_key:
        print(_api_key_error(root), file=sys.stderr)
        return 2
    session = Session.create(root, config.model)
    llm = _make_llm(config)
    input_pause = threading.Event()
    keyboard_lock = threading.Lock()
    approver = StdioApprover(
        timeout=config.approval_timeout,
        input_pause=input_pause,
        keyboard_lock=keyboard_lock,
    )
    allow_outside = allows_outside_workspace(config.permission_mode)
    extra_roots = extra_writable_roots(config.permission_mode)
    from keeper.mcp_connectors import tools_for_root as _mcp_tools

    tools = [ReadFileTool(root, allow_outside=allow_outside, extra_roots=extra_roots),
             ListDirTool(root, allow_outside=allow_outside, extra_roots=extra_roots),
             WriteFileTool(root, allow_outside=allow_outside, extra_roots=extra_roots),
             SearchTool(root, allow_outside=allow_outside, extra_roots=extra_roots),
             GlobTool(root, allow_outside=allow_outside, extra_roots=extra_roots),
             EditTool(root, allow_outside=allow_outside, extra_roots=extra_roots),
             UpdateMemoryTool(root), RequestCheckpointTool(root),
             ShellTool(root, permission_mode=config.permission_mode),
             *_mcp_tools(root),
             *manager_dispatch_tools(
                 project,
                 SyncApproverAdapter(approver),
                 llm=llm,
                 max_steps=config.max_steps,
             )]
    from keeper.loop import AgentLoop

    loop = AgentLoop(llm=llm, registry=Registry(tools), session=session, root=root,
                     max_steps=config.max_steps, approver=approver,
                     permission_mode=config.permission_mode,
                     context_window=config.context_window, reserve_tokens=config.reserve_tokens,
                     keep_tokens=config.keep_tokens,
                     system_override=manager_system_prompt(root, project, roster_for(project), config.context_window))
    try:
        if args.message:
            had_error = asyncio.run(render_async(loop.run(" ".join(args.message))))
            if had_error:
                return 1
            _maybe_auto_tidy(root, config, llm, "manager", no_tidy=args.no_tidy,
                             session_id=session.session_id)
            return 0
        render([SessionStart(session_id=session.session_id, path=str(session.path), model=config.model)])
        rc, clean_exit = asyncio.run(
            _repl(loop, session, input_pause, keyboard_lock)
        )
        if clean_exit:
            _maybe_auto_tidy(root, config, llm, "manager", no_tidy=args.no_tidy,
                             session_id=session.session_id)
        return rc
    except KeyboardInterrupt:
        print("\ninterrupted; session saved.", file=sys.stderr)
        return 130
    finally:
        _close_llm(llm)
        session.close()


def _open_session(
    args: argparse.Namespace, root: Path, model: str
) -> tuple[Session, bool]:
    if args.session:
        path = args.session.expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.exists():
            raise FileNotFoundError(path)
        return Session.load(path, root), True

    if args.resume:
        latest = Session.latest(root)
        if latest is None:
            raise FileNotFoundError(root / ".agent" / "sessions")
        return Session.load(latest, root), True

    return Session.create(root, model), False


async def _read_keys(
    loop: AgentLoop,
    idle_lines: asyncio.Queue,
    state: dict,
    input_pause: threading.Event,
    keyboard_lock: threading.Lock,
) -> None:
    """Windows TTY reader; poll without blocking the loop or using input()."""
    import msvcrt

    chars: list[str] = []
    skip_extended = False
    while True:
        if input_pause.is_set() or not keyboard_lock.acquire(blocking=False):
            await asyncio.sleep(0.03)
            continue
        char = None
        try:
            if not input_pause.is_set() and msvcrt.kbhit():
                char = msvcrt.getwch()
                if char in ("\x00", "\xe0"):
                    skip_extended = True
                    char = None
        finally:
            keyboard_lock.release()
        if char is None:
            await asyncio.sleep(0.03)
            continue
        if skip_extended:
            skip_extended = False
            continue
        if char in ("\r", "\n"):
            print()
            line = "".join(chars)
            chars.clear()
            # Windows msvcrt 对两个提交键返回不同字符：普通回车是 '\r'，
            # Ctrl+Enter 是 '\n'。语义照 pi（interactive-mode.ts:3500-3512,
            # 4679-4688）：运行中回车 = steering（插进本轮），Ctrl+Enter =
            # follow-up（排队等本轮结束）。空闲时两者都只是提交任务行。
            follow_up = char == "\n"
            if state["running"]:
                text = line.strip()
                if text:
                    queue = (
                        loop.follow_up_queue if follow_up else loop.steering_queue
                    )
                    queue.enqueue(text)
            else:
                await idle_lines.put(line)
            continue
        if char == "\x08":
            if chars:
                chars.pop()
                print("\b \b", end="", flush=True)
            continue
        if char == "\x03":
            chars.clear()
            run_task = state.get("run_task")
            if run_task is not None and not run_task.done():
                run_task.cancel()
            else:
                await idle_lines.put(KeyboardInterrupt)
            continue
        if char == "\x1a":
            chars.clear()
            await idle_lines.put(EOFError)
            continue
        chars.append(char)
        print(char, end="", flush=True)


async def _repl(
    loop: AgentLoop,
    session: Session,
    input_pause: threading.Event,
    keyboard_lock: threading.Lock,
) -> tuple[int, bool]:
    """交互模式；返回 ``(exit_code, clean_exit)``。

    只有 ``/exit``、``/quit`` 或 EOF 算 clean_exit；输入提示处 Ctrl+C
    不算，调用方据此决定是否在会话结束后自动整理记忆。
    """
    print("输入任务，/exit 退出，/session 查看会话文件。\n")
    idle_lines: asyncio.Queue = asyncio.Queue()
    state = {"running": False, "run_task": None}
    reader = asyncio.create_task(
        _read_keys(loop, idle_lines, state, input_pause, keyboard_lock)
    )
    try:
        while True:
            print("> ", end="", flush=True)
            value = await idle_lines.get()
            if value is EOFError:
                return 0, True
            if value is KeyboardInterrupt:
                print()
                return 0, False
            text = value.strip()

            if not text:
                continue
            if text in ("/exit", "/quit"):
                return 0, True
            if text == "/session":
                print(session.path)
                continue
            if text.startswith("/"):
                print("未知命令。可用：/exit, /session")
                continue

            try:
                state["running"] = True
                run_task = asyncio.create_task(render_async(loop.run(text)))
                state["run_task"] = run_task
                await run_task
            except asyncio.CancelledError:
                print(
                    "\ninterrupted; 可以继续输入下一个任务。",
                    file=sys.stderr,
                )
            finally:
                state["run_task"] = None
                state["running"] = False
    finally:
        reader.cancel()
        try:
            await reader
        except asyncio.CancelledError:
            pass


# ---------------------------------------------------------------------------
# M3 任务队列
# ---------------------------------------------------------------------------


def _load_store(root: Path) -> TaskStore | None:
    try:
        return TaskStore.load(root)
    except TaskStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None


def _load_recovered_store(root: Path) -> TaskStore | None:
    """add / list / run / --resume 共用：加载后先恢复一次，只提示真的变化。"""
    store = _load_store(root)
    if store is None:
        return None
    render(_task_events(store.recover()))
    return store


def _task_events(changes: Iterable) -> list[TaskEvent]:
    return [
        TaskEvent(
            action=change.action,
            task_id=change.task_id,
            status=change.status,
            detail=change.detail,
        )
        for change in changes
    ]


def create_client(*args: Any, **kwargs: Any) -> ChatClient:
    """惰性代理：避免顶层导入 keeper.llm（模块级仍可被测试 monkeypatch）。"""
    from keeper.llm import create_client as _create_client

    return _create_client(*args, **kwargs)


def _make_llm(config: Config) -> ChatClient:
    # A keyless local endpoint (Ollama, LM Studio) is a valid custom card;
    # the SDKs still want a non-empty string, so send a conventional dummy.
    # The provider answers 401 if it really wanted a key, which is a clearer
    # failure than the client refusing to construct.
    client = create_client(
        provider=config.provider,
        base_url=config.base_url,
        api_key=config.api_key or "not-needed",
        model=config.model,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        cache_retention=config.cache_retention,
        prompt_cache_key_mode=config.prompt_cache_key_mode,
        supports_long_cache_retention=config.supports_long_cache_retention,
        cache_control_format=config.cache_control_format,
        supports_cache_control_on_tools=config.supports_cache_control_on_tools,
        supports_explicit_prompt_cache_mode=(
            config.supports_explicit_prompt_cache_mode
        ),
        session_affinity_format=config.session_affinity_format,
        reasoning_effort=config.reasoning_effort,
    )
    # Cost probe attribution: compaction usage events need the provider/model
    # that actually served the call. Dynamic attribute; fake/test clients and
    # any client with __slots__ simply stay unattributed.
    try:
        client.cost_meta = {
            "provider_id": config.provider_id or config.provider,
            "provider": config.provider,
            "model": config.model,
            "card_id": config.card_id,
        }
    except AttributeError:
        pass
    return client


def _api_key_error(root: Path | None = None) -> str:
    env_path = (Path(root).expanduser() if root is not None else Path.cwd()) / ".env"
    return (
        "error: 没有找到 API key。\n"
        f"请在项目根目录的 .env 文件（{env_path}，参考 .env.example）中设置 "
        "KEEPER_API_KEY，或设置环境变量 KEEPER_API_KEY / DEEPSEEK_API_KEY；"
        "也可以在 Web 界面「设置 → 模型服务 → 添加模型服务」添加凭据卡。"
    )


def _print_task_list(store: TaskStore) -> None:
    if not store.tasks:
        print("(no tasks)")
        return
    for task in store.tasks:
        last = task.latest_outcome or "-"
        line = (
            f"{task.id}  {task.status:<7}  attempts={len(task.attempts)}  "
            f"last={last}  {task.title}"
        )
        if task.block_reason:
            line += f"  · blocked: {_short(task.block_reason, 160)}"
        if task.worker:
            line += f"  · worker={task.worker}"
        print(line)


def _execute_task(
    root: Path,
    store: TaskStore,
    task: Task,
    config: Config,
    *,
    no_tidy: bool = False,
) -> int:
    try:
        prepared = prepare_task_run(store, task.id, root, config.model)
    except (TaskRunError, TaskStoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    llm: ChatClient | None = None
    try:
        llm = _make_llm(config)
        if prepared.repaired:
            print(
                f"note: 修复了 {prepared.repaired} 个中断的工具调用（已写入会话）",
                file=sys.stderr,
            )
        start = SessionStart(
            session_id=prepared.session.session_id,
            path=str(prepared.session.path),
            resumed=prepared.resumed,
            model=config.model,
        )
        events = chain(
            [start],
            run_task_once(
                prepared,
                llm=llm,
                registry=_build_registry(
                    root, config.permission_mode,
                    current_session_id=prepared.session.session_id,
                    working_root=session_working_root(root, prepared.session)),
                approver=StdioApprover(timeout=config.approval_timeout),
                max_steps=config.max_steps,
                permission_mode=config.permission_mode,
                context_window=config.context_window,
                reserve_tokens=config.reserve_tokens,
                keep_tokens=config.keep_tokens,
            ),
        )
        try:
            render(events)
        except KeyboardInterrupt:
            print(
                "\ninterrupted; attempt 保持打开，下次启动会标记 interrupted。",
                file=sys.stderr,
            )
            return 130
        _maybe_auto_tidy(
            root,
            config,
            llm,
            "task",
            no_tidy=no_tidy,
            session_id=prepared.session.session_id,
        )
        return 0
    finally:
        if llm is not None:
            _close_llm(llm)
        prepared.session.close()


def _registered_project(root: Path):
    """按根目录找已注册项目；注册表损坏时提示并返回 None。"""
    try:
        registry_data = load_registry()
    except RegistryError as exc:
        print(f"warning: 无法读取项目注册表：{exc}", file=sys.stderr)
        return None
    resolved = Path(root).resolve()
    return next(
        (p for p in registry_data.projects.values() if p.root.resolve() == resolved),
        None,
    )


def _worker_specs(root: Path):
    """项目启用的 worker；未注册项目退到默认名册。"""
    project = _registered_project(root)
    if project is not None:
        return roster_for(project)
    return list(default_workers())


def _resolve_worker_slug(root: Path, slug: str) -> str:
    """校验 worker 名册；非法值抛 WorkerError，调用方明确报错。"""
    available = {spec.slug for spec in _worker_specs(root)}
    if slug not in available:
        raise WorkerError(
            f"未知或未启用的 worker: {slug!r}；可用: {', '.join(sorted(available))}"
        )
    return slug


def _execute_task_worker(
    root: Path,
    store: TaskStore,
    task: Task,
    config: Config,
    worker_slug: str,
    *,
    retry: bool,
    no_tidy: bool = False,
) -> int:
    """把队列项交给 worker：指派执行或阻塞后重试。"""
    project = _registered_project(root)
    if project is None:
        print(
            "error: worker 派发需要已注册项目；"
            f"请先运行 keeper project register {root}",
            file=sys.stderr,
        )
        return 2
    try:
        specs = {spec.slug: spec for spec in roster_for(project)}
    except WorkerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    spec = specs.get(worker_slug)
    if spec is None:
        print(
            f"error: worker {worker_slug!r} 不在项目 {project.id} 启用的名册里；"
            f"可用: {', '.join(sorted(specs))}",
            file=sys.stderr,
        )
        return 2

    llm: ChatClient | None = None
    try:
        if spec.kind == "built-in":
            if not config.api_key:
                print(_api_key_error(root), file=sys.stderr)
                return 2
            llm = _make_llm(config)
        record = run_task_worker(
            project,
            store,
            task.id,
            worker_slug,
            retry=retry,
            approver=StdioApprover(timeout=config.approval_timeout),
            llm=llm,
            max_steps=config.max_steps,
            permission_mode=config.permission_mode,
        )
        print(
            f"task {task.id} · worker={record.worker} · result={record.result}"
        )
        print(f"summary: {_short(record.summary, 300)}")
        if record.transcript:
            print(f"transcript: {record.transcript}")
        if _tidy_enabled(config, no_tidy):
            record_llm = llm
            own_llm = False
            if record_llm is None and config.api_key:
                record_llm = _make_llm(config)
                own_llm = True
            if record_llm is not None:
                _maybe_auto_tidy(root, config, record_llm, "task-worker",
                                 no_tidy=no_tidy, session_id=None)
                if own_llm:
                    _close_llm(record_llm)
            else:
                print("[memory] record warning: no API key for memory record round", file=sys.stderr)
        return 0
    except (TaskRunError, TaskStoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if llm is not None:
            _close_llm(llm)


def _task_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="keeper task", description="持久任务队列（M3）")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root",
        type=Path,
        default=None,
        help="项目根目录；默认已选项目，否则当前目录",
    )
    common.add_argument("--model", help="覆盖模型名")
    common.add_argument("--max-steps", type=int, help="单个任务的最大步数")

    sub = parser.add_subparsers(dest="command", required=True)
    add_parser = sub.add_parser("add", parents=[common], help="入队一个任务")
    add_parser.add_argument("title", nargs="+", help="任务标题")
    add_parser.add_argument("--worker", help="指派 worker（须在项目名册里）")
    sub.add_parser("list", parents=[common], help="列出任务")
    run_parser = sub.add_parser("run", parents=[common], help="运行队首或指定任务")
    run_parser.add_argument("id", nargs="?", help="任务 id；省略则跑队首 queued 任务")
    run_parser.add_argument(
        "--no-tidy",
        action="store_true",
        help="本次 attempt 结束后不自动整理项目记忆",
    )
    retry_parser = sub.add_parser(
        "retry", parents=[common], help="重跑阻塞或失败的任务，可换 worker"
    )
    retry_parser.add_argument("id", help="任务 id")
    retry_parser.add_argument("--worker", help="换一个 worker；省略则沿用原指派")
    retry_parser.add_argument("--no-tidy", action="store_true",
                              help="本次 attempt 结束后不自动记录/整理项目记忆")

    args = parser.parse_args(argv)

    root = _resolve_root(args.root)
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2

    store = _load_recovered_store(root)
    if store is None:
        return 2

    if args.command == "add":
        worker = None
        if args.worker:
            try:
                worker = _resolve_worker_slug(root, args.worker.strip())
            except WorkerError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
        try:
            task = store.add(" ".join(args.title), worker=worker)
        except TaskStoreError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        render(
            [
                TaskEvent(
                    action="add",
                    task_id=task.id,
                    status=task.status,
                    detail=task.title,
                )
            ]
        )
        print(task.id)
        return 0

    if args.command == "list":
        _print_task_list(store)
        return 0

    if args.command == "retry":
        task = store.get(args.id)
        if task is None:
            print(f"error: 任务不存在: {args.id}", file=sys.stderr)
            return 2
        if task.status != "blocked":
            print(
                f"error: 任务 {task.id} 当前状态为 {task.status}；"
                "只有 blocked（阻塞或失败）可以重试",
                file=sys.stderr,
            )
            return 2
        worker_slug = args.worker.strip() if args.worker else task.worker
        if worker_slug is None:
            project = _registered_project(root)
            if project is None:
                print(
                    "error: 需要 --worker，或先注册项目以使用 default_worker",
                    file=sys.stderr,
                )
                return 2
            worker_slug = project.default_worker
        try:
            worker_slug = _resolve_worker_slug(root, worker_slug)
        except WorkerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        config = load_config(
            model=args.model, max_steps=args.max_steps, root=root
        )
        return _execute_task_worker(
            root, store, task, config, worker_slug, retry=True,
            no_tidy=args.no_tidy,
        )

    # run
    config = load_config(model=args.model, max_steps=args.max_steps, root=root)
    no_tidy = args.no_tidy

    if args.id:
        task = store.get(args.id)
        if task is None:
            print(f"error: 任务不存在: {args.id}", file=sys.stderr)
            return 2
    else:
        task = store.next_queued()
        if task is None:
            print("error: 没有 queued 任务", file=sys.stderr)
            return 1

    if task.status != "queued":
        print(
            f"error: 任务 {task.id} 当前状态为 {task.status}，只有 queued 可以运行",
            file=sys.stderr,
        )
        return 2

    if task.worker:
        return _execute_task_worker(
            root, store, task, config, task.worker, retry=False,
            no_tidy=args.no_tidy,
        )

    if not config.api_key:
        print(_api_key_error(root), file=sys.stderr)
        return 2

    _startup_tidy_hint(
        root, _tidy_enabled(config, no_tidy), config.context_window
    )
    return _execute_task(root, store, task, config, no_tidy=no_tidy)


# ---------------------------------------------------------------------------
# M6 R1 项目注册表
# ---------------------------------------------------------------------------


def _pinned_target_arg(value: str | None) -> str | None:
    """CLI 显式开关：空串 / manager 表示 Manager；其他值原样返回 worker slug。"""
    if value is None:
        return None
    text = value.strip()
    if not text or text.lower() in ("manager", "off", "none"):
        return None
    return text


def _project_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="keeper project", description="项目注册表与项目选择（M6 R1）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add_parser = sub.add_parser("register", help="注册一个项目工作区")
    add_parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        default=Path.cwd(),
        help="项目根目录，默认当前目录",
    )
    add_parser.add_argument("--id", dest="project_id", help="项目 id，默认由目录名生成")
    add_parser.add_argument("--name", help="显示名，默认用 id")
    add_parser.add_argument(
        "--worker", action="append", dest="workers", help="启用的 worker，可重复"
    )
    add_parser.add_argument("--default-worker", help="默认 worker")
    add_parser.add_argument("--routing-rules", default="", help="项目级路由规则")
    add_parser.add_argument(
        "--pinned-target",
        help="新会话默认直连的 worker slug；manager 表示走管理者（显式开关）",
    )
    add_parser.add_argument(
        "--manager-default",
        action="store_true",
        help="新项目默认走管理者，不自动直连已安装的强 Agent",
    )

    sub.add_parser("list", help="列出已注册项目")
    show_parser = sub.add_parser("show", help="查看一个项目")
    show_parser.add_argument("id")
    set_parser = sub.add_parser("set", help="修改路由规则或名册")
    set_parser.add_argument("id")
    set_parser.add_argument(
        "--routing-rules", default=None, help="项目级路由规则（strip 后存）"
    )
    set_parser.add_argument(
        "--worker", action="append", dest="workers", help="启用的 worker，可重复"
    )
    set_parser.add_argument("--default-worker", default=None, help="默认 worker")
    set_parser.add_argument(
        "--pinned-target",
        default=None,
        help="默认直连 worker slug；manager 清除 pin 回到管理者",
    )
    set_parser.add_argument(
        "--verify-command",
        action="append",
        dest="verify_command",
        metavar="JSON_ARGV",
        help=(
            '验收命令 argv（JSON 字符串数组，可重复），例如 '
            '\'["python","-m","pytest","-q"]\''
        ),
    )
    set_parser.add_argument(
        "--verify-commands",
        default=None,
        metavar="JSON",
        help="一次性设置全部验收命令（JSON 数组的数组）",
    )
    set_parser.add_argument(
        "--clear-verify-commands",
        action="store_true",
        help="清空项目的验收命令",
    )
    set_parser.add_argument(
        "--verify-max-retries", type=int, default=None, help="验收失败自动修复轮数"
    )
    set_parser.add_argument(
        "--verify-timeout-seconds", type=int, default=None, help="单条验收命令超时（秒）"
    )
    set_parser.add_argument(
        "--verify-deadline-seconds", type=int, default=None, help="整轮验收总预算（秒）"
    )
    use_parser = sub.add_parser("use", help="选择当前项目")
    use_parser.add_argument("id")

    args = parser.parse_args(argv)
    try:
        if args.command == "register":
            pinned = _pinned_target_arg(args.pinned_target)
            if (
                not args.manager_default
                and args.pinned_target is None
            ):
                from keeper.web.sub_agent_setup import default_direct_target

                pinned = default_direct_target()
            if pinned is not None:
                from keeper.web.sub_agent_setup import is_cli_slug

                if not is_cli_slug(pinned):
                    raise RegistryError(
                        f"未知的 pinned target: {pinned!r}；已安装外部 worker: "
                        "claude-code, codex, pi，或 manager"
                    )
            workers = tuple(args.workers) if args.workers else None
            if pinned is not None:
                base = workers or ("built-in",)
                if pinned not in base:
                    base = (*base, pinned)
                workers = base
            project = register_project(
                args.path,
                project_id=args.project_id,
                name=args.name,
                workers=workers,
                default_worker=args.default_worker,
                sub_agent_deployment_instructions=args.routing_rules,
                default_pinned_target=pinned,
            )
            print(
                f"registered {project.id}  {project.name}  {project.root}"
                f"  pinned={project.default_pinned_target or 'manager'}"
            )
            return 0

        if args.command == "list":
            registry = load_registry()
            if not registry.projects:
                print("(no projects)")
                return 0
            for pid in sorted(registry.projects):
                project = registry.projects[pid]
                mark = "*" if registry.current == pid else " "
                print(
                    f"{mark} {project.id}  {project.name}  {project.root}"
                    f"  workers={','.join(project.workers)}"
                    f"  default={project.default_worker}"
                )
            return 0

        if args.command == "show":
            project = load_registry().projects.get(args.id)
            if project is None:
                raise RegistryError(f"未注册的项目: {args.id}")
            print(f"id: {project.id}")
            print(f"name: {project.name}")
            print(f"root: {project.root}")
            print(f"workers: {', '.join(project.workers)}")
            print(f"default_worker: {project.default_worker}")
            print(
                "default_pinned_target: "
                f"{project.default_pinned_target or 'manager'}"
            )
            print(f"routing rules: {project.sub_agent_deployment_instructions}")
            print(
                "verify_commands: "
                + json.dumps(
                    [list(command) for command in project.verify_commands],
                    ensure_ascii=False,
                )
            )
            print(f"verify_max_retries: {project.verify_max_retries}")
            print(f"verify_timeout_seconds: {project.verify_timeout_seconds}")
            print(f"verify_deadline_seconds: {project.verify_deadline_seconds}")
            return 0

        if args.command == "set":
            pin = UNSET
            if args.pinned_target is not None:
                pin = _pinned_target_arg(args.pinned_target)
                if pin is not None:
                    from keeper.web.sub_agent_setup import is_cli_slug

                    if not is_cli_slug(pin):
                        raise RegistryError(
                            f"未知的 pinned target: {pin!r}；可用: "
                            "claude-code, codex, pi, manager"
                        )
            verify_commands = None
            if args.verify_commands is not None and args.verify_command:
                raise RegistryError(
                    "--verify-commands 与 --verify-command 不能同时使用"
                )
            if args.clear_verify_commands:
                if args.verify_command or args.verify_commands is not None:
                    raise RegistryError(
                        "--clear-verify-commands 不能与验收命令参数同时使用"
                    )
                verify_commands = ()
            elif args.verify_commands is not None:
                try:
                    parsed = json.loads(args.verify_commands)
                except json.JSONDecodeError as exc:
                    raise RegistryError(
                        f"--verify-commands 不是合法 JSON: {exc}"
                    ) from exc
                if not isinstance(parsed, list):
                    raise RegistryError(
                        "--verify-commands 必须是 JSON 数组的数组"
                    )
                verify_commands = parsed
            elif args.verify_command:
                parsed_commands: list[list[str]] = []
                for raw in args.verify_command:
                    try:
                        value = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        raise RegistryError(
                            f"--verify-command 需要 JSON 字符串数组: {raw!r} ({exc})"
                        ) from exc
                    if not isinstance(value, list):
                        raise RegistryError(
                            f"--verify-command 需要 JSON 字符串数组: {raw!r}"
                        )
                    parsed_commands.append(value)
                verify_commands = parsed_commands
            project = set_project(
                args.id,
                sub_agent_deployment_instructions=args.routing_rules,
                workers=tuple(args.workers) if args.workers is not None else None,
                default_worker=args.default_worker,
                default_pinned_target=pin,
                verify_commands=verify_commands,
                verify_max_retries=args.verify_max_retries,
                verify_timeout_seconds=args.verify_timeout_seconds,
                verify_deadline_seconds=args.verify_deadline_seconds,
            )
            print(f"updated {project.id}")
            return 0

        project = use_project(args.id)
        print(f"current project: {project.id}  {project.root}")
        return 0
    except RegistryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


# ---------------------------------------------------------------------------
# per-agent 配置（照搬 keeper sub_agent_config_store）
# ---------------------------------------------------------------------------


def _sub_agent_store() -> SubAgentConfigStore:
    """keeper 侧存储位置：``keeper_home()/sub_agent_config.json``。"""
    return SubAgentConfigStore(str(keeper_home() / "sub_agent_config.json"))


def _request_to_params(args: argparse.Namespace) -> dict[str, str]:
    """照搬 upstream api/routes/settings.py 的 _request_to_params：None 跳过。

    keeper 从 HTTP body 取值，这里从命令行参数取值；字段映射保持一致。
    """
    raw = {
        "model": args.model,
        "effort": args.effort,
        "permission-mode": args.permission_mode,
        "approval-mode": args.approval_mode,
    }
    return {k: v for k, v in raw.items() if v is not None}


def _agent_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="keeper agent", description="per-agent 配置（参数覆盖 / 可执行文件位置）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出已持久化的 agent 参数")
    config_parser = sub.add_parser(
        "config", help="设置或查看一个 agent 的 CLI 参数（不带参数时为查看）"
    )
    config_parser.add_argument("slug")
    config_parser.add_argument("--model", default=None)
    config_parser.add_argument("--effort", default=None)
    config_parser.add_argument("--permission-mode", default=None)
    config_parser.add_argument("--approval-mode", default=None)

    set_parser = sub.add_parser(
        "set-override", help="保存用户指定的 agent 可执行文件位置（locate 覆盖）"
    )
    set_parser.add_argument("slug")
    set_parser.add_argument(
        "--answer", default="", help="agent 对 locate 提示的回答，或可执行文件路径"
    )

    clear_parser = sub.add_parser(
        "clear-override", help="清除 locate 覆盖（参数保持不变）"
    )
    clear_parser.add_argument("slug")

    args = parser.parse_args(argv)
    store = _sub_agent_store()
    try:
        if args.command == "list":
            print(json.dumps(store.all(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "config":
            params = _request_to_params(args)
            if params:
                # 照搬 settings.py:put_sub_agent_config：store.set 负责校验与持久化。
                cleaned = store.set(args.slug, params)
                print(json.dumps(
                    {"slug": args.slug, "config": cleaned}, ensure_ascii=False
                ))
                return 0
            payload = {
                "slug": args.slug,
                "config": store.get(args.slug),
                "schema": store.schema_for(args.slug),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if args.command == "set-override":
            # 照搬 settings.py:1510-1532（put_sub_agent_locate）：
            # 解析 answer → set_override(binary, path_prepend, env=names)。
            parsed = parse_locate_answer(args.answer)
            cleaned = store.set_override(
                args.slug,
                binary=parsed.command,
                path_prepend=list(parsed.path_prepend),
                env={name: "" for name in parsed.env_names},
            )
            print(json.dumps(
                {"slug": args.slug, "override": cleaned}, ensure_ascii=False
            ))
            return 0

        # 照搬 settings.py:1534-1537（delete_sub_agent_locate）：只清 locate。
        store.clear_override(args.slug)
        print(json.dumps(
            {"slug": args.slug, "override": None}, ensure_ascii=False
        ))
        return 0
    except (SubAgentConfigError, LocateAnswerError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


# ---------------------------------------------------------------------------
# M5 记忆治理
# ---------------------------------------------------------------------------


def _worktree_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="keeper worktree", description="会话级 git worktree")
    sub = parser.add_subparsers(dest="action", required=True)
    restore = sub.add_parser(
        "restore", help="丢弃会话的 worktree，会话回到项目目录")
    restore.add_argument("--session", help="会话 id；默认最近一个会话")
    restore.add_argument("--root", type=Path, default=None, help="项目根目录")
    args = parser.parse_args(argv)

    root = _resolve_root(args.root)
    sessions = Path(root) / SESSIONS_DIR
    session_id = args.session
    if not session_id:
        try:
            files = sorted(
                sessions.glob("*.jsonl"),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            files = []
        if not files:
            print("error: no session found", file=sys.stderr)
            return 2
        session_id = files[0].stem
    path = sessions / f"{session_id}.jsonl"
    if not path.is_file():
        print(f"error: session not found: {session_id}", file=sys.stderr)
        return 2

    from keeper import services

    try:
        services.restore_session_worktree(root, session_id)
    except services.ServiceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return (
            1
            if exc.code in {"no_worktree", "in_use", "discard_failed"}
            else 2
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"restored session {session_id} to the project folder")
    return 0


def _mcp_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="keeper mcp", description="keeper 标准 MCP Server（stdio / Streamable HTTP）"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="项目根目录；默认已选项目，否则当前目录",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="传输方式：stdio（默认）或仅绑定 127.0.0.1 的 streamable-http",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="streamable-http 监听端口（默认 8765）",
    )
    args = parser.parse_args(argv)
    root = _resolve_root(args.root)
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2
    try:
        from keeper import mcp_server

        if args.transport == "stdio":
            mcp_server.run_stdio(root)
        else:
            mcp_server.run_streamable_http(
                root,
                port=(
                    args.port
                    if args.port is not None
                    else mcp_server.DEFAULT_HTTP_PORT
                ),
            )
        return 0
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _proposal_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="keeper proposal", description="审批外部 Agent 的待处理提议"
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root",
        type=Path,
        default=None,
        help="项目根目录；默认已选项目，否则当前目录",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    list_parser = sub.add_parser("list", parents=[common], help="列出提议")
    list_parser.add_argument(
        "--status",
        choices=["pending", "approved", "rejected", "failed"],
        help="按状态过滤",
    )
    show_parser = sub.add_parser("show", parents=[common], help="查看一条提议（JSON）")
    show_parser.add_argument("id", help="提议 id")
    approve_parser = sub.add_parser(
        "approve", parents=[common], help="批准并执行一条 pending 提议"
    )
    approve_parser.add_argument("id", help="提议 id")
    reject_parser = sub.add_parser(
        "reject", parents=[common], help="拒绝一条 pending 提议"
    )
    reject_parser.add_argument("id", help="提议 id")
    reject_parser.add_argument("--reason", default="", help="拒绝原因")

    args = parser.parse_args(argv)
    root = _resolve_root(args.root)
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2
    from keeper import services

    try:
        if args.command == "list":
            items = services.list_proposals(root, status=args.status)
            if not items:
                print("no proposals")
                return 0
            for item in items:
                print(
                    f"{item['id']}\t{item['status']}\t{item['kind']}\t"
                    f"{item.get('summary', '')}"
                )
            return 0
        if args.command == "show":
            print(json.dumps(
                services.get_proposal(root, args.id),
                ensure_ascii=False,
                indent=2,
                default=str,
            ))
            return 0
        if args.command == "approve":
            proposal = services.approve_proposal(root, args.id)
            print(f"approved {proposal['id']}: {proposal['kind']}")
            if proposal.get("result") is not None:
                print(json.dumps(
                    proposal["result"], ensure_ascii=False, indent=2, default=str
                ))
            return 0
        if args.command == "reject":
            proposal = services.reject_proposal(root, args.id, reason=args.reason)
            print(f"rejected {proposal['id']}")
            return 0
    except services.ServiceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 2


def _memory_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="keeper memory", description="项目记忆治理（M5）"
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root",
        type=Path,
        default=None,
        help="项目根目录；默认已选项目，否则当前目录",
    )
    common.add_argument("--model", help="覆盖模型名")

    sub = parser.add_subparsers(dest="command", required=True)
    tidy_parser = sub.add_parser(
        "tidy", parents=[common], help="整理记忆（force，跳 due 闸门）"
    )
    tidy_parser.add_argument(
        "--check",
        action="store_true",
        help="只读查看 due / 预算 / 上次报告，不整理",
    )
    args = parser.parse_args(argv)
    root = _resolve_root(args.root)
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2

    config = load_config(model=args.model, root=root)
    context_window = config.context_window

    if args.check:
        try:
            decision = check_due(root, context_window=context_window)
            report = read_run_record(root)
        except Exception as exc:
            print(
                f"error: cannot check memory: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 2
        print(format_check(root, decision, report, context_window))
        return 0

    if not config.api_key:
        print(_api_key_error(root), file=sys.stderr)
        return 2

    llm = _make_llm(config)
    try:
        report = run_tidy_sync(
            root, llm, force=True, trigger="manual", context_window=context_window
        )
    except Exception as exc:
        print(
            f"error: tidy failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 2
    finally:
        _close_llm(llm)

    print(report.text())
    if report.error:
        print(f"error: {report.error}", file=sys.stderr)
    if report.outcome == "failed":
        return 2
    if report.outcome == "locked":
        print("[memory] tidy lock busy; retry later", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------------------
# 自动整理（M5.0 切片 5）
# ---------------------------------------------------------------------------


def _tidy_enabled(config: Config, no_tidy: bool) -> bool:
    return config.memory_auto and not no_tidy


def _startup_tidy_hint(
    root: Path, enabled: bool, context_window: int | None = None
) -> None:
    """启动时的廉价 due 检查：只读、只提示，不同步整理、不调用 LLM。"""
    if not enabled:
        return
    try:
        decision = check_due(root, context_window=context_window)
    except Exception:
        return
    if decision.due:
        print(f"[memory] tidy due: {decision.reason_text()}", file=sys.stderr)


def _maybe_auto_tidy(
    root: Path,
    config: Config,
    llm: ChatClient,
    trigger: str,
    *,
    no_tidy: bool = False,
    session_id: str | None = None,
) -> None:
    """会话 / attempt 正常结束后先同步记录，再按 due 闸门整理。

    跨 CLI 的“整理不抢占其它会话”仍没有可靠的低成本准入机制，所以这里
    保持同步：只在本进程的 CLI 边界跑，不拉起后台进程。
    """
    if not _tidy_enabled(config, no_tidy):
        return
    try:
        record = run_record_round_sync(
            root, llm, trigger=trigger, session_id=session_id
        )
        if record.outcome == "locked":
            print("[memory] record skipped: tidy lock busy", file=sys.stderr)
        elif record.outcome == "failed":
            print(f"[memory] record warning: {record.error or 'failed'}", file=sys.stderr)
        else:
            print(f"[memory] record {record.outcome}", file=sys.stderr)
        report = run_tidy_sync(
            root,
            llm,
            force=False,
            trigger=trigger,
            session_id=session_id,
            context_window=config.context_window,
        )
    except Exception as exc:
        print(
            f"[memory] tidy warning: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return

    if report.outcome == "skipped":
        return
    if report.outcome in {"failed", "locked"}:
        detail = report.error or report.reason or "unknown error"
        print(f"[memory] tidy warning: {detail}", file=sys.stderr)
        return
    print(f"[memory] {report.text()}", file=sys.stderr)


# ---------------------------------------------------------------------------
# 聊天入口（M0–M2 行为保持不变）
# ---------------------------------------------------------------------------


def _chat_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="keeper", description="项目级持久化 Agent（M2）")
    parser.add_argument("task", nargs="*", help="要执行的任务；省略则进入交互模式")
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="项目根目录；默认已选项目，否则当前目录",
    )
    parser.add_argument("--resume", action="store_true", help="续跑这个项目最近一次会话")
    parser.add_argument("--session", type=Path, help="加载指定会话文件")
    parser.add_argument("--model", help="覆盖模型名")
    parser.add_argument("--max-steps", type=int, help="单个任务的最大步数")
    parser.add_argument(
        "--no-tidy",
        action="store_true",
        help="本次会话结束后不自动整理项目记忆",
    )
    parser.add_argument(
        "--permission-mode",
        choices=[mode.value for mode in PermissionMode],
        default=None,
        help=(
            "权限模式：read-only 只读 / workspace-write 项目内写（默认）"
            " / full-access 全盘免审批"
        ),
    )
    parser.add_argument("--version", action="version", version=f"keeper {__version__}")
    args = parser.parse_args(argv)

    root = _resolve_root(args.root)
    if not root.is_dir():
        print(f"error: root is not a directory: {root}", file=sys.stderr)
        return 2

    config = load_config(
        model=args.model,
        max_steps=args.max_steps,
        permission_mode=args.permission_mode,
        root=root,
    )
    if not config.api_key:
        print(_api_key_error(root), file=sys.stderr)
        return 2

    no_tidy = args.no_tidy
    _startup_tidy_hint(
        root, _tidy_enabled(config, no_tidy), config.context_window
    )

    # --resume 先读 task 再读 session：恢复后若有 queued 任务，跑队首任务。
    if args.resume:
        store = _load_recovered_store(root)
        if store is None:
            return 2
        task = store.next_queued()
        if task is not None:
            return _execute_task(root, store, task, config, no_tidy=no_tidy)

    try:
        session, resumed = _open_session(args, root, config.model)
    except FileNotFoundError as exc:
        print(f"error: 找不到会话：{exc}", file=sys.stderr)
        return 2

    repaired = session.repair_dangling_tool_calls()
    if repaired:
        print(
            f"note: 修复了 {repaired} 个中断的工具调用（已写入会话）",
            file=sys.stderr,
        )

    llm = _make_llm(config)
    registry = _build_registry(
        root, config.permission_mode,
        current_session_id=session.session_id)
    input_pause = threading.Event()
    keyboard_lock = threading.Lock()
    approver = StdioApprover(
        timeout=config.approval_timeout,
        input_pause=input_pause,
        keyboard_lock=keyboard_lock,
    )
    from keeper.loop import AgentLoop

    loop = AgentLoop(
        llm=llm,
        registry=registry,
        session=session,
        root=root,
        max_steps=config.max_steps,
        approver=approver,
        permission_mode=config.permission_mode,
        context_window=config.context_window,
        reserve_tokens=config.reserve_tokens,
        keep_tokens=config.keep_tokens,
    )
    start = SessionStart(
        session_id=session.session_id,
        path=str(session.path),
        resumed=resumed,
        model=config.model,
    )

    try:
        if args.task:
            async def run_once():
                render([start])
                return await render_async(loop.run(" ".join(args.task)))
            had_error = asyncio.run(run_once())
            if had_error:
                return 1
            _maybe_auto_tidy(
                root,
                config,
                llm,
                "chat",
                no_tidy=no_tidy,
                session_id=session.session_id,
            )
            return 0
        render([start])
        rc, clean_exit = asyncio.run(
            _repl(loop, session, input_pause, keyboard_lock)
        )
        if clean_exit:
            _maybe_auto_tidy(
                root,
                config,
                llm,
                "repl",
                no_tidy=no_tidy,
                session_id=session.session_id,
            )
        return rc
    except KeyboardInterrupt:
        print("\ninterrupted; session saved.", file=sys.stderr)
        return 130
    finally:
        _close_llm(llm)
        session.close()


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    raw = list(sys.argv[1:] if argv is None else argv)

    if raw and raw[0] == "project":
        try:
            return _project_main(raw[1:])
        except KeyboardInterrupt:
            print("\ninterrupted.", file=sys.stderr)
            return 130

    if raw and raw[0] == "agent":
        try:
            return _agent_main(raw[1:])
        except KeyboardInterrupt:
            print("\ninterrupted.", file=sys.stderr)
            return 130

    if raw and raw[0] == "manager":
        try:
            return _manager_main(raw[1:])
        except KeyboardInterrupt:
            print("\ninterrupted; manager session saved.", file=sys.stderr)
            return 130
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if raw and raw[0] == "worktree":
        try:
            return _worktree_main(raw[1:])
        except KeyboardInterrupt:
            print("\ninterrupted.", file=sys.stderr)
            return 130
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if raw and raw[0] == "memory":
        try:
            return _memory_main(raw[1:])
        except KeyboardInterrupt:
            print(
                "\ninterrupted; memory files may be partially written; "
                "a backup exists under keeper/backups/.",
                file=sys.stderr,
            )
            return 130
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if raw and raw[0] == "mcp":
        try:
            return _mcp_main(raw[1:])
        except KeyboardInterrupt:
            return 130
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if raw and raw[0] == "proposal":
        try:
            return _proposal_main(raw[1:])
        except KeyboardInterrupt:
            return 130
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if raw and raw[0] == "task":
        try:
            return _task_main(raw[1:])
        except KeyboardInterrupt:
            print(
                "\ninterrupted; 任务未收尾，下次启动会标记 interrupted。",
                file=sys.stderr,
            )
            return 130
        except TaskStoreError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        return _chat_main(raw)
    except TaskStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
