"""登录链路测试：回调建会话、Cookie 下发、中间件解析主体、注销销毁会话。

不依赖真实 Redis 与真实 CAS：会话用内存实现，票据校验用 monkeypatch 替换。
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.audit.deps import get_audit_service
from app.auth.cas import CasIdentity
from app.auth.session import MemorySessionStore
from app.core.db import get_session
from app.main import create_app
from app.shared.principal import Principal

# /auth/me 的能力清单来自 Casbin 策略表，这里用最小策略代替真实主库
POLICY_ROWS = [
    ("dept_admin", "person", "read"),
    ("dept_admin", "person", "export"),
    ("dept_admin", "access", "read"),
    ("dept_admin", "grants", "apply"),
    ("viewer", "person", "read"),
]


class _Result:
    def __init__(self, rows: list[tuple[str, str, str]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, str, str]]:
        return list(self._rows)


class _PolicySession:
    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        return _Result(POLICY_ROWS)


class _AuditService:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.entries: list[Any] = []

    async def write(self, entry: Any) -> None:
        if self.fail:
            raise RuntimeError("audit db down")
        self.entries.append(entry)


@pytest.fixture()
def audit() -> _AuditService:
    return _AuditService()


@pytest.fixture()
def client(audit: _AuditService) -> Iterator[TestClient]:
    app = create_app(session_store=MemorySessionStore())
    app.dependency_overrides[get_audit_service] = lambda: audit
    app.dependency_overrides[get_session] = lambda: _PolicySession()
    yield TestClient(app)
    app.dependency_overrides.clear()


def _with_identity(monkeypatch: pytest.MonkeyPatch, identity: CasIdentity | None) -> None:
    async def fake_validate(ticket: str) -> CasIdentity | None:
        return identity

    monkeypatch.setattr("app.auth.router.validate_ticket", fake_validate)


def test_login_redirects_to_cas(client: TestClient) -> None:
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("http://cas.local/lyuapServer/login?service=")


def test_callback_sets_session_and_me_works(
    client: TestClient, audit: _AuditService, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_validate(ticket: str) -> CasIdentity | None:
        assert ticket == "ST-1"
        return CasIdentity("u1", {"role": "dept_admin", "deptid": "D01", "buildingid": "B01"})

    monkeypatch.setattr("app.auth.router.validate_ticket", fake_validate)

    response = client.get("/auth/cas/callback", params={"ticket": "ST-1", "format": "json"})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["user_id"] == "u1"
    assert data["role"] == "dept_admin"
    assert data["dept_ids"] == ["D01"]
    # JSON 回调下发主体信息前必须先写审计
    assert audit.entries[0].action == "QUERY"
    assert audit.entries[0].target_id == "u1"
    assert audit.entries[0].result_cnt == 1

    cookie = response.cookies.get("gams_session")
    assert cookie
    set_cookie = response.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    # 中间件从 Cookie 还原主体
    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["data"]["building_ids"] == ["B01"]
    assert me.json()["data"]["capabilities"] == [
        "access:read",
        "grants:apply",
        "person:export",
        "person:read",
    ]
    assert audit.entries[-1].query_cond == "endpoint=/auth/me"


def test_callback_redirects_browser_to_home(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_validate(ticket: str) -> CasIdentity | None:
        return CasIdentity("u2", {"role": "viewer"})

    monkeypatch.setattr("app.auth.router.validate_ticket", fake_validate)

    response = client.get(
        "/auth/cas/callback",
        params={"ticket": "ST-2"},
        headers={"accept": "text/html,application/xhtml+xml"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["location"] == "/"
    assert response.cookies.get("gams_session")
    assert client.get("/auth/me").status_code == 200


def test_callback_invalid_ticket_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_validate(ticket: str) -> CasIdentity | None:
        return None

    monkeypatch.setattr("app.auth.router.validate_ticket", fake_validate)
    response = client.get("/auth/cas/callback", params={"ticket": "ST-bad"})
    assert response.status_code == 401
    assert response.json()["data"] is None
    assert "gams_session" not in response.cookies


def test_me_without_session_is_401(client: TestClient) -> None:
    response = client.get("/auth/me")
    assert response.status_code == 401


def test_me_capabilities_cover_super_role(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_validate(ticket: str) -> CasIdentity | None:
        return CasIdentity("admin9", {"role": "sys_admin"})

    monkeypatch.setattr("app.auth.router.validate_ticket", fake_validate)
    login = client.get("/auth/cas/callback", params={"ticket": "ST-admin", "format": "json"})
    assert login.status_code == 200

    capabilities = client.get("/auth/me").json()["data"]["capabilities"]
    assert "policy:manage" in capabilities
    assert "grants:approve" in capabilities


def test_query_requires_session(client: TestClient) -> None:
    response = client.get(
        "/api/v1/access/records/by-person/P1",
        params={"start": "2026-12-01T00:00:00", "end": "2026-12-02T00:00:00"},
    )
    assert response.status_code == 401


def test_logout_destroys_session(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_validate(ticket: str) -> CasIdentity | None:
        return CasIdentity("u9", {"role": "viewer"})

    monkeypatch.setattr("app.auth.router.validate_ticket", fake_validate)
    client.get("/auth/cas/callback", params={"ticket": "ST-9", "format": "json"})
    assert client.get("/auth/me").status_code == 200

    response = client.post("/auth/logout", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"].startswith("http://cas.local/lyuapServer/logout")
    assert client.get("/auth/me").status_code == 401


def test_store_failure_degrades_to_anonymous() -> None:
    class BrokenStore(MemorySessionStore):
        async def load(self, session_id: str) -> Principal | None:
            raise RuntimeError("redis down")

    client = TestClient(create_app(session_store=BrokenStore()), cookies={"gams_session": "x"})
    response = client.get("/auth/me")
    assert response.status_code == 401


def test_json_callback_audit_failure_issues_no_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审计不可用时不允许下发会话，避免出现「无痕登录」。"""
    app = create_app(session_store=MemorySessionStore())
    app.dependency_overrides[get_audit_service] = lambda: _AuditService(fail=True)
    _with_identity(monkeypatch, CasIdentity("u3", {"role": "viewer"}))
    client = TestClient(app)

    response = client.get("/auth/cas/callback", params={"ticket": "ST-3", "format": "json"})

    assert response.status_code == 503
    assert "gams_session" not in response.cookies


def test_me_audit_failure_blocks_principal(
    client: TestClient, audit: _AuditService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_identity(monkeypatch, CasIdentity("u4", {"role": "viewer"}))
    client.get("/auth/cas/callback", params={"ticket": "ST-4"})
    audit.fail = True

    response = client.get("/auth/me")

    assert response.status_code == 503
    assert response.json()["data"] is None
