# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M6 worker dispatch, approval, and completion records."""

from __future__ import annotations

import asyncio
import json
import hashlib
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from keeper.events import ApprovalRequest
from keeper.fanout import FanoutBatch
from keeper.subprocess_flags import hidden_window_kwargs
from keeper.memory import (
    FILE_NAMES,
    INJECTION_ORDER,
    INTERNAL_DIR,
    layer1_dir,
    memory_path,
)
from keeper.projects import Project, keeper_home
from keeper.sub_agent_config import SubAgentConfigStore
from keeper.tools.base import Tool, ToolResult, error
from keeper.tools.fs import ListDirTool, ReadFileTool, SearchTool
from keeper.tools.glob import GlobTool
from keeper.tools.registry import Registry
from keeper.workers import WorkerSpec, default_workers, worker_memory_path

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from keeper.context import WorkerBrief

COMPLETION_RESULTS = frozenset({"done", "blocked", "failed", "interrupted"})
try:
    DEFAULT_TIMEOUT = max(0.1, float(os.getenv("KEEPER_WORKER_TIMEOUT", "1800")))
except ValueError:
    DEFAULT_TIMEOUT = 1800.0
_CLI_DEFAULTS = {
    # Defaults only; KEEPER_WORKER_<SLUG>_ARGV JSON array overrides each template.
    "claude-code": ["claude", "-p"],
    "codex": ["codex", "exec", "-", "-s", "workspace-write"],
    "pi": ["pi", "--print"],
}
# per-agent 配置的位置与 keeper 同名（``~/.keeper/sub_agent_config.json``）。
CONFIG_FILE = "sub_agent_config.json"


def _config_store(env: dict[str, str] | None = None) -> SubAgentConfigStore | None:
    """读 per-agent 配置；文件不存在时返回 None，接入前行为保持不变。"""
    if env is None:
        path = keeper_home() / CONFIG_FILE
    else:
        raw = env.get("KEEPER_HOME")
        home = Path(raw).expanduser() if raw and raw.strip() else Path.home() / ".keeper"
        path = home / CONFIG_FILE
    if not path.exists():
        return None
    return SubAgentConfigStore(str(path))


def _prepend_path(path_prepend: list[str], base: str | None = None) -> str:
    """``path_prepend`` in front of ``base`` (the daemon PATH by default),
    each directory once."""
    # 照搬 upstream agent_os/agents/setup_engine.py:981-987。
    existing = [p for p in (base if base is not None
                            else os.environ.get("PATH", "")).split(os.pathsep) if p]
    front = [p for p in path_prepend if p]
    return os.pathsep.join(front + [p for p in existing if p not in front])


def _worker_env(slug: str, base_env: dict[str, str] | None = None) -> dict[str, str] | None:
    """子进程环境：locate 的 PATH/env 与参数型 env。

    合并顺序照搬 upstream agent_os/agents/setup_engine.py:1576-1625：locate
    的 ``path_prepend`` 置于 PATH 最前，locate 的 env 不覆盖已存在的变量，
    store 的参数型 env 用 ``setdefault``。没有配置文件时返回 None（Popen
    继承父进程环境，行为与接入前一致）。
    """
    store = _config_store(base_env)
    if store is None:
        return None
    env = dict(os.environ if base_env is None else base_env)
    location = store.get_override(slug)
    if location is not None:
        if location.get("path_prepend"):
            env["PATH"] = _prepend_path(list(location["path_prepend"]), env.get("PATH"))
        for name, value in (location.get("env") or {}).items():
            if value and name not in env:
                env[name] = value
    for name, value in (store.build_extra_env(slug) or {}).items():
        env.setdefault(name, value)
    return env


@dataclass(frozen=True)
class CompletionRecord:
    worker: str
    result: str
    summary: str
    reply: str
    transcript: str | None
    started_at: str
    ended_at: str
    verified: bool = False

    def __post_init__(self) -> None:
        if not self.worker:
            raise ValueError("completion record 缺少 worker")
        if self.result not in COMPLETION_RESULTS:
            raise ValueError(f"completion record 的 result={self.result!r} 不合法")
        if self.result == "blocked" and not self.summary.strip():
            raise ValueError("blocked completion 必须包含原因")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record(worker: str, result: str, summary: str, reply: str = "", transcript: str | None = None,
            started: str | None = None, verified: bool = False) -> CompletionRecord:
    return CompletionRecord(worker, result, summary, reply, transcript, started or _now(), _now(), verified)


def _approval(project: Project, assignments: list[tuple[WorkerSpec, WorkerBrief]], approver: Any) -> str | None:
    rows = []
    for worker, brief in assignments:
        rows.append(
            f"worker: {worker.slug} ({worker.name})\nlabel: {brief.label}\n"
            f"task: {brief.task}\nallowed: {', '.join(brief.allowed) or '(未限定)'}\n"
            f"forbidden: {', '.join(brief.forbidden) or '(无)'}"
        )
    req = ApprovalRequest(tool="dispatch", summary=f"派发 {len(assignments)} 个任务到项目 {project.name} ({project.root})",
                          detail="\n\n---\n\n".join(rows))
    try:
        if approver is None or not bool(approver.confirm(req)):
            return "用户拒绝或审批失败"
    except BaseException as exc:
        return f"审批失败（{type(exc).__name__}: {exc}）"
    return None


def _snapshot(root: Path) -> dict[Path, bytes | None]:
    paths = {memory_path(root, FILE_NAMES[key]) for key in INJECTION_ORDER}
    return {path: path.read_bytes() if path.is_file() else None for path in paths}


def _restore_changed(snapshot: dict[Path, bytes | None]) -> list[Path]:
    changed = []
    for path, prior in snapshot.items():
        current = path.read_bytes() if path.is_file() else None
        if current == prior:
            continue
        changed.append(path)
        if prior is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(prior)
    return changed


def _project_fingerprint(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in {".git", "__pycache__"}]
        for name in files:
            path = Path(base) / name
            try:
                rel = path.relative_to(root).as_posix().casefold()
                found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
    return found


def _within_allowed(rel: str, root: Path, brief: WorkerBrief) -> bool:
    for allowed in brief.allowed:
        try:
            base = _safe_target(root, allowed).relative_to(root).as_posix().casefold()
            if rel == base or rel.startswith(base.rstrip("/") + "/"):
                return True
        except (ValueError, OSError):
            continue
    return False


def _scope_note(before_files: dict[str, str], root: Path, brief: WorkerBrief, slug: str,
                transcript_path: Path) -> str:
    """中断 / 超时 / 启动失败路径上的越界提示；只提示，不还原。"""
    try:
        after = _project_fingerprint(root)
        outside = _outside_allowed(before_files, after, root, brief, slug, transcript_path)
    except (OSError, ValueError):
        return ""
    return f"；提示：检测到 allowed 范围外改动：{', '.join(outside[:20])}" if outside else ""


def _outside_allowed(before: dict[str, str], after: dict[str, str], root: Path,
                     brief: WorkerBrief, slug: str, exclude: Path | None = None) -> list[str]:
    changed = [path for path in set(before) | set(after) if before.get(path) != after.get(path)]
    outside = []
    excluded = exclude.relative_to(root).as_posix().casefold() if exclude else None
    for rel in changed:
        if rel == excluded:
            continue
        try:
            target = (root / Path(rel)).resolve()
            if not _allowed_target(target, root, brief, slug):
                outside.append(rel)
        except (OSError, ValueError):
            outside.append(rel)
    return sorted(outside)


def _transcript_path(root: Path, slug: str) -> Path:
    path = worker_memory_path(root, slug).parent / "runs" / f"{uuid.uuid4().hex}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _cli_argv(slug: str, task: str, env: dict[str, str] | None = None) -> list[str]:
    source = os.environ if env is None else env
    key = f"KEEPER_WORKER_{slug.upper().replace('-', '_')}_ARGV"
    raw = source.get(key)
    if raw:
        value = json.loads(raw)
        if not isinstance(value, list) or not value or not all(isinstance(x, str) for x in value):
            raise ValueError(f"{key} must be a non-empty JSON argv array")
        argv = [x.replace("{input}", task) for x in value]
    else:
        template = _CLI_DEFAULTS.get(slug)
        if template is None:
            raise ValueError(f"没有 {slug} 的 CLI argv 模板")
        argv = [part.replace("{input}", task) for part in template]
    # Windows 上 npm 装的是 .CMD 垫片，CreateProcess 只补 .exe 不补 .CMD；
    # 用 which() 解析成真实可执行文件路径，shell=False 才能直接启动。
    name = argv[0]
    store = _config_store(env)
    if store is not None:
        # locate 覆盖：用户指定的可执行文件替换 argv[0]，仍走 which() 解析。
        # 照搬 upstream setup_engine.resolve_binary 的策略 0。
        location = store.get_override(slug)
        if location is not None:
            name = location["binary"]
    resolved = shutil.which(name)
    if resolved is None:
        looks_like_path = Path(name).is_absolute() or os.sep in name or bool(os.altsep and os.altsep in name)
        hint = "" if looks_like_path else f"；可用环境变量 {key} 覆盖"
        raise ValueError(f"{name} 不存在或不是可执行文件{hint}")
    argv[0] = resolved
    if store is not None:
        # 照搬 upstream setup_engine.py:1617-1629：持久化参数追加在自带参数
        # 之后；重复时由 CLI 自己的「后值胜出」决定。
        argv.extend(store.build_extra_args(slug))
    return argv


def _safe_target(root: Path, raw: str) -> Path:
    candidate = Path(raw)
    target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("path escapes project root")
    return target


def _inside_memory(target: Path, root: Path) -> bool:
    # Both the project's Layer-1 memory directory (possibly a configured
    # ``memory_root``) and the pre-move location are off-limits to workers.
    for memory_root in (layer1_dir(root), (Path(root).resolve() / INTERNAL_DIR)):
        try:
            if os.path.normcase(str(target)).startswith(
                os.path.normcase(str(memory_root)) + os.sep
            ):
                return True
        except OSError:
            continue
    return False


def _protected_memory_target(target: Path, root: Path) -> bool:
    if not _inside_memory(target, root):
        return False
    name = target.name.casefold()
    # Block canonical four files, archives/backups, and tidy markers in memory.
    canonical = {FILE_NAMES[k].casefold() for k in INJECTION_ORDER}
    return (name in canonical or name.endswith("_archive.md") or ".tidy" in name
            or "backup" in {p.casefold() for p in target.parts})


def _allowed_target(target: Path, root: Path, brief: WorkerBrief, slug: str) -> bool:
    private = worker_memory_path(root, slug).resolve()
    try:
        if os.path.normcase(str(target)) == os.path.normcase(str(private)):
            return True
    except OSError:
        pass
    rel = target.relative_to(root).as_posix().casefold()
    for denied in brief.forbidden:
        try:
            deny = _safe_target(root, denied).relative_to(root).as_posix().casefold()
            if rel == deny or rel.startswith(deny.rstrip("/") + "/"):
                return False
        except (ValueError, OSError):
            return False
    if not brief.allowed:
        return False
    for allowed in brief.allowed:
        try:
            base = _safe_target(root, allowed).relative_to(root).as_posix().casefold()
            if rel == base or rel.startswith(base.rstrip("/") + "/"):
                return True
        except (ValueError, OSError):
            continue
    return False


class ScopedWriteTool(Tool):
    """Worker-only writer enforcing allowed/forbidden at the tool boundary."""
    name = "write_file"
    description = "写入本次派发 allowed 范围或自己的私有 MEMORY.md。"
    parameters = {"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path","content"]}
    danger = "write"

    def __init__(self, root: Path, brief: WorkerBrief, slug: str) -> None:
        self.root = Path(root).resolve()
        self.brief = brief
        self.slug = slug

    def execute(self, args: dict[str, Any]) -> ToolResult:
        try:
            target = _safe_target(self.root, args.get("path", ""))
            if _protected_memory_target(target, self.root):
                return error("拒绝写入项目共享记忆、备份/归档或 tidy 标记")
            if not _allowed_target(target, self.root, self.brief, self.slug):
                return error("path 不在本次 allowed 范围内或命中 forbidden")
            content = args.get("content")
            if not isinstance(content, str):
                return error("content must be a string")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
            return ToolResult(True, f"wrote {target}")
        except (ValueError, OSError) as exc:
            return error(str(exc))


class SubmitResultTool(Tool):
    name = "submit_result"
    description = "Submit a non-empty summary of the completed task."
    parameters = {"type": "object", "properties": {"summary": {"type": "string"}},
                  "required": ["summary"]}

    def __init__(self, submitted: list[str]) -> None:
        self.submitted = submitted

    def execute(self, args: dict[str, Any]) -> ToolResult:
        summary = args.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return error("summary must be a non-empty string")
        self.submitted.append(summary.strip())
        return ToolResult(True, "result submitted")


class _DispatchAuthorizedApprover:
    """The one dispatch approval authorizes scoped worker writes hands-off."""
    def confirm(self, request: ApprovalRequest) -> bool:
        return request.tool == "write_file"


def _worker_registry(root: Path, brief: WorkerBrief, slug: str) -> Registry:
    return Registry([ReadFileTool(root), ListDirTool(root), SearchTool(root),
                     GlobTool(root), ScopedWriteTool(root, brief, slug),
                     SubmitResultTool([])])


# ---------------------------------------------------------------------------
# 活着的 worker 子进程：中断时整棵进程树一起杀，不留后台孤儿
# ---------------------------------------------------------------------------

_LIVE_LOCK = threading.Lock()
_LIVE_PROCS: dict[int, subprocess.Popen] = {}
_LIVE_SDK_PIDS: set[int] = set()


class _TransportUnavailable(RuntimeError):
    """transport 在回合真正开始前就不可用，此时还能安全退回一次性 CLI。"""


def _register_sdk_pid(pid: int) -> None:
    with _LIVE_LOCK:
        _LIVE_SDK_PIDS.add(pid)


def _unregister_sdk_pid(pid: int) -> None:
    with _LIVE_LOCK:
        _LIVE_SDK_PIDS.discard(pid)


def _kill_sdk_pid(pid: int) -> None:
    """SDK 的 disconnect 不会杀子进程，所以按 pid 杀掉整棵进程树。"""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=10,
                           **hidden_window_kwargs())
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass


def _kill_sdk_pids(pids: Iterable[int]) -> list[int]:
    killed: list[int] = []
    for pid in pids:
        _kill_sdk_pid(pid)
        killed.append(pid)
    return killed


def _register_live(proc: subprocess.Popen) -> None:
    with _LIVE_LOCK:
        _LIVE_PROCS[proc.pid] = proc


def _unregister_live(proc: subprocess.Popen) -> None:
    with _LIVE_LOCK:
        _LIVE_PROCS.pop(proc.pid, None)


def kill_live_workers() -> list[int]:
    """杀掉所有仍在运行的 worker 子进程树，返回被杀的 pid 列表。"""
    with _LIVE_LOCK:
        procs = list(_LIVE_PROCS.values())
        sdk_pids = list(_LIVE_SDK_PIDS)
    killed = _kill_sdk_pids(sdk_pids)
    for proc in procs:
        if proc.poll() is None:
            _kill_tree(proc)
            killed.append(proc.pid)
    return killed


def _kill_tree(proc: subprocess.Popen) -> None:
    """Windows 用 taskkill /T 连子进程一起杀；POSIX 先 terminate 再 kill。"""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10,
                           **hidden_window_kwargs())
        else:
            proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _transport_run(argv: list[str], context: str, root: Path,
                   timeout: float, slug: str) -> tuple[str, str, int]:
    """用会话 transport 跑一个 worker 回合（Batch 4：不再另写一次性逻辑）。

    启动前的失败抛 ``_TransportUnavailable``，调用方可以安全退回一次性
    CLI；``send()`` 之后的失败只作为非零结果返回，不静默重试（避免重复
    副作用）。transport 的回合超时转成带部分输出的 ``TimeoutExpired``，
    复用上层的 interrupted/transcript 处理。
    """
    from keeper.claude_sdk import Autonomy

    params: dict[str, str] = {}
    store = _config_store()
    if store is not None:
        params = store.get(slug) or {}
    env = _worker_env(slug)

    def _rate_limit(raw) -> None:
        # 队列回合也是真实读数：并入全局快照供 pin 菜单显示（Batch 5）。
        try:
            from keeper.web import agent_quota
            if slug == "codex":
                agent_quota.record_codex(raw, push=True)
            else:
                agent_quota.record_claude(raw)
        except Exception:
            logger.debug("rate-limit capture failed", exc_info=True)

    async def run() -> tuple[str, str, int]:
        if slug == "claude-code":
            try:
                from keeper.transports.claude_sdk_transport import (
                    HAS_SDK, ClaudeSDKTransport)
            except Exception as exc:  # noqa: BLE001 - pre-start fallback
                raise _TransportUnavailable(str(exc)) from exc
            if not HAS_SDK:
                raise _TransportUnavailable("claude-agent-sdk is not installed")
            transport = ClaudeSDKTransport(
                model=params.get("model"),
                effort=params.get("effort"),
                autonomy=Autonomy.HANDS_OFF,
                approval_mode="auto",
                rate_limit_sink=_rate_limit,
                turn_timeout=timeout,
            )
        elif slug == "codex":
            try:
                from keeper.transports.codex_app_server import (
                    CodexAppServerTransport)
            except Exception as exc:  # noqa: BLE001 - pre-start fallback
                raise _TransportUnavailable(str(exc)) from exc
            transport = CodexAppServerTransport(
                model=params.get("model"),
                effort=params.get("effort"),
                autonomy=Autonomy.HANDS_OFF,
                approval_mode="auto",
                rate_limit_sink=_rate_limit,
                turn_timeout=timeout,
            )
        else:
            raise _TransportUnavailable(f"no transport for {slug}")

        started = False
        pid: int | None = None
        try:
            try:
                await transport.start(
                    argv[0], list(argv[1:]), str(root), env)
            except Exception as exc:  # noqa: BLE001 - pre-turn fallback
                raise _TransportUnavailable(str(exc)) from exc
            started = True
            pid = transport.process_id
            if pid is not None:
                _register_sdk_pid(pid)
            try:
                await transport.send(context)
            except Exception as exc:  # noqa: BLE001 - turn already started
                return "", f"worker turn failed: {exc}", 1

            parts: list[str] = []
            error_text = ""
            cause = "error"
            async for event in transport.read_stream():
                if event.event_type == "message":
                    parts.append(event.raw_text or event.data.get("text", ""))
                elif event.event_type == "error":
                    error_text = (
                        event.data.get("error") or event.raw_text
                        or error_text)
                elif event.event_type == "turn_complete":
                    cause = event.data.get("cause") or "error"
                    break
            text = "".join(parts)
            if cause == "timeout":
                raise subprocess.TimeoutExpired(
                    argv, timeout, output=text, stderr=error_text)
            if cause == "success":
                return text, "", 0
            return text, error_text or f"transport turn ended: {cause}", 1
        finally:
            if started:
                try:
                    await transport.stop()
                except Exception:
                    logger.warning("transport stop failed", exc_info=True)
            if pid is not None:
                _unregister_sdk_pid(pid)

    return asyncio.run(run())


def _read_text(path: str) -> str:
    """读回临时输出文件；文件不存在（极少见）按空输出处理。"""
    try:
        # newline=None 复现 text=True 的通用换行翻译，reply 语义不变。
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _run_cli(argv: list[str], context: str, root: Path, timeout: float,
             slug: str, base_env: dict[str, str] | None = None) -> tuple[str, str, int]:
    """跑外部 CLI，stdout/stderr 各自落临时文件，返回 (stdout, stderr, 退出码)。

    照 upstream ``proc_runner``：``communicate(timeout=)`` 超时时异常里的
    stdout/stderr 通常是空的，worker 已经产生的输出会丢；把子进程输出直接
    指向文件，超时杀树后仍能从文件读回已写出的部分。stdin 必须保持管道：
    brief 是经 stdin 递给 CLI 的，两个文件也不能合并，stderr 是失败摘要的来源。
    超时抛出带 output 的 ``TimeoutExpired``，交给上层统一写 transcript。
    """
    out_fd, out_name = tempfile.mkstemp(prefix="keeper-stdout-", suffix=".log")
    err_fd, err_name = tempfile.mkstemp(prefix="keeper-stderr-", suffix=".log")
    env = _worker_env(slug, base_env)
    if env is None and base_env is not None:
        env = dict(base_env)
    try:
        timed_out: subprocess.TimeoutExpired | None = None
        with os.fdopen(out_fd, "w", encoding="utf-8", errors="replace") as out_file, \
                os.fdopen(err_fd, "w", encoding="utf-8", errors="replace") as err_file:
            proc = subprocess.Popen(argv, cwd=root, stdin=subprocess.PIPE, stdout=out_file,
                                    stderr=err_file, text=True, encoding="utf-8",
                                    errors="replace", shell=False, env=env,
                                    **hidden_window_kwargs())
            _register_live(proc)
            try:
                proc.communicate(input=context, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                _kill_tree(proc)
                timed_out = exc
            except KeyboardInterrupt:
                _kill_tree(proc)
                raise
            finally:
                _unregister_live(proc)
        stdout, stderr_text = _read_text(out_name), _read_text(err_name)
        if timed_out is not None:
            raise subprocess.TimeoutExpired(argv, timeout, output=stdout,
                                            stderr=stderr_text) from timed_out
        return stdout, stderr_text, proc.returncode
    finally:
        for name in (out_name, err_name):
            try:
                os.remove(name)
            except OSError:
                pass


async def _consume_builtin(
    loop: Any, context: str, submitted: list[str], state: dict[str, Any]
) -> None:
    """在内置 worker 的 asyncio.run 里消费 AgentLoop 的异步事件流。"""
    async for event in loop.run(context):
        if hasattr(event, "text") and event.__class__.__name__ == "FinalAnswer":
            state["reply"] = event.text
            state["result"] = "done" if submitted else "failed"
        if event.__class__.__name__ == "Stop":
            state["result"] = "failed"


def _builtin_dispatch(project: Project, worker: WorkerSpec, brief: WorkerBrief, context: str,
                      *, llm: Any, max_steps: int, timeout: float) -> tuple[str, str, str | None, str]:
    """Run an isolated AgentLoop. Shell and all mutating project tools are absent.

    内置 loop 现在是异步事件流；本函数是同步边界，用 ``asyncio.run`` 消费。
    """
    from keeper.loop import AgentLoop
    from keeper.session import Session
    root = Path(project.root).resolve()
    # 会话元数据记录归属（D-046）：worker 会话和管理者会话共用同一个
    # `.agent/sessions/`，靠 agent 字段区分，历史可回看。
    session = Session.create(root, "worker", agent=worker.slug)
    transcript = str(session.path)
    try:
        submitted: list[str] = []
        registry = Registry([ReadFileTool(root), ListDirTool(root), SearchTool(root),
                             GlobTool(root), ScopedWriteTool(root, brief, worker.slug),
                             SubmitResultTool(submitted)])
        loop = AgentLoop(llm=llm, registry=registry, session=session, root=root,
                         max_steps=max_steps, approver=_DispatchAuthorizedApprover(), system_override=(
                             "Restricted worker: MUST call submit_result with a non-empty summary before "
                             "finishing; a final answer alone is not delivery.\n" + context))
        state: dict[str, Any] = {"result": "failed", "reply": ""}
        asyncio.run(_consume_builtin(loop, context, submitted, state))
        result, reply = state["result"], state["reply"]
        summary = submitted[-1] if submitted else "未交付结果：worker 结束时没有调用 submit_result"
        if not reply.strip(): reply = summary if not submitted else "内置 worker 未产生非空最终回复"
        return result, reply, transcript, summary
    finally:
        session.close()


def _run_one_inner(project: Project, worker: WorkerSpec, brief: WorkerBrief, *, llm: Any,
             max_steps: int, timeout: float, completed: Iterable[CompletionRecord] = (),
             since: str | int | float | None = None,
             session_path: Path | None = None,
             env: dict[str, str] | None = None,
             cancel: threading.Event | None = None,
             context_prefix: str = "") -> CompletionRecord:
    started = _now(); root = Path(project.root).resolve()
    if cancel is not None and cancel.is_set():
        return _record(worker.slug, "interrupted", "worker 被中断", started=started)
    try:
        from keeper.context import worker_context
        context = worker_context(root, project, worker, brief, since=since, completed=completed,
                                 session_path=session_path)
        if context_prefix:
            context = f"{context_prefix.rstrip()}\n\n{context}"
        if worker.kind == "built-in":
            result, reply, transcript, summary = _builtin_dispatch(project, worker, brief, context,
                                                          llm=llm, max_steps=max_steps, timeout=timeout)
            return _record(worker.slug, result, summary, reply, transcript, started, verified=result == "done")
        snapshot = _snapshot(root)
        before_files = _project_fingerprint(root)
        transcript_path = _transcript_path(root, worker.slug)
        if cancel is not None and cancel.is_set():
            return _record(worker.slug, "interrupted", "worker 被中断", started=started)
        argv = _cli_argv(worker.slug, context, env=env)
        # A user-supplied argv override means "run this command, not the
        # agent's own session protocol"; keep it on the one-shot CLI path.
        override_key = (
            "KEEPER_WORKER_"
            + worker.slug.upper().replace("-", "_")
            + "_ARGV"
        )
        source_env = os.environ if env is None else env
        try:
            if (worker.slug in ("claude-code", "codex")
                    and not source_env.get(override_key)):
                try:
                    stdout, stderr_text, return_code = _transport_run(
                        argv, context, root, timeout, worker.slug)
                except _TransportUnavailable as exc:
                    logger.warning(
                        "%s transport unavailable before dispatch; falling "
                        "back to one-shot CLI: %s", worker.slug, exc)
                    stdout, stderr_text, return_code = _run_cli(
                        argv, context, root, timeout, worker.slug, base_env=env)
            else:
                stdout, stderr_text, return_code = _run_cli(
                    argv, context, root, timeout, worker.slug, base_env=env)
            reply = stdout.strip()
            stderr = stderr_text.strip()[:2000]
            with transcript_path.open("w", encoding="utf-8") as fh:
                fh.write("ARGV: " + json.dumps(argv, ensure_ascii=False) + "\nSTDIN:\n" + context +
                         "\nSTDOUT:\n" + stdout + "\nSTDERR:\n" + stderr_text)
            changed = _restore_changed(snapshot)
            if changed:
                return _record(worker.slug, "failed", "worker 违规写了项目记忆文件；已从快照还原", reply, str(transcript_path), started)
            after_files = _project_fingerprint(root)
            outside = _outside_allowed(before_files, after_files, root, brief, worker.slug, transcript_path)
            allowed_changed = any(before_files.get(rel) != after_files.get(rel)
                                  for rel in set(before_files) | set(after_files)
                                  if _within_allowed(rel, root, brief))
            scope_note = f"；提示：检测到 allowed 范围外改动：{', '.join(outside[:20])}" if outside else ""
            if return_code != 0:
                return _record(worker.slug, "failed", f"退出码 {return_code}; stderr: {stderr or '(空)'}{scope_note}", reply, str(transcript_path), started)
            if not reply:
                return _record(worker.slug, "failed", f"退出码为 0 但回复为空，不能判定成功{scope_note}", "", str(transcript_path), started)
            if brief.allowed and not allowed_changed:
                return _record(worker.slug, "failed", "声称完成但可写范围内无任何改动" + scope_note, reply, str(transcript_path), started)
            return _record(worker.slug, "done", f"外部 worker 返回候选结果（需管理者核验）{scope_note}", reply, str(transcript_path), started, verified=bool(brief.allowed and allowed_changed))
        except subprocess.TimeoutExpired as exc:
            _restore_changed(snapshot)
            note = _scope_note(before_files, root, brief, worker.slug, transcript_path)
            output = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = (exc.stderr or b"").decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            transcript_path.write_text(f"STDIN:\n{context}\nSTDOUT:\n{output}\nSTDERR:\n{err}", encoding="utf-8")
            return _record(worker.slug, "interrupted", f"worker 超时（{timeout:g}s）{note}", output, str(transcript_path), started)
        except KeyboardInterrupt:
            _restore_changed(snapshot)
            note = _scope_note(before_files, root, brief, worker.slug, transcript_path)
            transcript_path.write_text(f"STDIN:\n{context}\n\n[interrupted]", encoding="utf-8")
            return _record(worker.slug, "interrupted", f"worker 被中断{note}", "", str(transcript_path), started)
        except OSError as exc:
            _restore_changed(snapshot)
            note = _scope_note(before_files, root, brief, worker.slug, transcript_path)
            transcript_path.write_text(f"STDIN:\n{context}\n\n[launch failed: {exc}]", encoding="utf-8")
            return _record(worker.slug, "failed", f"无法启动 worker：{exc}{note}", "", str(transcript_path), started)
        finally:
            pass
    except Exception as exc:
        return _record(worker.slug, "failed", f"派发失败：{type(exc).__name__}: {exc}", "", None, started)


def _run_one(project: Project, worker: WorkerSpec, brief: WorkerBrief, *, batch: FanoutBatch | None = None,
             **rest: Any) -> CompletionRecord:
    """跑一个 worker；有批次记录时把结果吸收进批次（只吸收一次）。"""
    record = _run_one_inner(project, worker, brief, **rest)
    if batch is not None:
        try:
            batch.absorb(brief.label, status=record.result, summary=record.summary,
                         transcript=record.transcript)
        except OSError:
            pass
    return record


def dispatch_one(project: Project, brief: WorkerBrief, worker: WorkerSpec | str,
                 approver: Any, *, llm: Any = None, max_steps: int = 30,
                 timeout: float = DEFAULT_TIMEOUT,
                 completed: Iterable[CompletionRecord] = (),
                 since: str | int | float | None = None,
                 session_path: Path | None = None,
                 context_prefix: str = "",
                 skip_approval: bool = False) -> CompletionRecord:
    spec = next((w for w in default_workers() if w.slug == worker), None) if isinstance(worker, str) else worker
    if spec is None: return _record(str(worker), "failed", "未知 worker")
    if not skip_approval:
        reason = _approval(project, [(spec, brief)], approver)
        if reason: return _record(spec.slug, "blocked", reason)
    if spec.kind == "built-in" and llm is None:
        return _record(spec.slug, "failed", "built-in worker 缺少 LLM client")
    return _run_one(project, spec, brief, llm=llm, max_steps=max_steps, timeout=timeout,
                    completed=completed, since=since, session_path=session_path,
                    context_prefix=context_prefix)


def dispatch_fanout(project: Project, briefs: Iterable[WorkerBrief], workers: Iterable[WorkerSpec | str],
                    approver: Any, *, llm: Any = None, max_steps: int = 30,
                    timeout: float = DEFAULT_TIMEOUT) -> list[CompletionRecord]:
    jobs = list(briefs); selected = list(workers)
    if not 2 <= len(jobs) <= 5: raise ValueError("fanout 子任务数量必须为 2–5")
    if len(jobs) != len(selected): raise ValueError("fanout briefs 与 workers 数量必须一致")
    labels = [job.label.casefold() for job in jobs]
    if len(set(labels)) != len(labels): raise ValueError("fanout label 必须互不重复")
    specs = [next((w for w in default_workers() if w.slug == item), None) if isinstance(item, str) else item for item in selected]
    if any(spec is None for spec in specs): raise ValueError("fanout 含未知 worker")
    typed = [(spec, job) for spec, job in zip(specs, jobs) if spec is not None]
    reason = _approval(project, typed, approver)
    if reason: return [_record(spec.slug, "blocked", reason) for spec, _ in typed]
    if any(spec.kind == "built-in" for spec, _ in typed) and llm is None:
        return [_record(spec.slug, "failed", "built-in worker 缺少 LLM client") for spec, _ in typed]
    root = Path(project.root).resolve()
    try:
        batch: FanoutBatch | None = FanoutBatch.create(
            root, [(spec.slug, job.label) for spec, job in typed])
    except OSError:
        batch = None  # 批次记录落盘失败不阻断派发，只是事后查不到这一批
    results: list[CompletionRecord | None] = [None] * len(typed)
    # 快照派发时的环境：线程可能在调用方（或测试 monkeypatch）撤掉
    # KEEPER_WORKER_*_ARGV 之后才真正启动，不能那时再读 os.environ。
    dispatch_env = dict(os.environ)
    cancel = threading.Event()
    pool = ThreadPoolExecutor(max_workers=len(typed), thread_name_prefix="keeper-worker")
    futures = {pool.submit(_run_one, project, spec, job, batch=batch, llm=llm,
                           max_steps=max_steps, timeout=timeout,
                           env=dispatch_env, cancel=cancel): i
               for i, (spec, job) in enumerate(typed)}
    try:
        for future in as_completed(futures):
            i = futures[future]
            try: results[i] = future.result()
            except BaseException as exc: results[i] = _record(typed[i][0].slug, "failed", f"worker crashed: {exc}")
    except BaseException:
        # 中断：先置取消标记并撤掉未开始的任务，再杀掉还在跑的子进程树，
        # 然后把整批收尾落盘，最后照旧往外抛
        cancel.set()
        for future in futures:
            future.cancel()
        kill_live_workers()
        if batch is not None:
            try: batch.resolve("interrupted")
            except OSError: pass
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=False)
    if batch is not None:
        try: batch.resolve("finished")
        except OSError: pass
    return [record for record in results if record is not None]
