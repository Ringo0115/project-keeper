# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""keeper 标准 MCP Server（阶段 3）。

外部 Coding Agent（Claude Code / Codex / pi）通过 ``keeper mcp`` 挂载
keeper，不需要手抄路径就能读取项目记忆、查询/推进任务、触发验收，并查看
/ 提议回滚会话 worktree。

传输：

- ``stdio``（默认）：本地子进程，Claude Code / Codex 的常规接法；
- ``streamable-http``：强制只绑定 ``127.0.0.1``，所有 HTTP 请求必须带
  ``Authorization: Bearer <token>``（token 持久化在
  ``KEEPER_HOME/mcp_server_token.json``，也可用 ``KEEPER_MCP_TOKEN`` 覆盖）。

安全边界：

- 只读的查看/列表操作（记忆、任务、worktree、提议列表、触发验收）直接
  开放；
- 写项目记忆、修改项目验收配置（含 ``verify_commands``）以及回滚会话
  worktree（破坏性操作）只暴露 ``propose_*`` 工具，生成待审批提议，
  用户必须在 CLI / Web 明确批准后才执行；
- 标记任务完成暴露 ``complete_task``，但底层与内置 ``complete_task``
  工具、外部 worker 共用 ``keeper.services.complete_task_verified``，必然
  经过阶段 1 的验收钩子，不能绕过。
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Callable

from keeper import __version__
from keeper.atomic_write import atomic_write_text
from keeper.file_lock import FileLock
from keeper.permissions import PermissionMode
from keeper.projects import RegistryError, keeper_home
from keeper.services import (
    ServiceError,
    active_tasks_snapshot,
    block_task,
    check_session_merge,
    complete_task,
    get_task,
    list_proposals,
    list_session_worktrees,
    list_tasks,
    project_info,
    propose_memory_update,
    propose_project_config_update,
    propose_worktree_restore,
    read_project_memory,
    recent_failures_snapshot,
    run_project_verification,
)
from keeper.tasks import TaskStoreError

DEFAULT_HTTP_PORT = 8765
HTTP_HOST = "127.0.0.1"
HTTP_PATH = "/mcp"
TOKEN_FILE_NAME = "mcp_server_token.json"
TOKEN_ENV = "KEEPER_MCP_TOKEN"

_MEMORY_RESOURCES = (
    ("decisions", "DECISIONS.md", "耐久决策记录"),
    ("lessons", "LESSONS.md", "可复用教训与 playbook"),
    ("project_state", "PROJECT_STATE.md", "当前为真的项目状态"),
    ("index", "INDEX.md", "记忆文件导航（自动生成）"),
)


class MCPConfigError(RuntimeError):
    """MCP Server 启动配置 / token 存储错误。"""


# ---------------------------------------------------------------------------
# HTTP token + Streamable HTTP app
# ---------------------------------------------------------------------------


def http_token_path() -> Path:
    return keeper_home() / TOKEN_FILE_NAME


def load_or_create_http_token() -> str:
    """读取或生成持久化的本地 HTTP bearer token。

    ``KEEPER_MCP_TOKEN`` 非空时优先使用它（不落盘）；否则读写
    ``KEEPER_HOME/mcp_server_token.json``，缺失时用 ``secrets`` 生成并
    原子写入（POSIX 0600）。损坏的 token 文件直接报错，不静默换新 token
    导致用户配置失效。
    """
    override = os.getenv(TOKEN_ENV, "").strip()
    if override:
        return override

    path = http_token_path()
    lock = FileLock(keeper_home() / "mcp_server_token.lock")
    acquired = False
    for _ in range(40):
        if lock.acquire():
            acquired = True
            break
        time.sleep(0.05)
    if not acquired:
        raise MCPConfigError(
            f"MCP token file is busy: {keeper_home() / 'mcp_server_token.lock'}"
        )
    try:
        if path.exists():
            try:
                raw = path.read_text(encoding="utf-8")
                data = json.loads(raw)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                raise MCPConfigError(
                    f"cannot read MCP token file {path}: {exc}. "
                    "Delete it to generate a new token."
                ) from exc
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token.strip():
                raise MCPConfigError(
                    f"MCP token file {path} is damaged; delete it to "
                    "generate a new token."
                )
            return token.strip()
        token = secrets.token_urlsafe(32)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                path,
                json.dumps({"version": 1, "token": token}) + "\n",
            )
            if os.name != "nt":
                os.chmod(path, 0o600)
        except OSError as exc:
            raise MCPConfigError(f"cannot write MCP token file {path}: {exc}") from exc
        return token
    finally:
        if acquired:
            lock.release()


class BearerTokenMiddleware:
    """包在 Streamable HTTP ASGI app 外的本地 token 校验。

    所有 HTTP 请求（无论路径 / 方法）都必须带 ``Authorization: Bearer
    <token>``，比较用 ``hmac.compare_digest``；非 HTTP scope（lifespan 等）
    原样透传。
    """

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = str(token or "")

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        supplied = ""
        for key, value in scope.get("headers", ()):
            if key.lower() == b"authorization":
                text = value.decode("latin-1")
                scheme, _, rest = text.partition(" ")
                if scheme.lower() == "bearer":
                    supplied = rest.strip()
                break
        ok = bool(self.token) and hmac.compare_digest(
            supplied.encode("utf-8"), self.token.encode("utf-8")
        )
        if not ok:
            body = json.dumps({"error": "unauthorized"}).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build_http_app(
    root: Path,
    *,
    token: str | None = None,
    path: str = HTTP_PATH,
):
    """构建带本地 bearer token 校验的 Streamable HTTP ASGI app。"""
    from mcp.server.mcpserver import MCPServer  # noqa: F401 — 确认 SDK 可用

    bearer = token if token is not None else load_or_create_http_token()
    server = build_server(root)
    inner = server.streamable_http_app(
        streamable_http_path=path,
        host=HTTP_HOST,
    )
    return BearerTokenMiddleware(inner, bearer)


def run_streamable_http(
    root: Path,
    *,
    port: int = DEFAULT_HTTP_PORT,
    path: str = HTTP_PATH,
    token: str | None = None,
) -> None:
    """在 127.0.0.1 上启动 Streamable HTTP MCP Server。"""
    import uvicorn

    bearer = token if token is not None else load_or_create_http_token()
    app = build_http_app(root, token=bearer, path=path)
    print(
        f"keeper MCP Streamable HTTP: http://{HTTP_HOST}:{port}{path}\n"
        f"Authorization: Bearer {bearer}",
        file=sys.stderr,
        flush=True,
    )
    uvicorn.run(app, host=HTTP_HOST, port=int(port), log_level="warning")


# ---------------------------------------------------------------------------
# MCPServer construction
# ---------------------------------------------------------------------------


def _json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def _run_tool(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> str:
    from mcp.server.mcpserver.exceptions import ToolError

    from keeper.memory import MemoryOpError
    from keeper.proposals import ProposalError

    try:
        payload = fn(*args, **kwargs)
    except ServiceError as exc:
        raise ToolError(str(exc)) from exc
    except (MemoryOpError, ProposalError, TaskStoreError, RegistryError) as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — 预期失败要带干净文本给模型
        raise ToolError(f"{type(exc).__name__}: {exc}") from exc
    return _json(payload)


def build_server(root: Path, *, project_id: str | None = None):
    """为 ``root`` 构建一个 MCPServer；stdio 与 HTTP 共用同一份定义。"""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ResourceError
    from mcp.types import ToolAnnotations

    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise MCPConfigError(f"root is not a directory: {root}")

    instructions = (
        "keeper 项目工位 MCP Server。项目根目录："
        f"{root}。"
        "资源 keeper://memory/{decisions|lessons|project_state|index}、"
        "keeper://tasks/active、keeper://tasks/recent-failures 提供项目记忆与"
        "任务快照；工具可查询任务、触发验收、标记任务完成/阻塞。"
        "修改项目记忆、修改项目验收配置、回滚会话 worktree 只能调用 "
        "propose_* 创建待审批提议，不会直接执行；用户需在 keeper CLI/Web 批准。"
        "complete_task 仍会经过 keeper 的验收钩子，验收不通过不会标记完成。"
    )
    server = MCPServer(
        name="keeper",
        instructions=instructions,
        version=__version__,
    )

    read_only = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    read_idempotent = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    task_write = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
    proposal_write = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
    destructive_proposal = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    )

    # ------------------------------ Resources ------------------------------

    def register_memory_resource(key: str, name: str, description: str) -> None:
        def read() -> str:
            try:
                return read_project_memory(root, key)["content"]
            except ServiceError as exc:
                raise ResourceError(str(exc)) from exc

        read.__name__ = f"read_{key}_memory"
        server.resource(
            f"keeper://memory/{key}",
            name=f"memory-{key}",
            title=name,
            description=description,
            mime_type="text/markdown",
        )(read)

    for key, name, description in _MEMORY_RESOURCES:
        register_memory_resource(key, name, description)

    @server.resource(
        "keeper://tasks/active",
        name="tasks-active",
        title="Active tasks",
        description="当前 running / queued 任务快照（JSON）",
        mime_type="application/json",
    )
    def active_tasks_resource() -> str:
        try:
            return _json(active_tasks_snapshot(root))
        except ServiceError as exc:
            raise ResourceError(str(exc)) from exc

    @server.resource(
        "keeper://tasks/recent-failures",
        name="tasks-recent-failures",
        title="Recent failures",
        description="最近 blocked / failed / interrupted 任务与验收失败快照（JSON）",
        mime_type="application/json",
    )
    def recent_failures_resource() -> str:
        try:
            return _json(recent_failures_snapshot(root))
        except ServiceError as exc:
            raise ResourceError(str(exc)) from exc

    # -------------------------------- Tools --------------------------------

    @server.tool(
        name="project_info",
        description="查看当前 keeper 项目信息：注册状态、记忆目录、验收配置概览。只读。",
        annotations=read_only,
        structured_output=False,
    )
    def project_overview() -> str:
        return _run_tool(project_info, root)

    @server.tool(
        name="read_memory",
        description=(
            "读取一份项目记忆文件（decisions / lessons / project_state / index）的完整内容。"
            "只读；写入请用 propose_memory_update。"
        ),
        annotations=read_only,
        structured_output=False,
    )
    def read_memory(file: str) -> str:
        return _run_tool(read_project_memory, root, file)

    @server.tool(
        name="list_tasks",
        description="列出持久任务队列；可按状态过滤（queued / running / blocked / done）。只读。",
        annotations=read_only,
        structured_output=False,
    )
    def list_tasks_tool(status: str | None = None) -> str:
        return _run_tool(list_tasks, root, status)

    @server.tool(
        name="get_task",
        description="查看单条任务详情（状态、attempts、verify_failures 等）。只读。",
        annotations=read_only,
        structured_output=False,
    )
    def get_task_tool(task_id: str) -> str:
        return _run_tool(get_task, root, task_id)

    @server.tool(
        name="complete_task",
        description=(
            "把一条 running 任务标记为 done。会先执行项目配置的验收命令（阶段 1 验收钩子）；"
            "验收失败时不会标记完成，按持久化重试次数返回失败或转 blocked。"
        ),
        annotations=task_write,
        structured_output=False,
    )
    def complete_task_tool(task_id: str, transcript: str | None = None) -> str:
        return _run_tool(complete_task, root, task_id, transcript=transcript)

    @server.tool(
        name="block_task",
        description="把一条 running 任务标记为 blocked，并写入非空原因。",
        annotations=task_write,
        structured_output=False,
    )
    def block_task_tool(
        task_id: str, reason: str, transcript: str | None = None
    ) -> str:
        return _run_tool(
            block_task, root, task_id, reason, transcript=transcript
        )

    @server.tool(
        name="run_verification",
        description=(
            "触发项目配置的验收命令并返回结果（不改变任务状态）。可选 session_id 指定"
            "在某个会话的 worktree 里运行；默认在项目根目录运行。验收固定 workspace-write 沙箱。"
        ),
        annotations=read_idempotent,
        structured_output=False,
    )
    def run_verification(session_id: str | None = None) -> str:
        return _run_tool(
            run_project_verification,
            root,
            session_id=session_id,
            permission_mode=PermissionMode.WORKSPACE_WRITE,
        )

    @server.tool(
        name="check_session_merge",
        description=(
            "合并前集成检查：用临时 detached worktree 把某个会话的 worktree 分支合入"
            "目标分支（默认 base_branch，其次主仓库当前分支；可用 target_branch 指定），"
            "在临时 checkout 里跑项目 verify_commands，返回能否合入、冲突文件、改动文件"
            "与验收结果。不改主工作区、不移动任何分支；结果写入会话 worktree meta。"
        ),
        annotations=read_idempotent,
        structured_output=False,
    )
    def check_session_merge_tool(
        session_id: str, target_branch: str | None = None
    ) -> str:
        return _run_tool(
            check_session_merge,
            root,
            session_id,
            target_branch=target_branch,
            permission_mode=PermissionMode.WORKSPACE_WRITE,
        )

    @server.tool(
        name="list_worktrees",
        description="列出会话级 git worktree 与仓库可选 checkout 信息。只读。",
        annotations=read_only,
        structured_output=False,
    )
    def list_worktrees() -> str:
        return _run_tool(list_session_worktrees, root)

    @server.tool(
        name="list_proposals",
        description="列出待审批/已处理的提议（可按 pending / approved / rejected / failed 过滤）。只读。",
        annotations=read_only,
        structured_output=False,
    )
    def list_proposals_tool(status: str | None = None) -> str:
        return _run_tool(list_proposals, root, status)

    @server.tool(
        name="propose_memory_update",
        description=(
            "提议更新项目记忆（decisions / lessons / project_state）：生成 diff 预览和待审批提议，"
            "不会直接写入；返回 proposal id，需用户在 keeper CLI/Web 批准后生效。"
        ),
        annotations=proposal_write,
        structured_output=False,
    )
    def propose_memory_update_tool(
        file: str,
        action: str,
        entry: str,
        detail: list[str] | None = None,
        section: str | None = None,
        supersedes: str | None = None,
    ) -> str:
        args: dict[str, Any] = {
            "file": file,
            "action": action,
            "entry": entry,
        }
        if detail is not None:
            args["detail"] = detail
        if section is not None:
            args["section"] = section
        if supersedes is not None:
            args["supersedes"] = supersedes
        return _run_tool(propose_memory_update, root, args)

    @server.tool(
        name="propose_project_config_update",
        description=(
            "提议修改项目验收配置（verify_commands / verify_max_retries / "
            "verify_timeout_seconds / verify_deadline_seconds）：只创建待审批提议，"
            "不会直接修改注册表；需用户在 keeper CLI/Web 批准后生效。"
            "verify_commands 是 argv 数组的列表，传 [] 表示清空。"
        ),
        annotations=proposal_write,
        structured_output=False,
    )
    def propose_project_config_update_tool(
        verify_commands: list[list[str]] | None = None,
        verify_max_retries: int | None = None,
        verify_timeout_seconds: int | None = None,
        verify_deadline_seconds: int | None = None,
    ) -> str:
        changes: dict[str, Any] = {}
        if verify_commands is not None:
            changes["verify_commands"] = verify_commands
        if verify_max_retries is not None:
            changes["verify_max_retries"] = verify_max_retries
        if verify_timeout_seconds is not None:
            changes["verify_timeout_seconds"] = verify_timeout_seconds
        if verify_deadline_seconds is not None:
            changes["verify_deadline_seconds"] = verify_deadline_seconds
        return _run_tool(propose_project_config_update, root, changes)

    @server.tool(
        name="propose_worktree_restore",
        description=(
            "提议回滚（丢弃）某个会话的 keeper worktree（破坏性操作）：只创建待审批提议，"
            "不会删除任何文件；需用户在 keeper CLI/Web 批准后生效。"
        ),
        annotations=destructive_proposal,
        structured_output=False,
    )
    def propose_worktree_restore_tool(session_id: str) -> str:
        return _run_tool(propose_worktree_restore, root, session_id)

    return server


def run_stdio(root: Path) -> None:
    """以 stdio 传输运行 keeper MCP Server（stdout 只走 MCP 协议）。"""
    build_server(root).run("stdio")


__all__ = [
    "DEFAULT_HTTP_PORT",
    "HTTP_HOST",
    "HTTP_PATH",
    "MCPConfigError",
    "TOKEN_FILE_NAME",
    "BearerTokenMiddleware",
    "build_http_app",
    "build_server",
    "http_token_path",
    "load_or_create_http_token",
    "run_stdio",
    "run_streamable_http",
]
