"""diagnose 服务层单测：角色、时间窗、数据范围与证据聚合，不依赖数据库。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.core.errors import (
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
    RangeTooWideError,
    ScopeNotAllowedError,
)
from app.modules.diagnose.rules import GateEvidence, ReconcileEvidence, WindowEvidence
from app.modules.diagnose.service import DiagnosisReport, diagnose_gate
from app.shared.principal import Principal


class _PolicyResult:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _PolicySession:
    """能力判定只查策略表，业务读取全部由替身完成，不触达业务表。"""

    async def execute(self, stmt: Any, params: Any = None) -> _PolicyResult:
        if is_policy_sql(str(stmt)):
            return _PolicyResult(POLICY_ROWS)
        raise AssertionError("服务单测不应访问业务表")


START = datetime(2026, 12, 1, 0, 0, 0)
END = datetime(2026, 12, 2, 0, 0, 0)
GATE = GateEvidence(
    gate_id="LIB-MAIN",
    gate_name="图书馆正门",
    building_id="B01",
    status=1,
    direction_mode=3,
    device_id="DEV-01",
)
WINDOW = WindowEvidence(
    record_count=100,
    direction_conflict_count=0,
    max_ingest_lag_seconds=60,
    avg_ingest_lag_seconds=30.26,
)
RECONCILE = ReconcileEvidence(batch_count=1, declared_total=1000, accepted_total=1000)
ADMIN = Principal("u1", "sys_admin")


@dataclass
class _Readers:
    gate: GateEvidence | None = GATE
    grant_id: int | None = None
    gate_calls: int = 0
    grant_calls: int = 0

    async def gate_reader(self, session: Any, gate_id: str) -> GateEvidence | None:
        self.gate_calls += 1
        return self.gate

    async def stat_reader(
        self, session: Any, gate_id: str, start: datetime, end: datetime
    ) -> WindowEvidence:
        return WINDOW

    async def reconcile_reader(
        self, session: Any, start: datetime, end: datetime
    ) -> ReconcileEvidence:
        return RECONCILE

    async def grant_checker(
        self, session: Any, user_id: str, targets: frozenset[str]
    ) -> int | None:
        self.grant_calls += 1
        return self.grant_id


async def _run(
    *,
    principal: Principal = ADMIN,
    start: datetime = START,
    end: datetime = END,
    readers: _Readers | None = None,
) -> DiagnosisReport:
    stub = readers or _Readers()
    return await diagnose_gate(
        _PolicySession(),
        gate_id="LIB-MAIN",
        start=start,
        end=end,
        principal=principal,
        gate_reader=stub.gate_reader,
        stat_reader=stub.stat_reader,
        reconcile_reader=stub.reconcile_reader,
        grant_checker=stub.grant_checker,
    )


async def test_global_role_returns_report_without_grant() -> None:
    readers = _Readers()
    report = await _run(readers=readers)

    assert report.verdict.code == "none"
    assert report.grant_id is None
    assert readers.grant_calls == 0

    data = report.to_dict()
    assert data["gate"]["status_text"] == "启用"
    assert data["window"]["avg_ingest_lag_seconds"] == 30.3
    assert data["reconcile"]["diff_ratio"] == 0.0
    assert data["verdict"]["evidence"]
    assert "grant_id" not in data


async def test_in_scope_building_skips_grant_lookup() -> None:
    readers = _Readers()
    report = await _run(
        principal=Principal("u1", "building_admin", building_ids=("B01",)),
        readers=readers,
    )
    assert report.grant_id is None
    assert readers.grant_calls == 0


async def test_cross_building_with_grant_returns_grant_id() -> None:
    readers = _Readers(grant_id=12)
    report = await _run(
        principal=Principal("u1", "building_admin", building_ids=("B02",)),
        readers=readers,
    )
    assert report.grant_id == 12
    assert readers.grant_calls == 1
    assert report.to_dict()["grant_id"] == 12


async def test_cross_building_without_grant_is_denied() -> None:
    readers = _Readers(grant_id=None)
    with pytest.raises(ScopeNotAllowedError):
        await _run(
            principal=Principal("u1", "building_admin", building_ids=("B02",)),
            readers=readers,
        )
    assert readers.grant_calls == 1


async def test_role_without_permission_is_denied_before_read() -> None:
    readers = _Readers()
    with pytest.raises(PermissionDeniedError):
        await _run(principal=Principal("u1", "student"), readers=readers)
    assert readers.gate_calls == 0


async def test_unknown_gate_is_not_found() -> None:
    with pytest.raises(NotFoundError):
        await _run(readers=_Readers(gate=None))


async def test_end_not_after_start_is_invalid() -> None:
    with pytest.raises(InvalidParamError):
        await _run(start=END, end=START)


async def test_range_over_ninety_days_is_rejected() -> None:
    with pytest.raises(RangeTooWideError):
        await _run(end=START + timedelta(days=91))


async def test_report_without_grant_omits_grant_field() -> None:
    report = await _run()
    assert "grant_id" not in report.to_dict()


async def test_avg_lag_rounds_to_one_decimal() -> None:
    report = await _run()
    assert report.to_dict()["window"]["avg_ingest_lag_seconds"] == 30.3
