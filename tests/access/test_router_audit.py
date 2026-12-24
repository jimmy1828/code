"""查询接口与审计联动：成功先审计再返回，审计失败即 503，越权仍留痕。"""

from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import Principal, get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app

START = datetime(2026, 12, 1, 0, 0, 0)
END = datetime(2026, 12, 2, 0, 0, 0)
RECORD = (
    "2023010101",
    "LIB-MAIN",
    "图书馆正门",
    datetime(2026, 12, 1, 8, 30, 0, 123000),
    1,
    2,
    0,
    None,
    "dc_library",
)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(self, *, person: bool = True, total: int = 1) -> None:
        self.person = person
        self.total = total

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if "FROM persons" in sql:
            return _Result([("2023010101", "张三", "D01")] if self.person else [])
        if "FROM auth_grant" in sql:
            return _Result([])
        if "FROM access_points" in sql and "LIKE" in sql:
            return _Result([("LIB-MAIN", "图书馆正门", "B01")])
        if "FROM access_points WHERE gate_id" in sql:
            return _Result([("LIB-MAIN", "图书馆正门", "B01")])
        if "LEFT JOIN access_points" in sql:
            return _Result([RECORD])
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: Any = None) -> int:
        return self.total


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


def _url(path: str = "/api/v1/access/records/by-person/2023010101") -> str:
    return f"{path}?start=2026-12-01T00:00:00&end=2026-12-02T00:00:00"


def test_success_writes_audit_before_returning(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(),
        audit=audit,
    )
    response = client.get(_url())
    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["person"]["name"] == "张*"
    assert body["data"]["items"][0]["access_time"] == "2026-12-01 08:30:00.123"
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == 1
    assert audit.entries[0].target_id == "2023010101"


def test_audit_failure_blocks_data(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )
    response = client.get(_url())
    app.dependency_overrides.clear()

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert body["data"] is None


def test_scope_denied_still_audited(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
        session=_Session(),
        audit=audit,
    )
    response = client.get(_url())
    app.dependency_overrides.clear()

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 0


def test_unknown_person_audited_with_zero_count(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(person=False),
        audit=audit,
    )
    response = client.get(_url())
    app.dependency_overrides.clear()

    assert response.status_code == 404
    assert audit.entries[0].result_cnt == 0


def test_missing_principal_is_401(client: TestClient) -> None:
    _override(principal=None, session=_Session(), audit=_AuditService())
    response = client.get(_url())
    app.dependency_overrides.clear()

    assert response.status_code == 401


def test_person_keyword_search_audits_and_masks(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(),
        audit=audit,
    )
    response = client.post(
        "/api/v1/access/records/person-search",
        json={"keyword": "张三", "start": START.isoformat(), "end": END.isoformat()},
    )
    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["persons"] == [{"person_id": "2023010101", "name": "张*", "dept_id": "D01"}]
    assert body["data"]["items"][0]["person_id"] == "2023010101"
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 1
    assert "keyword_len=2" in audit.entries[0].query_cond
    assert "张三" not in audit.entries[0].query_cond


def test_person_keyword_cross_dept_denied_and_audited(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
        session=_Session(),
        audit=audit,
    )
    response = client.post(
        "/api/v1/access/records/person-search",
        json={"keyword": "张三", "start": START.isoformat(), "end": END.isoformat()},
    )
    app.dependency_overrides.clear()

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 0


def test_gate_query_returns_gate_info(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "building_admin", building_ids=("B01",)),
        session=_Session(),
        audit=audit,
    )
    response = client.get(_url("/api/v1/access/records/by-gate/LIB-MAIN"))
    app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["data"]["gate"]["building_id"] == "B01"
    assert audit.entries[0].target_id == "LIB-MAIN"


def test_gate_keyword_search_audits_and_returns_gates(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "building_admin", building_ids=("B01",)),
        session=_Session(),
        audit=audit,
    )
    response = client.post(
        "/api/v1/access/records/gate-search",
        json={"keyword": "图书馆", "start": START.isoformat(), "end": END.isoformat()},
    )
    app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["gates"] == [
        {"gate_id": "LIB-MAIN", "gate_name": "图书馆正门", "building_id": "B01"}
    ]
    assert body["data"]["items"][0]["gate_id"] == "LIB-MAIN"
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 1
    assert "keyword=图书馆" in audit.entries[0].query_cond


def test_gate_keyword_cross_building_denied_and_audited(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "building_admin", building_ids=("B02",)),
        session=_Session(),
        audit=audit,
    )
    response = client.post(
        "/api/v1/access/records/gate-search",
        json={"keyword": "图书馆", "start": START.isoformat(), "end": END.isoformat()},
    )
    app.dependency_overrides.clear()

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].result_cnt == 0
