"""人员主数据导入：角色、整批校验、upsert、审计与回滚。"""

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
from app.shared.principal import Principal

IMPORT_URL = "/api/v1/person/persons/import"
HEADER = (
    "person_id,student_no,staff_no,cert_hash,name,dept_id,dept_name,"
    "person_type,status,source_system,created_at,updated_at"
)
ROW_1 = "P001,S001,,,张三,D01,计算机学院,1,1,dc_person,2026-01-01 00:00:00,2026-01-02 00:00:00"
ROW_2 = "P002,,T002,,李四,D01,计算机学院,2,1,dc_person,2026-01-01 00:00:00,2026-01-02 00:00:00"


def _csv(*rows: str) -> bytes:
    return ("\n".join((HEADER, *rows)) + "\n").encode("utf-8")


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    def __init__(self, *, conflict: bool = False) -> None:
        self.conflict = conflict
        self.executed: list[Any] = []
        self.committed = False
        self.rolled_back = False

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        self.executed.append((sql, params))
        if self.conflict:
            raise IntegrityError("INSERT INTO persons", {}, Exception("duplicate"))
        return _Result([])

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _ForbiddenSession:
    """除策略表外的数据库动作都视为越权：导入前必须完成能力判定。"""

    async def execute(self, stmt: object, params: Any = None) -> Any:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError("越权请求不应写库")

    async def commit(self) -> None:
        raise AssertionError("越权请求不应提交")

    async def rollback(self) -> None:
        raise AssertionError("越权请求不应回滚")


class _AuditService:
    def __init__(self, *, fail_outcome: str | None = None) -> None:
        self.fail_outcome = fail_outcome
        self.entries: list[Any] = []

    async def write(self, entry: Any) -> None:
        if self.fail_outcome is not None and entry.outcome == self.fail_outcome:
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


def _upload(client: TestClient, content: bytes) -> Any:
    return client.post(IMPORT_URL, files={"file": ("persons.csv", content, "text/csv")})


@pytest.mark.parametrize("role", ["viewer", "dept_admin", "audit_admin"])
def test_import_rejects_roles_without_write_permission(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", role, dept_ids=("D01",)),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = _upload(client, _csv(ROW_1))

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "IMPORT"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


def test_import_valid_csv_upserts_and_audits(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = _upload(client, _csv(ROW_1, ROW_2))

    assert response.status_code == 200
    assert response.json()["data"] == {"dataset": "persons", "total": 2, "written": 2}
    assert session.committed is True
    assert session.rolled_back is False
    _sql, params = session.executed[0]
    assert [row["person_id"] for row in params] == ["P001", "P002"]
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]
    assert audit.entries[0].result_cnt == 2


def test_import_duplicate_person_id_rejects_whole_batch(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("u1", "security_admin"), session=session, audit=audit)

    response = _upload(client, _csv(ROW_1, ROW_1))

    assert response.status_code == 422
    assert response.json()["code"] == int(ErrorCode.IMPORT_REJECTED)
    problem = response.json()["data"]["problems"][0]
    assert problem["line"] == 3
    assert problem["field"] == "person_id"
    assert session.executed == []
    assert [entry.outcome for entry in audit.entries] == ["REJECTED"]


def test_import_invalid_enum_rejects_batch(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session()
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = _upload(client, _csv(ROW_1.replace(",1,1,", ",9,1,")))

    assert response.status_code == 422
    assert response.json()["data"]["problems"][0]["field"] == "person_type"
    assert session.committed is False


def test_import_bad_time_format_rejects_batch(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = _upload(client, _csv(ROW_1.replace("2026-01-02 00:00:00", "2026/01/02")))

    assert response.status_code == 422
    assert response.json()["data"]["problems"][0]["field"] == "updated_at"


def test_import_header_mismatch_rejects_batch(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = _upload(client, b"person_id,name\nP001,zhang\n")

    assert response.status_code == 422
    assert response.json()["data"]["problems"][0]["field"] == "file"


def test_import_non_utf8_rejects_batch(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = _upload(client, _csv(ROW_1).decode("utf-8").encode("gb18030"))

    assert response.status_code == 422
    assert "UTF-8" in response.json()["data"]["problems"][0]["reason"]


def test_import_audit_attempt_failure_blocks_commit(client: TestClient) -> None:
    audit = _AuditService(fail_outcome="ATTEMPT")
    session = _Session()
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = _upload(client, _csv(ROW_1))

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert session.committed is False
    assert session.rolled_back is True


def test_import_unique_conflict_rolls_back(client: TestClient) -> None:
    audit = _AuditService()
    session = _Session(conflict=True)
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=audit)

    response = _upload(client, _csv(ROW_1))

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert session.committed is False
    assert session.rolled_back is True
    assert [entry.outcome for entry in audit.entries] == ["REJECTED"]
