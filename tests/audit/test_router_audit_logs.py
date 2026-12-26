"""审计日志查询接口：角色门禁、参数校验、审计本身 fail-closed。"""

from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import Principal, get_audit_service, get_request_principal
from app.audit.read_db import get_audit_read_session
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app

NOW = datetime(2026, 12, 14, 10, 0, 0)
URL = "/api/v1/audit/logs"


class _Result:
    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self._rows = rows or []

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


def _row() -> tuple[object, ...]:
    return (
        1,
        "u1",
        "dept_admin",
        "QUERY",
        "SUCCESS",
        "P001",
        "scope=person",
        3,
        None,
        7,
        "10.0.0.1",
        NOW,
    )


class _Session:
    def __init__(self, *, rows: list[tuple[object, ...]] | None = None, total: int = 0) -> None:
        self.rows = rows or []
        self.total = total

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        return self.total

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        return _Result(self.rows)


class _PolicySession:
    """主库策略会话：审计查询的能力判定只查 `casbin_rule`。"""

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError(f"策略会话不应执行其他 SQL: {stmt}")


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


@pytest.fixture(autouse=True)
def _clear_overrides() -> Any:
    yield
    app.dependency_overrides.clear()


def _override(
    *,
    principal: Principal | None,
    session: _Session,
    audit: _AuditService,
) -> None:
    if principal is not None:
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_request_principal] = lambda: principal
    app.dependency_overrides[get_audit_read_session] = lambda: session
    app.dependency_overrides[get_session] = lambda: _PolicySession()
    app.dependency_overrides[get_audit_service] = lambda: audit


def _params(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "start": "2026-12-13T10:00:00",
        "end": "2026-12-14T10:00:00",
    }
    base.update(overrides)
    return base


def test_requires_audit_or_sys_admin(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=audit,
    )
    response = client.get(URL, params=_params())

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "AUDIT_QUERY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_returns_page_and_writes_audit_query(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("a1", "audit_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=audit,
    )
    response = client.get(URL, params=_params(action="QUERY"))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["log_id"] == 1
    assert data["items"][0]["grant_id"] == 7
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "AUDIT_QUERY"
    assert audit.entries[0].outcome == "SUCCESS"
    assert audit.entries[0].result_cnt == 1


def test_audit_write_failure_blocks_data(client: TestClient) -> None:
    _override(
        principal=Principal("a1", "sys_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=_AuditService(fail=True),
    )
    response = client.get(URL, params=_params())

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)


def test_missing_time_range_is_400(client: TestClient) -> None:
    _override(
        principal=Principal("a1", "audit_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=_AuditService(),
    )
    response = client.get(URL)

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)


def test_inverted_range_is_400(client: TestClient) -> None:
    _override(
        principal=Principal("a1", "audit_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=_AuditService(),
    )
    response = client.get(
        URL, params=_params(start="2026-12-14T10:00:00", end="2026-12-13T10:00:00")
    )

    assert response.status_code == 400


def test_unauthenticated_is_401(client: TestClient) -> None:
    _override(principal=None, session=_Session(), audit=_AuditService())
    response = client.get(URL, params=_params())

    assert response.status_code == 401
