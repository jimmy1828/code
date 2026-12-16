"""人员批量导出：强制导出授权单、条数上限、姓名脱敏、审计 fail-closed 与 CSV 安全。"""

import csv
import io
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
from app.shared.principal import Principal

EXPORT_URL = "/api/v1/person/persons/export"

ROW_A = (
    "P001",
    "S001",
    None,
    "张三",
    "D01",
    "计算机学院",
    1,
    1,
    "dc_person",
    datetime(2026, 12, 1, 8, 0, 0),
)
ROW_B = (
    "P002",
    "S002",
    None,
    "=cmd|' /C calc'!A0",
    "D01",
    "计算机学院",
    1,
    1,
    "dc_person",
    datetime(2026, 12, 1, 8, 0, 0),
)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Session:
    """按 SQL 特征返回数据；导出授权命中时返回 (grant_id, scope, max_rows)。"""

    def __init__(
        self,
        *,
        rows: list[tuple[object, ...]] | None = None,
        grant: tuple[int, str, int | None] | None = None,
    ) -> None:
        self.rows = [ROW_A, ROW_B] if rows is None else rows
        self.grant = grant
        self.params: list[dict[str, Any]] = []

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        self.params.append(params or {})
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if "FROM auth_grant" in sql:
            return _Result([] if self.grant is None else [self.grant])
        if "FROM persons" in sql:
            limit = int((params or {}).get("limit", len(self.rows)))
            return _Result(self.rows[:limit])
        return _Result([])

    async def scalar(self, stmt: object, params: Any = None) -> int:
        return len(self.rows)


class _ForbiddenSession:
    """除策略表外的数据库动作都视为越权：导出前必须完成能力判定。"""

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


def _rows(response: Any) -> list[list[str]]:
    text = response.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_export_requires_grant_even_for_global_role(client: TestClient) -> None:
    """红线 8：批量导出必须持有导出授权单，全局角色也不例外。"""
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(grant=None),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.GRANT_REQUIRED)
    assert audit.entries[0].action == "EXPORT"
    assert audit.entries[0].result_cnt == 0


def test_export_returns_csv_with_grant_and_masked_name(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(grant=(77, "D01", None)),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "no-store" in response.headers["cache-control"]
    assert "attachment" in response.headers["content-disposition"]
    rows = _rows(response)
    assert rows[0][0] == "person_id"
    assert rows[1][3] == "张三"  # 本部门：部门管理员可见全名
    assert audit.entries[0].action == "EXPORT"
    assert audit.entries[0].result_cnt == 2
    assert audit.entries[0].grant_id == 77


def test_export_masks_name_for_cross_dept_admin(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D09",)),
        session=_Session(grant=(78, "D01", None)),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 200
    assert _rows(response)[1][3] == "张*"


def test_export_neutralizes_formula_injection(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(grant=(79, "D01", None)),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 200
    assert _rows(response)[2][3].startswith("'=")


def test_export_row_limit_from_grant_is_422(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(grant=(80, "D01", 1)),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 422
    assert response.json()["code"] == int(ErrorCode.RESULT_TOO_LARGE)
    assert audit.entries[0].result_cnt == 0


def test_export_viewer_is_forbidden_before_db(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "viewer", dept_ids=("D01",)),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert audit.entries[0].result_cnt == 0


def test_export_audit_failure_blocks_file(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(grant=(81, "D01", None)),
        audit=_AuditService(fail=True),
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01"})

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)


def test_export_invalid_dept_id_is_400(client: TestClient) -> None:
    """部门编码会进入下载文件名，非法字符（含换行）必须拒绝，防止响应头注入。"""
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(grant=(83, "D01", None)),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": 'D01"\r\nX'})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_export_short_keyword_is_400(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(grant=(82, "D01", None)),
        audit=audit,
    )

    response = client.post(EXPORT_URL, json={"dept_id": "D01", "keyword": "张"})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0
