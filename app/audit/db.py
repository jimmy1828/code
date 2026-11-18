"""审计库连接：独立实例（3307），应用侧只持有 audit_writer 账号。"""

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
def get_audit_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        settings.audit_db_url,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=5,
        max_overflow=5,
    )


def get_audit_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_audit_engine(), expire_on_commit=False, autoflush=False)


async def get_audit_session() -> AsyncIterator[AsyncSession]:
    async with get_audit_session_factory()() as session:
        yield session
