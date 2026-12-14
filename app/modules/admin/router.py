"""授权单管理接口：申请、审批、拒绝、本人授权单查询。

路由层只做参数解析与审计依赖注入；状态机、角色判定与校验全部在 service 层。
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder, require_audit
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.response import ok
from app.modules.admin.service import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    apply_grant,
    approve_grant,
    extend_grant,
    get_grant,
    list_my_grants,
    list_pending_grants,
    reject_grant,
    revoke_grant,
)
from app.shared.principal import Principal
from app.shared.time import LOCAL_TZ


class GrantApplyIn(BaseModel):
    grant_type: int = Field(description="1 跨部门查询 / 2 批量导出 / 3 短时连续多人查询")
    scope_dept: list[str] = Field(min_length=1, description="授权范围编码列表")
    valid_from: datetime = Field(description="生效开始时间，Asia/Shanghai")
    valid_to: datetime = Field(description="生效截止时间，Asia/Shanghai")
    max_rows: int | None = Field(default=None, description="单次返回条数上限")
    purpose: str | None = Field(default=None, max_length=16, description="用途编码")


class GrantDecisionIn(BaseModel):
    note: str | None = Field(default=None, max_length=255, description="审批意见")


class GrantRejectIn(BaseModel):
    note: str = Field(min_length=1, max_length=255, description="拒绝原因，必填")


class GrantRevokeIn(BaseModel):
    reason: str = Field(min_length=1, max_length=255, description="撤销原因，必填")


class GrantExtendIn(BaseModel):
    valid_to: datetime = Field(description="延期后的截止时间，Asia/Shanghai")


def _local(value: datetime) -> datetime:
    """带时区入参统一换算到 Asia/Shanghai 本地时间，与库内口径一致。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(LOCAL_TZ).replace(tzinfo=None)


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


router = APIRouter(prefix="/api/v1/admin/grants", tags=["admin"])


@router.post("")
async def create_grant(
    request: Request,
    payload: GrantApplyIn,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("GRANT_APPLY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await apply_grant(
        session,
        principal=principal,
        audit=audit,
        grant_type=payload.grant_type,
        scope_dept=payload.scope_dept,
        valid_from=_local(payload.valid_from),
        valid_to=_local(payload.valid_to),
        max_rows=payload.max_rows,
        purpose=payload.purpose,
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))


@router.post("/{grant_id}/approve")
async def approve(
    request: Request,
    grant_id: Annotated[int, Path(ge=1)],
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("GRANT_APPROVE"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: GrantDecisionIn | None = None,
) -> dict[str, Any]:
    view = await approve_grant(
        session,
        principal=principal,
        audit=audit,
        grant_id=grant_id,
        note=payload.note if payload is not None else None,
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))


@router.post("/{grant_id}/reject")
async def reject(
    request: Request,
    grant_id: Annotated[int, Path(ge=1)],
    payload: GrantRejectIn,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("GRANT_REJECT"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await reject_grant(
        session,
        principal=principal,
        audit=audit,
        grant_id=grant_id,
        note=payload.note,
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))


@router.get("/mine")
async def my_grants(
    request: Request,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("QUERY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    status: Annotated[int | None, Query(description="按状态过滤")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    result = await list_my_grants(
        session,
        principal=principal,
        audit=audit,
        status=status,
        page=page,
        size=size,
    )
    return ok(result.to_dict(), trace_id=_trace_id(request))


@router.get("/pending")
async def pending_grants(
    request: Request,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("QUERY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    result = await list_pending_grants(
        session,
        principal=principal,
        audit=audit,
        page=page,
        size=size,
    )
    return ok(result.to_dict(), trace_id=_trace_id(request))


@router.get("/{grant_id}")
async def grant_detail(
    request: Request,
    grant_id: Annotated[int, Path(ge=1)],
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("QUERY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await get_grant(session, principal=principal, audit=audit, grant_id=grant_id)
    return ok(view.to_dict(), trace_id=_trace_id(request))


@router.post("/{grant_id}/revoke")
async def revoke(
    request: Request,
    grant_id: Annotated[int, Path(ge=1)],
    payload: GrantRevokeIn,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("GRANT_REVOKE"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await revoke_grant(
        session,
        principal=principal,
        audit=audit,
        grant_id=grant_id,
        reason=payload.reason,
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))


@router.post("/{grant_id}/extend")
async def extend(
    request: Request,
    grant_id: Annotated[int, Path(ge=1)],
    payload: GrantExtendIn,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("GRANT_EXTEND"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await extend_grant(
        session,
        principal=principal,
        audit=audit,
        grant_id=grant_id,
        valid_to=_local(payload.valid_to),
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))
