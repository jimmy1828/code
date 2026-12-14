"""审计库只读连接：独立实例（3307），应用侧使用 audit_reader 账号（仅 SELECT）。

读写账号物理分离：查询审计日志不得复用 audit_writer，避免只写链路上出现查询能力。
"""

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings


@lru_cache(maxsize=1)
def get_audit_read_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        settings.audit_read_db_url,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=2,
        max_overflow=2,
    )


def get_audit_read_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_audit_read_engine(), expire_on_commit=False, autoflush=False)


async def get_audit_read_session() -> AsyncIterator[AsyncSession]:
    async with get_audit_read_session_factory()() as session:
        yield session
