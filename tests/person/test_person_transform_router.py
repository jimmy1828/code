"""人员数据转换接口：角色准入、审计闭环、文件错误与敏感值收敛。"""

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

TRANSFORM_URL = "/api/v1/person/persons/transform"
HEADER = (
    "person_id,student_no,staff_no,cert_hash,name,dept_id,dept_name,"
    "person_type,status,source_system,created_at,updated_at"
)
HASH_UPPER = "A" * 64
VALID = "S001,S001,,,张三,D01,,学生,在籍,dc_person,2026-09-01 08:00:00,2026-09-02 09:00:00"


def _csv(*rows: str) -> bytes:
    return ("\ufeff" + "\n".join([HEADER, *rows])).encode("utf-8")


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _ForbiddenSession:
    """转换预览只做能力判定，不读业务表、不提交事务。"""

    async def execute(self, stmt: object, params: Any = None) -> Any:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError("转换预览只读，不应访问业务数据")

    async def commit(self) -> None:
        raise AssertionError("转换预览不应提交事务")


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


def _override(*, principal: Principal | None, audit: Any) -> None:
    if principal is not None:
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_request_principal] = lambda: principal
    app.dependency_overrides[get_session] = lambda: _ForbiddenSession()
    app.dependency_overrides[get_audit_service] = lambda: audit


def test_transform_returns_counts_and_issues_without_values(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), audit=audit)
    content = _csv(
        VALID,
        "S002,S002,T002,,李四,D02,,学生,在籍,dc_person," "2026-09-01 08:00:00,2026-09-01 08:00:00",
    )

    response = client.post(TRANSFORM_URL, files={"file": ("persons.csv", content, "text/csv")})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total_rows"] == 2
    assert data["transformed"] == 1
    assert data["skipped"] == 1
    assert data["issue_count"] == 1
    assert data["issues"] == [{"line": 3, "field": "staff_no", "reason": "与 person_id 不一致"}]
    assert "张三" not in response.text
    assert "李四" not in response.text
    assert HASH_UPPER not in response.text
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == 1
    assert "op=transform" in audit.entries[0].query_cond


@pytest.mark.parametrize("role", ["dept_admin", "viewer", "building_admin"])
def test_transform_requires_import_roles(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", role, dept_ids=("D01",)), audit=audit)

    response = client.post(TRANSFORM_URL, files={"file": ("persons.csv", _csv(VALID), "text/csv")})

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert audit.entries[0].result_cnt == 0


def test_transform_rejects_invalid_source_system(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), audit=audit)

    response = client.post(
        TRANSFORM_URL,
        params={"source_system": "bad source"},
        files={"file": ("persons.csv", _csv(VALID), "text/csv")},
    )

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_transform_file_error_is_audited(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "security_admin"), audit=audit)

    response = client.post(
        TRANSFORM_URL, files={"file": ("persons.csv", b"name,dept_id\n", "text/csv")}
    )

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_transform_oversized_file_is_rejected(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), audit=audit)

    response = client.post(
        TRANSFORM_URL,
        files={"file": ("persons.csv", b"x" * (MAX_IMPORT_BYTES + 1), "text/csv")},
    )

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_transform_audit_failure_blocks_report(client: TestClient) -> None:
    _override(principal=Principal("u1", "sys_admin"), audit=_AuditService(fail=True))

    response = client.post(TRANSFORM_URL, files={"file": ("persons.csv", _csv(VALID), "text/csv")})

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
