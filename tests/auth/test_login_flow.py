"""登录链路测试：回调建会话、Cookie 下发、中间件解析主体、注销销毁会话。

不依赖真实 Redis 与真实 CAS：会话用内存实现，票据校验用 monkeypatch 替换。
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.auth.cas import CasIdentity
from app.auth.session import MemorySessionStore
from app.main import create_app
from app.shared.principal import Principal


@pytest.fixture()
def client() -> Iterator[TestClient]:
    app = create_app(session_store=MemorySessionStore())
    yield TestClient(app)


def test_login_redirects_to_cas(client: TestClient) -> None:
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("http://cas.local/lyuapServer/login?service=")


def test_callback_sets_session_and_me_works(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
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

    cookie = response.cookies.get("gams_session")
    assert cookie
    set_cookie = response.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    # 中间件从 Cookie 还原主体
    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["data"]["building_ids"] == ["B01"]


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
