"""定时任务装配：入库队列轮询与通行流水分区预建（APScheduler）。

由 app.main 的 lifespan 启停；测试环境（GAMS_ENV=test）不启动。
"""

import logging
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.config import get_settings
from app.core.db import get_ddl_session_factory
from app.modules.ops.partitions import ensure_month_partition, partition_name
from app.modules.ops.queue import STATUS_FAILED, process_pending
from app.modules.ops.scanner import scan_staging_once
from app.shared.time import now_local

logger = logging.getLogger("gams.ops")

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
QUEUE_INTERVAL_SECONDS = 60
QUEUE_BATCH_LIMIT = 20
PARTITION_CHECK_HOUR = 1

JOB_QUEUE = "ops:ingest_queue"
JOB_PARTITION = "ops:partitions"
JOB_SCAN = "ops:ingest_scan"


async def poll_ingest_queue() -> None:
    """轮询入库队列；异常只记类型，避免堆栈里带出数据行内容。"""
    try:
        results = await process_pending(limit=QUEUE_BATCH_LIMIT)
    except Exception as exc:
        logger.error("入库队列轮询失败 type=%s", type(exc).__name__)
        return
    for item in results:
        if item.status == STATUS_FAILED:
            logger.warning(
                "批次入库失败 queue_id=%s batch_id=%s retry=%s",
                item.queue_id,
                item.batch_id,
                item.retry_count,
            )


async def scan_staging_job() -> None:
    """扫描 staging 并自动入队/登记拒收；异常只记类型。"""
    try:
        summary = await scan_staging_once()
    except Exception as exc:
        logger.error("staging 扫描失败 type=%s", type(exc).__name__)
        return
    if summary.invalid:
        logger.warning("staging 扫描存在不可用报告 invalid=%s", summary.invalid)


def _upcoming_months(today: date) -> list[tuple[int, int]]:
    """当月与下月，保证跨月前分区已就绪。"""
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    return [(today.year, today.month), (next_month.year, next_month.month)]


async def ensure_upcoming_partitions() -> None:
    try:
        # 分区变更属于 DDL，应用账号 gams_app 仅有 DML，必须走迁移账号
        factory = get_ddl_session_factory()
        async with factory() as session:
            for year, month in _upcoming_months(now_local().date()):
                if await ensure_month_partition(session, year, month):
                    logger.info("已预建分区 %s", partition_name(year, month))
    except Exception as exc:
        logger.error("分区预建失败 type=%s", type(exc).__name__)


def build_scheduler() -> AsyncIOScheduler:
    settings = get_settings()
    scheduler = AsyncIOScheduler(timezone=LOCAL_TZ)
    scheduler.add_job(
        poll_ingest_queue,
        trigger=IntervalTrigger(seconds=QUEUE_INTERVAL_SECONDS),
        id=JOB_QUEUE,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    if settings.ingest_scan_enabled:
        scheduler.add_job(
            scan_staging_job,
            trigger=IntervalTrigger(seconds=settings.ingest_scan_interval_seconds),
            id=JOB_SCAN,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    scheduler.add_job(
        ensure_upcoming_partitions,
        trigger=CronTrigger(hour=PARTITION_CHECK_HOUR, minute=0, timezone=LOCAL_TZ),
        # 启动即执行一次：新部署或跨月重启时立即补齐当月/下月分区，不依赖 01:00 定时
        next_run_time=now_local(),
        id=JOB_PARTITION,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    return scheduler
