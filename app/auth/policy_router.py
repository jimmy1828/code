"""访问策略管理接口（Casbin）。

分层约束：auth 层不直接依赖 `app.audit`，主体依赖与审计守卫（fail-closed）由 `app.main`
注入；查询与变更使用不同审计动作码，便于审计追溯。
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.policy_service import AuditWriter, add_policy, list_policies, remove_policy
from app.core.db import get_session
from app.core.response import ok
from app.shared.principal import Principal

PrincipalDep = Callable[[Request], Principal]
AuditGuard = Callable[..., Awaitable[AuditWriter]]


class PolicyIn(BaseModel):
    role: str = Field(min_length=1, max_length=32, description="角色编码")
    resource: str = Field(min_length=1, max_length=32, description="资源编码")
    action: str = Field(min_length=1, max_length=32, description="动作编码")


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


def build_router(
    *,
    principal_dep: PrincipalDep,
    query_audit_guard: AuditGuard,
    manage_audit_guard: AuditGuard,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/auth/policies", tags=["auth"])

    @router.get("")
    async def list_items(
        request: Request,
        principal: Annotated[Principal, Depends(principal_dep)],
        audit: Annotated[AuditWriter, Depends(query_audit_guard)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        result = await list_policies(session, principal=principal, audit=audit)
        return ok(result.to_dict(), trace_id=_trace_id(request))

    @router.post("")
    async def create_item(
        request: Request,
        payload: PolicyIn,
        principal: Annotated[Principal, Depends(principal_dep)],
        audit: Annotated[AuditWriter, Depends(manage_audit_guard)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        rule = await add_policy(
            session,
            principal=principal,
            audit=audit,
            role=payload.role,
            resource=payload.resource,
            action=payload.action,
        )
        return ok(rule.to_dict(), trace_id=_trace_id(request))

    # 用 POST 而非 DELETE：CORS 白名单只允许 GET/POST，不下放更多方法
    @router.post("/remove")
    async def remove_item(
        request: Request,
        payload: PolicyIn,
        principal: Annotated[Principal, Depends(principal_dep)],
        audit: Annotated[AuditWriter, Depends(manage_audit_guard)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        rule = await remove_policy(
            session,
            principal=principal,
            audit=audit,
            role=payload.role,
            resource=payload.resource,
            action=payload.action,
        )
        return ok(rule.to_dict(), trace_id=_trace_id(request))

    return router
