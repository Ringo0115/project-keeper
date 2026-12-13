# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""M5 本地云端客户端：鉴权头、幂等状态码、错误解析、网络失败与脱敏。"""

from __future__ import annotations

import httpx
import pytest

from keeper.cloud_client import (
    CloudClient,
    CloudClientError,
    mask_credentials,
    normalize_base_url,
)

TASK = {
    "id": "11111111-2222-3333-4444-555555555555",
    "repo_url": "https://alice:secret@example.com/acme/app.git",
    "status": "queued",
    "target_branch": "keeper/fix-123456",
}


def _client(handler, *, token="test-token", timeout=5.0):
    return CloudClient(
        "https://cloud.example.com/",
        token,
        timeout=timeout,
        transport=httpx.MockTransport(handler),
    )


def test_create_task_sends_auth_and_distinguishes_created():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = request.content.decode("utf-8")
        return httpx.Response(201, json=TASK)

    task, created = _client(handler).create_task(
        {"client_request_id": "r1", "repo_url": "https://example.com/a.git"}
    )
    assert created is True
    assert task["id"] == TASK["id"]
    assert seen["method"] == "POST"
    assert seen["url"] == "https://cloud.example.com/api/v1/tasks"
    assert seen["auth"] == "Bearer test-token"
    assert "client_request_id" in seen["body"]

    def idempotent(request):
        return httpx.Response(200, json=TASK)

    task, created = _client(idempotent).create_task({"client_request_id": "r1"})
    assert created is False


def test_cloud_error_payload_is_parsed():
    def handler(request):
        return httpx.Response(
            409,
            json={"code": "INVALID_STATE_TRANSITION", "message": "already running"},
        )

    with pytest.raises(CloudClientError) as excinfo:
        _client(handler).retry_task("abc")
    assert excinfo.value.code == "INVALID_STATE_TRANSITION"
    assert excinfo.value.status_code == 409
    assert excinfo.value.message == "already running"


def test_logs_use_cursor_query_parameters():
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(
            200,
            json={"logs": [], "next_after_id": 12, "has_more": False},
        )

    result = _client(handler).get_logs("abc", after_id=7, limit=50)
    assert result["next_after_id"] == 12
    assert seen["params"] == {"after_id": "7", "limit": "50"}


def test_retry_and_cancel_are_post_requests():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json=TASK)

    client = _client(handler)
    client.retry_task("abc", extra_instruction="add tests")
    client.cancel_task("abc")
    assert calls[0][0] == "POST"
    assert calls[0][1] == "/api/v1/tasks/abc/retry"
    assert b"add tests" in calls[0][2]
    assert calls[1][1] == "/api/v1/tasks/abc/cancel"


def test_network_and_timeout_errors_are_normalized():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(CloudClientError) as excinfo:
        _client(refuse).healthz()
    assert excinfo.value.code == "CLOUD_UNREACHABLE"

    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(CloudClientError) as excinfo:
        _client(slow).healthz()
    assert excinfo.value.code == "CLOUD_TIMEOUT"


def test_check_accepts_404_as_valid_auth():
    def handler(request):
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(
            404, json={"code": "TASK_NOT_FOUND", "message": "not found"}
        )

    result = _client(handler).check()
    assert result["ok"] is True


def test_check_reports_invalid_token_and_missing_token():
    def unauthorized(request):
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(
            401, json={"code": "UNAUTHORIZED", "message": "invalid bearer token"}
        )

    result = _client(unauthorized).check()
    assert result["ok"] is False
    assert result["code"] == "UNAUTHORIZED"

    result = _client(unauthorized, token="").check()
    assert result["ok"] is False
    assert result["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "value",
    [
        "https://cloud.example.com/",
        "http://127.0.0.1:8000/prefix/",
    ],
)
def test_normalize_base_url_accepts_http_urls(value):
    assert not normalize_base_url(value).endswith("/")


@pytest.mark.parametrize(
    "value",
    ["", "ftp://example.com", "not-a-url", "https://example.com/?x=1", "https://exa mple.com"],
)
def test_normalize_base_url_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        normalize_base_url(value)


def test_mask_credentials_hides_userinfo():
    masked = mask_credentials("https://alice:secret@example.com/a.git")
    assert masked == "https://***@example.com/a.git"
    assert mask_credentials("https://example.com/a.git") == "https://example.com/a.git"
