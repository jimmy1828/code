"""审计日志查询接口（只读）。

分层约束：审计层不得直接 import `app.auth`，主体依赖与审计守卫（fail-closed）均由
`app.main` 注入，保持 `app.auth` 与 `app.audit` 同层互不依赖。
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder
from app.audit.query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    AuditQuery,
    CapabilityChecker,
    list_audit_logs,
)
from app.audit.read_db import get_audit_read_session
from app.core.db import get_session
from app.core.response import ok
from app.shared.principal import Principal
from app.shared.time import LOCAL_TZ

PrincipalDep = Callable[[Request], Principal]
AuditGuard = Callable[..., Awaitable[AuditRecorder]]


def _local(value: datetime) -> datetime:
    """带时区入参统一换算到 Asia/Shanghai 本地时间，与审计库写入口径一致。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(LOCAL_TZ).replace(tzinfo=None)


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


def build_router(
    *,
    principal_dep: PrincipalDep,
    audit_guard: AuditGuard,
    capability_checker: CapabilityChecker,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/audit", tags=["audit"])

    @router.get("/logs")
    async def list_logs(
        request: Request,
        principal: Annotated[Principal, Depends(principal_dep)],
        audit: Annotated[AuditRecorder, Depends(audit_guard)],
        session: Annotated[AsyncSession, Depends(get_audit_read_session)],
        policy_session: Annotated[AsyncSession, Depends(get_session)],
        start: Annotated[datetime, Query(description="起始时间（含），Asia/Shanghai")],
        end: Annotated[datetime, Query(description="截止时间（不含），Asia/Shanghai")],
        user_id: Annotated[str | None, Query(max_length=64, description="操作人账号")] = None,
        action: Annotated[str | None, Query(max_length=64, description="操作类型")] = None,
        outcome: Annotated[
            str | None, Query(max_length=64, description="结果 ATTEMPT/SUCCESS")
        ] = None,
        target_id: Annotated[str | None, Query(max_length=64, description="操作对象标识")] = None,
        grant_id: Annotated[int | None, Query(ge=1, description="授权单编号")] = None,
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        result = await list_audit_logs(
            session,
            principal=principal,
            audit=audit,
            capability_checker=capability_checker,
            policy_session=policy_session,
            query=AuditQuery(
                start=_local(start),
                end=_local(end),
                user_id=user_id,
                action=action,
                outcome=outcome,
                target_id=target_id,
                grant_id=grant_id,
            ),
            page=page,
            size=size,
        )
        return ok(result.to_dict(), trace_id=_trace_id(request))

    return router
