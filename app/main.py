"""应用装配：路由、中间件、统一异常处理。

生产环境由 GAMS_ENV=prod 关闭 /docs 与 /openapi.json。
"""

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.middleware import SessionMiddleware
from app.auth.router import router as auth_router
from app.auth.session import SessionStore, build_redis_store
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.response import fail
from app.modules.access.router import build_router as build_access_router
from app.modules.access.service import PersonBrief as AccessPersonBrief
from app.modules.admin.router import router as admin_router
from app.modules.admin.service import GRANT_TYPE_EXPORT, find_grant, find_grant_allowance
from app.modules.ops.queue import recover_stale_processing
from app.modules.ops.router import router as ops_router
from app.modules.ops.scanner import scan_staging_once
from app.modules.ops.scheduler import build_scheduler
from app.modules.person.router import build_router as build_person_router
from app.modules.person.service import get_person_brief as load_person_brief

logger = logging.getLogger("gams")

TRACE_ID_HEADER = "X-Trace-Id"


async def resolve_person(session: AsyncSession, person_id: str) -> AccessPersonBrief | None:
    """跨模块适配：person 服务返回自身 brief，access 只接收自己的类型。"""
    brief = await load_person_brief(session, person_id)
    if brief is None:
        return None
    return AccessPersonBrief(brief.person_id, brief.name, brief.dept_id)


async def check_grant(session: AsyncSession, user_id: str, targets: frozenset[str]) -> int | None:
    return await find_grant(session, user_id=user_id, targets=targets)


async def check_export_grant(
    session: AsyncSession, user_id: str, targets: frozenset[str]
) -> tuple[int, int | None] | None:
    """导出授权：返回 (grant_id, max_rows)，未覆盖返回 None。"""
    allowance = await find_grant_allowance(
        session, user_id=user_id, targets=targets, grant_type=GRANT_TYPE_EXPORT
    )
    if allowance is None:
        return None
    return allowance.grant_id, allowance.max_rows


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = getattr(request.state, "trace_id", None)
    error = exc if isinstance(exc, AppError) else AppError()
    return JSONResponse(status_code=error.status_code, content=fail(error, trace_id))


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = getattr(request.state, "trace_id", None)
    # 只记录类型与 trace_id，禁止把条件、证件号等敏感信息写入日志
    logger.error("未处理异常 trace_id=%s type=%s", trace_id, type(exc).__name__)
    return JSONResponse(status_code=500, content=fail(AppError(), trace_id))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动定时任务（队列轮询、staging 扫描、分区预建）；测试环境不启动，避免干扰用例。

    启动兜底顺序：回收陈旧「处理中」→ 全量补扫一次 → 启动调度。
    任一兜底步骤失败只记错误类型，不阻止应用启动（避免 staging 权限问题拖垮 API）。
    """
    scheduler = None
    if get_settings().env != "test":
        try:
            recovered = await recover_stale_processing()
            if recovered:
                logger.warning("已回收陈旧处理中队列行 count=%s", recovered)
        except Exception as exc:
            logger.error("回收陈旧队列失败 type=%s", type(exc).__name__)
        try:
            await scan_staging_once(full=True)
        except Exception as exc:
            logger.error("启动全量扫描失败 type=%s", type(exc).__name__)
        scheduler = build_scheduler()
        scheduler.start()
        logger.info("定时任务已启动 jobs=%s", [job.id for job in scheduler.get_jobs()])
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


def create_app(session_store: SessionStore | None = None) -> FastAPI:
    settings = get_settings()
    store = session_store if session_store is not None else build_redis_store()

    app = FastAPI(
        title="高校门禁信息综合管理系统",
        version="0.1.0",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.session_store = store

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

    # 会话中间件后注册 → 先执行：先解析主体，再进入路由依赖
    app.add_middleware(SessionMiddleware, store=store, cookie_name=settings.session_cookie_name)

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(ops_router)
    app.include_router(
        build_access_router(resolve_person=resolve_person, grant_checker=check_grant)
    )
    app.include_router(
        build_person_router(grant_checker=check_grant, export_grant_checker=check_export_grant)
    )

    @app.get("/healthz", tags=["ops"])
    async def healthz(request: Request) -> dict[str, Any]:
        """存活探针：不访问数据库、不写审计，仅供进程/容器健康检查。"""
        return {"status": "ok", "trace_id": getattr(request.state, "trace_id", None)}

    return app


app = create_app()
