"""通行流水月度分区维护（APScheduler 每日/每月触发）。

pmax 是兜底分区，新月份必须通过 REORGANIZE pmax 纳入；
直接 ADD PARTITION 在存在 MAXVALUE 分区时会失败。
"""

from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_ddl_session_factory

_TABLE = "access_records"


def _month_end_month(year: int, month: int) -> date:
    """返回该月下个月的第一天，作为 VALUES LESS THAN 的边界。"""
    if month == 12:
        return date(year + 1, 1, 1)
    return date(year, month + 1, 1)


def partition_name(year: int, month: int) -> str:
    return f"p{year}{month:02d}"


async def partition_exists(session: AsyncSession, year: int, month: int) -> bool:
    count = await session.scalar(
        text(
            "SELECT COUNT(*) FROM information_schema.partitions "
            "WHERE table_schema = DATABASE() AND table_name = :table "
            "AND partition_name = :name"
        ),
        {"table": _TABLE, "name": partition_name(year, month)},
    )
    return bool(count)


async def ensure_month_partition(session: AsyncSession, year: int, month: int) -> bool:
    """幂等地预建指定月份分区，返回是否真的新建。

    注意：DDL 不支持参数占位符，这里的分区名与日期均由整数/date 计算得出，
    不接受任何外部字符串输入，因此可以安全拼接。
    """
    if await partition_exists(session, year, month):
        return False

    name = partition_name(year, month)
    if not (1 <= month <= 12):
        raise ValueError("month 必须在 1-12 之间")
    boundary = _month_end_month(year, month).isoformat()
    ddl = (
        f"ALTER TABLE {_TABLE} REORGANIZE PARTITION pmax INTO ("
        f"PARTITION {name} VALUES LESS THAN (TO_DAYS('{boundary}')), "
        "PARTITION pmax VALUES LESS THAN MAXVALUE)"
    )
    await session.execute(text(ddl))
    await session.commit()
    return True


async def ensure_month_partition_ddl(year: int, month: int) -> bool:
    """用迁移账号（具备 DDL）预建分区；应用账号 gams_app 仅有 DML 权限。"""
    factory = get_ddl_session_factory()
    async with factory() as session:
        return await ensure_month_partition(session, year, month)
