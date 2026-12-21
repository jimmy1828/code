"""主库连接（延迟创建，import 时不建立连接，便于测试与健康检查）。"""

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
def get_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        settings.db_url,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=10,
        max_overflow=20,
    )


@lru_cache(maxsize=1)
def get_ddl_engine() -> AsyncEngine:
    """DDL 专用引擎：使用迁移账号（具备 DDL），应用账号仅 DML 无法执行分区变更。"""
    settings = get_settings()
    return create_async_engine(
        settings.db_url_migration,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=2,
        max_overflow=2,
    )


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False, autoflush=False)


def get_ddl_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_ddl_engine(), expire_on_commit=False, autoflush=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_session_factory()() as session:
        yield session
