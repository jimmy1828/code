"""接入批次运维接口的角色边界：读接口 3 角色可查，重试仅 2 角色；其余一律 403。

403 在读取或修改业务表之前返回；仅允许策略校验与拒绝审计（outcome=REJECTED）留痕：
本文件的 `_ForbiddenSession` 一旦被用于其他 SQL 即抛 AssertionError，用于证明无业务副作用。
"""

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

LIST_URL = "/api/v1/ops/ingest/batches"
BATCH_ID = "p0-8-valid-1"
DETAIL_URL = f"{LIST_URL}/{BATCH_ID}"
RETRY_URL = f"{LIST_URL}/{BATCH_ID}/retry"

# 与 _view_batch 解包的 14 列顺序一致
BATCH_ROW = (
    BATCH_ID,
    "dc_library",
    "access_records",
    2,
    2,
    2,
    0,
    5,
    None,
    datetime(2026, 12, 1, 8, 0, 0),
    datetime(2026, 12, 1, 8, 1, 0),
    3,
    0,
    None,
)

READ_ROLES = ("sys_admin", "security_admin", "audit_admin")
RETRY_ROLES = ("sys_admin", "security_admin")
NON_READ_ROLES = ("dept_admin", "viewer", "building_admin")
NON_RETRY_ROLES = ("audit_admin", "dept_admin", "viewer")


class _Result:
    def __init__(
        self,
        rows: list[tuple[object, ...]] | None = None,
        *,
        rowcount: int = 0,
    ) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _ForbiddenSession:
    """403 用例专用：除策略表外的业务 SQL 与事务动作都视为越权副作用。"""

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        if is_policy_sql(str(stmt)):
            return _Result(POLICY_ROWS)
        raise AssertionError(f"403 请求不应执行 SQL: {stmt}")

    async def scalar(self, stmt: object, params: Any = None) -> int:
        raise AssertionError(f"403 请求不应执行 SQL: {stmt}")

    async def commit(self) -> None:
        raise AssertionError("403 请求不应提交事务")

    async def rollback(self) -> None:
        raise AssertionError("403 请求不应回滚事务")


class _Session:
    """成功路径的最小桩：队列行、更新结果、批次行。"""

    def __init__(
        self,
        *,
        queue_row: tuple[object, ...] = (7, 4),
        batch_exists: bool = True,
        queue_exists: bool = True,
    ) -> None:
        self.queue_row = queue_row
        self.batch_exists = batch_exists
        self.queue_exists = queue_exists
        self.total = 1 if batch_exists else 0

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        if sql.startswith("UPDATE ingest_queue"):
            return _Result(rowcount=1)
        if "FROM ingest_queue" in sql:
            return _Result([self.queue_row] if self.queue_exists else [])
        if "FROM ingest_batch" in sql:
            return _Result([BATCH_ROW] if self.batch_exists else [])
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: Any = None) -> int:
        return self.total

    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


class _AuditService:
    def __init__(self) -> None:
        self.entries: list[Any] = []

    async def write(self, entry: Any) -> None:
        self.entries.append(entry)


class _BrokenAuditService:
    """审计库不可用：写入必失败，用于验证 fail-closed（503 且不返回数据）。"""

    def __init__(self) -> None:
        self.attempts = 0

    async def write(self, entry: Any) -> None:
        self.attempts += 1
        raise ConnectionError("audit db down")


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides() -> Any:
    yield
    app.dependency_overrides.clear()


def _override(*, principal: Principal, session: Any, audit: Any) -> None:
    app.dependency_overrides[get_current_principal] = lambda: principal
    app.dependency_overrides[get_request_principal] = lambda: principal
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_audit_service] = lambda: audit


# ---------------------------------------------------------------- 403：读接口
@pytest.mark.parametrize("role", NON_READ_ROLES)
@pytest.mark.parametrize(
    ("method", "url"),
    [("GET", LIST_URL), ("GET", DETAIL_URL)],
)
def test_read_denied_for_non_read_roles(
    client: TestClient, role: str, method: str, url: str
) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", role),
        session=_ForbiddenSession(),
        audit=audit,
    )
    response = client.request(method, url)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].result_cnt == 0


# ---------------------------------------------------------------- 403：重试接口
@pytest.mark.parametrize("role", NON_RETRY_ROLES)
def test_retry_denied_for_non_retry_roles(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", role),
        session=_ForbiddenSession(),
        audit=audit,
    )
    response = client.post(RETRY_URL)

    assert response.status_code == 403
    assert response.json()["code"] == int(ErrorCode.PERMISSION_DENIED)
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "INGEST_RETRY"
    assert audit.entries[0].outcome == "REJECTED"
    assert audit.entries[0].target_id == BATCH_ID
    assert audit.entries[0].result_cnt == 0


# ---------------------------------------------------------------- 允许的角色可读
@pytest.mark.parametrize("role", READ_ROLES)
def test_read_allowed_roles_return_page(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", role), session=_Session(), audit=audit)
    response = client.get(LIST_URL)

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["batch_id"] == BATCH_ID
    assert len(audit.entries) == 1
    assert audit.entries[0].action == "QUERY"


@pytest.mark.parametrize("role", READ_ROLES)
def test_detail_allowed_roles_return_batch(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", role), session=_Session(), audit=audit)
    response = client.get(DETAIL_URL)

    assert response.status_code == 200
    assert response.json()["data"]["batch_id"] == BATCH_ID
    assert audit.entries[0].target_id == BATCH_ID


# ---------------------------------------------------------------- 允许的角色可重试
@pytest.mark.parametrize("role", RETRY_ROLES)
def test_retry_allowed_roles_succeed(client: TestClient, role: str) -> None:
    audit = _AuditService()
    _override(principal=Principal("u1", role), session=_Session(), audit=audit)
    response = client.post(RETRY_URL)

    assert response.status_code == 200
    assert response.json()["data"]["batch_id"] == BATCH_ID
    assert [entry.action for entry in audit.entries] == ["INGEST_RETRY", "INGEST_RETRY"]
    assert [entry.outcome for entry in audit.entries] == ["ATTEMPT", "SUCCESS"]


# ---------------------------------------------------------------- 401：未登录
@pytest.mark.parametrize(
    ("method", "url"),
    [("GET", LIST_URL), ("GET", DETAIL_URL), ("POST", RETRY_URL)],
)
def test_unauthenticated_requests_return_401(client: TestClient, method: str, url: str) -> None:
    """不带会话 Cookie：中间件不写 principal，依赖抛 401，且不触碰库与审计。"""
    audit = _AuditService()
    # 只覆盖会话与审计，保留真实的 get_current_principal / get_request_principal
    app.dependency_overrides[get_session] = lambda: _ForbiddenSession()
    app.dependency_overrides[get_audit_service] = lambda: audit

    response = client.request(method, url)

    assert response.status_code == 401
    assert response.json()["code"] == int(ErrorCode.NOT_AUTHENTICATED)
    assert response.json()["data"] is None
    assert audit.entries == [], "未登录请求不应写审计"


# ---------------------------------------------------------------- 503：审计 fail-closed
@pytest.mark.parametrize(
    ("method", "url"),
    [("GET", LIST_URL), ("GET", DETAIL_URL), ("POST", RETRY_URL)],
)
def test_audit_failure_blocks_response(client: TestClient, method: str, url: str) -> None:
    """审计写失败必须返回 503 且 data 为空，绝不降级放行。"""
    audit = _BrokenAuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    response = client.request(method, url)

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == int(ErrorCode.AUDIT_UNAVAILABLE)
    assert body["data"] is None
    assert audit.attempts == 1, "审计只尝试一次，失败即拒绝"


# ---------------------------------------------------------------- 400：非 FAILED 批次拒绝重试
@pytest.mark.parametrize(
    ("queue_row", "message"),
    [
        ((7, 1), "仅失败的批次可重试"),
        ((7, 2), "仅失败的批次可重试"),
        ((7, 3), "仅失败的批次可重试"),
    ],
)
def test_retry_rejected_when_queue_not_failed(
    client: TestClient, queue_row: tuple[object, ...], message: str
) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(queue_row=queue_row),
        audit=audit,
    )
    response = client.post(RETRY_URL)

    assert response.status_code == 400
    assert response.json()["code"] == int(ErrorCode.INVALID_PARAM)
    assert response.json()["message"] == message
    # 拒绝也要留痕：只记一条结果数为 0 的审计，不出现 ATTEMPT
    assert [entry.outcome for entry in audit.entries] == ["SUCCESS"]
    assert audit.entries[0].result_cnt == 0


def test_retry_rejected_when_batch_not_enqueued(client: TestClient) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(queue_exists=False),
        audit=audit,
    )
    response = client.post(RETRY_URL)

    assert response.status_code == 400
    assert response.json()["message"] == "批次尚未入队，无需重试"
    assert [entry.outcome for entry in audit.entries] == ["SUCCESS"]


# ---------------------------------------------------------------- 404：批次不存在
@pytest.mark.parametrize(
    ("method", "url"),
    [("GET", DETAIL_URL), ("POST", RETRY_URL)],
)
def test_missing_batch_returns_404(client: TestClient, method: str, url: str) -> None:
    audit = _AuditService()
    _override(
        principal=Principal("u1", "sys_admin"),
        session=_Session(batch_exists=False, queue_exists=False),
        audit=audit,
    )
    response = client.request(method, url)

    assert response.status_code == 404
    assert response.json()["code"] == int(ErrorCode.NOT_FOUND)
    # 查不到也要留痕（result_cnt=0），防止「查了但没记录」
    assert audit.entries[0].result_cnt == 0
    assert audit.entries[0].target_id == BATCH_ID


# ---------------------------------------------------------------- 响应不含 staging 路径
def test_response_never_exposes_staging_path(client: TestClient) -> None:
    """批次详情与列表都不得出现服务器绝对路径（AC-8）。"""
    audit = _AuditService()
    _override(principal=Principal("u1", "sys_admin"), session=_Session(), audit=audit)

    for url in (LIST_URL, DETAIL_URL):
        raw = client.get(url).text
        assert "/data/gams" not in raw
        assert "staging_path" not in raw
        assert ".csv" not in raw
