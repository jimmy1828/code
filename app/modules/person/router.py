"""人员查询接口：先成功写审计，再返回数据（fail-closed）。

数据范围与授权单判定全部在 service 层；本层只做参数解析与审计编排。
"""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder, require_audit
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import AppError
from app.core.response import ok
from app.modules.person.service import (
    DEFAULT_PAGE_SIZE,
    GLOBAL_ROLES,
    MAX_PAGE_SIZE,
    GrantChecker,
    PersonView,
    get_face_status,
    get_person_detail,
    list_consents,
    search_persons,
)
from app.shared.principal import Principal


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


def _condition(**fields: object) -> str:
    """审计条件只记录查询参数，不记录返回内容。"""
    return ";".join(f"{key}={value}" for key, value in fields.items())


def _name_masker(principal: Principal) -> Callable[[PersonView], bool]:
    """姓名可见性：全局角色可见全名；部门管理员本部门全名、跨部门脱敏；其余一律脱敏。"""
    if principal.role in GLOBAL_ROLES:
        return lambda _view: False
    if principal.role == "dept_admin":
        own = frozenset(principal.dept_ids)
        return lambda view: view.dept_id not in own
    return lambda _view: True


def build_router(*, grant_checker: GrantChecker) -> APIRouter:
    router = APIRouter(prefix="/api/v1/person", tags=["person"])

    @router.get("/persons")
    async def list_persons(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        keyword: Annotated[str, Query(description="姓名/学号/工号/卡号，至少 2 个字符")] = "",
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        condition = _condition(keyword=keyword.strip(), page=page, size=size)
        try:
            result = await search_persons(
                session,
                keyword=keyword,
                principal=principal,
                grant_checker=grant_checker,
                page=page,
                size=size,
            )
        except AppError:
            # 越权、参数不合法、查无结果也必须留痕
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(
            result_cnt=result.total,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        return ok(
            result.to_dict(mask_name=_name_masker(principal)),
            trace_id=_trace_id(request),
        )

    @router.get("/persons/{person_id}")
    async def person_detail(
        request: Request,
        person_id: Annotated[str, Path(min_length=1, max_length=32)],
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        condition = _condition(person_id=person_id)
        try:
            result = await get_person_detail(
                session,
                person_id=person_id,
                principal=principal,
                grant_checker=grant_checker,
            )
        except AppError:
            await audit.record(result_cnt=0, target_id=person_id, query_cond=condition)
            raise
        await audit.record(
            result_cnt=1,
            target_id=person_id,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        mask = _name_masker(principal)
        return ok(
            result.person.to_dict(mask_name=mask(result.person)),
            trace_id=_trace_id(request),
        )

    @router.get("/persons/{person_id}/face")
    async def person_face(
        request: Request,
        person_id: Annotated[str, Path(min_length=1, max_length=32)],
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        condition = _condition(person_id=person_id, dataset="face_ref")
        try:
            view, grant_id = await get_face_status(
                session,
                person_id=person_id,
                principal=principal,
                grant_checker=grant_checker,
            )
        except AppError:
            await audit.record(result_cnt=0, target_id=person_id, query_cond=condition)
            raise
        await audit.record(
            result_cnt=1 if view.status is not None else 0,
            target_id=person_id,
            query_cond=condition,
            grant_id=grant_id,
        )
        return ok(view.to_dict(), trace_id=_trace_id(request))

    @router.get("/persons/{person_id}/consents")
    async def person_consents(
        request: Request,
        person_id: Annotated[str, Path(min_length=1, max_length=32)],
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        condition = _condition(person_id=person_id, dataset="consent", page=page, size=size)
        try:
            result = await list_consents(
                session,
                person_id=person_id,
                principal=principal,
                grant_checker=grant_checker,
                page=page,
                size=size,
            )
        except AppError:
            await audit.record(result_cnt=0, target_id=person_id, query_cond=condition)
            raise
        await audit.record(
            result_cnt=len(result.items),
            target_id=person_id,
            query_cond=condition,
            grant_id=result.grant_id,
        )
        return ok(result.to_dict(), trace_id=_trace_id(request))

    return router
