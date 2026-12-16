# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端控制面 FastAPI 路由。

启动（工厂模式，避免导入模块时连接数据库）::

    uvicorn keeper.cloud.api:create_app --factory --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import secrets
from typing import Generator

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from keeper.cloud import service
from keeper.cloud.config import CloudConfig, load_cloud_config
from keeper.cloud.db import create_db_engine, create_session_factory, init_db
from keeper.cloud.model_config import (
    effective_model_config,
    public_model_config,
    test_model_config,
    update_model_config,
)
from keeper.cloud.schemas import (
    LogEntryResponse,
    LogsResponse,
    RetryRequest,
    TaskCreateRequest,
    TaskDetailResponse,
)


def get_session(request: Request) -> Generator[Session, None, None]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def require_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    token = request.app.state.config.token
    if not token:
        raise service.Unauthorized("cloud token is not configured")
    scheme, _, provided = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not provided:
        raise service.Unauthorized("missing bearer token")
    if not secrets.compare_digest(provided, token):
        raise service.Unauthorized("invalid bearer token")


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(service.CloudError)
    async def _cloud_error(_request: Request, exc: service.CloudError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        parts = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", ()) if part != "body")
            parts.append(f"{location}: {error.get('msg', 'invalid value')}" if location else str(error.get("msg", "")))
        return JSONResponse(
            status_code=400,
            content={"code": "VALIDATION_ERROR", "message": "; ".join(parts) or "invalid request"},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        codes = {
            401: "UNAUTHORIZED",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
        }
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": codes.get(exc.status_code, "HTTP_ERROR"),
                "message": str(exc.detail),
            },
        )


def _task_detail(task) -> TaskDetailResponse:
    return TaskDetailResponse.model_validate(task)


def create_app(
    config: CloudConfig | None = None,
    session_factory=None,
) -> FastAPI:
    """构造应用；测试可注入配置与会话工厂。"""

    config = config or load_cloud_config()
    if session_factory is None:
        engine = create_db_engine(config.database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)

    app = FastAPI(title="keeper cloud control plane", version="1.0.0")
    app.state.config = config
    app.state.session_factory = session_factory
    _register_error_handlers(app)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])

    @router.post("/tasks", response_model=TaskDetailResponse, status_code=201)
    def create_task(
        payload: TaskCreateRequest,
        request: Request,
        response: Response,
        session: Session = Depends(get_session),
    ) -> TaskDetailResponse:
        task, created = service.create_task(
            session, payload, request.app.state.config
        )
        if not created:
            response.status_code = 200
        return _task_detail(task)

    @router.get("/tasks/{task_id}", response_model=TaskDetailResponse)
    def get_task(
        task_id: str,
        session: Session = Depends(get_session),
    ) -> TaskDetailResponse:
        return _task_detail(service.get_task(session, task_id, with_attempts=True))

    @router.get("/tasks/{task_id}/logs", response_model=LogsResponse)
    def get_task_logs(
        task_id: str,
        after_id: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=1000),
        session: Session = Depends(get_session),
    ) -> LogsResponse:
        rows, next_after_id, has_more = service.list_logs(
            session, task_id, after_id=after_id, limit=limit
        )
        return LogsResponse(
            logs=[LogEntryResponse.model_validate(row) for row in rows],
            next_after_id=next_after_id,
            has_more=has_more,
        )

    @router.post("/tasks/{task_id}/retry", response_model=TaskDetailResponse)
    def retry_task(
        task_id: str,
        payload: RetryRequest | None = None,
        session: Session = Depends(get_session),
    ) -> TaskDetailResponse:
        task = service.retry_task(
            session,
            task_id,
            extra_instruction=payload.extra_instruction if payload else None,
        )
        return _task_detail(task)

    @router.post("/tasks/{task_id}/cancel", response_model=TaskDetailResponse)
    def cancel_task(
        task_id: str,
        session: Session = Depends(get_session),
    ) -> TaskDetailResponse:
        return _task_detail(service.cancel_task(session, task_id))

    # ----------------------------------------------------------- model config

    @router.get("/config")
    def get_config(
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict:
        return {"config": public_model_config(effective_model_config(session))}

    @router.put("/config")
    def put_config(
        payload: dict,
        session: Session = Depends(get_session),
    ) -> dict:
        config = update_model_config(session, payload)
        return {"config": public_model_config(config)}

    @router.post("/config/test")
    async def test_config(
        session: Session = Depends(get_session),
    ) -> dict:
        return await test_model_config(effective_model_config(session))

    app.include_router(router)

    return app
