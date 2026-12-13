# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""SQLAlchemy 引擎与会话。

不提供模块级全局引擎：配置在调用时读取，测试可以自由注入内存库。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from keeper.cloud.config import load_cloud_config
from keeper.cloud.models import Base


def create_db_engine(database_url: str | None = None, *, echo: bool = False) -> Engine:
    """按 URL 创建引擎；SQLite 内存库固定用 ``StaticPool`` 共享连接。"""

    url = database_url or load_cloud_config().database_url
    kwargs: dict = {"echo": echo, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        # timeout：文件库被后台线程短暂占用时等待，而不是立刻报 locked。
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if ":memory:" in url or url in {"sqlite://", "sqlite+pysqlite://"}:
            kwargs["poolclass"] = StaticPool
    return create_engine(url, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    """建表（M1 用 ``create_all``；正式迁移在部署文档里给出）。"""

    Base.metadata.create_all(engine)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """提交或回滚后自动关闭会话。"""

    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
