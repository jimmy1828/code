"""会话存储：Redis 为唯一真实实现，测试用内存实现替代。

会话号由 `secrets.token_urlsafe` 生成，Cookie 中不承载任何身份信息；
Redis 里只存主体元数据（用户、角色、数据范围），不存证件号等敏感内容。
"""

import json
import secrets
from typing import Any, Protocol

import redis.asyncio as aioredis

from app.core.config import get_settings
from app.shared.principal import Principal

SESSION_KEY_PREFIX = "gams:session:"


class SessionStore(Protocol):
    async def create(self, principal: Principal) -> str: ...

    async def load(self, session_id: str) -> Principal | None: ...

    async def destroy(self, session_id: str) -> None: ...


def _dump(principal: Principal) -> str:
    return json.dumps(
        {
            "user_id": principal.user_id,
            "role": principal.role,
            "dept_ids": list(principal.dept_ids),
            "building_ids": list(principal.building_ids),
        },
        ensure_ascii=False,
    )


def _load(raw: str) -> Principal | None:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    user_id = data.get("user_id")
    role = data.get("role")
    if not isinstance(user_id, str) or not isinstance(role, str):
        return None
    return Principal(
        user_id=user_id,
        role=role,
        dept_ids=tuple(str(item) for item in data.get("dept_ids") or ()),
        building_ids=tuple(str(item) for item in data.get("building_ids") or ()),
    )


class RedisSessionStore:
    def __init__(self, client: aioredis.Redis, ttl_seconds: int) -> None:
        self._client = client
        self._ttl = ttl_seconds

    async def create(self, principal: Principal) -> str:
        session_id = secrets.token_urlsafe(32)
        await self._client.set(SESSION_KEY_PREFIX + session_id, _dump(principal), ex=self._ttl)
        return session_id

    async def load(self, session_id: str) -> Principal | None:
        raw = await self._client.get(SESSION_KEY_PREFIX + session_id)
        if raw is None:
            return None
        return _load(raw if isinstance(raw, str) else raw.decode("utf-8"))

    async def destroy(self, session_id: str) -> None:
        await self._client.delete(SESSION_KEY_PREFIX + session_id)


class MemorySessionStore:
    """仅用于测试与本地无 Redis 场景；进程重启即失效，不得用于生产。"""

    def __init__(self) -> None:
        self._data: dict[str, Principal] = {}

    async def create(self, principal: Principal) -> str:
        session_id = secrets.token_urlsafe(32)
        self._data[session_id] = principal
        return session_id

    async def load(self, session_id: str) -> Principal | None:
        return self._data.get(session_id)

    async def destroy(self, session_id: str) -> None:
        self._data.pop(session_id, None)


def build_redis_store() -> RedisSessionStore:
    settings = get_settings()
    # redis-py 5.x 未给 from_url 标注类型，返回类型按 Redis 客户端处理
    client: aioredis.Redis = aioredis.from_url(  # type: ignore[no-untyped-call]  # 上游未标注
        settings.redis_url, decode_responses=True
    )
    return RedisSessionStore(client, settings.session_ttl_seconds)
