"""方案 A 写库侧：读取接入层报告与干净文件，写入通行流水。

边界（AGENTS §2-5）：本模块不 import app.modules.access 的 ORM 模型，
对 access_records 只使用参数化 executemany（规则 §2-4）；
批次状态维护使用本模块的 IngestBatch。分区维护复用 partitions.ensure_month_partition。

幂等：uk_src(source_system, raw_row_id, access_time) 命中时 ON DUPLICATE KEY UPDATE id = id
不产生变更，重复条数由 rowcount 差值统计；已完成的批次再次投递直接跳过。
"""

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_session_factory
from app.core.errors import IngestRejectedError, InvalidParamError
from app.modules.ops.models import IngestBatch
from app.modules.ops.partitions import ensure_month_partition
from app.shared.time import now_local

STATUS_WRITING = 4
STATUS_DONE = 5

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


def load_report(report_path: Path) -> BatchReport:
    """读取并校验 report.json；未通过校验的批次不允许进入写库环节。"""
    if not report_path.is_file():
        raise InvalidParamError(f"报告文件不存在：{report_path}")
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
        raise IngestRejectedError(f"干净文件不存在：{clean}")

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

        # 分区必须先于写入；DDL 在 MySQL 中隐式提交，故放在业务事务之前
        for year, month in _months(rows):
            await ensure_month_partition(session, year, month)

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
