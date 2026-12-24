"""方案 A 写库侧：读取接入层报告与干净文件，写入通行流水。

边界（AGENTS §2-5）：本模块不 import app.modules.access 的 ORM 模型，
对 access_records 只使用参数化 executemany（规则 §2-4）；
批次状态维护使用本模块的 IngestBatch。分区维护复用 partitions.ensure_month_partition_ddl。

幂等：uk_src(source_system, raw_row_id, access_time) 命中时 ON DUPLICATE KEY UPDATE id = id
不产生变更，重复条数由 rowcount 差值统计；已完成的批次再次投递直接跳过。
"""

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import Select, bindparam, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.policy_service import require_capability
from app.core.db import get_session_factory
from app.core.errors import (
    IngestRejectedError,
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
)
from app.modules.ops.models import IngestBatch, IngestQueue
from app.modules.ops.partitions import ensure_month_partition_ddl, partition_exists
from app.shared.principal import Principal
from app.shared.time import now_local

STATUS_WRITING = 4
STATUS_DONE = 5
STATUS_REJECTED = 6

# 拒收原因只允许接入层生成的「分类:字段:原因」短串，超长截断
REASON_MAX_LEN = 512
BATCH_ID_MAX_LEN = 64
SUPPORTED_DATASET = "access_records"

# 单次 executemany 的行数，避免单条 SQL 过大
CHUNK_SIZE = 5000

# 与 contracts/dataset_access_records.md 的 11 列一致；不 import ingest，避免跨层耦合
CLEAN_FIELDS: tuple[str, ...] = (
    "person_id",
    "gate_id",
    "access_time",
    "direction",
    "auth_type",
    "result",
    "device_id",
    "batch_id",
    "source_system",
    "ingest_at",
    "raw_row_id",
)

_INSERT_SQL = text(
    "INSERT INTO access_records "
    "(person_id, gate_id, access_time, direction, auth_type, result, device_id, "
    "batch_id, source_system, ingest_at, raw_row_id) VALUES "
    "(:person_id, :gate_id, :access_time, :direction, :auth_type, :result, :device_id, "
    ":batch_id, :source_system, :ingest_at, :raw_row_id) "
    "ON DUPLICATE KEY UPDATE id = id"
)

_EXISTING_SQL = text(
    "SELECT raw_row_id, access_time FROM access_records "
    "WHERE source_system = :source_system AND raw_row_id IN :ids"
)


@dataclass(frozen=True, slots=True)
class BatchReport:
    """接入层 report.json 中写库需要的字段。"""

    batch_id: str
    source_system: str
    dataset: str
    declared_count: int
    received_count: int
    accepted_count: int
    rejected_count: int
    clean_path: Path


@dataclass(frozen=True, slots=True)
class ApplyResult:
    batch_id: str
    inserted_count: int
    duplicated_count: int
    skipped: bool


@dataclass(frozen=True, slots=True)
class RejectedReport:
    """接入层 report.json 中登记「整批拒收」需要的字段（不含行内容）。"""

    batch_id: str
    source_system: str
    dataset: str
    declared_count: int
    received_count: int
    accepted_count: int
    rejected_count: int
    first_reason: str | None


def load_report(report_path: Path) -> BatchReport:
    """读取并校验 report.json；未通过校验的批次不允许进入写库环节。"""
    if not report_path.is_file():
        # 不回显绝对路径：错误消息会原样进入响应体，暴露服务器目录结构
        raise InvalidParamError("批次报告文件缺失或不可读")
    payload: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8"))

    if payload.get("valid") is not True:
        reason = payload.get("first_reason") or "未通过校验"
        raise IngestRejectedError(f"批次 {payload.get('batch_id')} 校验未通过：{reason}")
    if payload.get("dataset") != "access_records":
        raise InvalidParamError(f"不支持的数据集：{payload.get('dataset')}")

    clean_path = payload.get("clean_path")
    if not isinstance(clean_path, str) or not clean_path:
        raise IngestRejectedError("报告缺少干净文件路径")
    clean = Path(clean_path)
    if not clean.is_file():
        raise IngestRejectedError("报告指向的干净文件不存在")

    return BatchReport(
        batch_id=str(payload["batch_id"]),
        source_system=str(payload["source_system"]),
        dataset=str(payload["dataset"]),
        declared_count=int(payload.get("declared_count") or 0),
        received_count=int(payload.get("received_count") or 0),
        accepted_count=int(payload.get("accepted_count") or 0),
        rejected_count=int(payload.get("rejected_count") or 0),
        clean_path=clean,
    )


def _read_clean_rows(path: Path, *, ingest_at: datetime) -> list[dict[str, Any]]:
    """把干净 CSV 转成可参数化的行；值域已由接入层校验，这里只做类型转换。"""
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [field for field in CLEAN_FIELDS if field not in (reader.fieldnames or [])]
        if missing:
            raise IngestRejectedError(f"干净文件缺少列：{','.join(missing)}")
        for raw in reader:
            rows.append(
                {
                    "person_id": raw["person_id"],
                    "gate_id": raw["gate_id"],
                    "access_time": datetime.fromisoformat(raw["access_time"]),
                    "direction": int(raw["direction"]),
                    "auth_type": int(raw["auth_type"]),
                    "result": int(raw["result"]),
                    "device_id": raw["device_id"] or None,
                    "batch_id": raw["batch_id"],
                    "source_system": raw["source_system"],
                    "ingest_at": ingest_at,
                    "raw_row_id": raw["raw_row_id"],
                }
            )
    return rows


def _months(rows: list[dict[str, Any]]) -> list[tuple[int, int]]:
    return sorted({(row["access_time"].year, row["access_time"].month) for row in rows})


async def _write_batch_row(
    session: AsyncSession, report: BatchReport, *, existing: IngestBatch | None
) -> IngestBatch:
    """新建或复用批次记录，并置为「入库中」。"""
    if existing is not None:
        existing.status = STATUS_WRITING
        existing.declared_count = report.declared_count
        existing.received_count = report.received_count
        existing.accepted_count = report.accepted_count
        existing.rejected_count = report.rejected_count
        existing.staging_path = str(report.clean_path.parent)
        return existing

    batch = IngestBatch(
        batch_id=report.batch_id,
        source_system=report.source_system,
        dataset=report.dataset,
        declared_count=report.declared_count,
        received_count=report.received_count,
        accepted_count=report.accepted_count,
        rejected_count=report.rejected_count,
        status=STATUS_WRITING,
        staging_path=str(report.clean_path.parent),
        started_at=now_local(),
    )
    session.add(batch)
    return batch


async def _existing_keys(
    session: AsyncSession, source_system: str, chunk: list[dict[str, Any]]
) -> set[tuple[str, datetime]]:
    """查本批已存在的幂等键 (raw_row_id, access_time)。

    ON DUPLICATE KEY UPDATE 的 rowcount 在开启 CLIENT_FOUND_ROWS 时对「命中但未变更」
    也返回 1，无法区分新增与重复，因此重复条数改为插入前比对。
    """
    stmt = _EXISTING_SQL.bindparams(bindparam("ids", expanding=True))
    params = {"source_system": source_system, "ids": [row["raw_row_id"] for row in chunk]}
    result = await session.execute(stmt, params)
    return {(row[0], row[1]) for row in result}


async def _insert_rows(
    session: AsyncSession, rows: list[dict[str, Any]], *, source_system: str
) -> tuple[int, int]:
    """参数化 executemany 分批写入，返回 (实际新增, 已存在重复)。"""
    inserted = 0
    duplicated = 0
    for start in range(0, len(rows), CHUNK_SIZE):
        chunk = rows[start : start + CHUNK_SIZE]
        existing = await _existing_keys(session, source_system, chunk)
        chunk_duplicated = sum(
            1 for row in chunk if (row["raw_row_id"], row["access_time"]) in existing
        )
        await session.execute(_INSERT_SQL, chunk)
        duplicated += chunk_duplicated
        inserted += len(chunk) - chunk_duplicated
    return inserted, duplicated


async def apply_report(
    report_path: Path,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ApplyResult:
    """把一份通过的接入报告写入 access_records，并把批次置为完成。

    已完成的批次（status=5）再次调用直接跳过，保证重放安全。
    """
    report = load_report(report_path)
    rows = _read_clean_rows(report.clean_path, ingest_at=now_local())
    if len(rows) != report.accepted_count:
        raise IngestRejectedError(
            f"干净文件条数 {len(rows)} 与报告 accepted_count {report.accepted_count} 不一致"
        )

    factory = session_factory or get_session_factory()
    async with factory() as session:
        existing = await session.get(IngestBatch, report.batch_id)
        if existing is not None and existing.status == STATUS_DONE:
            return ApplyResult(
                batch_id=report.batch_id,
                inserted_count=0,
                duplicated_count=0,
                skipped=True,
            )

        # 分区必须先于写入；DDL 在 MySQL 中隐式提交，且应用账号仅有 DML，
        # 故缺失分区时用迁移账号单独建，避免污染业务事务
        for year, month in _months(rows):
            if not await partition_exists(session, year, month):
                await ensure_month_partition_ddl(year, month)

        batch = await _write_batch_row(session, report, existing=existing)
        try:
            inserted, duplicated = await _insert_rows(
                session, rows, source_system=report.source_system
            )
        except Exception:
            await session.rollback()
            raise

        batch.status = STATUS_DONE
        batch.finished_at = now_local()
        await session.commit()

    return ApplyResult(
        batch_id=report.batch_id,
        inserted_count=inserted,
        duplicated_count=duplicated,
        skipped=False,
    )


def _count(payload: dict[str, Any], key: str) -> int:
    try:
        return int(payload.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _read_rejected_report(report_path: Path) -> RejectedReport | None:
    """读取无效报告的最小字段；结构损坏或批次号非法返回 None（不写库）。"""
    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None

    batch_id = payload.get("batch_id")
    if not isinstance(batch_id, str) or not batch_id or len(batch_id) > BATCH_ID_MAX_LEN:
        return None
    if payload.get("dataset") != SUPPORTED_DATASET:
        return None

    reason = payload.get("first_reason")
    return RejectedReport(
        batch_id=batch_id,
        source_system=str(payload.get("source_system") or ""),
        dataset=SUPPORTED_DATASET,
        declared_count=_count(payload, "declared_count"),
        received_count=_count(payload, "received_count"),
        accepted_count=_count(payload, "accepted_count"),
        rejected_count=_count(payload, "rejected_count"),
        first_reason=str(reason) if reason else None,
    )


async def record_rejected_report(
    report_path: Path,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    reason: str | None = None,
) -> bool:
    """把校验未通过的批次登记为「整批拒收」（status=6），返回是否写入/更新。

    已完成的批次（status=5）不允许降级为拒收；重复登记只更新状态与计数，不新增行。
    reject_reason 只取接入层生成的短串或调用方给定的固定原因，禁止写入人员标识或行内容。
    """
    report = _read_rejected_report(report_path)
    if report is None:
        return False

    factory = session_factory or get_session_factory()
    now = now_local()
    text_reason = reason or report.first_reason or "未通过校验"
    reject_reason = text_reason[:REASON_MAX_LEN]
    staging_path = str(report_path.parent)

    async with factory() as session:
        existing = await session.get(IngestBatch, report.batch_id)
        if existing is not None:
            if existing.status == STATUS_DONE:
                return False
            if existing.status == STATUS_REJECTED and existing.reject_reason == reject_reason:
                # 已登记为同一原因，避免扫描器每轮重复提交
                return False
            existing.status = STATUS_REJECTED
            existing.declared_count = report.declared_count
            existing.received_count = report.received_count
            existing.accepted_count = report.accepted_count
            existing.rejected_count = report.rejected_count
            existing.reject_reason = reject_reason
            existing.staging_path = staging_path
            existing.finished_at = now
            await session.commit()
            return True

        session.add(
            IngestBatch(
                batch_id=report.batch_id,
                source_system=report.source_system,
                dataset=report.dataset,
                declared_count=report.declared_count,
                received_count=report.received_count,
                accepted_count=report.accepted_count,
                rejected_count=report.rejected_count,
                status=STATUS_REJECTED,
                reject_reason=reject_reason,
                staging_path=staging_path,
                started_at=now,
                finished_at=now,
            )
        )
        await session.commit()
        return True


# ---- 接入批次运维查询与重试（P0） ----

# 与 queue.py 的队列状态保持一致；service 被 queue 导入，不能反向 import queue
QUEUE_STATUS_PENDING = 1
QUEUE_STATUS_FAILED = 4

BATCH_STATUS_TEXT: dict[int, str] = {
    1: "待校验",
    2: "校验中",
    3: "校验通过",
    4: "入库中",
    5: "完成",
    6: "整批拒收",
}

BATCH_PAGE_SIZE = 20
BATCH_MAX_PAGE_SIZE = 100
_QUEUE_ERROR_TYPE_MAX = 64


class AuditWriter(Protocol):
    """审计记录器（由路由层 require_audit 提供，action 已在依赖中确定）。"""

    async def record(
        self,
        *,
        result_cnt: int | None = None,
        target_id: str | None = None,
        query_cond: str | None = None,
        grant_id: int | None = None,
        outcome: str | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class BatchView:
    batch_id: str
    source_system: str
    dataset: str
    declared_count: int
    received_count: int
    accepted_count: int
    rejected_count: int
    status: int
    reject_reason: str | None
    started_at: datetime
    finished_at: datetime | None
    queue_status: int | None
    queue_retry_count: int | None
    queue_last_error: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "batch_id": self.batch_id,
            "source_system": self.source_system,
            "dataset": self.dataset,
            "declared_count": self.declared_count,
            "received_count": self.received_count,
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "status": self.status,
            "status_text": BATCH_STATUS_TEXT.get(self.status, "未知"),
            "reject_reason": self.reject_reason,
            "started_at": self.started_at.isoformat(sep=" "),
            "finished_at": self.finished_at.isoformat(sep=" ") if self.finished_at else None,
            "queue": {
                "status": self.queue_status,
                "retry_count": self.queue_retry_count,
                # 只返回异常类型，不返回可能夹带路径/内容的完整消息
                "last_error_type": self.queue_last_error,
            },
        }


@dataclass(frozen=True, slots=True)
class BatchPage:
    total: int
    page: int
    size: int
    items: list[BatchView]

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "page": self.page,
            "size": self.size,
            "items": [item.to_dict() for item in self.items],
        }


_BATCH_COLUMNS = (
    IngestBatch.batch_id,
    IngestBatch.source_system,
    IngestBatch.dataset,
    IngestBatch.declared_count,
    IngestBatch.received_count,
    IngestBatch.accepted_count,
    IngestBatch.rejected_count,
    IngestBatch.status,
    IngestBatch.reject_reason,
    IngestBatch.started_at,
    IngestBatch.finished_at,
    IngestQueue.status,
    IngestQueue.retry_count,
    IngestQueue.last_error,
)


def _error_type(value: str | None) -> str | None:
    if not value:
        return None
    return value.split(":", 1)[0].strip()[:_QUEUE_ERROR_TYPE_MAX] or None


def _view_batch(row: Any) -> BatchView:
    return BatchView(
        batch_id=str(row[0]),
        source_system=str(row[1]),
        dataset=str(row[2]),
        declared_count=int(row[3]),
        received_count=int(row[4]),
        accepted_count=int(row[5]),
        rejected_count=int(row[6]),
        status=int(row[7]),
        reject_reason=row[8],
        started_at=row[9],
        finished_at=row[10],
        queue_status=int(row[11]) if row[11] is not None else None,
        queue_retry_count=int(row[12]) if row[12] is not None else None,
        queue_last_error=_error_type(row[13]),
    )


def _batch_stmt(
    *,
    source_system: str | None,
    status: int | None,
    dataset: str | None,
    batch_id: str | None = None,
) -> Select[Any]:
    stmt = (
        select(*_BATCH_COLUMNS)
        .select_from(IngestBatch)
        .outerjoin(IngestQueue, IngestQueue.batch_id == IngestBatch.batch_id)
    )
    if batch_id is not None:
        stmt = stmt.where(IngestBatch.batch_id == batch_id)
    if source_system is not None:
        stmt = stmt.where(IngestBatch.source_system == source_system)
    if status is not None:
        stmt = stmt.where(IngestBatch.status == status)
    if dataset is not None:
        stmt = stmt.where(IngestBatch.dataset == dataset)
    return stmt


def _count_stmt(
    *, source_system: str | None, status: int | None, dataset: str | None
) -> Select[Any]:
    stmt = select(func.count()).select_from(IngestBatch)
    if source_system is not None:
        stmt = stmt.where(IngestBatch.source_system == source_system)
    if status is not None:
        stmt = stmt.where(IngestBatch.status == status)
    if dataset is not None:
        stmt = stmt.where(IngestBatch.dataset == dataset)
    return stmt


async def _fetch_batch(session: AsyncSession, batch_id: str) -> BatchView | None:
    row = (
        await session.execute(
            _batch_stmt(source_system=None, status=None, dataset=None, batch_id=batch_id)
        )
    ).first()
    return _view_batch(row) if row is not None else None


async def _require_read_capability(
    session: AsyncSession,
    principal: Principal,
    *,
    audit: AuditWriter,
    query_cond: str,
    target_id: str | None = None,
) -> None:
    try:
        await require_capability(
            session,
            principal=principal,
            resource="ops",
            action="read",
            message="仅系统管理员、安全管理员或审计管理员可查询接入批次",
        )
    except PermissionDeniedError:
        await audit.record(
            result_cnt=0,
            target_id=target_id,
            query_cond=f"{query_cond};reason=permission_denied",
            outcome="REJECTED",
        )
        raise


async def list_ingest_batches(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    source_system: str | None = None,
    status: int | None = None,
    dataset: str | None = None,
    page: int = 1,
    size: int = BATCH_PAGE_SIZE,
) -> BatchPage:
    """分页查询接入批次；先成功写审计再返回（fail-closed）。"""
    await _require_read_capability(
        session,
        principal,
        audit=audit,
        query_cond=f"scope=ingest_batches;page={page};size={size}",
    )
    if status is not None and status not in BATCH_STATUS_TEXT:
        raise InvalidParamError("批次状态取值不合法")
    if not 1 <= size <= BATCH_MAX_PAGE_SIZE:
        raise InvalidParamError(f"每页条数必须在 1 到 {BATCH_MAX_PAGE_SIZE} 之间")

    total = int(
        (
            await session.scalar(
                _count_stmt(source_system=source_system, status=status, dataset=dataset)
            )
        )
        or 0
    )
    rows = (
        await session.execute(
            _batch_stmt(source_system=source_system, status=status, dataset=dataset)
            .order_by(IngestBatch.started_at.desc(), IngestBatch.batch_id.desc())
            .limit(size)
            .offset((page - 1) * size)
        )
    ).all()

    await audit.record(
        result_cnt=len(rows),
        query_cond=(
            f"source={source_system};status={status};dataset={dataset};page={page};size={size}"
        ),
    )
    return BatchPage(total=total, page=page, size=size, items=[_view_batch(row) for row in rows])


async def get_ingest_batch(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    batch_id: str,
) -> BatchView:
    """按批次号查询详情；不存在时也先留痕再抛 404。"""
    await _require_read_capability(
        session,
        principal,
        audit=audit,
        target_id=batch_id,
        query_cond="scope=ingest_batch_detail",
    )
    view = await _fetch_batch(session, batch_id)
    if view is None:
        await audit.record(result_cnt=0, target_id=batch_id)
        raise NotFoundError("接入批次不存在")

    await audit.record(result_cnt=1, target_id=batch_id)
    return view


async def retry_ingest_batch(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    batch_id: str,
) -> BatchView:
    """把失败批次重新置为待处理；提交前记 ATTEMPT、提交后补记 SUCCESS。"""
    try:
        await require_capability(
            session,
            principal=principal,
            resource="ops",
            action="retry",
            message="仅系统管理员或安全管理员可重试接入批次",
        )
    except PermissionDeniedError:
        await audit.record(
            target_id=batch_id,
            result_cnt=0,
            query_cond="op=ingest_retry;reason=permission_denied",
            outcome="REJECTED",
        )
        raise

    row = (
        await session.execute(
            select(IngestQueue.queue_id, IngestQueue.status)
            .where(IngestQueue.batch_id == batch_id)
            .order_by(IngestQueue.queue_id.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        if await _fetch_batch(session, batch_id) is None:
            await audit.record(result_cnt=0, target_id=batch_id)
            raise NotFoundError("接入批次不存在")
        await audit.record(result_cnt=0, target_id=batch_id)
        raise InvalidParamError("批次尚未入队，无需重试")

    queue_id = int(row[0])
    if int(row[1]) != QUEUE_STATUS_FAILED:
        await audit.record(result_cnt=0, target_id=batch_id)
        raise InvalidParamError("仅失败的批次可重试")

    try:
        result = await session.execute(
            update(IngestQueue)
            .where(
                IngestQueue.queue_id == queue_id,
                IngestQueue.status == QUEUE_STATUS_FAILED,
            )
            .values(
                status=QUEUE_STATUS_PENDING,
                retry_count=IngestQueue.retry_count + 1,
                last_error=None,
                updated_at=now_local(),
            )
        )
        if (getattr(result, "rowcount", 0) or 0) != 1:
            raise InvalidParamError("批次已被处理，请刷新后重试")
        await audit.record(
            target_id=batch_id,
            query_cond=f"queue_id={queue_id}",
            outcome="ATTEMPT",
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    await audit.record(
        target_id=batch_id,
        query_cond=f"queue_id={queue_id}",
        outcome="SUCCESS",
    )
    view = await _fetch_batch(session, batch_id)
    if view is None:  # pragma: no cover - 刚更新即丢失属于存储异常
        raise NotFoundError("接入批次不存在")
    return view


# ---- 故障归属判定只读证据：批次对账计数（diagnose 通过 main 注入调用） ----


@dataclass(frozen=True, slots=True)
class ReconcileStat:
    batch_id: str
    source_system: str
    declared_count: int
    accepted_count: int


async def list_reconcile_stats(
    session: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    dataset: str = SUPPORTED_DATASET,
) -> list[ReconcileStat]:
    """按批次开始时间统计声明条数与校验通过条数，供对账差判定使用。

    不放宽到路由层：本函数只读，不含角色判定与审计，由 diagnose 编排。
    """
    rows = (
        await session.execute(
            select(
                IngestBatch.batch_id,
                IngestBatch.source_system,
                IngestBatch.declared_count,
                IngestBatch.accepted_count,
            )
            .where(
                IngestBatch.dataset == dataset,
                IngestBatch.started_at >= start,
                IngestBatch.started_at < end,
            )
            .order_by(IngestBatch.started_at, IngestBatch.batch_id)
        )
    ).all()
    return [
        ReconcileStat(
            batch_id=str(row[0]),
            source_system=str(row[1]),
            declared_count=int(row[2]),
            accepted_count=int(row[3]),
        )
        for row in rows
    ]
