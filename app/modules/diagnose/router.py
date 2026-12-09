"""故障归属判定接口：只读；必须先成功写审计，再返回判定结果（fail-closed）。

路由层只做参数解析与审计编排；角色、时间窗、数据范围与阈值判定都在 service/rules。
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder, require_audit
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import AppError
from app.core.response import ok
from app.modules.diagnose.service import (
    DiagnosisReport,
    GateReader,
    GrantChecker,
    ReconcileReader,
    StatReader,
    diagnose_gate,
)
from app.shared.principal import Principal
from app.shared.time import LOCAL_TZ


def _local(value: datetime) -> datetime:
    """带时区入参统一换算到 Asia/Shanghai 本地时间，与库内口径一致。"""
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
    gate_reader: GateReader,
    stat_reader: StatReader,
    reconcile_reader: ReconcileReader,
    grant_checker: GrantChecker,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/diagnose", tags=["diagnose"])

    @router.get("/attribution")
    async def attribute_fault(
        request: Request,
        gate_id: Annotated[str, Query(min_length=1, max_length=32, description="门点标识")],
        start: Annotated[datetime, Query(description="开始时间，Asia/Shanghai")],
        end: Annotated[datetime, Query(description="结束时间，Asia/Shanghai")],
        principal: Annotated[Principal, Depends(get_current_principal)],
        audit: Annotated[AuditRecorder, Depends(require_audit("QUERY", purpose="TRACE"))],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, Any]:
        local_start, local_end = _local(start), _local(end)
        condition = _condition(
            gate_id=gate_id,
            start=local_start.isoformat(),
            end=local_end.isoformat(),
        )
        try:
            report: DiagnosisReport = await diagnose_gate(
                session,
                gate_id=gate_id,
                start=local_start,
                end=local_end,
                principal=principal,
                gate_reader=gate_reader,
                stat_reader=stat_reader,
                reconcile_reader=reconcile_reader,
                grant_checker=grant_checker,
            )
        except AppError:
            # 越权、参数不合法、门点不存在也必须留痕
            await audit.record(result_cnt=0, target_id=gate_id, query_cond=condition)
            raise
        await audit.record(
            result_cnt=report.window.record_count,
            target_id=gate_id,
            query_cond=condition,
            grant_id=report.grant_id,
        )
        return ok(report.to_dict(), trace_id=_trace_id(request))

    return router
