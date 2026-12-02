"""Redis 会话存储单测：用假客户端验证键前缀、TTL 与脏数据处理。"""

from typing import Any

from app.auth.session import SESSION_KEY_PREFIX, RedisSessionStore
from app.shared.principal import Principal


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ttl[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def delete(self, key: str) -> int:
        self.data.pop(key, None)
        return 1


async def test_roundtrip_and_ttl() -> None:
    client: Any = FakeRedis()
    store = RedisSessionStore(client, ttl_seconds=600)
    principal = Principal("u1", "dept_admin", dept_ids=("D01",), building_ids=("B01",))

    session_id = await store.create(principal)
    key = SESSION_KEY_PREFIX + session_id
    assert key in client.data
    assert client.ttl[key] == 600

    loaded = await store.load(session_id)
    assert loaded == principal

    await store.destroy(session_id)
    assert await store.load(session_id) is None


async def test_corrupted_payload_returns_none() -> None:
    client: Any = FakeRedis()
    store = RedisSessionStore(client, ttl_seconds=600)
    client.data[SESSION_KEY_PREFIX + "bad"] = "{not-json"
    assert await store.load("bad") is None

    client.data[SESSION_KEY_PREFIX + "bad2"] = '{"role": "viewer"}'
    assert await store.load("bad2") is None
