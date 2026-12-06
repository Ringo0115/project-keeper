# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tailscale 远程访问：给「在手机上用 keeper」提供真实的地址和开关。

keeper 只监听 ``127.0.0.1``，手机在外网通过 Tailscale 私有网络访问，
由 ``tailscale serve`` 把 ``https://<machine>.<tailnet>.ts.net`` 反代到
本机 keeper 端口。设备授权由 Tailscale 账号承担：只有登录同一账号的
设备能打开该地址，共享 Wi-Fi 上的其他人访问不到，因此 keeper 不需要
自建中继，也不需要额外的配对令牌。

这个模块只负责三件事：找到 Tailscale、读状态、开关 serve。它不保存
任何密钥；``tailscale serve`` 的配置归 Tailscale 自己管理。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys

from fastapi import APIRouter, FastAPI, HTTPException, Request

from keeper.subprocess_flags import hidden_window_kwargs
from keeper.web.net_guard import require_local

DEFAULT_PORT = 8123
PROBE_TIMEOUT_SECONDS = 8.0
# ``tailscale serve`` exits quickly once Serve is enabled for the tailnet. When
# it is not, the CLI prints an activation URL and then waits — cap the wait.
ACTION_TIMEOUT_SECONDS = 15.0

_SERVE_URL_RE = re.compile(r"https://login\.tailscale\.com/\S*serve\S*")

router = APIRouter()


def _candidate_executables() -> list[str]:
    """Tailscale CLI 的常见安装位置；PATH 之外的副本靠这里兜底。"""
    if sys.platform == "win32":
        return [
            r"C:\Program Files\Tailscale\tailscale.exe",
            r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        ]
    if sys.platform == "darwin":
        return ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"]
    return ["/usr/bin/tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale"]


def _find_exe() -> str | None:
    """返回 Tailscale CLI 的路径，找不到返回 ``None``。"""
    for path in _candidate_executables():
        if os.path.isfile(path):
            return path
    return shutil.which("tailscale")


def _run(
    exe: str,
    args: list[str],
    timeout: float = PROBE_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """同步跑一次 Tailscale CLI；调用方负责放到线程里。"""
    return subprocess.run(
        [exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **hidden_window_kwargs(),
    )


def _loads(text: str) -> dict | None:
    try:
        data = json.loads(text or "")
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _serve_proxies_port(exe: str, port: int) -> bool:
    """``tailscale serve`` 是否已经把 *port* 发布出去。

    新版支持 ``serve status --json``；老版本只输出文本，因此 JSON 解析失败
    时退回文本匹配。两种形状里目标的写法都是 ``127.0.0.1:<port>`` 或
    ``localhost:<port>``。
    """
    targets = (f"127.0.0.1:{port}", f"localhost:{port}")
    result = _run(exe, ["serve", "status", "--json"])
    if result.returncode == 0:
        data = _loads(result.stdout)
        if data is not None:
            blob = json.dumps(data)
            return any(target in blob for target in targets)
    result = _run(exe, ["serve", "status"])
    if result.returncode != 0:
        return False
    return any(target in result.stdout for target in targets)


def remote_access_status(port: int = DEFAULT_PORT) -> dict:
    """Tailscale 的当前状态；字段形状即前端 ``RemoteAccessStatus``。"""
    payload: dict = {
        "installed": False,
        "running": False,
        "needs_login": False,
        "dns_name": None,
        "url": None,
        "serve_enabled": False,
        "port": port,
        "error": None,
    }

    exe = _find_exe()
    if exe is None:
        return payload

    payload["installed"] = True
    try:
        result = _run(exe, ["status", "--json"])
    except (OSError, subprocess.SubprocessError) as exc:
        payload["error"] = f"tailscale status failed: {exc}"
        return payload
    if result.returncode != 0:
        payload["error"] = (result.stderr or result.stdout).strip()[:500] or (
            "tailscale status failed"
        )
        return payload

    data = _loads(result.stdout)
    if data is None:
        payload["error"] = "tailscale status returned invalid JSON"
        return payload

    state = str(data.get("BackendState") or "")
    self_info = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    dns_name = str(self_info.get("DNSName") or "").rstrip(".") or None

    payload["running"] = state == "Running"
    payload["needs_login"] = state in {"NeedsLogin", "NeedsMachineAuth"}
    payload["dns_name"] = dns_name
    payload["url"] = f"https://{dns_name}" if dns_name else None
    if payload["running"]:
        try:
            payload["serve_enabled"] = _serve_proxies_port(exe, port)
        except (OSError, subprocess.SubprocessError) as exc:
            payload["error"] = f"tailscale serve status failed: {exc}"
    return payload


def _service_port(request: Request) -> int:
    """keeper 实际监听的端口：桌面壳写 ``KEEPER_PORT``，否则看本机请求。"""
    raw = (os.environ.get("KEEPER_PORT") or "").strip()
    if raw.isdigit():
        return int(raw)
    port = request.url.port
    if port and port not in (80, 443):
        return int(port)
    return DEFAULT_PORT


@router.get("/api/v2/network/remote-access")
async def get_remote_access(request: Request):
    return await asyncio.to_thread(remote_access_status, _service_port(request))


@router.get("/api/v2/network/lan-url")
async def get_lan_url():
    """LAN 直连已关闭：保留路由是为了让旧客户端拿到 JSON 而不是 SPA 的 HTML。"""
    return {"ip": None, "error": "LAN access is disabled; use Tailscale remote access"}


@router.post("/api/v2/network/remote-access/serve")
async def enable_remote_access(request: Request):
    """把本机 keeper 端口发布到 Tailscale 网络（仅本机可调用）。"""
    require_local(request)
    port = _service_port(request)
    exe = _find_exe()
    if exe is None:
        raise HTTPException(status_code=400, detail="Tailscale is not installed")

    try:
        result = await asyncio.to_thread(
            _run, exe, ["serve", "--bg", str(port)], ACTION_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        output = " ".join(
            part for part in (exc.stdout, exc.stderr) if isinstance(part, str)
        )
        match = _SERVE_URL_RE.search(output)
        if match:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Tailscale Serve is not enabled for your tailnet. Enable it at "
                    f"{match.group(0)} and try again."
                ),
            ) from exc
        raise HTTPException(
            status_code=400,
            detail="tailscale serve timed out",
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:500]
        raise HTTPException(
            status_code=400,
            detail=detail or "tailscale serve failed",
        )
    return await asyncio.to_thread(remote_access_status, port)


def register_remote_access(app: FastAPI) -> None:
    app.include_router(router)
