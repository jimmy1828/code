"""应用装配：路由、中间件、统一异常处理。

生产环境由 GAMS_ENV=prod 关闭 /docs 与 /openapi.json。
"""

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.response import fail

logger = logging.getLogger("gams")

TRACE_ID_HEADER = "X-Trace-Id"


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = getattr(request.state, "trace_id", None)
    error = exc if isinstance(exc, AppError) else AppError()
    return JSONResponse(status_code=error.status_code, content=fail(error, trace_id))


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = getattr(request.state, "trace_id", None)
    # 只记录类型与 trace_id，禁止把条件、证件号等敏感信息写入日志
    logger.error("未处理异常 trace_id=%s type=%s", trace_id, type(exc).__name__)
    return JSONResponse(status_code=500, content=fail(AppError(), trace_id))


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="高校门禁信息综合管理系统",
        version="0.1.0",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )

    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type", "X-CSRF-Token", "X-Requested-With", TRACE_ID_HEADER],
        )

    @app.middleware("http")
    async def trace_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming = request.headers.get(TRACE_ID_HEADER, "")
        request.state.trace_id = incoming or uuid.uuid4().hex[:16]
        response = await call_next(request)
        response.headers[TRACE_ID_HEADER] = request.state.trace_id
        return response

    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    @app.get("/healthz", tags=["ops"])
    async def healthz(request: Request) -> dict[str, Any]:
        """存活探针：不访问数据库、不写审计，仅供进程/容器健康检查。"""
        return {"status": "ok", "trace_id": getattr(request.state, "trace_id", None)}

    return app


app = create_app()
