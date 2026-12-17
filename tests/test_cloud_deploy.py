# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""「部署到我的云服务器」：参数校验、远程脚本、后台任务与本地路由。"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402

from keeper import cloud_deploy  # noqa: E402
from keeper.web.app import create_app  # noqa: E402


def _wait_job(job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = cloud_deploy.get_deploy_job(job_id)
        assert job is not None
        if job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("deployment job did not finish")


@pytest.fixture(autouse=True)
def _reset_deploy_state(monkeypatch):
    monkeypatch.setattr(cloud_deploy, "_JOBS", {})
    monkeypatch.setattr(cloud_deploy, "_ACTIVE_ID", None)


# ------------------------------------------------------------------ validation


def test_validate_payload_defaults_and_trimming():
    params = cloud_deploy.validate_deploy_payload({"host": " 203.0.113.10 "})
    assert params["host"] == "203.0.113.10"
    assert params["user"] == "ubuntu"
    assert params["port"] == 22
    assert params["api_port"] == 80
    assert params["repo_url"] == cloud_deploy.DEFAULT_REPO_URL
    assert params["branch"] == cloud_deploy.DEFAULT_BRANCH
    assert params["pypi_index"] == cloud_deploy.DEFAULT_PYPI_INDEX
    assert params["private_key"] == ""
    assert params["key_path"] == ""


@pytest.mark.parametrize(
    "payload, fragment",
    [
        ({}, "host"),
        ({"host": "bad host"}, "host"),
        ({"host": "-oProxyCommand=x"}, "host"),
        ({"host": "example.com", "user": "root;rm"}, "user"),
        ({"host": "example.com", "port": 0}, "port"),
        ({"host": "example.com", "port": 70000}, "port"),
        ({"host": "example.com", "api_port": "abc"}, "api_port"),
        ({"host": "example.com", "repo_url": "ftp://x/y"}, "repo_url"),
        ({"host": "example.com", "branch": "../evil"}, "branch"),
        ({"host": "example.com", "branch": "-bad"}, "branch"),
        ({"host": "example.com", "pypi_index": "not-a-url"}, "pypi_index"),
        ({"host": "example.com", "private_key": "hello"}, "private key"),
        ({"host": "example.com", "key_path": "/definitely/missing.pem"}, "key file"),
    ],
)
def test_validate_payload_rejects_bad_input(payload, fragment):
    with pytest.raises(cloud_deploy.DeployError) as exc:
        cloud_deploy.validate_deploy_payload(payload)
    assert exc.value.code == "DEPLOY_VALIDATION_ERROR"
    assert fragment in exc.value.message


def test_remote_script_quotes_values_and_emits_markers():
    script = cloud_deploy.build_remote_script(
        repo_url="https://github.com/acme/keeper.git",
        branch="main",
        pypi_index="https://pypi.tuna.tsinghua.edu.cn/simple",
        api_port=8080,
    )
    assert "REPO=https://github.com/acme/keeper.git" in script
    assert "BRANCH=main" in script
    assert "API_PORT=8080" in script
    assert "TARGET=/opt/keeper-cloud" in script
    assert "__KEEPER_DEPLOY_TOKEN__=" in script
    assert "__KEEPER_DEPLOY_PORT__=" in script
    assert "docker compose" not in script or "compose build" in script
    assert "dk compose build --build-arg PIP_INDEX_URL=\"$MIRROR\"" in script
    assert "KEEPER_CLOUD_TOKEN=" in script
    assert "KEEPER_CLOUD_DB_PASSWORD=" in script
    # 已有 .env 时沿用旧 Token，不覆盖配置文件。
    assert "if [ ! -f \"$ENV_FILE\" ]" in script


# ------------------------------------------------------------------ job runner


def test_deploy_job_succeeds_and_hides_token(monkeypatch):
    captured = {}
    key_paths = []

    def fake_execute(command, script, on_line):
        captured["command"] = command
        captured["script"] = script
        for part in command:
            if part.endswith(".pem"):
                key_paths.append(part)
        on_line("[deploy] fetching code (main)...")
        on_line("__KEEPER_DEPLOY_PORT__=8080")
        on_line("__KEEPER_DEPLOY_TOKEN__=super-secret-token-123")
        return 0

    def fake_probe(base_url, token, *, attempts=10):
        captured["probe"] = (base_url, token)
        return True, ""

    saved = {}
    monkeypatch.setattr(cloud_deploy, "_execute_ssh", fake_execute)
    monkeypatch.setattr(cloud_deploy, "_probe_health", fake_probe)

    started = cloud_deploy.start_deploy(
        {
            "host": "203.0.113.10",
            "user": "ubuntu",
            "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n",
            "api_port": 8080,
        },
        on_success=lambda base_url, token: saved.update(
            {"base_url": base_url, "token": token}
        ),
    )
    job = _wait_job(started["id"])

    assert job["state"] == "succeeded"
    assert job["base_url"] == "http://203.0.113.10:8080"
    assert job["error"] == ""
    joined = "\n".join(job["logs"])
    assert "super-secret-token-123" not in joined
    assert "__KEEPER_DEPLOY_TOKEN__" not in joined
    assert "__KEEPER_DEPLOY_PORT__" not in joined
    assert "[deploy] fetching code (main)..." in joined
    assert saved == {
        "base_url": "http://203.0.113.10:8080",
        "token": "super-secret-token-123",
    }
    assert captured["probe"] == (
        "http://203.0.113.10:8080",
        "super-secret-token-123",
    )
    assert key_paths and not __import__("os").path.exists(key_paths[0])
    assert "IdentitiesOnly=yes" in captured["command"]
    assert "ubuntu@203.0.113.10" in captured["command"]


def test_deploy_job_default_port_builds_bare_base_url(monkeypatch):
    monkeypatch.setattr(
        cloud_deploy,
        "_execute_ssh",
        lambda command, script, on_line: (
            on_line("__KEEPER_DEPLOY_TOKEN__=tok-1234567890") or 0
        ),
    )
    seen = {}
    monkeypatch.setattr(
        cloud_deploy,
        "_probe_health",
        lambda base_url, token, *, attempts=10: seen.update(
            {"base_url": base_url}
        )
        or (True, ""),
    )
    started = cloud_deploy.start_deploy({"host": "203.0.113.10"})
    job = _wait_job(started["id"])
    assert job["state"] == "succeeded"
    assert job["base_url"] == "http://203.0.113.10"
    assert seen["base_url"] == "http://203.0.113.10"


def test_deploy_job_reports_remote_failure_and_health_failure(monkeypatch):
    called = []
    monkeypatch.setattr(
        cloud_deploy,
        "_execute_ssh",
        lambda command, script, on_line: (on_line("docker compose up failed") or 17),
    )
    started = cloud_deploy.start_deploy({"host": "203.0.113.10", "key_path": ""})
    job = _wait_job(started["id"])
    assert job["state"] == "failed"
    assert job["error_code"] == "DEPLOY_FAILED"
    assert "exit 17" in job["error"]
    assert "docker compose up failed" in "\n".join(job["logs"])
    assert called == []

    monkeypatch.setattr(
        cloud_deploy,
        "_execute_ssh",
        lambda command, script, on_line: (
            on_line("__KEEPER_DEPLOY_TOKEN__=tok-abcdef1234") or 0
        ),
    )
    monkeypatch.setattr(
        cloud_deploy, "_probe_health", lambda base_url, token, *, attempts=10: (False, "connection failed")
    )
    started = cloud_deploy.start_deploy({"host": "203.0.113.10"})
    job = _wait_job(started["id"])
    assert job["state"] == "failed"
    assert job["error_code"] == "HEALTH_CHECK_FAILED"
    assert "203.0.113" not in (job["error"] or "") or "security group" in job["error"]


def test_deploy_rejects_concurrent_job(monkeypatch):
    import threading

    gate = threading.Event()
    started_evt = threading.Event()

    def blocking_execute(command, script, on_line):
        started_evt.set()
        gate.wait(timeout=5)
        on_line("__KEEPER_DEPLOY_TOKEN__=tok-zzzzzzzzzz")
        return 0

    monkeypatch.setattr(cloud_deploy, "_execute_ssh", blocking_execute)
    monkeypatch.setattr(
        cloud_deploy, "_probe_health", lambda base_url, token, *, attempts=10: (True, "")
    )
    first = cloud_deploy.start_deploy({"host": "203.0.113.10"})
    assert started_evt.wait(timeout=2)
    with pytest.raises(cloud_deploy.DeployError) as exc:
        cloud_deploy.start_deploy({"host": "203.0.113.11"})
    assert exc.value.code == "DEPLOY_IN_PROGRESS"
    gate.set()
    assert _wait_job(first["id"])["state"] == "succeeded"


# ------------------------------------------------------------------ local API


def test_local_deploy_routes_start_poll_and_save_settings(monkeypatch):
    monkeypatch.setattr(
        cloud_deploy,
        "_execute_ssh",
        lambda command, script, on_line: (
            on_line("[deploy] cloud services started")
            or on_line("__KEEPER_DEPLOY_PORT__=80")
            or on_line("__KEEPER_DEPLOY_TOKEN__=route-token-abc123")
            or 0
        ),
    )
    monkeypatch.setattr(
        cloud_deploy, "_probe_health", lambda base_url, token, *, attempts=10: (True, "")
    )
    client = TestClient(create_app())

    started = client.post(
        "/api/v2/cloud/deploy",
        json={"host": "203.0.113.10", "user": "ubuntu", "api_port": 80},
    )
    assert started.status_code == 200, started.text
    job_id = started.json()["job"]["id"]
    polled = client.get(f"/api/v2/cloud/deploy/{job_id}")
    assert polled.status_code == 200
    job = _wait_job(job_id)
    via_api = client.get(f"/api/v2/cloud/deploy/{job_id}").json()["job"]
    assert via_api["state"] == "succeeded", job
    assert "route-token-abc123" not in str(via_api)

    settings = client.get("/api/v2/cloud/settings").json()
    assert settings["base_url"] == "http://203.0.113.10"
    assert settings["token_set"] is True
    assert settings["configured"] is True


def test_local_deploy_routes_validate_and_404():
    client = TestClient(create_app())
    bad = client.post("/api/v2/cloud/deploy", json={"host": ""})
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "DEPLOY_VALIDATION_ERROR"
    missing = client.get("/api/v2/cloud/deploy/nope")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "DEPLOY_NOT_FOUND"
