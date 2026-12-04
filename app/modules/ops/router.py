"""接入批次运维接口：只读查询与失败重试，全部走审计 fail-closed。

路由层只做参数解析与审计依赖注入；角色判定、分页与状态机校验在 service 层。
响应中不返回 staging 绝对路径，避免泄露服务器目录结构。
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder, require_audit
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.response import ok
from app.modules.ops.service import (
    BATCH_MAX_PAGE_SIZE,
    BATCH_PAGE_SIZE,
    get_ingest_batch,
    list_ingest_batches,
    retry_ingest_batch,
)
from app.shared.principal import Principal

router = APIRouter(prefix="/api/v1/ops/ingest/batches", tags=["ops"])


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


@router.get("")
async def list_batches(
    request: Request,
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("QUERY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    source_system: Annotated[str | None, Query(max_length=32, description="来源系统")] = None,
    status: Annotated[int | None, Query(ge=1, le=6, description="批次状态")] = None,
    dataset: Annotated[str | None, Query(max_length=32, description="数据集")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=BATCH_MAX_PAGE_SIZE)] = BATCH_PAGE_SIZE,
) -> dict[str, Any]:
    result = await list_ingest_batches(
        session,
        principal=principal,
        audit=audit,
        source_system=source_system,
        status=status,
        dataset=dataset,
        page=page,
        size=size,
    )
    return ok(result.to_dict(), trace_id=_trace_id(request))


@router.get("/{batch_id}")
async def get_batch(
    request: Request,
    batch_id: Annotated[str, Path(min_length=1, max_length=64)],
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("QUERY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await get_ingest_batch(
        session,
        principal=principal,
        audit=audit,
        batch_id=batch_id,
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))


@router.post("/{batch_id}/retry")
async def retry_batch(
    request: Request,
    batch_id: Annotated[str, Path(min_length=1, max_length=64)],
    principal: Annotated[Principal, Depends(get_current_principal)],
    audit: Annotated[AuditRecorder, Depends(require_audit("INGEST_RETRY"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    view = await retry_ingest_batch(
        session,
        principal=principal,
        audit=audit,
        batch_id=batch_id,
    )
    return ok(view.to_dict(), trace_id=_trace_id(request))
