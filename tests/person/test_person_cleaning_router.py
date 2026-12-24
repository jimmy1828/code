"""人员清洗接口：预览/执行、角色、部门过滤、审计闭环与敏感值收敛。"""

from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app
from app.modules.person.service import MAX_CLEANING_ROWS
from app.shared.principal import Principal

CLEANING_URL = "/api/v1/person/persons/cleaning"
HASH_UPPER = "A" * 64
CREATED = datetime(2026, 12, 1, 8, 0, 0)
UPDATED = datetime(2026, 12, 2, 9, 0, 0)

ROW_CLEANABLE = (
    "P001",
    " P001 ",
    None,
    HASH_UPPER,
    " 张三 ",
    "D01",
    "  ",
    1,
    1,
    " dc_person ",
    CREATED,
    UPDATED,
)
ROW_ISSUE = (
    " P002",
    "P002",
    None,
    None,
    "李四",
    "D02",
    "计算机学院",
    1,
    1,
    "dc_person",
    CREATED,
    UPDATED,
)
ROW_IDENTICAL = (
    "P003",
    "P003",
    None,
    None,
    "王五",
    "D03",
    None,
    1,
    1,
    "dc_person",
    CREATED,
    UPDATED,
)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    """预览：所有 execute 都返回扫描行。"""

    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.rows = [ROW_CLEANABLE, ROW_ISSUE] if rows is None else rows
        self.calls: list[str] = []
        self.params: list[Any] = []

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        self.calls.append(sql)
        self.params.append(params or {})
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        return _Result(self.rows)


class _ApplySession(_Session):
    """执行：改写语句参数为 list（executemany），其余返回扫描行。"""

    def __init__(
        self,
        rows: list[tuple[object, ...]] | None = None,
        *,
        fail_update: bool = False,
    ) -> None:
        super().__init__(rows)
        self.fail_update = fail_update
        self.committed = False
        self.rolled_back = False

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        self.calls.append(sql)
        if is_policy_sql(sql):
            self.params.append({})
            return _Result(POLICY_ROWS)
        if isinstance(params, list):
            self.params.append(params)
            if self.fail_update:
                raise IntegrityError("UPDATE persons", {}, Exception("duplicate"))
            return _Result([])
        self.params.append(params or {})
        return _Result(self.rows)

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _ForbiddenSession:
    """除策略表外的数据库动作都视为越权：用于证明能力判定先于业务操作。"""

    async def execute(self, stmt: object, params: Any = None) -> Any:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError("越权请求不应访问数据库")

    async def commit(self) -> None:
        raise AssertionError("越权请求不应提交事务")

    async def rollback(self) -> None:
        raise AssertionError("越权请求不应回滚事务")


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


def test_preview_returns_changes_and_issues_without_values(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = client.get(CLEANING_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["dataset"] == "persons"
    assert data["applied"] is False
    assert data["scanned"] == 2
    assert data["cleanable_persons"] == 1
    assert data["cleanable_fields"] == 5
    assert data["updated_persons"] == 0
    assert data["skipped_persons"] == 1
    assert data["issue_count"] == 1
    assert data["issues"][0] == {
        "person_id": "P002",
        "field": "person_id",
        "reason": "主键含首尾空白，不可自动修改",
    }
    actions = {(change["field"], change["action"]) for change in data["changes"]}
    assert ("cert_hash", "lower") in actions
    assert ("dept_name", "nullify") in actions
    assert data["changes"][0]["action_label"]
    raw = response.text
    assert HASH_UPPER not in raw
    assert "张三" not in raw
    assert "李四" not in raw
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == 2


def test_preview_dept_filter_is_passed_down(client: TestClient) -> None:
    session = _Session(rows=[ROW_CLEANABLE])
    audit = _AuditService()
    _override(principal=Principal("u1", "security_admin"), session=session, audit=audit)

    response = client.get(CLEANING_URL, params={"dept_id": "D01"})

    assert response.status_code == 200
    assert any(params.get("dept_id") == "D01" for params in session.params)
    assert "dept=D01" in audit.entries[0].query_cond


def test_preview_invalid_dept_is_400_and_audited(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_ForbiddenSession(), audit=audit)

    response = client.get(CLEANING_URL, params={"dept_id": "D 01"})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


@pytest.mark.parametrize("role", ["dept_admin", "viewer", "building_admin"])
def test_preview_write_roles_only(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", role), session=_ForbiddenSession(), audit=audit)

    response = client.get(CLEANING_URL)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert audit.entries[0].result_cnt == 0


def test_preview_audit_failure_blocks_report(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )

    response = client.get(CLEANING_URL)

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)


def test_preview_scan_limit_exceeded_is_422(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(rows=[ROW_IDENTICAL] * (MAX_CLEANING_ROWS + 1)),
        audit=_AuditService(),
    )

    response = client.get(CLEANING_URL)

    assert response.status_code == 422
    assert response.json()["code"] == int(ErrorCode.RESULT_TOO_LARGE)


def test_apply_updates_cleanable_rows_and_records_attempt_success(client: TestClient) -> None:
    session = _ApplySession(rows=[ROW_CLEANABLE, ROW_ISSUE])
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = client.post(CLEANING_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["applied"] is True
    assert data["updated_persons"] == 1
    assert data["cleanable_fields"] == 5

    assert session.committed is True
    assert session.rolled_back is False
    assert len([sql for sql in session.calls if not is_policy_sql(sql)]) == 2
    update_params = session.params[-1]
    assert isinstance(update_params, list) and len(update_params) == 1
    row = update_params[0]
    assert row["person_id"] == "P001"
    assert row["student_no"] == "P001"
    assert row["cert_hash"] == "a" * 64
    assert row["dept_name"] is None

    assert [entry.action for entry in audit.entries] == ["IMPORT", "IMPORT"]
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]
    assert [entry.result_cnt for entry in audit.entries] == [1, 1]


def test_apply_without_changes_skips_update(client: TestClient) -> None:
    session = _ApplySession(rows=[ROW_IDENTICAL])
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = client.post(CLEANING_URL)

    assert response.status_code == 200
    assert response.json()["data"]["updated_persons"] == 0
    assert len([sql for sql in session.calls if not is_policy_sql(sql)]) == 1
    assert session.committed is False
    assert [entry.outcome for entry in audit.entries] == ["SUCCESS"]
    assert audit.entries[0].result_cnt == 0


def test_apply_unique_conflict_rolls_back_and_is_400(client: TestClient) -> None:
    session = _ApplySession(rows=[ROW_CLEANABLE], fail_update=True)
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = client.post(CLEANING_URL)

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert session.rolled_back is True
    assert session.committed is False
    assert [entry.outcome for entry in audit.entries] == ["REJECTED"]
    assert audit.entries[0].result_cnt == 0


def test_apply_audit_failure_rolls_back(client: TestClient) -> None:
    session = _ApplySession(rows=[ROW_CLEANABLE])
    _override(
        principal=Principal("u1", "sys_admin"),
        session=session,
        audit=_AuditService(fail=True),
    )

    response = client.post(CLEANING_URL)

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert session.rolled_back is True
    assert session.committed is False


def test_apply_rejects_non_write_role_without_touching_db(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = client.post(CLEANING_URL)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "IMPORT"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0
