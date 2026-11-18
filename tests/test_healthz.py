"""存活探针测试：不依赖数据库与审计库。"""

from httpx import ASGITransport, AsyncClient

from app.main import app


async def test_healthz_ok() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["X-Trace-Id"]


async def test_cors_wildcard_absent() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz", headers={"Origin": "http://evil.example"})

    # 未在白名单内的来源不得获得放行头
    assert response.headers.get("access-control-allow-origin") != "*"
