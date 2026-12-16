"""故障归属接口：判定结果、数据范围、审计 fail-closed 与错误留痕。"""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import Principal, get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app

URL = "/api/v1/diagnose/attribution?gate_id=LIB-MAIN"
WINDOW = "&start=2026-12-01T00:00:00&end=2026-12-02T00:00:00"

GATE_ENABLED = ("LIB-MAIN", "图书馆正门", "B01", 1, 3, "DEV-01")
GATE_MAINTENANCE = ("LIB-MAIN", "图书馆正门", "B01", 3, 3, "DEV-01")
STAT_CLEAN = (100, 0, 60, 30.0)
BATCH_CLEAN = [("b1", "dc_library", 1000, 1000)]


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(
        self,
        *,
        gate: tuple[object, ...] | None = GATE_ENABLED,
        stat: tuple[object, ...] = STAT_CLEAN,
        batches: list[tuple[object, ...]] | None = None,
    ) -> None:
        self.gate = gate
        self.stat = stat
        self.batches = BATCH_CLEAN if batches is None else batches

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if "FROM access_points WHERE gate_id" in sql:
            return _Result([self.gate] if self.gate is not None else [])
        if "TIMESTAMPDIFF" in sql:
            return _Result([self.stat])
        if "FROM ingest_batch" in sql:
            return _Result(list(self.batches))
        if "FROM auth_grant" in sql:
            return _Result([])
        raise AssertionError(f"unexpected sql: {sql}")


class _AuditService:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.entries: list[Any] = []

    async def write(self, entry: Any) -> None:
        if self.fail:
            raise RuntimeError("audit db down")
        self.entries.append(entry)


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def _override(
    *,
    principal: Principal | None,
    session: _Session,
    audit: _AuditService,
) -> None:
    if principal is not None:
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_request_principal] = lambda: principal
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_audit_service] = lambda: audit


def _get(path: str = URL) -> Any:
    response = TestClient(app).get(path + WINDOW)
    app.dependency_overrides.clear()
    return response


def test_maintenance_gate_verdict_and_audit() -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(gate=GATE_MAINTENANCE),
        audit=audit,
    )
    response = _get()

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["gate"]["status_text"] == "维修中"
    assert body["data"]["verdict"]["code"] == "device"
    assert body["data"]["verdict"]["confidence"] == "high"
    assert body["data"]["window"]["record_count"] == 100
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == 100
    assert audit.entries[0].target_id == "LIB-MAIN"


def test_ingest_delay_verdict() -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(stat=(10, 0, 3600, 1200.0)),
        audit=_AuditService(),
    )
    response = _get()

    assert response.status_code == 200
    assert response.json()["data"]["verdict"]["code"] == "ingestion"


def test_reconcile_diff_verdict() -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(batches=[("b1", "dc_library", 1000, 990)]),
        audit=_AuditService(),
    )
    response = _get()

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["reconcile"]["alert"] is True
    assert data["verdict"]["code"] == "ingestion"


def test_missing_records_is_unknown() -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(stat=(0, 0, None, None), batches=[]),
        audit=_AuditService(),
    )
    response = _get()

    assert response.status_code == 200
    assert response.json()["data"]["verdict"]["code"] == "unknown"


def test_direction_conflict_is_data_quality() -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(stat=(100, 7, 60, 30.0)),
        audit=_AuditService(),
    )
    response = _get()

    assert response.status_code == 200
    assert response.json()["data"]["verdict"]["code"] == "data_quality"


def test_clean_window_is_none() -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(),
    )
    response = _get()

    assert response.status_code == 200
    assert response.json()["data"]["verdict"]["code"] == "none"


def test_building_scope_allowed_without_grant() -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "building_admin", building_ids=("B01",)),
        session=_Session(),
        audit=audit,
    )
    response = _get()

    assert response.status_code == 200
    assert "grant_id" not in response.json()["data"]
    assert audit.entries[0].result_cnt == 100


def test_cross_building_without_grant_is_403_and_audited() -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "building_admin", building_ids=("B02",)),
        session=_Session(),
        audit=audit,
    )
    response = _get()

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 0


def test_role_without_diagnose_permission_is_403_and_audited() -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "student"),
        session=_Session(),
        audit=audit,
    )
    response = _get()

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 0


def test_unknown_gate_is_404_and_audited() -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(gate=None),
        audit=audit,
    )
    response = _get()

    assert response.status_code == 404
    assert audit.entries[0].result_cnt == 0


def test_invalid_window_is_400_and_audited() -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=audit,
    )
    response = TestClient(app).get(URL + "&start=2026-12-02T00:00:00&end=2026-12-01T00:00:00")
    app.dependency_overrides.clear()

    assert response.status_code == 400
    assert audit.entries[0].result_cnt == 0


def test_audit_failure_blocks_verdict() -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )
    response = _get()

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert body["data"] is None


def test_missing_principal_is_401() -> None:
    _override(principal=None, session=_Session(), audit=_AuditService())
    response = _get()

    assert response.status_code == 401
