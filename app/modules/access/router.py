"""通行流水查询接口：必须先成功写入审计，再返回数据（fail-closed）。

路由层只做参数解析与审计编排；时间段、数据范围、授权单判定都在 service 层。
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder, require_audit
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import AppError
from app.core.response import ok
from app.modules.access.service import (
    DEFAULT_PAGE_SIZE,
    MAX_KEYWORD_LEN,
    MAX_PAGE_SIZE,
    GrantChecker,
    PersonKeywordResolver,
    PersonResolver,
    needs_name_mask,
    query_by_gate,
    query_by_gate_keyword,
    query_by_person,
    query_by_person_keyword,
)
from app.shared.principal import Principal
from app.shared.time import LOCAL_TZ


class KeywordQueryRequest(BaseModel):
    """按人员/门点信息查流水：关键词走请求体，姓名/工号/门点名不进 URL、访问日志与浏览器历史。"""

    keyword: str = Field(default="", max_length=MAX_KEYWORD_LEN)
    start: datetime
    end: datetime
    page: int = Field(default=1, ge=1)
    size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


def _local(value: datetime) -> datetime:
    """带时区的入参统一换算到 Asia/Shanghai 本地时间，与库内口径一致。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(LOCAL_TZ).replace(tzinfo=None)


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


def _condition(**fields: object) -> str:
    """审计条件只记录查询参数，不记录返回内容。"""
    return ";".join(f"{key}={value}" for key, value in fields.items())


def build_router(
    *,
    resolve_person: PersonResolver,
    resolve_persons: PersonKeywordResolver,
    grant_checker: GrantChecker,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/access", tags=["access"])

    @router.get("/records/by-person/{person_id}")
    async def list_person_records(
        request: Request,
        person_id: Annotated[str, Path(min_length=1, max_length=32)],
        start: Annotated[datetime, Query(description="开始时间，Asia/Shanghai")],
        end: Annotated[datetime, Query(description="结束时间，Asia/Shanghai")],
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        local_start, local_end = _local(start), _local(end)
        condition = _condition(
            person_id=person_id,
            start=local_start.isoformat(),
            end=local_end.isoformat(),
            page=page,
            size=size,
        )
        try:
            result = await query_by_person(
                session,
                person_id=person_id,
                start=local_start,
                end=local_end,
                principal=principal,
                resolve_person=resolve_person,
                grant_checker=grant_checker,
                page=page,
                size=size,
            )
        except AppError:
            await audit.record(result_cnt=0, target_id=person_id, query_cond=condition)
            raise
        await audit.record(
            result_cnt=result.total,
            target_id=person_id,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        return ok(
            result.to_dict(mask_name=needs_name_mask(principal)),
            trace_id=_trace_id(request),
        )

    @router.post("/records/person-search")
    async def list_records_by_person_keyword(
        request: Request,
        payload: KeywordQueryRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        local_start, local_end = _local(payload.start), _local(payload.end)
        condition = _condition(
            keyword_len=len(payload.keyword.strip()),
            start=local_start.isoformat(),
            end=local_end.isoformat(),
            page=payload.page,
            size=payload.size,
        )
        try:
            result = await query_by_person_keyword(
                session,
                keyword=payload.keyword,
                start=local_start,
                end=local_end,
                principal=principal,
                resolve_persons=resolve_persons,
                grant_checker=grant_checker,
                page=payload.page,
                size=payload.size,
            )
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(
            result_cnt=result.total,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        return ok(
            result.to_dict(mask_name=needs_name_mask(principal)),
            trace_id=_trace_id(request),
        )

    @router.post("/records/gate-search")
    async def list_records_by_gate_keyword(
        request: Request,
        payload: KeywordQueryRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        local_start, local_end = _local(payload.start), _local(payload.end)
        condition = _condition(
            keyword=payload.keyword.strip(),
            start=local_start.isoformat(),
            end=local_end.isoformat(),
            page=payload.page,
            size=payload.size,
        )
        try:
            result = await query_by_gate_keyword(
                session,
                keyword=payload.keyword,
                start=local_start,
                end=local_end,
                principal=principal,
                grant_checker=grant_checker,
                page=payload.page,
                size=payload.size,
            )
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(
            result_cnt=result.total,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        return ok(
            result.to_dict(mask_name=needs_name_mask(principal)),
            trace_id=_trace_id(request),
        )

    @router.get("/records/by-gate/{gate_id}")
    async def list_gate_records(
        request: Request,
        gate_id: Annotated[str, Path(min_length=1, max_length=32)],
        start: Annotated[datetime, Query(description="开始时间，Asia/Shanghai")],
        end: Annotated[datetime, Query(description="结束时间，Asia/Shanghai")],
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        local_start, local_end = _local(start), _local(end)
        condition = _condition(
            gate_id=gate_id,
            start=local_start.isoformat(),
            end=local_end.isoformat(),
            page=page,
            size=size,
        )
        try:
            result = await query_by_gate(
                session,
                gate_id=gate_id,
                start=local_start,
                end=local_end,
                principal=principal,
                grant_checker=grant_checker,
                page=page,
                size=size,
            )
        except AppError:
            await audit.record(result_cnt=0, target_id=gate_id, query_cond=condition)
            raise
        await audit.record(
            result_cnt=result.total,
            target_id=gate_id,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        return ok(
            result.to_dict(mask_name=needs_name_mask(principal)),
            trace_id=_trace_id(request),
        )

    return router
