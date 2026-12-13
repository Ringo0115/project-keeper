#!/usr/bin/env python
# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Cloud execution end-to-end acceptance harness (M7 T7.1).

Runs the real control plane (FastAPI + PostgreSQL + RabbitMQ + Celery) and a
real worker process. By default the Agent command is replaced by a
deterministic test command, so the pipeline is validated without spending
model tokens. Set ``KEEPER_CLOUD_E2E_REAL_AGENT=1`` together with
``KEEPER_PROVIDER`` / ``KEEPER_BASE_URL`` / ``KEEPER_API_KEY`` / ``KEEPER_MODEL``
to additionally run one task through the real keeper CLI and model.

Required environment::

    KEEPER_CLOUD_TEST_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/db
    KEEPER_CLOUD_TEST_BROKER_URL=amqp://user:pass@host:5672//

Optional: ``KEEPER_CLOUD_TEST_PORT`` (default 8126).

Covers: AC-04 (cloud keeps running), AC-05 (branch push), AC-10 (retry),
AC-11 (cancel), AC-13 (idempotency), AC-15 (log redaction). The other ACs are
covered by the unit/component suites listed in the acceptance report.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
TOKEN = "e2e-token"
SECRET = "sk-e2e-supersecret-1234567890"
DB_URL = os.environ.get("KEEPER_CLOUD_TEST_DATABASE_URL", "")
BROKER_URL = os.environ.get("KEEPER_CLOUD_TEST_BROKER_URL", "")
PORT = int(os.environ.get("KEEPER_CLOUD_TEST_PORT", "8126"))

WORKER_ENTRY = """
import sys
sys.path.insert(0, {repo!r})

import keeper.cloud.worker_tasks as wt

REAL_AGENT = {real!r}

def _fake_agent(workspace, prompt):
    if REAL_AGENT and "REAL_AGENT" in prompt:
        return [
            sys.executable, "-m", "keeper",
            "--root", str(workspace.repo),
            "--permission-mode", "full-access",
            "--no-tidy", "--", prompt,
        ]
    if "SLEEP" in prompt:
        code = "import time; time.sleep(30)"
    else:
        code = (
            "import os, time\\n"
            "from pathlib import Path\\n"
            "Path('cloud.txt').write_text(str(time.time()))\\n"
            "print('agent done')\\n"
            "print(os.environ.get('OPENAI_API_KEY', ''))\\n"
        )
    return [sys.executable, "-c", code]

_original = wt.run_cloud_task

def _run(task_id, **kwargs):
    kwargs["agent_command_builder"] = _fake_agent
    return _original(task_id, **kwargs)

wt.run_cloud_task = _run
from keeper.cloud.celery_app import app  # noqa: E402,F401
"""


def _wait(predicate, timeout: float, interval: float = 0.5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _make_repo(base: Path) -> tuple[Path, Path]:
    source = base / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "main")
    _git(source, "config", "user.name", "E2E")
    _git(source, "config", "user.email", "e2e@example.com")
    (source / "README.md").write_text("hello\n", encoding="utf-8")
    _git(source, "add", "-A")
    _git(source, "commit", "-qm", "init")
    bare = base / "remote.git"
    _git(base, "clone", "-q", "--bare", str(source), str(bare))
    return source, bare


def _branch_sha(bare: Path, branch: str) -> str | None:
    result = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


class Harness:
    def __init__(self):
        self.base = Path(tempfile.mkdtemp(prefix="keeper-cloud-e2e-"))
        self.workspaces = self.base / "workspaces"
        self.worker_log: list[str] = []
        self.server = None
        self.thread = None
        self.worker = None

    def env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "KEEPER_CLOUD_DATABASE_URL": DB_URL,
                "KEEPER_CLOUD_BROKER_URL": BROKER_URL,
                "KEEPER_CLOUD_TOKEN": TOKEN,
                "KEEPER_CLOUD_WORKSPACE_ROOT": str(self.workspaces),
                "KEEPER_CLOUD_TASK_TIMEOUT": "300",
                "KEEPER_CLOUD_HEARTBEAT_TIMEOUT": "60",
                "OPENAI_API_KEY": SECRET,
            }
        )
        if os.environ.get("KEEPER_CLOUD_E2E_REAL_AGENT") == "1":
            for name in (
                "KEEPER_PROVIDER",
                "KEEPER_BASE_URL",
                "KEEPER_API_KEY",
                "KEEPER_MODEL",
            ):
                if os.environ.get(name):
                    env[name] = os.environ[name]
            env.setdefault("KEEPER_MAX_TOKENS", "4096")
            env.setdefault("KEEPER_MAX_STEPS", "10")
            env.setdefault("KEEPER_CONTEXT_WINDOW", "128000")
            env["KEEPER_MEMORY_AUTO"] = "0"
            env["KEEPER_FILE_HISTORY"] = "0"
        return env

    def start_api(self):
        # The API runs in this process; point its config at the same stack.
        os.environ.update(self.env())
        from keeper.cloud.api import create_app

        app = create_app()
        config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        if not _wait(lambda: self.server.started, 20):
            raise RuntimeError("cloud API did not start")

    def start_worker(self):
        entry = self.base / "e2e_worker_entry.py"
        entry.write_text(
            WORKER_ENTRY.format(
                repo=str(REPO_ROOT),
                real=os.environ.get("KEEPER_CLOUD_E2E_REAL_AGENT") == "1",
            ),
            encoding="utf-8",
        )
        env = self.env()
        env["PYTHONPATH"] = str(REPO_ROOT)
        self.worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "e2e_worker_entry",
                "worker",
                "--pool=solo",
                "--concurrency=1",
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
            ],
            cwd=str(self.base),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        ready = threading.Event()

        def read():
            for line in self.worker.stdout:
                self.worker_log.append(line.rstrip())
                if "ready." in line:
                    ready.set()

        threading.Thread(target=read, daemon=True).start()
        if not ready.wait(40):
            raise RuntimeError("celery worker did not start:\n" + "\n".join(self.worker_log[-20:]))

    def stop(self):
        from keeper.process_kill import kill_process_tree

        if self.worker is not None:
            kill_process_tree(self.worker.pid)
            try:
                self.worker.wait(timeout=10)
            except Exception:
                pass
        if self.server is not None:
            self.server.should_exit = True
            if self.thread is not None:
                self.thread.join(timeout=5)
        shutil.rmtree(self.base, ignore_errors=True)


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=f"http://127.0.0.1:{PORT}",
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=30,
    )


def _create(client, bare: Path, prompt: str, request_id: str) -> dict:
    response = client.post(
        "/api/v1/tasks",
        json={
            "client_request_id": request_id,
            "owner_user": "e2e",
            "repo_url": str(bare),
            "base_branch": "main",
            "title": "E2E task",
            "prompt": prompt,
            "acceptance_criteria": ["cloud.txt exists"],
            "worker_type": "local_dir",
        },
    )
    response.raise_for_status()
    return response.json()


def _get(client, task_id: str) -> dict:
    response = client.get(f"/api/v1/tasks/{task_id}")
    response.raise_for_status()
    return response.json()


def _wait_status(client, task_id: str, statuses: set[str], timeout: float = 90) -> dict:
    def check():
        value = _get(client, task_id)
        return value if value["status"] in statuses else None

    task = _wait(check, timeout)
    if task is None:
        raise RuntimeError(
            f"task {task_id} did not reach {statuses}; last={_get(client, task_id)}"
        )
    return task


def main() -> int:
    if not DB_URL or not BROKER_URL:
        print(
            "SKIP: set KEEPER_CLOUD_TEST_DATABASE_URL and "
            "KEEPER_CLOUD_TEST_BROKER_URL to run the end-to-end harness.",
            file=sys.stderr,
        )
        return 2

    harness = Harness()
    results: list[tuple[str, bool, str]] = []
    try:
        from keeper.cloud import db
        from keeper.cloud.models import Base

        engine = db.create_db_engine(DB_URL)
        Base.metadata.drop_all(engine)
        db.init_db(engine)
        engine.dispose()

        source, bare = _make_repo(harness.base)
        harness.start_api()
        harness.start_worker()

        with _client() as client:
            # AC-04 / AC-05 / AC-15
            request_id = uuid.uuid4().hex
            created = _create(client, bare, "write a file", request_id)
            task_id = created["id"]
            task = _wait_status(client, task_id, {"succeeded", "failed", "cancelled"})
            branch_sha = _branch_sha(bare, task["target_branch"])
            results.append(
                ("AC-04 cloud completes without a local keeper", task["status"] == "succeeded", task["status"])
            )
            results.append(
                (
                    "AC-05 result pushed to its own branch",
                    bool(task["commit_sha"]) and branch_sha == task["commit_sha"],
                    f"{task['target_branch']} @ {(branch_sha or '')[:12]}",
                )
            )

            logs = client.get(f"/api/v1/tasks/{task_id}/logs?after_id=0&limit=1000").json()
            text = "\n".join(row["content"] for row in logs["logs"])
            results.append(
                (
                    "AC-15 logs redact API keys",
                    SECRET not in text and "***" in text,
                    "redacted" if SECRET not in text else "LEAKED",
                )
            )

            # AC-13 idempotency: same client_request_id returns the same task.
            duplicate = _create(client, bare, "write a file", request_id)
            results.append(
                (
                    "AC-13 duplicate submission is idempotent",
                    duplicate["id"] == task_id,
                    duplicate["id"],
                )
            )

            # AC-10 retry: a second attempt, force-pushing the same branch.
            retried = client.post(f"/api/v1/tasks/{task_id}/retry", json={}).json()
            retried_task = _wait_status(client, task_id, {"succeeded", "failed"})
            new_sha = retried_task["commit_sha"]
            results.append(
                (
                    "AC-10 retry creates a new attempt",
                    retried_task["current_attempt"] == 2
                    and retried["current_attempt"] == 2
                    and new_sha not in (None, task["commit_sha"]),
                    f"attempt {retried_task['current_attempt']}, {new_sha[:12] if new_sha else 'no sha'}",
                )
            )
            results.append(
                (
                    "AC-10 retry force-updates the same branch",
                    _branch_sha(bare, retried_task["target_branch"]) == new_sha,
                    retried_task["target_branch"],
                )
            )

            # AC-11 cancel while running.
            cancel_request = uuid.uuid4().hex
            cancelled = _create(client, bare, "SLEEP", cancel_request)
            _wait_status(client, cancelled["id"], {"running"}, timeout=60)
            client.post(f"/api/v1/tasks/{cancelled['id']}/cancel")
            cancelled_task = _wait_status(
                client, cancelled["id"], {"cancelled", "failed"}, timeout=60
            )
            results.append(
                (
                    "AC-11 cancel stops the task",
                    cancelled_task["status"] == "cancelled",
                    cancelled_task["status"],
                )
            )
            results.append(
                (
                    "AC-14 workspace cleaned after cancel",
                    bool(
                        _wait(
                            lambda: not any(harness.workspaces.iterdir()),
                            15,
                        )
                    ),
                    "clean" if not any(harness.workspaces.iterdir()) else "leftovers",
                )
            )

            if os.environ.get("KEEPER_CLOUD_E2E_REAL_AGENT") == "1":
                real_request = uuid.uuid4().hex
                real_created = _create(
                    client,
                    bare,
                    "REAL_AGENT: Create a file named hello.txt containing exactly: "
                    "hello from cloud. Do not do anything else.",
                    real_request,
                )
                real_task = _wait_status(
                    client,
                    real_created["id"],
                    {"succeeded", "failed", "cancelled"},
                    timeout=300,
                )
                real_branch = real_task["target_branch"]
                shown = subprocess.run(
                    ["git", "--git-dir", str(bare), "show", f"{real_branch}:hello.txt"],
                    capture_output=True,
                    text=True,
                )
                real_logs = client.get(
                    f"/api/v1/tasks/{real_created['id']}/logs?after_id=0&limit=1000"
                ).json()
                real_text = "\n".join(row["content"] for row in real_logs["logs"])
                provider_key = os.environ.get("KEEPER_API_KEY", "")
                results.append(
                    (
                        "Real model agent completes a cloud task",
                        real_task["status"] == "succeeded"
                        and shown.returncode == 0
                        and "hello from cloud" in shown.stdout,
                        real_task["status"]
                        + (
                            f", hello.txt={'ok' if shown.returncode == 0 else 'missing'}"
                        ),
                    )
                )
                results.append(
                    (
                        "Real model logs do not leak the provider key",
                        not provider_key or provider_key not in real_text,
                        "redacted" if not provider_key or provider_key not in real_text else "LEAKED",
                    )
                )

        print(json.dumps(
            [{"check": name, "ok": ok, "detail": detail} for name, ok, detail in results],
            ensure_ascii=False,
            indent=2,
        ))
        failed = [name for name, ok, _ in results if not ok]
        if failed:
            print("FAILED: " + ", ".join(failed), file=sys.stderr)
            return 1
        print("E2E ACCEPTANCE OK")
        return 0
    finally:
        harness.stop()


if __name__ == "__main__":
    raise SystemExit(main())
