# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端控制面配置：全部来自环境变量，默认值对齐 ``deploy/cloud``。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Mapping

DEFAULT_DATABASE_URL = "postgresql+psycopg://keeper:keeper@localhost:5432/keeper"
DEFAULT_BROKER_URL = "amqp://keeper:keeper@localhost:5672//"
DEFAULT_TASK_TIMEOUT_SECONDS = 1800
DEFAULT_HEARTBEAT_TIMEOUT_SECONDS = 60
DEFAULT_WORKSPACE_ROOT = "/tmp/keeper-cloud"
DEFAULT_WORKER_TYPE = "docker"
DEFAULT_LOG_PAGE_SIZE = 200
DEFAULT_RESULT_BRANCH_PREFIX = "keeper/"
DEFAULT_MULTI_USER = False
DEFAULT_DOCKER_BIN = "docker"
DEFAULT_TASK_IMAGE = "keeper-cloud-worker:latest"
DEFAULT_DOCKER_NETWORK = "bridge"
DEFAULT_DOCKER_USER = "1000:1000"  # 普通账号；空 = 跟 Worker 同 UID
DEFAULT_DOCKER_READ_ONLY = True
DEFAULT_DOCKER_MEMORY = "4g"
DEFAULT_DOCKER_CPUS = "2"
DEFAULT_DOCKER_PIDS_LIMIT = 512
DEFAULT_LLM_PROXY_URL = ""
DEFAULT_EGRESS_PROXY_URL = ""
DEFAULT_KEEP_FAILED_WORKSPACES = False
DEFAULT_REAP_INTERVAL_SECONDS = 30
# 验收 Hook：Agent 提交前在任务容器里执行的确定性检查。
DEFAULT_VERIFY_MAX_RETRIES = 2
DEFAULT_VERIFY_TIMEOUT_SECONDS = 300


@dataclass(frozen=True)
class CloudConfig:
    """控制面的运行时配置。

    ``token`` 为空表示没有配置鉴权令牌；API 会拒绝所有需要鉴权的请求，
    而不是放行（见 M2 的鉴权实现）。
    """

    database_url: str = DEFAULT_DATABASE_URL
    broker_url: str = DEFAULT_BROKER_URL
    token: str = ""
    task_timeout_seconds: int = DEFAULT_TASK_TIMEOUT_SECONDS
    heartbeat_timeout_seconds: int = DEFAULT_HEARTBEAT_TIMEOUT_SECONDS
    workspace_root: str = DEFAULT_WORKSPACE_ROOT
    worker_type: str = DEFAULT_WORKER_TYPE
    log_page_size: int = DEFAULT_LOG_PAGE_SIZE
    result_branch_prefix: str = DEFAULT_RESULT_BRANCH_PREFIX
    multi_user: bool = DEFAULT_MULTI_USER
    docker_bin: str = DEFAULT_DOCKER_BIN
    task_image: str = DEFAULT_TASK_IMAGE
    # docker run --network 的值；生产可用 none 或只连受控代理网络。
    docker_network: str = DEFAULT_DOCKER_NETWORK
    # 容器加固：非 root、只读根文件系统、资源上限。
    docker_user: str = DEFAULT_DOCKER_USER
    docker_read_only: bool = DEFAULT_DOCKER_READ_ONLY
    docker_memory: str = DEFAULT_DOCKER_MEMORY
    docker_cpus: str = DEFAULT_DOCKER_CPUS
    docker_pids_limit: int = DEFAULT_DOCKER_PIDS_LIMIT
    # 模型出口代理地址；设置后任务容器只拿代理地址和假 Key。
    llm_proxy_url: str = DEFAULT_LLM_PROXY_URL
    # 通用出口代理地址；设置后任务容器只许经代理访问白名单域名，且网络必须 internal。
    egress_proxy_url: str = DEFAULT_EGRESS_PROXY_URL
    # 失败时保留宿主工作区目录（容器仍会删除）；默认只留快照。
    keep_failed_workspaces: bool = DEFAULT_KEEP_FAILED_WORKSPACES
    reap_interval_seconds: int = DEFAULT_REAP_INTERVAL_SECONDS
    # 验收 Hook：命令列表（argv 字符串，shlex 切分）。空 = 不启用。
    verify_commands: tuple[str, ...] = ()
    # 验收失败后自动回传 Agent 自修的最大轮数；0 = 失败直接挂起转人工。
    verify_max_retries: int = DEFAULT_VERIFY_MAX_RETRIES
    verify_timeout_seconds: int = DEFAULT_VERIFY_TIMEOUT_SECONDS


def _int_env(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _bool_env(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _commands_env(raw: str | None) -> tuple[str, ...]:
    """解析验收命令：JSON 字符串数组优先，其次按行分隔。"""
    if not raw or not raw.strip():
        return ()
    text = raw.strip()
    items: object = None
    try:
        items = json.loads(text)
    except ValueError:
        items = None
    if not isinstance(items, list):
        items = text.splitlines()
    commands: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            commands.append(item.strip())
    return tuple(commands)


def load_cloud_config(env: Mapping[str, str] | None = None) -> CloudConfig:
    """从环境变量读取配置；``env`` 参数用于测试注入。"""

    source = os.environ if env is None else env
    return CloudConfig(
        database_url=source.get("KEEPER_CLOUD_DATABASE_URL", DEFAULT_DATABASE_URL),
        broker_url=source.get("KEEPER_CLOUD_BROKER_URL", DEFAULT_BROKER_URL),
        token=source.get("KEEPER_CLOUD_TOKEN", ""),
        task_timeout_seconds=_int_env(
            source, "KEEPER_CLOUD_TASK_TIMEOUT", DEFAULT_TASK_TIMEOUT_SECONDS
        ),
        heartbeat_timeout_seconds=_int_env(
            source,
            "KEEPER_CLOUD_HEARTBEAT_TIMEOUT",
            DEFAULT_HEARTBEAT_TIMEOUT_SECONDS,
        ),
        workspace_root=source.get("KEEPER_CLOUD_WORKSPACE_ROOT", DEFAULT_WORKSPACE_ROOT),
        worker_type=source.get("KEEPER_CLOUD_WORKER_TYPE", DEFAULT_WORKER_TYPE),
        log_page_size=_int_env(source, "KEEPER_CLOUD_LOG_PAGE_SIZE", DEFAULT_LOG_PAGE_SIZE),
        result_branch_prefix=source.get(
            "KEEPER_CLOUD_BRANCH_PREFIX", DEFAULT_RESULT_BRANCH_PREFIX
        ),
        multi_user=_bool_env(source, "KEEPER_CLOUD_MULTI_USER", DEFAULT_MULTI_USER),
        docker_bin=source.get("KEEPER_CLOUD_DOCKER_BIN", DEFAULT_DOCKER_BIN),
        task_image=source.get("KEEPER_CLOUD_TASK_IMAGE", DEFAULT_TASK_IMAGE),
        docker_network=source.get(
            "KEEPER_CLOUD_DOCKER_NETWORK", DEFAULT_DOCKER_NETWORK
        ),
        docker_user=source.get("KEEPER_CLOUD_DOCKER_USER", DEFAULT_DOCKER_USER),
        docker_read_only=_bool_env(
            source,
            "KEEPER_CLOUD_DOCKER_READ_ONLY",
            DEFAULT_DOCKER_READ_ONLY,
        ),
        docker_memory=source.get(
            "KEEPER_CLOUD_DOCKER_MEMORY", DEFAULT_DOCKER_MEMORY
        ),
        docker_cpus=source.get("KEEPER_CLOUD_DOCKER_CPUS", DEFAULT_DOCKER_CPUS),
        docker_pids_limit=_int_env(
            source,
            "KEEPER_CLOUD_DOCKER_PIDS_LIMIT",
            DEFAULT_DOCKER_PIDS_LIMIT,
        ),
        llm_proxy_url=source.get(
            "KEEPER_CLOUD_LLM_PROXY_URL", DEFAULT_LLM_PROXY_URL
        ).rstrip("/"),
        egress_proxy_url=source.get(
            "KEEPER_CLOUD_EGRESS_PROXY_URL", DEFAULT_EGRESS_PROXY_URL
        ).rstrip("/"),
        keep_failed_workspaces=_bool_env(
            source,
            "KEEPER_CLOUD_KEEP_FAILED_WORKSPACES",
            DEFAULT_KEEP_FAILED_WORKSPACES,
        ),
        reap_interval_seconds=_int_env(
            source, "KEEPER_CLOUD_REAP_INTERVAL", DEFAULT_REAP_INTERVAL_SECONDS
        ),
        verify_commands=_commands_env(source.get("KEEPER_CLOUD_VERIFY_COMMANDS")),
        verify_max_retries=max(
            0,
            _int_env(
                source,
                "KEEPER_CLOUD_VERIFY_MAX_RETRIES",
                DEFAULT_VERIFY_MAX_RETRIES,
            ),
        ),
        verify_timeout_seconds=max(
            1,
            _int_env(
                source,
                "KEEPER_CLOUD_VERIFY_TIMEOUT",
                DEFAULT_VERIFY_TIMEOUT_SECONDS,
            ),
        ),
    )
