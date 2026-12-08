# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tailscale remote-access status and the local-only enable action."""

from __future__ import annotations

import json
import subprocess

from fastapi.testclient import TestClient

from keeper.web import remote_access
from keeper.web.app import create_app


def _client(local: bool = True) -> TestClient:
    host = "127.0.0.1" if local else "192.168.1.20"
    return TestClient(create_app(), client=(host, 50000))


def _completed(args: list[str], code: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(args, code, stdout=stdout, stderr=stderr)


def _status_json(state: str = "Running") -> str:
    return json.dumps({
        "BackendState": state,
        "Self": {
            "DNSName": "keeper-pc.tailnet-abc.ts.net.",
            "TailscaleIPs": ["100.101.102.103"],
            "Online": True,
        },
    })


def _serve_json(port: int = 8123) -> str:
    return json.dumps({
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "keeper-pc.tailnet-abc.ts.net:443": {
                "Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}},
            },
        },
    })


def _patch_exe(monkeypatch, found: bool = True):
    monkeypatch.setattr(
        remote_access,
        "_find_exe",
        lambda: (r"C:\Program Files\Tailscale\tailscale.exe" if found else None),
    )


def test_not_installed_reports_empty_state(monkeypatch):
    _patch_exe(monkeypatch, found=False)

    body = _client().get("/api/v2/network/remote-access").json()

    assert body["installed"] is False
    assert body["running"] is False
    assert body["url"] is None
    assert body["serve_enabled"] is False
    assert body["port"] == 8123


def test_running_with_serve_returns_tailnet_url(monkeypatch):
    _patch_exe(monkeypatch)

    def fake_run(exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS):
        stdout = (
            _serve_json() if args[:2] == ["serve", "status"] else _status_json()
        )
        return _completed([exe, *args], stdout=stdout)

    monkeypatch.setattr(remote_access, "_run", fake_run)

    body = _client().get("/api/v2/network/remote-access").json()

    assert body["installed"] is True
    assert body["running"] is True
    assert body["needs_login"] is False
    assert body["dns_name"] == "keeper-pc.tailnet-abc.ts.net"
    assert body["url"] == "https://keeper-pc.tailnet-abc.ts.net"
    assert body["serve_enabled"] is True


def test_serve_disabled_when_proxy_target_is_another_port(monkeypatch):
    _patch_exe(monkeypatch)
    outputs = {
        ("status", "--json"): _status_json(),
        ("serve", "status", "--json"): _serve_json(port=9000),
    }

    def fake_run(exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS):
        return _completed([exe, *args], stdout=outputs[tuple(args)])

    monkeypatch.setattr(remote_access, "_run", fake_run)

    body = _client().get("/api/v2/network/remote-access").json()

    assert body["running"] is True
    assert body["serve_enabled"] is False


def test_needs_login_is_reported(monkeypatch):
    _patch_exe(monkeypatch)
    monkeypatch.setattr(
        remote_access,
        "_run",
        lambda exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS: _completed(
            [exe, *args], stdout=_status_json("NeedsLogin")
        ),
    )

    body = _client().get("/api/v2/network/remote-access").json()

    assert body["installed"] is True
    assert body["running"] is False
    assert body["needs_login"] is True


def test_enable_runs_tailscale_serve_and_returns_fresh_status(monkeypatch):
    _patch_exe(monkeypatch)
    calls: list[list[str]] = []

    def fake_run(exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS):
        calls.append(list(args))
        if args[:2] == ["serve", "--bg"]:
            return _completed([exe, *args])
        if args == ["status", "--json"]:
            return _completed([exe, *args], stdout=_status_json())
        return _completed([exe, *args], stdout=_serve_json())

    monkeypatch.setattr(remote_access, "_run", fake_run)

    response = _client().post("/api/v2/network/remote-access/serve")

    assert response.status_code == 200
    assert calls[0] == ["serve", "--bg", "8123"]
    assert response.json()["serve_enabled"] is True


def test_enable_is_loopback_only(monkeypatch):
    _patch_exe(monkeypatch)
    monkeypatch.setattr(
        remote_access,
        "_run",
        lambda exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS: _completed(
            [exe, *args]
        ),
    )

    response = _client(local=False).post("/api/v2/network/remote-access/serve")

    assert response.status_code == 403


def test_enable_without_tailscale_is_a_bad_request(monkeypatch):
    _patch_exe(monkeypatch, found=False)

    response = _client().post("/api/v2/network/remote-access/serve")

    assert response.status_code == 400
    assert response.json()["detail"] == "Tailscale is not installed"


def test_enable_turns_a_hung_serve_into_an_activation_url(monkeypatch):
    _patch_exe(monkeypatch)

    def fake_run(exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS):
        raise subprocess.TimeoutExpired(
            cmd=[exe, *args],
            timeout=timeout,
            output=(
                "Serve is not enabled on your tailnet.\nTo enable, visit:\n\n"
                "         https://login.tailscale.com/f/serve?node=abc123\n"
            ),
        )

    monkeypatch.setattr(remote_access, "_run", fake_run)

    response = _client().post("/api/v2/network/remote-access/serve")

    assert response.status_code == 400
    assert "https://login.tailscale.com/f/serve?node=abc123" in (
        response.json()["detail"]
    )


def test_enable_surfaces_cli_failure(monkeypatch):
    _patch_exe(monkeypatch)

    def fake_run(exe, args, timeout=remote_access.PROBE_TIMEOUT_SECONDS):
        return _completed(
            [exe, *args], code=1, stderr="HTTPS is disabled for this tailnet"
        )

    monkeypatch.setattr(remote_access, "_run", fake_run)

    response = _client().post("/api/v2/network/remote-access/serve")

    assert response.status_code == 400
    assert "HTTPS is disabled" in response.json()["detail"]
