"""CAS 登录入口、回调与注销。

- `/auth/login`：302 到 CAS 登录页（service 来自配置，不接受请求参数）；
- `/auth/cas/callback`：校验票据 → 写审计 → 建会话 → 下发 HttpOnly Cookie → 302 回系统首页
  （配置 `web_home_url`；显式要求 JSON 的程序化调用保留原 JSON 响应）；
- `/auth/me`：返回当前会话主体，先成功写审计再返回；
- `/auth/logout`：先销毁本地会话，再 302 到 CAS logout。

审计实现由 `app.main` 注入：auth 层不直接 import `app.audit`，遵守分层契约。
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Protocol, cast

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.cas import (
    build_login_url,
    build_logout_url,
    principal_from_identity,
    validate_ticket,
)
from app.auth.deps import get_current_principal
from app.auth.policy_service import capabilities_for
from app.auth.session import SessionStore
from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import NotAuthenticatedError
from app.core.response import ok
from app.shared.principal import Principal


class AuditRecorder(Protocol):
    """审计记录器结构：只声明 auth 需要的方法，具体实现由应用装配层注入。"""

    async def record(
        self,
        *,
        result_cnt: int | None = None,
        target_id: str | None = None,
        query_cond: str | None = None,
    ) -> None: ...


# 审计守卫（等价 require_audit 的返回值）、审计服务依赖与记录器工厂
AuditGuard = Callable[..., Awaitable[AuditRecorder]]
AuditServiceDep = Callable[[], Any]
AuditRecorderFactory = Callable[..., AuditRecorder]


def get_store(request: Request) -> SessionStore:
    return cast(SessionStore, request.app.state.session_store)


SessionDep = Annotated[SessionStore, Depends(get_store)]


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return value if isinstance(value, str) else None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _wants_json(request: Request) -> bool:
    """仅当调用方显式要求时才返回 JSON，浏览器默认走 302 回系统首页。"""
    if request.query_params.get("format") == "json":
        return True
    accept = request.headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


def build_router(
    *,
    audit_guard: AuditGuard,
    audit_service_dep: AuditServiceDep,
    audit_recorder_factory: AuditRecorderFactory,
) -> APIRouter:
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.get("/login")
    async def login() -> RedirectResponse:
        return RedirectResponse(build_login_url(), status_code=302)

    @router.get("/cas/callback")
    async def cas_callback(
        request: Request,
        store: SessionDep,
        ticket: Annotated[str, Query(min_length=1)],
        audit_service: Annotated[Any, Depends(audit_service_dep)],
    ) -> Response:
        identity = await validate_ticket(ticket)
        if identity is None:
            raise NotAuthenticatedError("票据无效或已过期")

        principal = principal_from_identity(identity)
        if _wants_json(request):
            # 回调路径不在会话中间件范围内，没有 request.state.principal，
            # 只能手工构造记录器；审计写失败即 503，会话不会被创建。
            await audit_recorder_factory(
                principal,
                action="QUERY",
                purpose="TRACE",
                client_ip=_client_ip(request),
                service=audit_service,
            ).record(
                result_cnt=1,
                target_id=principal.user_id,
                query_cond="endpoint=/auth/cas/callback;format=json",
            )

        session_id = await store.create(principal)

        settings = get_settings()
        if _wants_json(request):
            response: Response = JSONResponse(
                ok(
                    {
                        "user_id": principal.user_id,
                        "role": principal.role,
                        "dept_ids": list(principal.dept_ids),
                        "building_ids": list(principal.building_ids),
                    },
                    trace_id=_trace_id(request),
                )
            )
        else:
            response = RedirectResponse(settings.web_home_url, status_code=302)
        response.set_cookie(
            settings.session_cookie_name,
            session_id,
            max_age=settings.session_ttl_seconds,
            httponly=True,
            secure=settings.env == "prod",
            samesite="lax",
            path="/",
        )
        return response

    @router.get("/me")
    async def me(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(audit_guard)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, object]:
        # 会话主体信息同属受审数据：先成功写审计再返回，失败即 503
        await audit.record(
            result_cnt=1,
            target_id=principal.user_id,
            query_cond="endpoint=/auth/me",
        )
        return ok(
            {
                "user_id": principal.user_id,
                "role": principal.role,
                "dept_ids": list(principal.dept_ids),
                "building_ids": list(principal.building_ids),
                # capabilities 由 Casbin 策略表实时计算，只用于前端界面门禁
                "capabilities": await capabilities_for(session, principal.role),
            },
            trace_id=_trace_id(request),
        )

    @router.post("/logout")
    async def logout(request: Request, store: SessionDep) -> Response:
        settings = get_settings()
        session_id = request.cookies.get(settings.session_cookie_name)
        if session_id:
            await store.destroy(session_id)
        response = RedirectResponse(build_logout_url(), status_code=302)
        response.delete_cookie(settings.session_cookie_name, path="/")
        return response

    return router
