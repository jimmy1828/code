"""staging 扫描：把接入层落盘的 report.json 自动入队或登记整批拒收。

由 APScheduler 周期调用（见 scheduler.py），启动时额外做一次全量扫描兜底。
边界：本模块属于 ops，不 import ingest；只读取 report.json 元数据，不解析行内容。
"""

import json
import logging
import os
import stat as stat_module
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.modules.ops.queue import enqueue, latest_status
from app.modules.ops.service import record_rejected_report

logger = logging.getLogger("gams.ops")

REPORT_NAME = "report.json"
SUPPORTED_DATASET = "access_records"
SOURCE_MAX_LEN = 32
BATCH_ID_MAX_LEN = 64
OUT_OF_ROOT_REASON = "report:clean_path:out_of_staging_root"

OUTCOME_ENQUEUED = "enqueued"
OUTCOME_REJECTED = "rejected"
OUTCOME_SKIPPED = "skipped"
OUTCOME_INVALID = "invalid"


@dataclass(slots=True)
class ScanSummary:
    scanned: int = 0
    enqueued: int = 0
    rejected: int = 0
    skipped: int = 0
    invalid: int = 0
    truncated: bool = False


def _list_dir(path: str) -> list[os.DirEntry[str]]:
    try:
        return list(os.scandir(path))
    except OSError:
        return []


def _iter_report_files(root: Path) -> Iterator[tuple[Path, float]]:
    """只遍历 <root>/<source>/<dataset>/<batch>/report.json 四层，不跟随符号链接。"""
    for source in _list_dir(str(root)):
        if not source.is_dir(follow_symlinks=False):
            continue
        for dataset in _list_dir(source.path):
            if not dataset.is_dir(follow_symlinks=False):
                continue
            for batch in _list_dir(dataset.path):
                if not batch.is_dir(follow_symlinks=False):
                    continue
                report = Path(batch.path) / REPORT_NAME
                try:
                    info = os.stat(report, follow_symlinks=False)
                except OSError:
                    continue
                if stat_module.S_ISREG(info.st_mode):
                    yield report, info.st_mtime


def _load_payload(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _basic_fields_ok(payload: dict[str, Any]) -> bool:
    batch_id = payload.get("batch_id")
    source = payload.get("source_system")
    return (
        payload.get("dataset") == SUPPORTED_DATASET
        and isinstance(batch_id, str)
        and 0 < len(batch_id) <= BATCH_ID_MAX_LEN
        and isinstance(source, str)
        and 0 < len(source) <= SOURCE_MAX_LEN
    )


def _clean_path_allowed(payload: dict[str, Any], root: Path) -> bool:
    """干净文件必须位于 staging 根目录内且真实存在，防止路径穿越读取任意文件。"""
    clean = payload.get("clean_path")
    if not isinstance(clean, str) or not clean:
        return False
    resolved = Path(clean).resolve()
    if not resolved.is_relative_to(root.resolve()):
        return False
    return resolved.is_file()


async def _process_path(
    path: Path,
    *,
    root: Path,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> str:
    payload = _load_payload(path)
    if payload is None or not _basic_fields_ok(payload):
        logger.warning("接入报告不可用 name=%s", path.parent.name)
        return OUTCOME_INVALID

    if payload.get("valid") is True:
        if not _clean_path_allowed(payload, root):
            logger.warning("接入报告路径越界 name=%s", path.parent.name)
            recorded = await record_rejected_report(
                path, session_factory=session_factory, reason=OUT_OF_ROOT_REASON
            )
            return OUTCOME_REJECTED if recorded else OUTCOME_SKIPPED
        # 已入队（含失败）一律跳过：失败批次由运维接口人工重试，扫描器不自动重跑
        if await latest_status(payload["batch_id"], session_factory=session_factory) is not None:
            return OUTCOME_SKIPPED
        await enqueue(path, session_factory=session_factory)
        return OUTCOME_ENQUEUED

    recorded = await record_rejected_report(path, session_factory=session_factory)
    return OUTCOME_REJECTED if recorded else OUTCOME_SKIPPED


async def scan_staging_once(
    *,
    full: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> ScanSummary:
    """扫描一轮 staging：静默期外的报告按 mtime 升序处理，单轮最多 max_reports 份。"""
    settings = get_settings()
    root = Path(settings.ingest_staging_dir)
    now = time.time()
    cutoff: float | None = None
    if not full and settings.ingest_scan_lookback_hours > 0:
        cutoff = now - settings.ingest_scan_lookback_hours * 3600
    settle_before = now - settings.ingest_scan_settle_seconds

    summary = ScanSummary()
    processed = 0
    for path, mtime in sorted(_iter_report_files(root), key=lambda item: item[1]):
        summary.scanned += 1
        if mtime > settle_before:
            summary.skipped += 1
            continue
        if cutoff is not None and mtime < cutoff:
            summary.skipped += 1
            continue
        if processed >= settings.ingest_scan_max_reports:
            summary.truncated = True
            break

        processed += 1
        try:
            outcome = await _process_path(path, root=root, session_factory=session_factory)
        except Exception as exc:
            # 单份报告失败不影响同轮其它批次；日志只记目录名与异常类型
            logger.warning("接入报告处理失败 name=%s type=%s", path.parent.name, type(exc).__name__)
            outcome = OUTCOME_INVALID

        if outcome == OUTCOME_ENQUEUED:
            summary.enqueued += 1
        elif outcome == OUTCOME_REJECTED:
            summary.rejected += 1
        elif outcome == OUTCOME_INVALID:
            summary.invalid += 1
        else:
            summary.skipped += 1

    logger.info(
        "staging 扫描完成 scanned=%s enqueued=%s rejected=%s skipped=%s invalid=%s truncated=%s",
        summary.scanned,
        summary.enqueued,
        summary.rejected,
        summary.skipped,
        summary.invalid,
        summary.truncated,
    )
    return summary
