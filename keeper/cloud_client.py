# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""本地 keeper 调用云端控制面的 HTTP 客户端。

只传任务元数据；代码与产物全部走 Git Remote。所有错误统一成
``CloudClientError``，带上云端错误码或本地网络错误码，供 Web 路由展示。
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

import httpx

DEFAULT_TIMEOUT_SECONDS = 30.0
CONNECT_TIMEOUT_SECONDS = 5.0
HEALTH_TIMEOUT_SECONDS = 8.0

_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")


class CloudClientError(Exception):
    """云端不可达、鉴权失败或返回了非 2xx。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
    ):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(f"{code}: {message}")


def normalize_base_url(raw: str) -> str:
    """校验并规范化云端地址；非法时抛 ``ValueError``。"""

    value = (raw or "").strip().rstrip("/")
    if not value:
        raise ValueError("cloud base url is empty")
    if any(char.isspace() for char in value):
        raise ValueError("cloud base url must not contain whitespace")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("cloud base url must be an http(s) URL")
    if parts.query or parts.fragment:
        raise ValueError("cloud base url must not contain query or fragment")
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def mask_credentials(value: str | None) -> str | None:
    """把 URL 里的 ``user:token@`` 换成 ``***@``，用于前端展示。"""

    if not isinstance(value, str):
        return value
    return _URL_CREDENTIALS.sub(r"\1***@", value)


class CloudClient:
    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = normalize_base_url(base_url)
        self.token = token or ""
        self.timeout = timeout
        self.transport = transport

    # ------------------------------------------------------------------ core

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        expected: tuple[int, ...] = (200,),
    ) -> tuple[int, dict]:
        timeout = httpx.Timeout(
            self.timeout,
            connect=min(CONNECT_TIMEOUT_SECONDS, self.timeout),
            read=self.timeout,
        )
        try:
            with httpx.Client(
                timeout=timeout,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.request(
                    method,
                    self._url(path),
                    headers=self._headers(),
                    json=json,
                    params=params,
                )
        except httpx.TimeoutException as exc:
            raise CloudClientError(
                "CLOUD_TIMEOUT", "cloud service timed out"
            ) from exc
        except httpx.RequestError as exc:
            raise CloudClientError(
                "CLOUD_UNREACHABLE", f"cannot reach cloud service: {exc}"
            ) from exc

        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            payload = {}

        if response.status_code not in expected:
            code = payload.get("code") or f"HTTP_{response.status_code}"
            message = payload.get("message") or (
                response.text.strip()[:500] or response.reason_phrase
            )
            raise CloudClientError(
                str(code), str(message), status_code=response.status_code
            )
        return response.status_code, payload

    # ------------------------------------------------------------------- API

    def healthz(self) -> dict:
        _, payload = self._request("GET", "/healthz")
        return payload

    def check(self) -> dict:
        """地址 + Token 的可用性检查；不抛异常，返回可展示的结果。"""

        try:
            self.healthz()
        except CloudClientError as exc:
            return {
                "ok": False,
                "stage": "healthz",
                "code": exc.code,
                "message": exc.message,
            }
        if not self.token:
            return {
                "ok": False,
                "stage": "auth",
                "code": "UNAUTHORIZED",
                "message": "cloud token is not configured",
            }
        try:
            self.get_task("__keeper_connection_test__")
        except CloudClientError as exc:
            if exc.status_code == 404:
                return {
                    "ok": True,
                    "stage": "auth",
                    "code": None,
                    "message": "cloud is reachable and the token is valid",
                }
            return {
                "ok": False,
                "stage": "auth",
                "code": exc.code,
                "message": exc.message,
            }
        return {
            "ok": True,
            "stage": "auth",
            "code": None,
            "message": "cloud is reachable and the token is valid",
        }

    def create_task(self, payload: dict) -> tuple[dict, bool]:
        status, data = self._request(
            "POST", "/api/v1/tasks", json=payload, expected=(200, 201)
        )
        return data, status == 201

    def get_task(self, task_id: str) -> dict:
        _, data = self._request("GET", f"/api/v1/tasks/{task_id}")
        return data

    def get_logs(
        self, task_id: str, *, after_id: int = 0, limit: int = 200
    ) -> dict:
        _, data = self._request(
            "GET",
            f"/api/v1/tasks/{task_id}/logs",
            params={"after_id": after_id, "limit": limit},
        )
        return data

    def retry_task(self, task_id: str, *, extra_instruction: str | None = None) -> dict:
        body = {"extra_instruction": extra_instruction} if extra_instruction else None
        _, data = self._request(
            "POST", f"/api/v1/tasks/{task_id}/retry", json=body
        )
        return data

    def cancel_task(self, task_id: str) -> dict:
        _, data = self._request("POST", f"/api/v1/tasks/{task_id}/cancel")
        return data

    def get_model_config(self) -> dict:
        _, data = self._request("GET", "/api/v1/config")
        return data.get("config", data)

    def put_model_config(self, patch: dict) -> dict:
        _, data = self._request("PUT", "/api/v1/config", json=patch)
        return data.get("config", data)

    def test_model_config(self) -> dict:
        _, data = self._request("POST", "/api/v1/config/test")
        return data


__all__ = [
    "CloudClient",
    "CloudClientError",
    "mask_credentials",
    "normalize_base_url",
]
