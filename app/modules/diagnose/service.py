"""故障归属判定服务：校验窗口与角色、判定数据范围、聚合证据并给出归属。

本模块只读；跨模块证据通过 main.py 注入的读取函数获得，禁止 import 其他模块 ORM。
数据范围（ABAC）与授权单判定只在本层执行。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import (
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
    RangeTooWideError,
    ScopeNotAllowedError,
)
from app.modules.diagnose.rules import (
    DIRECTION_MODE_TEXT,
    GATE_STATUS_TEXT,
    GateEvidence,
    ReconcileEvidence,
    Verdict,
    WindowEvidence,
    evaluate,
)
from app.shared.principal import Principal

MAX_RANGE_DAYS = 90

GLOBAL_ROLES = frozenset({"sys_admin", "security_admin", "audit_admin"})
DIAGNOSE_ROLES = frozenset(GLOBAL_ROLES | {"dept_admin", "building_admin", "viewer"})

GateReader = Callable[[AsyncSession, str], Awaitable[GateEvidence | None]]
StatReader = Callable[[AsyncSession, str, datetime, datetime], Awaitable[WindowEvidence]]
ReconcileReader = Callable[[AsyncSession, datetime, datetime], Awaitable[ReconcileEvidence]]
GrantChecker = Callable[[AsyncSession, str, frozenset[str]], Awaitable[int | None]]


@dataclass(frozen=True, slots=True)
class DiagnosisReport:
    gate: GateEvidence
    window: WindowEvidence
    reconcile: ReconcileEvidence
    verdict: Verdict
    grant_id: int | None = None

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "gate": {
                "gate_id": self.gate.gate_id,
                "gate_name": self.gate.gate_name,
                "building_id": self.gate.building_id,
                "status": self.gate.status,
                "status_text": GATE_STATUS_TEXT.get(self.gate.status, "未知"),
                "direction_mode": self.gate.direction_mode,
                "direction_mode_text": DIRECTION_MODE_TEXT.get(self.gate.direction_mode, "未知"),
                "device_id": self.gate.device_id,
            },
            "window": {
                "record_count": self.window.record_count,
                "direction_conflict_count": self.window.direction_conflict_count,
                "max_ingest_lag_seconds": self.window.max_ingest_lag_seconds,
                "avg_ingest_lag_seconds": (
                    round(self.window.avg_ingest_lag_seconds, 1)
                    if self.window.avg_ingest_lag_seconds is not None
                    else None
                ),
            },
            "reconcile": {
                "batch_count": self.reconcile.batch_count,
                "declared_total": self.reconcile.declared_total,
                "accepted_total": self.reconcile.accepted_total,
                "diff": self.reconcile.diff,
                "diff_ratio": round(self.reconcile.diff_ratio, 6),
                "alert": self.reconcile.alert,
            },
            "verdict": {
                "code": self.verdict.code,
                "text": self.verdict.text,
                "confidence": self.verdict.confidence,
                "evidence": list(self.verdict.evidence),
            },
        }
        if self.grant_id is not None:
            data["grant_id"] = self.grant_id
        return data


def _require_read_role(principal: Principal) -> None:
    if principal.role not in DIAGNOSE_ROLES:
        raise PermissionDeniedError("无权执行故障归属判定")


def _validate_window(start: datetime, end: datetime) -> None:
    if end <= start:
        raise InvalidParamError("结束时间必须晚于开始时间")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise RangeTooWideError(f"查询跨度不得超过 {MAX_RANGE_DAYS} 天")


async def diagnose_gate(
    session: AsyncSession,
    *,
    gate_id: str,
    start: datetime,
    end: datetime,
    principal: Principal,
    gate_reader: GateReader,
    stat_reader: StatReader,
    reconcile_reader: ReconcileReader,
    grant_checker: GrantChecker,
) -> DiagnosisReport:
    """对单个门点做故障归属判定；只读，不写业务数据。"""
    _require_read_role(principal)
    _validate_window(start, end)

    gate = await gate_reader(session, gate_id)
    if gate is None:
        raise NotFoundError("门点不存在")

    grant_id: int | None = None
    if principal.role not in GLOBAL_ROLES and gate.building_id not in principal.building_ids:
        grant_id = await grant_checker(session, principal.user_id, frozenset({gate.building_id}))
        if grant_id is None:
            raise ScopeNotAllowedError()

    window = await stat_reader(session, gate_id, start, end)
    reconcile = await reconcile_reader(session, start, end)
    verdict = evaluate(gate, window, reconcile)
    return DiagnosisReport(
        gate=gate,
        window=window,
        reconcile=reconcile,
        verdict=verdict,
        grant_id=grant_id,
    )
