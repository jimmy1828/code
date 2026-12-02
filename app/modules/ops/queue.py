"""入库队列：落盘批次排队 → 定时轮询写入，失败可重试。

替代消息队列（AGENTS §1），由 APScheduler 周期调用 process_pending（或 process_next）。
批次被领取后若进程中断会停在「处理中」，需人工/巡检重置，不自动抢占。
"""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_session_factory
from app.core.errors import IngestRejectedError
from app.modules.ops.models import IngestQueue
from app.modules.ops.service import ApplyResult, apply_report, load_report
from app.shared.time import now_local

STATUS_PENDING = 1
STATUS_PROCESSING = 2
STATUS_SUCCESS = 3
STATUS_FAILED = 4

MAX_RETRY = 3
ERROR_MAX_LEN = 512

_CLAIM_SQL = text(
    "SELECT queue_id, batch_id, staging_path, retry_count FROM ingest_queue "
    "WHERE status = :pending ORDER BY enqueued_at, queue_id LIMIT 1 "
    "FOR UPDATE SKIP LOCKED"
)
_MARK_PROCESSING_SQL = text(
    "UPDATE ingest_queue SET status = :processing, updated_at = :now WHERE queue_id = :queue_id"
)
_MARK_FINISHED_SQL = text(
    "UPDATE ingest_queue SET status = :status, retry_count = :retry_count, "
    "last_error = :last_error, updated_at = :now WHERE queue_id = :queue_id"
)
_LATEST_SQL = text(
    "SELECT queue_id, status FROM ingest_queue WHERE batch_id = :batch_id "
    "ORDER BY queue_id DESC LIMIT 1"
)
_RESET_FAILED_SQL = text(
    "UPDATE ingest_queue SET status = :pending, retry_count = retry_count + 1, "
    "last_error = NULL, updated_at = :now WHERE queue_id = :queue_id"
)


@dataclass(frozen=True, slots=True)
class QueueResult:
    queue_id: int
    batch_id: str
    status: int
    retry_count: int
    applied: ApplyResult | None
    error: str | None


def _brief(exc: Exception) -> str:
    """异常摘要只保留类型与消息，禁止写入行内容或人员标识。"""
    return f"{type(exc).__name__}: {exc}"[:ERROR_MAX_LEN]


async def enqueue(
    report_path: Path,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """把已通过校验的批次入队，返回 queue_id；同一批次重复入队不新增行。

    失败的旧队列记录会被重置为待处理并累加重试次数（人工重投入口）。
    """
    report = load_report(report_path)
    factory = session_factory or get_session_factory()
    now = now_local()

    async with factory() as session:
        latest = (await session.execute(_LATEST_SQL, {"batch_id": report.batch_id})).first()
        if latest is not None:
            queue_id = int(latest[0])
            if int(latest[1]) != STATUS_FAILED:
                return queue_id
            await session.execute(
                _RESET_FAILED_SQL,
                {"pending": STATUS_PENDING, "now": now, "queue_id": queue_id},
            )
            await session.commit()
            return queue_id

        row = IngestQueue(
            batch_id=report.batch_id,
            dataset=report.dataset,
            source_system=report.source_system,
            staging_path=str(report_path.parent),
            status=STATUS_PENDING,
            retry_count=0,
            enqueued_at=now,
            updated_at=now,
        )
        session.add(row)
        await session.commit()
        return int(row.queue_id)


async def _finish(
    factory: async_sessionmaker[AsyncSession],
    queue_id: int,
    *,
    status: int,
    retry_count: int,
    error: str | None,
) -> None:
    async with factory() as session:
        await session.execute(
            _MARK_FINISHED_SQL,
            {
                "status": status,
                "retry_count": retry_count,
                "last_error": error,
                "now": now_local(),
                "queue_id": queue_id,
            },
        )
        await session.commit()


async def process_next(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    max_retry: int = MAX_RETRY,
) -> QueueResult | None:
    """领取并处理一条待入库记录；队列为空返回 None。

    校验拒收为终态失败；其他异常按 max_retry 退避重试（重新置为待处理）。
    """
    factory = session_factory or get_session_factory()
    now = now_local()

    async with factory() as session:
        claimed = (await session.execute(_CLAIM_SQL, {"pending": STATUS_PENDING})).first()
        if claimed is None:
            return None
        queue_id, batch_id, staging_path, retry_count = (
            int(claimed[0]),
            str(claimed[1]),
            str(claimed[2]),
            int(claimed[3]),
        )
        await session.execute(
            _MARK_PROCESSING_SQL,
            {"processing": STATUS_PROCESSING, "now": now, "queue_id": queue_id},
        )
        await session.commit()

    report_path = Path(staging_path) / "report.json"
    try:
        applied = await apply_report(report_path, session_factory=factory)
    except IngestRejectedError as exc:
        error = _brief(exc)
        await _finish(
            factory,
            queue_id,
            status=STATUS_FAILED,
            retry_count=retry_count,
            error=error,
        )
        return QueueResult(queue_id, batch_id, STATUS_FAILED, retry_count, None, error)
    except Exception as exc:
        retries = retry_count + 1
        status = STATUS_FAILED if retries >= max_retry else STATUS_PENDING
        error = _brief(exc)
        await _finish(
            factory,
            queue_id,
            status=status,
            retry_count=retries,
            error=error,
        )
        return QueueResult(queue_id, batch_id, status, retries, None, error)

    await _finish(
        factory,
        queue_id,
        status=STATUS_SUCCESS,
        retry_count=retry_count,
        error=None,
    )
    return QueueResult(queue_id, batch_id, STATUS_SUCCESS, retry_count, applied, None)


async def process_pending(
    *,
    limit: int = 20,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    max_retry: int = MAX_RETRY,
) -> list[QueueResult]:
    """定时任务入口：最多处理 limit 条，处理到队列为空或达到上限为止。"""
    results: list[QueueResult] = []
    for _ in range(limit):
        result = await process_next(session_factory=session_factory, max_retry=max_retry)
        if result is None:
            break
        results.append(result)
    return results


async def pending_count(*, session_factory: async_sessionmaker[AsyncSession] | None = None) -> int:
    factory = session_factory or get_session_factory()
    async with factory() as session:
        stmt = text("SELECT COUNT(*) FROM ingest_queue WHERE status IN :states").bindparams(
            bindparam("states", expanding=True)
        )
        count = await session.scalar(stmt, {"states": [STATUS_PENDING, STATUS_PROCESSING]})
    return int(count or 0)
