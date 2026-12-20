# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M5 本地后端：设置保存、Git 前置检查、控制面代理与本地验收。"""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402

from keeper.cloud_client import CloudClientError  # noqa: E402
from keeper.projects import register_project  # noqa: E402
from keeper.web import cloud_routes  # noqa: E402
from keeper.web.app import create_app  # noqa: E402


def _client() -> TestClient:
    return TestClient(create_app())


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _project_id() -> str:
    return "p" + uuid.uuid4().hex[:10]


@pytest.fixture()
def repo(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-b", "main")
    _git(source, "config", "user.name", "Test")
    _git(source, "config", "user.email", "test@example.com")
    (source / "README.md").write_text("hello\n", encoding="utf-8")
    _git(source, "add", "-A")
    _git(source, "commit", "-m", "init")
    bare = tmp_path / "remote.git"
    _git(tmp_path, "clone", "--bare", str(source), str(bare))

    project = tmp_path / "project"
    _git(tmp_path, "clone", str(bare), str(project))
    _git(project, "config", "user.name", "Test")
    _git(project, "config", "user.email", "test@example.com")
    return SimpleNamespace(project=project, bare=bare, source=source, tmp=tmp_path)


class FakeCloud:
    def __init__(self, task: dict | None = None):
        self.task = task or {
            "id": "abc123",
            "repo_url": "https://alice:secret@example.com/acme/app.git",
            "status": "succeeded",
            "target_branch": "keeper/fix-123456",
            "base_branch": "main",
            "commit_sha": "deadbeef",
        }
        self.calls: list[tuple] = []

    def create_task(self, payload):
        self.calls.append(("create", payload))
        task = dict(self.task)
        task.update({"repo_url": payload["repo_url"], "status": "queued"})
        return task, True

    def get_task(self, task_id):
        self.calls.append(("get", task_id))
        return dict(self.task)

    def get_logs(self, task_id, *, after_id=0, limit=200):
        self.calls.append(("logs", task_id, after_id, limit))
        return {"logs": [], "next_after_id": after_id, "has_more": False}

    def retry_task(self, task_id, *, extra_instruction=None):
        self.calls.append(("retry", task_id, extra_instruction))
        task = dict(self.task)
        task["status"] = "queued"
        return task

    def cancel_task(self, task_id):
        self.calls.append(("cancel", task_id))
        task = dict(self.task)
        task["status"] = "cancelled"
        return task


# --------------------------------------------------------------------- settings


def test_cloud_settings_defaults_and_secret_handling():
    client = _client()
    assert client.get("/api/v2/cloud/settings").json() == {
        "base_url": "",
        "token_set": False,
        "configured": False,
    }

    saved = client.put(
        "/api/v2/cloud/settings",
        json={"base_url": "https://cloud.example.com/", "token": "secret-token"},
    )
    assert saved.status_code == 200
    assert saved.json() == {
        "base_url": "https://cloud.example.com",
        "token_set": True,
        "configured": True,
    }
    assert "secret-token" not in saved.text

    # 只改地址时 Token 保留；空 Token 表示清除。
    assert client.put(
        "/api/v2/cloud/settings", json={"base_url": "https://cloud2.example.com"}
    ).json()["token_set"] is True
    assert client.put(
        "/api/v2/cloud/settings", json={"token": ""}
    ).json()["token_set"] is False

    assert client.put(
        "/api/v2/cloud/settings", json={"base_url": "not-a-url"}
    ).status_code == 400


def test_test_connection_without_config_is_a_clear_failure():
    response = _client().post("/api/v2/cloud/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "CLOUD_NOT_CONFIGURED"


# -------------------------------------------------------------------- preflight


def test_preflight_blocks_non_git_project(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    project = register_project(plain, project_id=_project_id())
    check = _client().get(
        "/api/v2/cloud/preflight", params={"project_id": project.id}
    ).json()
    assert check["is_git"] is False
    assert check["blocked"] is True
    assert check["blockers"][0]["code"] == "NOT_A_GIT_REPO"


def test_preflight_blocks_repo_without_remote(tmp_path):
    folder = tmp_path / "noremote"
    folder.mkdir()
    _git(folder, "init", "-b", "main")
    _git(folder, "config", "user.name", "Test")
    _git(folder, "config", "user.email", "test@example.com")
    (folder / "a.txt").write_text("a\n", encoding="utf-8")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-m", "init")
    project = register_project(folder, project_id=_project_id())

    check = _client().get(
        "/api/v2/cloud/preflight", params={"project_id": project.id}
    ).json()
    assert check["is_git"] is True
    assert check["blocked"] is True
    assert [item["code"] for item in check["blockers"]] == ["NO_REMOTE"]


def test_preflight_blocks_repo_without_commits(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    _git(folder, "init", "-b", "main")
    _git(folder, "remote", "add", "origin", "https://example.com/a.git")
    project = register_project(folder, project_id=_project_id())

    check = _client().get(
        "/api/v2/cloud/preflight", params={"project_id": project.id}
    ).json()
    assert check["blocked"] is True
    assert {item["code"] for item in check["blockers"]} == {"NO_COMMITS"}


def test_preflight_warns_about_uncommitted_changes(repo):
    project = register_project(repo.project, project_id=_project_id())
    (repo.project / "dirty.txt").write_text("dirty\n", encoding="utf-8")

    check = _client().get(
        "/api/v2/cloud/preflight", params={"project_id": project.id}
    ).json()
    assert check["blocked"] is False
    assert check["is_git"] is True
    assert check["has_commits"] is True
    assert check["uncommitted"] is True
    assert check["warnings"][0]["code"] == "UNCOMMITTED_CHANGES"
    assert "不会同步到云端" in check["warnings"][0]["message"]


def test_preflight_masks_remote_credentials(repo):
    _git(
        repo.project,
        "remote",
        "set-url",
        "origin",
        "https://alice:secret@example.com/acme/app.git",
    )
    project = register_project(repo.project, project_id=_project_id())
    check = _client().get(
        "/api/v2/cloud/preflight", params={"project_id": project.id}
    ).json()
    assert check["remote_url"] == "https://***@example.com/acme/app.git"
    assert "secret" not in str(check)


# --------------------------------------------------------------------- dispatch


def test_dispatch_blocks_before_calling_cloud(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    project = register_project(plain, project_id=_project_id())
    fake = FakeCloud()
    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: fake)

    response = _client().post(
        "/api/v2/cloud/tasks",
        json={
            "project_id": project.id,
            "client_request_id": "r1",
            "title": "Fix",
            "prompt": "fix it",
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "CLOUD_PREFLIGHT_BLOCKED"
    assert fake.calls == []


def test_dispatch_sends_metadata_and_masks_response(repo, monkeypatch):
    _git(
        repo.project,
        "remote",
        "set-url",
        "origin",
        "https://alice:secret@example.com/acme/app.git",
    )
    project = register_project(repo.project, project_id=_project_id())
    fake = FakeCloud()
    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: fake)

    response = _client().post(
        "/api/v2/cloud/tasks",
        json={
            "project_id": project.id,
            "client_request_id": "r1",
            "title": "Fix login",
            "prompt": "修复登录",
            "acceptance_criteria": ["登录成功"],
            "worker_type": "docker",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created"] is True
    assert body["task"]["repo_url"] == "https://***@example.com/acme/app.git"
    assert "secret" not in response.text

    payload = fake.calls[0][1]
    assert payload["repo_url"] == "https://alice:secret@example.com/acme/app.git"
    assert payload["base_branch"] == "main"
    assert payload["acceptance_criteria"] == ["登录成功"]
    assert payload["worker_type"] == "docker"


def test_dispatch_rejects_local_dir_worker_type(repo, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    fake = FakeCloud()
    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: fake)

    response = _client().post(
        "/api/v2/cloud/tasks",
        json={
            "project_id": project.id,
            "client_request_id": "r1",
            "prompt": "fix",
            "worker_type": "local_dir",
        },
    )
    assert response.status_code == 400
    assert fake.calls == []


def test_dispatch_allows_dirty_worktree_with_warning(repo, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    (repo.project / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    fake = FakeCloud()
    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: fake)

    response = _client().post(
        "/api/v2/cloud/tasks",
        json={
            "project_id": project.id,
            "client_request_id": "r1",
            "prompt": "fix",
        },
    )
    assert response.status_code == 201
    assert fake.calls and fake.calls[0][0] == "create"


def test_proxy_task_logs_retry_cancel(repo, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    fake = FakeCloud()
    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: fake)
    client = _client()

    assert client.get("/api/v2/cloud/tasks/abc123").json()["task"]["id"] == "abc123"
    logs = client.get(
        "/api/v2/cloud/tasks/abc123/logs", params={"after_id": 3, "limit": 25}
    ).json()
    assert logs == {"logs": [], "next_after_id": 3, "has_more": False}
    assert client.post(
        "/api/v2/cloud/tasks/abc123/retry",
        json={"extra_instruction": "add tests"},
    ).json()["task"]["status"] == "queued"
    assert client.post(
        "/api/v2/cloud/tasks/abc123/cancel"
    ).json()["task"]["status"] == "cancelled"
    assert ("logs", "abc123", 3, 25) in fake.calls
    assert ("retry", "abc123", "add tests") in fake.calls
    assert ("cancel", "abc123") in fake.calls
    assert project.id  # project registered; proxy routes only need the task id


def test_proxy_masks_task_credentials(repo, monkeypatch):
    register_project(repo.project, project_id=_project_id())
    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: FakeCloud())
    response = _client().get("/api/v2/cloud/tasks/abc123")
    assert "secret" not in response.text
    assert response.json()["task"]["repo_url"].startswith("https://***@")


def test_proxy_model_config_round_trip(monkeypatch):
    calls = []

    class FakeModelCloud:
        def get_model_config(self):
            calls.append(("get",))
            return {
                "provider": "anthropic",
                "base_url": "https://up.example/api",
                "model": "deepseek-v4.1-flash",
                "api_key_set": True,
                "api_key_hint": "••••a1b2",
            }

        def put_model_config(self, patch):
            calls.append(("put", patch))
            return {
                "provider": patch.get("provider", "anthropic"),
                "model": patch.get("model", "deepseek-v4.1-flash"),
                "api_key_set": True,
                "api_key_hint": "••••a1b2",
            }

        def test_model_config(self):
            calls.append(("test",))
            return {
                "ok": True,
                "code": None,
                "message": "model call succeeded",
                "provider": "anthropic",
                "model": "deepseek-v4.1-flash",
                "latency_ms": 12,
            }

    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: FakeModelCloud())
    client = _client()
    got = client.get("/api/v2/cloud/model-config")
    assert got.status_code == 200
    assert got.json()["config"]["api_key_set"] is True
    assert "api_key\"" not in got.text

    put = client.put(
        "/api/v2/cloud/model-config",
        json={"model": "new-model", "reasoning_effort": "high"},
    )
    assert put.status_code == 200
    assert put.json()["config"]["model"] == "new-model"

    tested = client.post("/api/v2/cloud/model-config/test")
    assert tested.status_code == 200
    assert tested.json()["ok"] is True
    assert ("put", {"model": "new-model", "reasoning_effort": "high"}) in calls
    assert ("test",) in calls


def test_model_config_requires_cloud_connection():
    client = _client()
    response = client.get("/api/v2/cloud/model-config")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "CLOUD_NOT_CONFIGURED"
    assert client.post("/api/v2/cloud/model-config/test").status_code == 409


def test_proxy_maps_cloud_task_not_found(repo, monkeypatch):
    register_project(repo.project, project_id=_project_id())

    class Missing(FakeCloud):
        def get_task(self, task_id):
            raise CloudClientError("TASK_NOT_FOUND", "missing", status_code=404)

    monkeypatch.setattr(cloud_routes, "_cloud_client", lambda: Missing())
    response = _client().get("/api/v2/cloud/tasks/abc123")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "TASK_NOT_FOUND"


# ---------------------------------------------------------------- acceptance


@pytest.fixture()
def cloud_branch(repo):
    work = repo.tmp / "cloud-work"
    _git(repo.tmp, "clone", str(repo.bare), str(work))
    _git(work, "config", "user.name", "Cloud")
    _git(work, "config", "user.email", "cloud@example.com")
    _git(work, "checkout", "-b", "keeper/fix-abc123")
    (work / "cloud.txt").write_text("hello from cloud\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "cloud change")
    _git(work, "push", "origin", "keeper/fix-abc123")
    sha = _git(work, "rev-parse", "HEAD").stdout.strip()
    return SimpleNamespace(branch="keeper/fix-abc123", sha=sha)


def _task_for(cloud_branch: SimpleNamespace) -> dict:
    return {
        "id": "abc123",
        "repo_url": "https://example.com/acme/app.git",
        "status": "succeeded",
        "target_branch": cloud_branch.branch,
        "base_branch": "main",
        "commit_sha": cloud_branch.sha,
    }


def test_diff_fetches_cloud_branch(repo, cloud_branch, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    monkeypatch.setattr(
        cloud_routes, "_cloud_client", lambda: FakeCloud(_task_for(cloud_branch))
    )

    response = _client().get(
        "/api/v2/cloud/tasks/abc123/diff",
        params={"project_id": project.id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["branch"] == cloud_branch.branch
    assert body["commit_sha"] == cloud_branch.sha
    assert "cloud.txt" in body["stat"]
    assert "hello from cloud" in body["diff"]


def test_checkout_cloud_branch(repo, cloud_branch, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    monkeypatch.setattr(
        cloud_routes, "_cloud_client", lambda: FakeCloud(_task_for(cloud_branch))
    )

    response = _client().post(
        "/api/v2/cloud/tasks/abc123/checkout", json={"project_id": project.id}
    )
    assert response.status_code == 200, response.text
    assert _git(repo.project, "branch", "--show-current").stdout.strip() == cloud_branch.branch
    assert (repo.project / "cloud.txt").read_text(encoding="utf-8") == "hello from cloud\n"


def test_merge_cloud_branch_fast_forward(repo, cloud_branch, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    monkeypatch.setattr(
        cloud_routes, "_cloud_client", lambda: FakeCloud(_task_for(cloud_branch))
    )

    response = _client().post(
        "/api/v2/cloud/tasks/abc123/merge", json={"project_id": project.id}
    )
    assert response.status_code == 200, response.text
    assert _git(repo.project, "branch", "--show-current").stdout.strip() == "main"
    assert _git(repo.project, "rev-parse", "HEAD").stdout.strip() == cloud_branch.sha
    assert (repo.project / "cloud.txt").exists()


def test_merge_refuses_dirty_worktree(repo, cloud_branch, monkeypatch):
    project = register_project(repo.project, project_id=_project_id())
    (repo.project / "README.md").write_text("dirty\n", encoding="utf-8")
    monkeypatch.setattr(
        cloud_routes, "_cloud_client", lambda: FakeCloud(_task_for(cloud_branch))
    )

    response = _client().post(
        "/api/v2/cloud/tasks/abc123/merge", json={"project_id": project.id}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "LOCAL_CHANGES"
