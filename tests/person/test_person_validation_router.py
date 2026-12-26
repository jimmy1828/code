"""人员数据质量巡检接口：数据范围、角色、分页、脱敏与审计 fail-closed。"""

from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app
from app.modules.person.service import MAX_VALIDATION_ROWS
from app.shared.principal import Principal

VALIDATION_URL = "/api/v1/person/persons/validation"

HASH_OK = "a" * 64
ROW_OK = (
    "P001",
    "P001",
    None,
    HASH_OK,
    "张三",
    "D01",
    "计算机学院",
    1,
    1,
    "dc_person",
    datetime(2026, 12, 1, 8, 0, 0),
    datetime(2026, 12, 2, 9, 0, 0),
)
# 7 项问题：source_system 空、dept_name 空、cert_hash 格式错、枚举越界 ×2、
# student_no 与 person_id 不一致、updated_at 早于 created_at
ROW_BAD = (
    "P002",
    "S999",
    None,
    "XYZ",
    "李四",
    "D02",
    "",
    9,
    0,
    "",
    datetime(2026, 12, 2, 8, 0, 0),
    datetime(2026, 12, 1, 8, 0, 0),
)
BAD_FIELDS = [
    "source_system",
    "dept_name",
    "cert_hash",
    "person_type",
    "status",
    "student_no",
    "updated_at",
]


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.rows = [ROW_OK, ROW_BAD] if rows is None else rows
        self.calls: list[str] = []
        self.params: list[dict[str, Any]] = []

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        self.calls.append(sql)
        self.params.append(params or {})
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        return _Result(self.rows)

    async def scalar(self, stmt: object, params: Any = None) -> Any:
        raise AssertionError("巡检不应使用标量查询")


class _ForbiddenSession:
    """除策略表外的数据库动作都视为越权：用于证明能力判定先于业务查询。"""

    async def execute(self, stmt: object, params: Any = None) -> Any:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError("越权请求不应访问数据库")

    async def scalar(self, stmt: object, params: Any = None) -> Any:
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


def test_validation_reports_issues_with_counts(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = client.get(VALIDATION_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["dataset"] == "persons"
    assert data["scanned"] == 2
    assert data["invalid_persons"] == 1
    assert data["issue_count"] == len(BAD_FIELDS)
    assert [issue["field"] for issue in data["issues"]] == BAD_FIELDS
    assert data["issues"][0]["person_id"] == "P002"
    assert data["issues"][0]["severity"] in {"ERROR", "WARN"}
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == len(BAD_FIELDS)


def test_validation_dept_admin_is_scoped_and_needs_no_grant(client: TestClient) -> None:
    session = _Session(rows=[ROW_OK])
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=session,
        audit=_AuditService(),
    )

    response = client.get(VALIDATION_URL)

    assert response.status_code == 200
    assert response.json()["data"]["issue_count"] == 0
    assert any(params.get("depts") == ["D01"] for params in session.params)
    assert not any("auth_grant" in sql for sql in session.calls), "巡检不因授权单扩大范围"


def test_validation_dept_admin_without_dept_returns_empty(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=()),
        session=_ForbiddenSession(),
        audit=_AuditService(),
    )

    response = client.get(VALIDATION_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["scanned"] == 0
    assert data["issue_count"] == 0
    assert data["issues"] == []


@pytest.mark.parametrize("role", ["building_admin", "unknown_role"])
def test_validation_unreadable_role_forbidden(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", role),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = client.get(VALIDATION_URL)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert audit.entries[0].result_cnt == 0


def test_validation_audit_failure_blocks_report(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )

    response = client.get(VALIDATION_URL)

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)


def test_validation_page_size_over_limit_is_400(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(),
    )

    response = client.get(VALIDATION_URL, params={"size": 51})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)


def test_validation_second_page_returns_next_issues(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(rows=[ROW_BAD]),
        audit=_AuditService(),
    )

    response = client.get(VALIDATION_URL, params={"page": 2, "size": 2})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["issue_count"] == len(BAD_FIELDS)
    assert [issue["field"] for issue in data["issues"]] == BAD_FIELDS[2:4]


def test_validation_scan_limit_exceeded_is_422(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(rows=[ROW_OK] * (MAX_VALIDATION_ROWS + 1)),
        audit=_AuditService(),
    )

    response = client.get(VALIDATION_URL)

    assert response.status_code == 422
    assert response.json()["code"] == int(ErrorCode.RESULT_TOO_LARGE)


def test_validation_response_excludes_sensitive_values(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(),
    )

    raw = client.get(VALIDATION_URL).text

    assert HASH_OK not in raw
    assert "张三" not in raw
    assert "李四" not in raw
