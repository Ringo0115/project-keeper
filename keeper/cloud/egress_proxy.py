# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端任务出口代理：默认拒绝，只放行配置过的域名和端口。

任务容器在内部 Docker 网络里没有直连外网的路，HTTP(S)_PROXY 指向这里。
支持 HTTPS 隧道（CONNECT）和普通 HTTP 代理请求；不拆 TLS，也不记请求内容。

环境变量：
- ``KEEPER_CLOUD_EGRESS_ALLOWED_HOSTS``：逗号分隔的允许域名（支持 ``*.example.com``）；
  空 = 全部拒绝。
- ``KEEPER_CLOUD_EGRESS_ALLOWED_PORTS``：允许的端口，默认 ``80,443``。
- ``KEEPER_CLOUD_EGRESS_LISTEN_HOST`` / ``..._LISTEN_PORT``：监听地址，默认 ``0.0.0.0:8888``。
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
from contextlib import suppress
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlsplit

LOGGER = logging.getLogger("keeper.cloud.egress_proxy")

DEFAULT_PORTS = (80, 443)
DEFAULT_LISTEN_HOST = "0.0.0.0"
DEFAULT_LISTEN_PORT = 8888
_HEADER_LIMIT = 64 * 1024
_CONNECT_TIMEOUT = 15.0


@dataclass(frozen=True)
class EgressConfig:
    allowed_hosts: tuple[str, ...]
    allowed_ports: tuple[int, ...] = DEFAULT_PORTS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "EgressConfig":
        source = os.environ if env is None else env
        raw_hosts = source.get("KEEPER_CLOUD_EGRESS_ALLOWED_HOSTS", "")
        hosts = tuple(
            part.strip().lower().rstrip(".")
            for part in raw_hosts.split(",")
            if part.strip()
        )
        raw_ports = source.get("KEEPER_CLOUD_EGRESS_ALLOWED_PORTS", "")
        ports: list[int] = []
        if raw_ports.strip():
            for part in raw_ports.split(","):
                part = part.strip()
                if not part:
                    continue
                try:
                    port = int(part)
                except ValueError:
                    continue
                if 1 <= port <= 65535 and port not in ports:
                    ports.append(port)
        return cls(allowed_hosts=hosts, allowed_ports=tuple(ports) or DEFAULT_PORTS)

    def host_allowed(self, host: str) -> bool:
        value = (host or "").strip().lower().strip("[]").rstrip(".")
        if not value:
            return False
        # Exact entries are matched first, including explicit IPs.
        if value in self.allowed_hosts:
            return True
        try:
            ipaddress.ip_address(value)
        except ValueError:
            pass
        else:
            # Bare IP addresses are rejected unless explicitly allowlisted.
            return False
        for entry in self.allowed_hosts:
            if entry.startswith("*."):
                suffix = entry[1:]  # ".example.com"
                if len(entry) > 2 and value.endswith(suffix) and value != suffix[1:]:
                    return True
        return False


def _host_port(authority: str) -> tuple[str, int] | None:
    raw = authority.strip()
    if not raw:
        return None
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return None
        host = raw[1:end]
        rest = raw[end + 1 :]
        if not rest.startswith(":"):
            return None
        port_text = rest[1:]
    else:
        host, sep, port_text = raw.rpartition(":")
        if not sep:
            return None
    try:
        port = int(port_text)
    except ValueError:
        return None
    if not 1 <= port <= 65535:
        return None
    return host, port


def _response(status: str, body: bytes = b"") -> bytes:
    return (
        f"HTTP/1.1 {status}\r\n"
        "Content-Length: "
        f"{len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii") + body


async def _pipe(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        with suppress(Exception):
            writer.close()


async def _relay(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream_writer: asyncio.StreamWriter,
) -> None:
    tasks = [
        asyncio.create_task(_pipe(client_reader, upstream_writer)),
        asyncio.create_task(_pipe(upstream_reader, client_writer)),
    ]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    for task in pending:
        with suppress(asyncio.CancelledError):
            await task


async def _handle_connect(
    authority: str,
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    config: EgressConfig,
) -> None:
    parsed = _host_port(authority)
    if parsed is None:
        client_writer.write(_response("400 Bad Request"))
        await client_writer.drain()
        return
    host, port = parsed
    if port not in config.allowed_ports or not config.host_allowed(host):
        LOGGER.info("egress denied %s:%s", host, port)
        client_writer.write(_response("403 Forbidden"))
        await client_writer.drain()
        return
    try:
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=_CONNECT_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError):
        LOGGER.info("egress upstream failed %s:%s", host, port)
        client_writer.write(_response("502 Bad Gateway"))
        await client_writer.drain()
        return
    LOGGER.info("egress allowed %s:%s", host, port)
    client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await client_writer.drain()
    try:
        await _relay(
            client_reader, client_writer, upstream_reader, upstream_writer
        )
    finally:
        with suppress(Exception):
            upstream_writer.close()


async def _handle_http(
    method: str,
    target: str,
    version: str,
    header_lines: list[str],
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    config: EgressConfig,
) -> None:
    parts = urlsplit(target)
    if parts.scheme.lower() != "http":
        client_writer.write(_response("400 Bad Request"))
        await client_writer.drain()
        return
    host = parts.hostname
    port = parts.port or 80
    if not host or port not in config.allowed_ports or not config.host_allowed(host):
        LOGGER.info("egress denied %s:%s", host or "?", port)
        client_writer.write(_response("403 Forbidden"))
        await client_writer.drain()
        return
    netloc = host
    if parts.port is not None:
        netloc = f"{host}:{parts.port}"
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    headers = [
        line
        for line in header_lines
        if not line.lower().startswith(
            ("proxy-connection:", "proxy-authorization:", "connection:", "keep-alive:")
        )
    ]
    headers = [line for line in headers if not line.lower().startswith("host:")]
    headers.insert(0, f"Host: {netloc}")
    headers.append("Connection: close")
    try:
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=_CONNECT_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError):
        LOGGER.info("egress upstream failed %s:%s", host, port)
        client_writer.write(_response("502 Bad Gateway"))
        await client_writer.drain()
        return
    LOGGER.info("egress allowed %s:%s", host, port)
    request_head = (
        f"{method} {path} {version}\r\n" + "\r\n".join(headers) + "\r\n\r\n"
    ).encode("latin1", "replace")
    upstream_writer.write(request_head)
    await upstream_writer.drain()
    try:
        await _relay(
            client_reader, client_writer, upstream_reader, upstream_writer
        )
    finally:
        with suppress(Exception):
            upstream_writer.close()


async def handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    config: EgressConfig,
) -> None:
    try:
        try:
            raw = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=_CONNECT_TIMEOUT
            )
        except asyncio.LimitOverrunError:
            writer.write(_response("431 Request Header Fields Too Large"))
            await writer.drain()
            return
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            return
        if len(raw) > _HEADER_LIMIT:
            writer.write(_response("431 Request Header Fields Too Large"))
            await writer.drain()
            return
        lines = raw.decode("latin1").split("\r\n")
        request_line = lines[0]
        parts = request_line.split()
        if len(parts) != 3:
            writer.write(_response("400 Bad Request"))
            await writer.drain()
            return
        method, target, version = parts
        header_lines = [line for line in lines[1:] if line]
        if method.upper() == "CONNECT":
            await _handle_connect(target, reader, writer, config)
        else:
            await _handle_http(
                method,
                target,
                version,
                header_lines,
                reader,
                writer,
                config,
            )
    except (ConnectionError, OSError):
        pass
    finally:
        with suppress(Exception):
            writer.close()


async def create_server(
    config: EgressConfig,
    host: str = DEFAULT_LISTEN_HOST,
    port: int = DEFAULT_LISTEN_PORT,
) -> asyncio.AbstractServer:
    return await asyncio.start_server(
        lambda reader, writer: handle_client(reader, writer, config),
        host,
        port,
        limit=_HEADER_LIMIT,
    )


async def _serve_forever(config: EgressConfig, host: str, port: int) -> None:
    server = await create_server(config, host, port)
    addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets or [])
    LOGGER.info("keeper cloud egress proxy listening on %s", addresses)
    async with server:
        await server.serve_forever()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = EgressConfig.from_env()
    host = os.environ.get("KEEPER_CLOUD_EGRESS_LISTEN_HOST", DEFAULT_LISTEN_HOST)
    try:
        port = int(os.environ.get("KEEPER_CLOUD_EGRESS_LISTEN_PORT", str(DEFAULT_LISTEN_PORT)))
    except ValueError:
        port = DEFAULT_LISTEN_PORT
    LOGGER.info("allowed hosts: %s", ", ".join(config.allowed_hosts) or "(none)")
    asyncio.run(_serve_forever(config, host, port))


if __name__ == "__main__":
    main()


__all__ = [
    "DEFAULT_LISTEN_HOST",
    "DEFAULT_LISTEN_PORT",
    "DEFAULT_PORTS",
    "EgressConfig",
    "create_server",
    "handle_client",
    "main",
]
