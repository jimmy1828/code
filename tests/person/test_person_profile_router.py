"""人员合规数据查询：人脸引用状态与同意凭证，含范围判定、审计与脱敏边界。"""

from datetime import date, datetime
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

FACE_URL = "/api/v1/person/persons/P001/face"
CONSENT_URL = "/api/v1/person/persons/P001/consents"

PERSON_ROW_A = (
    "P001",
    "S001",
    None,
    "张三",
    "D01",
    "计算机学院",
    1,
    1,
    "dc_library",
    datetime(2026, 12, 1, 8, 0, 0),
)
PERSON_ROW_B = (
    "P002",
    "S002",
    None,
    "李四",
    "D02",
    "外国语学院",
    1,
    1,
    "dc_library",
    datetime(2026, 12, 1, 8, 0, 0),
)
FACE_ROW = ("P001", 3, date(2026, 3, 1), "face_platform", 1, datetime(2026, 12, 1, 9, 0, 0))
CONSENT_ROWS = [
    (11, "ACCESS", datetime(2026, 11, 1, 10, 0, 0), None, "ARC-2026-0001"),
    (
        10,
        "TRACE",
        datetime(2026, 10, 1, 10, 0, 0),
        datetime(2026, 11, 2, 10, 0, 0),
        "ARC-2026-0002",
    ),
]


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Session:
    """按 SQL 特征返回数据；记录参数以便断言审计与分页条件。"""

    def __init__(
        self,
        *,
        person: tuple[object, ...] | None = PERSON_ROW_A,
        face: tuple[object, ...] | None = FACE_ROW,
        consents: list[tuple[object, ...]] | None = None,
        grant_id: int | None = None,
    ) -> None:
        self.person = person
        self.face = face
        self.consents = CONSENT_ROWS if consents is None else consents
        self.grant_id = grant_id
        self.params: list[dict[str, Any]] = []

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        self.params.append(params or {})
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if "FROM face_ref" in sql:
            return _Result([] if self.face is None else [self.face])
        if "FROM consent" in sql:
            return _Result(self.consents)
        if "FROM auth_grant" in sql:
            if self.grant_id is None:
                return _Result([])
            return _Result([(self.grant_id, "D01,D02", None)])
        if "FROM persons" in sql:
            return _Result([] if self.person is None else [self.person])
        return _Result([])

    async def scalar(self, stmt: object, params: Any = None) -> int:
        self.params.append(params or {})
        if "FROM consent" in str(stmt):
            return len(self.consents)
        return 0


class _ForbiddenSession:
    """除策略表外的数据库动作都视为越权：用于证明能力判定先于业务查询。"""

    async def execute(self, stmt: object, params: Any = None) -> _Result:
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


# ---------------------------------------------------------------- 人脸引用
def test_face_status_returns_state_not_feature_ref(client: TestClient) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = client.get(FACE_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == 1
    assert data["status_label"] == "有效"
    assert data["captured_at"] == "2026-03-01"
    assert "feature_ref" not in response.text
    assert audit.entries[0].result_cnt == 1
    assert audit.entries[0].target_id == "P001"


def test_face_status_without_record(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(face=None),
        audit=audit,
    )

    response = client.get(FACE_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["has_record"] is False
    assert data["status"] is None
    assert data["status_label"] == "无记录"
    assert audit.entries[0].result_cnt == 0


def test_face_status_person_missing_is_404(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(person=None),
        audit=audit,
    )

    response = client.get(FACE_URL)

    assert response.status_code == 404
    assert response.json()["code"] == int(ErrorCode.NOT_FOUND)
    assert audit.entries[0].result_cnt == 0


# ---------------------------------------------------------------- 同意凭证
def test_consents_return_history_with_active_flag(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)), session=_Session(), audit=audit
    )

    response = client.get(CONSENT_URL)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 2
    items = data["items"]
    assert items[0]["purpose_label"] == "门禁通行"
    assert items[0]["active"] is True
    assert items[1]["active"] is False
    assert items[1]["withdraw_at"] is not None
    assert audit.entries[0].result_cnt == 2


def test_consents_empty_history(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(consents=[]),
        audit=audit,
    )

    response = client.get(CONSENT_URL)

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 0
    assert response.json()["data"]["items"] == []
    assert audit.entries[0].result_cnt == 0


def test_consents_page_size_over_limit_is_400(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(),
    )

    response = client.get(CONSENT_URL, params={"size": 51})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)


# ---------------------------------------------------------------- 角色与范围
def test_viewer_can_read_face_status(client: TestClient) -> None:
    """人脸状态属人员页状态列，viewer 在本部门范围内可见。"""
    audit = _AuditService()
    _override(
        principal=Principal("u1", "viewer", dept_ids=("D01",)),
        session=_Session(),
        audit=audit,
    )

    response = client.get(FACE_URL)

    assert response.status_code == 200
    assert response.json()["data"]["status_label"] == "有效"
    assert "feature_ref" not in response.text
    assert audit.entries[0].result_cnt == 1


def test_viewer_cannot_read_consents(client: TestClient) -> None:
    """同意凭证仅合规角色可见，viewer 一律不可见。"""
    audit = _AuditService()
    _override(
        principal=Principal("u1", "viewer", dept_ids=("D01",)),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = client.get(CONSENT_URL)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert audit.entries[0].result_cnt == 0


@pytest.mark.parametrize("url", [FACE_URL, CONSENT_URL])
def test_unknown_role_forbidden(client: TestClient, url: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "unknown_role"),
        session=_ForbiddenSession(),
        audit=audit,
    )

    response = client.get(url)

    assert response.status_code == 403
    assert audit.entries[0].result_cnt == 0


@pytest.mark.parametrize("url", [FACE_URL, CONSENT_URL])
def test_cross_dept_without_grant_is_403(client: TestClient, url: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D09",)),
        session=_Session(person=PERSON_ROW_A),
        audit=audit,
    )

    response = client.get(url)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.SCOPE_NOT_ALLOWED)
    assert audit.entries[0].result_cnt == 0


@pytest.mark.parametrize("url", [FACE_URL, CONSENT_URL])
def test_cross_dept_with_grant_returns_grant_id(client: TestClient, url: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
        session=_Session(person=PERSON_ROW_A, grant_id=66),
        audit=audit,
    )

    response = client.get(url)

    assert response.status_code == 200
    # 人脸接口返回单对象，授权单只进审计；同意凭证列表在 data 中回显 grant_id
    if url == CONSENT_URL:
        assert response.json()["data"]["grant_id"] == 66
    assert audit.entries[0].grant_id == 66


# ---------------------------------------------------------------- 审计 fail-closed
def test_audit_failure_blocks_face_data(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )

    response = client.get(FACE_URL)

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert response.json()["data"] is None


def test_missing_principal_is_401(client: TestClient) -> None:
    _override(principal=None, session=_Session(), audit=_AuditService())

    response = client.get(CONSENT_URL)

    assert response.status_code == 401
    assert response.json()["code"] == int(ErrorCode.NOT_AUTHENTICATED)
