"""人员全量对账接口：角色准入、审计闭环、文件错误与条数比对。"""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app
from app.modules.person.import_csv import MAX_IMPORT_BYTES
from app.shared.principal import Principal

RECONCILE_URL = "/api/v1/person/persons/reconcile"
HEADER = "person_id,name"
ROWS = ("P001,张三", "P002,李四", "P003,王五")


def _csv(*rows: str) -> bytes:
    return ("\ufeff" + "\n".join([HEADER, *rows])).encode("utf-8")


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    def __init__(self, count: int) -> None:
        self.count = count
        self.params: list[dict[str, Any]] = []

    async def scalar(self, stmt: object, params: Any = None) -> Any:
        self.params.append(params or {})
        return self.count

    async def execute(self, stmt: object, params: Any = None) -> Any:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError("对账只做标量计数，不应读取明细")


class _ForbiddenSession:
    async def scalar(self, stmt: object, params: Any = None) -> Any:
        raise AssertionError("越权请求不应访问数据库")

    async def execute(self, stmt: object, params: Any = None) -> Any:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError("越权请求不应访问数据库")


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
    yield TestClient(app)
    app.dependency_overrides.clear()


def _override(*, principal: Principal | None, session: Any, audit: Any) -> None:
    if principal is not None:
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_request_principal] = lambda: principal
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_audit_service] = lambda: audit


def test_reconcile_reports_counts_and_audits(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session(count=2)
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = client.post(RECONCILE_URL, files={"file": ("persons.csv", _csv(*ROWS), "text/csv")})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["dataset"] == "persons"
    assert data["source_system"] == "dc_person"
    assert data["declared_rows"] == 3
    assert data["db_rows"] == 2
    assert data["diff"] == 1
    assert data["diff_ratio"] == pytest.approx(1 / 3)
    assert data["alert"] is True
    assert {"source_system": "dc_person"} in session.params
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == 2
    assert "op=reconcile" in audit.entries[0].query_cond


def test_reconcile_within_threshold_has_no_alert(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "viewer"), session=_Session(count=3), audit=audit)

    response = client.post(RECONCILE_URL, files={"file": ("persons.csv", _csv(*ROWS), "text/csv")})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["diff"] == 0
    assert data["alert"] is False


@pytest.mark.parametrize("role", ["building_admin"])
def test_reconcile_requires_read_roles(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", role, dept_ids=("D01",)),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = client.post(RECONCILE_URL, files={"file": ("persons.csv", _csv(*ROWS), "text/csv")})

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert audit.entries[0].result_cnt == 0


def test_reconcile_rejects_invalid_source_system(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_ForbiddenSession(), audit=audit)

    response = client.post(
        RECONCILE_URL,
        params={"source_system": "bad source"},
        files={"file": ("persons.csv", _csv(*ROWS), "text/csv")},
    )

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_reconcile_file_error_is_audited(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_ForbiddenSession(), audit=audit)

    response = client.post(RECONCILE_URL, files={"file": ("persons.csv", b"", "text/csv")})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_reconcile_oversized_file_is_rejected(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_ForbiddenSession(), audit=audit)

    response = client.post(
        RECONCILE_URL,
        files={"file": ("persons.csv", b"x" * (MAX_IMPORT_BYTES + 1), "text/csv")},
    )

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_reconcile_audit_failure_blocks_report(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(count=3),
        audit=_AuditService(fail=True),
    )

    response = client.post(RECONCILE_URL, files={"file": ("persons.csv", _csv(*ROWS), "text/csv")})

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
