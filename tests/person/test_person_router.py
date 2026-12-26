"""人员查询接口：角色、数据范围、授权单、脱敏与审计 fail-closed。"""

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

LIST_URL = "/api/v1/person/persons/query"
DETAIL_URL = "/api/v1/person/persons/P001"

ROW_A = (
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
ROW_B = (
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


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Session:
    """按 SQL 特征返回数据；记录 SQL 与参数以便断言查询条件。"""

    def __init__(
        self,
        *,
        rows: list[tuple[object, ...]] | None = None,
        grant_id: int | None = None,
    ) -> None:
        self.rows = [ROW_A, ROW_B] if rows is None else rows
        self.grant_id = grant_id
        self.calls: list[str] = []
        self.params: list[dict[str, Any]] = []

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        self.calls.append(sql)
        self.params.append(params or {})
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if "DISTINCT dept_id" in sql:
            return _Result([(row[4],) for row in self.rows])
        if "FROM auth_grant" in sql:
            if self.grant_id is None:
                return _Result([])
            return _Result([(self.grant_id, "D01,D02", None)])
        if "LIMIT" in sql:
            return _Result(self.rows)
        return _Result(self.rows[:1])

    async def scalar(self, stmt: object, params: Any = None) -> int:
        self.calls.append(str(stmt))
        self.params.append(params or {})
        return len(self.rows)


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


# ---------------------------------------------------------------- 放行角色
@pytest.mark.parametrize("role", ["sys_admin", "security_admin", "audit_admin"])
def test_global_roles_see_full_name(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", role), session=_Session(), audit=audit)

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 2
    assert data["items"][0]["name"] == "张三"
    assert "grant_id" not in data
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].result_cnt == 2


def test_viewer_sees_masked_name_in_own_dept(client: TestClient) -> None:
    """viewer 即使查询本部门人员也必须脱敏。"""
    _override(
        principal=Principal("u1", "viewer", dept_ids=("D01",)),
        session=_Session(rows=[ROW_A]),
        audit=_AuditService(),
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["name"] == "张*"


def test_dept_admin_sees_full_name_in_own_dept(client: TestClient) -> None:
    """dept_admin 查询本部门人员可见全名。"""
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(rows=[ROW_A]),
        audit=_AuditService(),
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["name"] == "张三"


def test_dept_admin_cross_dept_grant_masks_outside_dept(client: TestClient) -> None:
    """dept_admin 凭授权单跨部门查询：本部门全名、范围外部门脱敏。"""
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(grant_id=88),
        audit=_AuditService(),
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert items[0]["name"] == "张三"
    assert items[1]["name"] == "李*"


# ---------------------------------------------------------------- 403 角色
@pytest.mark.parametrize("role", ["building_admin", "unknown_role"])
@pytest.mark.parametrize("url", [LIST_URL, DETAIL_URL])
def test_unreadable_roles_forbidden(client: TestClient, role: str, url: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", role),
        session=_ForbiddenSession(),
        audit=audit,
    )

    if url == LIST_URL:
        response = client.post(url, json={"keyword": "张三"})
    else:
        response = client.get(url)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert response.json()["data"] is None
    assert audit.entries[0].result_cnt == 0, "越权也要留痕"


# ---------------------------------------------------------------- 数据范围
def test_dept_admin_scoped_to_own_dept(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(rows=[ROW_A]),
        audit=audit,
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 1
    assert "grant_id" not in response.json()["data"]


def test_cross_dept_without_grant_is_403(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(),
        audit=audit,
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.SCOPE_NOT_ALLOWED)
    assert audit.entries[0].result_cnt == 0


def test_cross_dept_with_grant_returns_grant_id(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(grant_id=88),
        audit=audit,
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 200
    assert response.json()["data"]["grant_id"] == 88
    assert audit.entries[0].grant_id == 88


def test_detail_out_of_scope_is_403(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D09",)),
        session=_Session(rows=[ROW_A]),
        audit=audit,
    )

    response = client.get(DETAIL_URL)

    assert response.status_code == 403
    assert audit.entries[0].target_id == "P001"


def test_detail_in_scope_ok(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        session=_Session(rows=[ROW_A]),
        audit=audit,
    )

    response = client.get(DETAIL_URL)

    assert response.status_code == 200
    assert response.json()["data"]["person_id"] == "P001"
    assert audit.entries[0].result_cnt == 1


def test_detail_missing_is_404(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(rows=[]),
        audit=audit,
    )

    response = client.get(DETAIL_URL)

    assert response.status_code == 404
    assert response.json()["code"] == int(ErrorCode.NOT_FOUND)
    assert audit.entries[0].result_cnt == 0


# ---------------------------------------------------------------- 参数校验
@pytest.mark.parametrize("keyword", ["", " ", "张"])
def test_keyword_too_short_is_400(client: TestClient, keyword: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = client.post(LIST_URL, json={"keyword": keyword})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert audit.entries[0].result_cnt == 0


def test_page_size_over_limit_is_400(client: TestClient) -> None:
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=_AuditService())

    response = client.post(LIST_URL, json={"keyword": "张三", "size": 51})

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)


def test_like_wildcards_are_escaped(client: TestClient) -> None:
    """用户输入的 % 不得被当作通配符，否则等于绕过关键词限制拖库。"""
    session = _Session(rows=[])
    _override(principal=Principal("u1", "sys_admin"), session=session, audit=_AuditService())

    response = client.post(LIST_URL, json={"keyword": "%%"})

    assert response.status_code == 200
    patterns = [params.get("pattern") for params in session.params]
    assert "%!%!%%" in patterns, patterns


# ---------------------------------------------------------------- 脱敏与审计
def test_response_has_no_sensitive_fields(client: TestClient) -> None:
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=_AuditService())

    raw = client.post(LIST_URL, json={"keyword": "张三"}).text

    assert "cert_hash" not in raw
    assert "feature_ref" not in raw


def test_audit_failure_blocks_data(client: TestClient) -> None:
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(),
        audit=_AuditService(fail=True),
    )

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 503
    assert response.json()["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert response.json()["data"] is None


def test_missing_principal_is_401(client: TestClient) -> None:
    _override(principal=None, session=_Session(), audit=_AuditService())

    response = client.post(LIST_URL, json={"keyword": "张三"})

    assert response.status_code == 401
    assert response.json()["code"] == int(ErrorCode.NOT_AUTHENTICATED)
