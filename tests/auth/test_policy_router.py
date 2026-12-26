"""策略管理接口：主体/审计注入、能力校验、越权与未登录拒绝。"""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.audit.deps import get_audit_service, get_request_principal
from app.auth.deps import get_current_principal
from app.core.db import get_session
from app.core.errors import ErrorCode
from app.main import app
from app.shared.principal import Principal

URL = "/api/v1/auth/policies"
RULES = [
    ("sys_admin", "policy", "manage"),
    ("sys_admin", "policy", "read"),
    ("viewer", "person", "read"),
]


class _Result:
    def __init__(self, rows: list[tuple[object, ...]] | None = None, *, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    def __init__(
        self, rules: list[tuple[str, str, str]] | None = None, *, delete_rowcount: int = 1
    ) -> None:
        self.rules = RULES if rules is None else rules
        self.delete_rowcount = delete_rowcount
        self.inserted: list[dict[str, object]] = []

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        sql = str(stmt)
        if sql.startswith("SELECT v0, v1, v2 FROM casbin_rule"):
            return _Result(list(self.rules))
        if sql.startswith("INSERT INTO casbin_rule"):
            assert params is not None
            self.inserted.append(params)
            return _Result()
        if sql.startswith("DELETE FROM casbin_rule"):
            return _Result(rowcount=self.delete_rowcount)
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        return 0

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


def test_list_policies_writes_audit_first(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("admin1", "sys_admin"), session=_Session(), audit=audit)

    response = client.get(URL)

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == len(RULES)
    assert body["data"]["items"][0] == {
        "role": "sys_admin",
        "resource": "policy",
        "action": "manage",
    }
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "POLICY_QUERY"
    assert audit.entries[0].outcome == "SUCCESS"
    assert audit.entries[0].result_cnt == len(RULES)


def test_list_policies_denied_for_viewer(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "viewer"), session=_Session(), audit=audit)

    response = client.get(URL)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "POLICY_QUERY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_create_policy_audits_attempt_and_success(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("admin1", "sys_admin"), session=session, audit=audit)

    response = client.post(
        URL, json={"role": "dept_admin", "resource": "person", "action": "export"}
    )

    assert response.status_code == 200
    assert response.json()["data"]["role"] == "dept_admin"
    assert session.inserted == [{"role": "dept_admin", "resource": "person", "action": "export"}]
    assert [entry.action for entry in audit.entries] == ["POLICY_MANAGE", "POLICY_MANAGE"]
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]


def test_create_policy_rejects_unknown_capability(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("admin1", "sys_admin"), session=session, audit=audit)

    response = client.post(URL, json={"role": "viewer", "resource": "*", "action": "*"})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert session.inserted == []
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "POLICY_MANAGE"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_create_policy_empty_fields_is_400_and_audited(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("admin1", "sys_admin"), session=session, audit=audit)

    response = client.post(URL, json={"role": "", "resource": "", "action": ""})

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == int(ErrorCode.INVALID_PARAM)
    assert body["trace_id"] is not None
    assert session.inserted == []
    assert len(audit.entries) == 1
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_create_policy_denied_for_non_admin(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("u1", "security_admin"), session=session, audit=audit)

    response = client.post(URL, json={"role": "viewer", "resource": "person", "action": "read"})

    assert response.status_code == 403
    assert session.inserted == []
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "POLICY_MANAGE"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_remove_policy_missing_returns_404(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("admin1", "sys_admin"),
        session=_Session(delete_rowcount=0),
        audit=audit,
    )

    response = client.post(
        f"{URL}/remove", json={"role": "viewer", "resource": "person", "action": "read"}
    )

    assert response.status_code == 404
    assert response.json()["code"] == int(ErrorCode.NOT_FOUND)
    assert audit.entries == []


def test_remove_policy_writes_audit(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("admin1", "sys_admin"), session=_Session(), audit=audit)

    response = client.post(
        f"{URL}/remove", json={"role": "viewer", "resource": "person", "action": "read"}
    )

    assert response.status_code == 200
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]


def test_audit_unavailable_blocks_response(client: TestClient) -> None:
    _override(
        principal=Principal("admin1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )

    response = client.get(URL)

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)


def test_unauthenticated_is_401(client: TestClient) -> None:
    app.dependency_overrides[get_session] = lambda: _Session()
    response = client.get(URL)
    assert response.status_code == 401
