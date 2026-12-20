# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""验收 Hook 演示：Agent 故意写出错误代码 → Hook 拦截 → 回传报错 → 自修通过。

不调用真实 LLM：用一个假 Agent 命令模拟两轮执行；工作区、Git、SQLite
与 Worker 状态机都是真实的。直接运行：

    python scripts/demo_verification_hook.py
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from keeper.cloud import db, service, worker_tasks  # noqa: E402
from keeper.cloud.config import CloudConfig  # noqa: E402
from keeper.cloud.models import CloudTask, CloudTaskLog  # noqa: E402
from keeper.cloud.runners.local_dir import LocalDirRunner  # noqa: E402
from keeper.cloud.schemas import TaskCreateRequest  # noqa: E402
from sqlalchemy import select  # noqa: E402


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _verify_command() -> str:
    code = (
        "import pathlib, sys\n"
        "p = pathlib.Path('hello.txt')\n"
        "text = p.read_text(encoding='utf-8') if p.exists() else '<missing>'\n"
        "if text != 'hi':\n"
        "    sys.stderr.write('AssertionError: hello.txt should be hi, got ' + repr(text) + '\\n')\n"
        "    sys.exit(1)\n"
    )
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="keeper-verify-demo-"))
    source = base / "source"
    source.mkdir()
    _git(source, "init", "-b", "main")
    _git(source, "config", "user.name", "Demo")
    _git(source, "config", "user.email", "demo@example.com")
    (source / "README.md").write_text("demo\n", encoding="utf-8")
    _git(source, "add", "-A")
    _git(source, "commit", "-m", "init")
    bare = base / "remote.git"
    _git(base, "clone", "--bare", str(source), str(bare))

    url = f"sqlite+pysqlite:///{(base / 'cloud.db').as_posix()}"
    engine = db.create_db_engine(url)
    db.init_db(engine)
    factory = db.create_session_factory(engine)
    config = CloudConfig(
        database_url=url,
        broker_url="memory://",
        token="demo",
        workspace_root=str(base / "workspaces"),
        task_timeout_seconds=60,
        verify_commands=(_verify_command(),),
        verify_max_retries=2,
    )
    request = TaskCreateRequest(
        client_request_id=uuid.uuid4().hex,
        repo_url=str(bare),
        base_branch="main",
        title="创建 hello.txt",
        prompt="在仓库根目录创建 hello.txt，内容为 hi",
        acceptance_criteria=["hello.txt 内容为 hi"],
    )
    with db.session_scope(factory) as session:
        task, _ = service.create_task(session, request, config, enqueue=lambda _id: "demo")
        task_id = task.id

    rounds = {"n": 0}

    def fake_agent(workspace, prompt):
        rounds["n"] += 1
        # 第一轮故意写错（模拟 Agent 写出有缺陷的实现）；第二轮看到 Hook
        # 回传的报错后修复。
        value = "oops" if rounds["n"] == 1 else "hi"
        return [
            sys.executable,
            "-c",
            f"from pathlib import Path; Path('hello.txt').write_text({value!r}, encoding='utf-8')",
        ]

    final = worker_tasks.run_cloud_task(
        task_id,
        session_factory=factory,
        config=config,
        runner=LocalDirRunner(base / "workspaces"),
        agent_command_builder=fake_agent,
    )

    with db.session_scope(factory) as session:
        task = session.get(CloudTask, task_id)
        rows = session.scalars(
            select(CloudTaskLog)
            .where(CloudTaskLog.task_id == task_id)
            .order_by(CloudTaskLog.id)
        ).all()
    print(f"=== task final status: {final} ===")
    print(f"commit_sha: {task.commit_sha}")
    print(f"diff: {task.diff_summary}")
    print(f"agent invocations: {rounds['n']}")
    print("=== task log trace ===")
    for row in rows:
        for line in row.content.splitlines():
            print(f"[{row.stream}] {line}")
    engine.dispose()
    return 0 if final == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
