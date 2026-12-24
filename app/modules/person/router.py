"""人员查询接口：先成功写审计，再返回数据（fail-closed）。

数据范围与授权单判定全部在 service 层；本层只做参数解析与审计编排。
"""

import csv
import io
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Path, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder, require_audit
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import AppError
from app.core.response import ok
from app.modules.person.import_csv import MAX_IMPORT_BYTES
from app.modules.person.service import (
    DEFAULT_PAGE_SIZE,
    MAX_KEYWORD_LEN,
    MAX_PAGE_SIZE,
    ExportGrantChecker,
    GrantChecker,
    PersonView,
    apply_person_cleaning,
    export_persons,
    get_face_status,
    get_person_detail,
    import_persons,
    list_consents,
    name_masker,
    preview_person_cleaning,
    reconcile_persons,
    search_persons,
    transform_persons,
    validate_persons,
)
from app.shared.principal import Principal
from app.shared.time import now_local

EXPORT_COLUMNS = (
    "person_id",
    "student_no",
    "staff_no",
    "name",
    "dept_id",
    "dept_name",
    "person_type",
    "status",
    "source_system",
    "updated_at",
)


class PersonQueryRequest(BaseModel):
    """人员检索入参：关键词走请求体，姓名不进 URL、访问日志与浏览器历史。"""

    keyword: str = Field(default="", max_length=MAX_KEYWORD_LEN)
    page: int = Field(default=1, ge=1)
    size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class PersonExportRequest(BaseModel):
    """批量导出入参：同样走请求体，避免导出条件出现在 URL 中。"""

    dept_id: str = Field(min_length=1, max_length=32)
    keyword: str | None = Field(default=None, max_length=MAX_KEYWORD_LEN)


def _trace_id(request: Request) -> str | None:
    value = getattr(request.state, "trace_id", None)
    return str(value) if value is not None else None


def _condition(**fields: object) -> str:
    """审计条件只记录查询参数，不记录返回内容。"""
    return ";".join(f"{key}={value}" for key, value in fields.items())


def _csv_safe(value: object) -> str:
    """防止表格公式注入：以 = + - @ 或控制字符开头的值加单引号前缀。"""
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _build_csv(items: list[PersonView], mask: Callable[[PersonView], bool]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    for item in items:
        row = item.to_dict(mask_name=mask(item))
        writer.writerow([_csv_safe(row[column]) for column in EXPORT_COLUMNS])
    # 带 BOM 便于 Excel 直接打开中文；文件不落盘，仅随响应流式返回
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def build_router(
    *, grant_checker: GrantChecker, export_grant_checker: ExportGrantChecker
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/person", tags=["person"])

    @router.post("/persons/query")
    async def list_persons(
        request: Request,
        payload: PersonQueryRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        keyword, page, size = payload.keyword, payload.page, payload.size
        condition = _condition(keyword_len=len(keyword.strip()), page=page, size=size)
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
            result.to_dict(mask_name=name_masker(principal)),
            trace_id=_trace_id(request),
        )

    @router.post("/persons/export")
    async def export_person_csv(
        request: Request,
        payload: PersonExportRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("EXPORT", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> StreamingResponse:
        dept_id, keyword = payload.dept_id, payload.keyword
        condition = _condition(dept_id=dept_id.strip(), keyword_len=len((keyword or "").strip()))
        try:
            result = await export_persons(
                session,
                dept_id=dept_id,
                keyword=keyword,
                principal=principal,
                export_grant_checker=export_grant_checker,
            )
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        csv_bytes = _build_csv(result.items, name_masker(principal))
        # 先成功写审计再吐数据：审计失败直接 503，文件不会生成
        await audit.record(
            result_cnt=len(result.items),
            query_cond=condition,
            grant_id=result.grant_id,
        )
        filename = f"persons_{result.dept_id}_{now_local():%Y%m%d%H%M%S}.csv"
        return StreamingResponse(
            iter([csv_bytes]),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/persons/import")
    async def import_person_csv(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("IMPORT"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        file: Annotated[UploadFile, File(description="人员主数据 CSV，UTF-8，12 列")],
    ) -> dict[str, Any]:
        # 多读 1 字节用于识别超限；文件只驻留内存，不落盘
        content = await file.read(MAX_IMPORT_BYTES + 1)
        result = await import_persons(session, content=content, principal=principal, audit=audit)
        return ok(result.to_dict(), trace_id=_trace_id(request))

    @router.get("/persons/validation")
    async def person_validation(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        page: Annotated[int, Query(ge=1)] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        condition = _condition(dataset="persons", op="validate", page=page, size=size)
        try:
            report = await validate_persons(session, principal=principal, page=page, size=size)
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(result_cnt=report.issue_count, query_cond=condition)
        return ok(report.to_dict(), trace_id=_trace_id(request))

    @router.get("/persons/cleaning")
    async def person_cleaning_preview(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        dept_id: Annotated[
            str | None, Query(min_length=1, max_length=32, description="可选，按部门清洗")
        ] = None,
    ) -> dict[str, Any]:
        condition = _condition(dataset="persons", op="cleaning_preview", dept=dept_id or "ALL")
        try:
            report = await preview_person_cleaning(session, principal=principal, dept_id=dept_id)
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(result_cnt=report.scanned, query_cond=condition)
        return ok(report.to_dict(), trace_id=_trace_id(request))

    @router.post("/persons/cleaning")
    async def person_cleaning_apply(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("IMPORT"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        dept_id: Annotated[
            str | None, Query(min_length=1, max_length=32, description="可选，按部门清洗")
        ] = None,
    ) -> dict[str, Any]:
        # 事务与审计闭环在 service 层完成（ATTEMPT / SUCCESS / REJECTED）
        report = await apply_person_cleaning(
            session, principal=principal, audit=audit, dept_id=dept_id
        )
        return ok(report.to_dict(), trace_id=_trace_id(request))

    @router.post("/persons/transform")
    async def transform_person_csv(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        file: Annotated[UploadFile, File(description="源系统人员导出 CSV，UTF-8")],
        source_system: Annotated[
            str, Query(min_length=1, max_length=32, description="源系统编码，缺省 dc_person")
        ] = "dc_person",
    ) -> dict[str, Any]:
        # 转换预览只读：先成功写审计再返回，不回显任何字段原值
        condition = _condition(dataset="persons", op="transform", source=source_system)
        content = await file.read(MAX_IMPORT_BYTES + 1)
        try:
            report = await transform_persons(
                session, content, principal=principal, source_system=source_system
            )
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(result_cnt=report.transformed, query_cond=condition)
        return ok(report.to_dict(), trace_id=_trace_id(request))

    @router.post("/persons/reconcile")
    async def reconcile_person_csv(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
        file: Annotated[UploadFile, File(description="当日全量人员快照 CSV，UTF-8")],
        source_system: Annotated[
            str, Query(min_length=1, max_length=32, description="来源系统编码，缺省 dc_person")
        ] = "dc_person",
    ) -> dict[str, Any]:
        # 对账只比对条数：先成功写审计再返回，响应不含任何人员字段
        condition = _condition(dataset="persons", op="reconcile", source=source_system)
        content = await file.read(MAX_IMPORT_BYTES + 1)
        try:
            report = await reconcile_persons(
                session, content, principal=principal, source_system=source_system
            )
        except AppError:
            await audit.record(result_cnt=0, query_cond=condition)
            raise
        await audit.record(result_cnt=report.result.db_rows, query_cond=condition)
        return ok(report.to_dict(), trace_id=_trace_id(request))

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
        mask = name_masker(principal)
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
