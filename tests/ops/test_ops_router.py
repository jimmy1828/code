"""接入批次运维接口的角色边界：读接口 3 角色可查，重试仅 2 角色；其余一律 403。

403 必须在触碰数据库与审计之前返回（越权请求不产生任何副作用）：
本文件的 `_ForbiddenSession` 一旦被调用即抛 AssertionError，用于证明未落库。
"""

from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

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
    """403 用例专用：任何 SQL / 事务动作都视为越权副作用。"""

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        raise AssertionError(f"403 请求不应执行 SQL: {stmt}")

    async def scalar(self, stmt: object, params: Any = None) -> int:
        raise AssertionError(f"403 请求不应执行 SQL: {stmt}")

    async def commit(self) -> None:
        raise AssertionError("403 请求不应提交事务")

    async def rollback(self) -> None:
        raise AssertionError("403 请求不应回滚事务")


class _Session:
    """成功路径的最小桩：队列行、更新结果、批次行。"""

    def __init__(self, *, queue_row: tuple[object, ...] = (7, 4)) -> None:
        self.queue_row = queue_row
        self.total = 1

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        sql = str(stmt)
        if sql.startswith("UPDATE ingest_queue"):
            return _Result(rowcount=1)
        if "FROM ingest_queue" in sql:
            return _Result([self.queue_row])
        if "FROM ingest_batch" in sql:
            return _Result([BATCH_ROW])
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


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides() -> Any:
    yield
    app.dependency_overrides.clear()


def _override(*, principal: Principal, session: Any, audit: _AuditService) -> None:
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
    assert audit.entries == [], "403 不应写审计（角色判定先于审计落库）"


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
    assert audit.entries == []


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
