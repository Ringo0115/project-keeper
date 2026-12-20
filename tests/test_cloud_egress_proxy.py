# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import asyncio

from keeper.cloud.egress_proxy import EgressConfig, create_server


def test_egress_config_host_matching():
    cfg = EgressConfig(allowed_hosts=("github.com", "*.example.com", "10.0.0.5"))
    assert cfg.host_allowed("github.com") is True
    assert cfg.host_allowed("github.com.") is True
    assert cfg.host_allowed("a.example.com") is True
    assert cfg.host_allowed("a.b.example.com") is True
    assert cfg.host_allowed("example.com") is False
    assert cfg.host_allowed("evilgithub.com") is False
    assert cfg.host_allowed("10.0.0.5") is True
    assert cfg.host_allowed("10.0.0.6") is False
    assert cfg.host_allowed("attacker.example") is False

    env_cfg = EgressConfig.from_env(
        {
            "KEEPER_CLOUD_EGRESS_ALLOWED_HOSTS": "GitHub.com, *.Example.com",
            "KEEPER_CLOUD_EGRESS_ALLOWED_PORTS": "443,80,443",
        }
    )
    assert env_cfg.allowed_hosts == ("github.com", "*.example.com")
    assert env_cfg.allowed_ports == (443, 80)
    assert EgressConfig.from_env({}).allowed_hosts == ()


def _connect(port: int):
    return asyncio.open_connection("127.0.0.1", port)


def test_connect_tunnel_allows_allowlisted_host_and_port():
    async def scenario():
        async def echo(reader, writer):
            data = await reader.read(100)
            if data:
                writer.write(data)
                await writer.drain()
            writer.close()

        upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
        up_port = upstream.sockets[0].getsockname()[1]
        config = EgressConfig(allowed_hosts=("127.0.0.1",), allowed_ports=(up_port,))
        proxy = await create_server(config, "127.0.0.1", 0)
        proxy_port = proxy.sockets[0].getsockname()[1]
        try:
            reader, writer = await _connect(proxy_port)
            writer.write(
                f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()
            )
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            assert b"200 Connection Established" in head
            writer.write(b"ping")
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(4), 5) == b"ping"
            writer.close()
        finally:
            proxy.close()
            await proxy.wait_closed()
            upstream.close()
            await upstream.wait_closed()

    asyncio.run(scenario())


def test_connect_denies_unknown_host_and_bare_ip():
    async def scenario():
        config = EgressConfig(allowed_hosts=("github.com",), allowed_ports=(443,))
        proxy = await create_server(config, "127.0.0.1", 0)
        proxy_port = proxy.sockets[0].getsockname()[1]
        try:
            for target in ("attacker.example:443", "127.0.0.1:443", "github.com:22"):
                reader, writer = await _connect(proxy_port)
                writer.write(
                    f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()
                )
                await writer.drain()
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                assert b"403" in head, (target, head)
                writer.close()
        finally:
            proxy.close()
            await proxy.wait_closed()

    asyncio.run(scenario())


def test_plain_http_proxy_request_is_forwarded():
    async def scenario():
        async def upstream_handler(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
            )
            await writer.drain()
            writer.close()

        upstream = await asyncio.start_server(upstream_handler, "127.0.0.1", 0)
        up_port = upstream.sockets[0].getsockname()[1]
        config = EgressConfig(allowed_hosts=("127.0.0.1",), allowed_ports=(up_port,))
        proxy = await create_server(config, "127.0.0.1", 0)
        proxy_port = proxy.sockets[0].getsockname()[1]
        try:
            reader, writer = await _connect(proxy_port)
            writer.write(
                f"GET http://127.0.0.1:{up_port}/hello HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{up_port}\r\n\r\n".encode()
            )
            await writer.drain()
            data = await asyncio.wait_for(reader.read(), 5)
            assert b"HTTP/1.1 200 OK" in data
            assert data.endswith(b"ok")
            writer.close()
        finally:
            proxy.close()
            await proxy.wait_closed()
            upstream.close()
            await upstream.wait_closed()

    asyncio.run(scenario())
