# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Celery 应用：RabbitMQ Broker 配置与任务入队 / 撤销。"""

from __future__ import annotations

from celery import Celery

from keeper.cloud.config import CloudConfig, load_cloud_config

# Worker 侧任务名在 M3 的 worker_tasks.py 里注册；这里用名字发送，
# 避免控制面导入 Worker 模块。
TASK_EXECUTE_CLOUD_TASK = "keeper.cloud.worker_tasks.execute_cloud_task"
TASK_REAP_STALE_TASKS = "keeper.cloud.worker_tasks.reap_stale_tasks"


def create_celery_app(config: CloudConfig | None = None) -> Celery:
    config = config or load_cloud_config()
    app = Celery("keeper-cloud", broker=config.broker_url)
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_default_queue="keeper-cloud",
        # Worker 启动时导入任务模块，否则 execute_cloud_task 不会注册。
        include=["keeper.cloud.worker_tasks"],
        worker_prefetch_multiplier=1,
        # Worker 崩溃时任务不自动重投：由巡检统一收尾为 WORKER_LOST，
        # 避免同一任务被重复执行。
        task_acks_late=False,
        broker_connection_retry_on_startup=True,
        beat_schedule={
            "keeper-cloud-reap-stale-tasks": {
                "task": TASK_REAP_STALE_TASKS,
                "schedule": float(max(5, config.reap_interval_seconds)),
            }
        },
    )
    return app


app = create_celery_app()


def enqueue_cloud_task(task_id: str) -> str:
    """发送执行任务，返回 Celery task id。"""

    result = app.send_task(TASK_EXECUTE_CLOUD_TASK, args=[task_id])
    return result.id


def revoke_cloud_task(celery_task_id: str) -> None:
    """撤销排队中的消息。

    不强制 terminate：运行中的 Worker 通过数据库里的 cancelled 状态协作式
    终止 Agent 并清理工作区；硬杀进程会留下未清理的临时目录。
    """

    app.control.revoke(celery_task_id, terminate=False)
