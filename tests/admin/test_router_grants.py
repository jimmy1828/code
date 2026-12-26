"""授权单接口与审计联动：成功先审计、越权/自批/重复审批拒绝、未登录 401。"""

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import Principal, get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app

NOW = datetime(2026, 12, 2, 10, 0, 0)
URL = "/api/v1/admin/grants"


class _Result:
    def __init__(
        self,
        rows: list[tuple[object, ...]] | None = None,
        *,
        lastrowid: int = 0,
        rowcount: int = 0,
    ) -> None:
        self._rows = rows or []
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


def _row(*, status: int = 1, applicant_id: str = "u1") -> tuple[object, ...]:
    return (
        1,
        applicant_id,
        1,
        "D01,D02",
        100,
        NOW,
        NOW + timedelta(days=7),
        None,
        status,
        "TRACE",
        NOW,
        None,
        None,
        None,
        None,
        None,
    )


class _Session:
    def __init__(
        self,
        *,
        row: tuple[object, ...] | None = None,
        rows: list[tuple[object, ...]] | None = None,
        total: int = 0,
    ) -> None:
        self.row = row
        self.rows = rows or []
        self.total = total
        self.inserted_id: int | None = None

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if sql.startswith("INSERT INTO auth_grant"):
            self.inserted_id = 7
            return _Result(lastrowid=7)
        if sql.startswith("UPDATE auth_grant"):
            return _Result(rowcount=1)
        if "LIMIT" in sql:
            return _Result(self.rows)
        if "FROM auth_grant WHERE grant_id" in sql:
            row = self.row
            if row is not None and self.inserted_id is not None:
                row = (self.inserted_id, *row[1:])
            return _Result([row] if row else [])
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        return self.total

    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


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
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_audit_service] = lambda: audit


def _apply_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "grant_type": 1,
        "scope_dept": ["D01", "D02"],
        "valid_from": "2026-12-02T10:00:00",
        "valid_to": "2026-12-09T10:00:00",
        "max_rows": 100,
        "purpose": "TRACE",
    }
    body.update(overrides)
    return body


def test_create_grant_writes_audit(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(row=_row()),
        audit=audit,
    )
    response = client.post(URL, json=_apply_body())

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["grant_id"] == 7
    assert body["data"]["status"] == 1
    assert body["data"]["scope_dept"] == ["D01", "D02"]
    assert len(audit.entries) == 2
    assert audit.entries[0].action == "GRANT_APPLY"
    assert audit.entries[0].outcome == "ATTEMPT"
    assert audit.entries[1].outcome == "SUCCESS"
    assert audit.entries[0].grant_id == 7


def test_create_grant_rejects_inverted_window(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(),
        audit=audit,
    )
    response = client.post(
        URL, json=_apply_body(valid_from="2026-12-09T10:00:00", valid_to="2026-12-02T10:00:00")
    )

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "GRANT_APPLY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0
    assert audit.entries[0].query_cond == "op=apply_grant;reason=invalid_param"


def test_create_grant_empty_scope_is_400_and_audited(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=session,
        audit=audit,
    )
    response = client.post(URL, json=_apply_body(scope_dept=[]))

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == int(ErrorCode.INVALID_PARAM)
    assert body["message"] == "授权范围不能为空"
    assert body["trace_id"] is not None
    assert session.inserted_id is None
    assert len(audit.entries) == 1
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_approve_requires_admin_role(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(row=_row(applicant_id="u2")),
        audit=audit,
    )
    response = client.post(f"{URL}/1/approve", json={"note": "同意"})

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "GRANT_APPROVE"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].target_id == "1"
    assert audit.entries[0].grant_id == 1
    assert audit.entries[0].result_cnt == 0


def test_approve_forbids_self_approval(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("admin1", "sys_admin"),
        session=_Session(row=_row(applicant_id="admin1")),
        audit=audit,
    )
    response = client.post(f"{URL}/1/approve", json={"note": "同意"})

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "GRANT_APPROVE"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].target_id == "1"
    assert audit.entries[0].grant_id == 1
    assert audit.entries[0].result_cnt == 0


def test_approve_success_audits(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("admin1", "sys_admin"),
        session=_Session(row=_row(applicant_id="u1")),
        audit=audit,
    )
    response = client.post(f"{URL}/1/approve", json={"note": "同意"})

    assert response.status_code == 200
    assert audit.entries[0].action == "GRANT_APPROVE"
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]
    assert audit.entries[0].grant_id == 1


def test_reject_requires_note(client: TestClient) -> None:
    _override(
        principal=Principal("admin1", "sys_admin"),
        session=_Session(row=_row(applicant_id="u1")),
        audit=_AuditService(),
    )
    response = client.post(f"{URL}/1/reject", json={})

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == int(ErrorCode.INVALID_PARAM)
    assert body["trace_id"] is not None


def test_reject_success_audits(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("admin1", "security_admin"),
        session=_Session(row=_row(applicant_id="u1")),
        audit=audit,
    )
    response = client.post(f"{URL}/1/reject", json={"note": "范围过大"})

    assert response.status_code == 200
    assert audit.entries[0].action == "GRANT_REJECT"
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]


def test_mine_returns_page_after_audit(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=audit,
    )
    response = client.get(f"{URL}/mine")

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["total"] == 1
    assert len(body["data"]["items"]) == 1
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].outcome == "SUCCESS"
    assert audit.entries[0].result_cnt == 1


def test_mine_audit_failure_blocks_data(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=_AuditService(fail=True),
    )
    response = client.get(f"{URL}/mine")

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)


def test_pending_requires_approver_role(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(rows=[_row()], total=1),
        audit=audit,
    )
    response = client.get(f"{URL}/pending")

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_pending_returns_page_after_audit(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("admin1", "security_admin"),
        session=_Session(rows=[_row(applicant_id="u2")], total=1),
        audit=audit,
    )
    response = client.get(f"{URL}/pending")

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["applicant_id"] == "u2"
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].outcome == "SUCCESS"
    assert audit.entries[0].result_cnt == 1


def test_unauthenticated_is_401(client: TestClient) -> None:
    _override(principal=None, session=_Session(), audit=_AuditService())
    response = client.get(f"{URL}/mine")

    assert response.status_code == 401


def test_detail_returns_grant_after_audit(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(row=_row()),
        audit=audit,
    )
    response = client.get(f"{URL}/1")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["grant_id"] == 1
    assert data["revoke_reason"] is None
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].outcome == "SUCCESS"


def test_detail_denies_stranger(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(row=_row(applicant_id="u2")),
        audit=audit,
    )
    response = client.get(f"{URL}/1")

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].target_id == "1"
    assert audit.entries[0].grant_id == 1


def test_revoke_success_audits(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(row=_row(status=2)),
        audit=audit,
    )
    response = client.post(f"{URL}/1/revoke", json={"reason": "不再需要"})

    assert response.status_code == 200
    assert audit.entries[0].action == "GRANT_REVOKE"
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]
    assert audit.entries[0].grant_id == 1


def test_revoke_requires_reason(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(row=_row(status=2)),
        audit=_AuditService(),
    )
    response = client.post(f"{URL}/1/revoke", json={"reason": ""})

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == int(ErrorCode.INVALID_PARAM)
    assert body["message"] == "请求参数不合法"


def test_extend_requires_approver_role(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin"),
        session=_Session(row=_row(status=2)),
        audit=audit,
    )
    response = client.post(f"{URL}/1/extend", json={"valid_to": "2026-12-20T10:00:00"})

    assert response.status_code == 403
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "GRANT_EXTEND"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].target_id == "1"
    assert audit.entries[0].grant_id == 1


def test_extend_success_audits(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("admin1", "sys_admin"),
        session=_Session(row=_row(status=2)),
        audit=audit,
    )
    response = client.post(f"{URL}/1/extend", json={"valid_to": "2026-12-16T10:00:00"})

    assert response.status_code == 200
    assert audit.entries[0].action == "GRANT_EXTEND"
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]
