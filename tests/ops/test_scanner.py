"""staging 扫描单测：入队/拒收分流、静默期、回看窗口、上限与异常隔离。"""

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from app.core.config import get_settings
from app.modules.ops import scanner as scanner_module
from app.modules.ops.scanner import OUT_OF_ROOT_REASON, ScanSummary, scan_staging_once

SETTLE_SECONDS = 5


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    settings = get_settings()
    monkeypatch.setattr(settings, "ingest_staging_dir", str(tmp_path))
    monkeypatch.setattr(settings, "ingest_scan_settle_seconds", SETTLE_SECONDS)
    monkeypatch.setattr(settings, "ingest_scan_lookback_hours", 72)
    monkeypatch.setattr(settings, "ingest_scan_max_reports", 200)
    return tmp_path


def _make_report(
    root: Path,
    *,
    batch_id: str = "dc_library-20261201-130000-0001",
    valid: bool = True,
    age_seconds: int = 60,
    clean_path: Path | None = None,
    dataset: str = "access_records",
    payload_override: dict[str, Any] | None = None,
) -> Path:
    batch_dir = root / "dc_library" / dataset / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    clean = clean_path
    if clean is None:
        clean = batch_dir / "clean.csv"
        clean.write_text("person_id\n", encoding="utf-8")
    payload = {
        "batch_id": batch_id,
        "source_system": "dc_library",
        "dataset": dataset,
        "declared_count": 1,
        "received_count": 1,
        "accepted_count": 1 if valid else 0,
        "rejected_count": 0 if valid else 1,
        "valid": valid,
        "first_reason": None if valid else "STRUCTURE:card_no:缺少必需列",
        "clean_path": str(clean),
    }
    if payload_override:
        payload.update(payload_override)
    path = batch_dir / "report.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    mtime = time.time() - age_seconds
    os.utime(path, (mtime, mtime))
    return path


async def _no_queue_row(batch_id: str, **_: Any) -> int | None:
    return None


async def test_valid_report_is_enqueued(staged: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []
    rejected: list[Path] = []

    async def _enqueue(path: Path, **_: Any) -> int:
        calls.append(path)
        return 1

    async def _reject(path: Path, **_: Any) -> bool:
        rejected.append(path)
        return True

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "record_rejected_report", _reject)
    monkeypatch.setattr(scanner_module, "latest_status", _no_queue_row)
    report = _make_report(staged)

    summary = await scan_staging_once()

    assert summary == ScanSummary(scanned=1, enqueued=1)
    assert calls == [report]
    assert rejected == []


async def test_already_enqueued_report_is_skipped(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _status(batch_id: str, **_: Any) -> int | None:
        return 4  # FAILED 也不自动重跑，重试走运维接口

    async def _enqueue(path: Path, **_: Any) -> int:  # pragma: no cover - 不应被调用
        raise AssertionError("已入队批次不应重复入队")

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "latest_status", _status)
    _make_report(staged)

    summary = await scan_staging_once()

    assert summary.skipped == 1
    assert summary.enqueued == 0


async def test_invalid_report_is_recorded_as_rejected(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hints: list[str | None] = []

    async def _reject(path: Path, **kwargs: Any) -> bool:
        hints.append(kwargs.get("reason"))
        return True

    async def _enqueue(path: Path, **_: Any) -> int:  # pragma: no cover - 不应被调用
        raise AssertionError("无效报告不应入队")

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "record_rejected_report", _reject)
    _make_report(staged, valid=False)

    summary = await scan_staging_once()

    assert summary.rejected == 1
    assert hints == [None]


async def test_fresh_report_waits_for_settle_window(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _enqueue(path: Path, **_: Any) -> int:  # pragma: no cover
        raise AssertionError("静默期内不应入队")

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    _make_report(staged, age_seconds=1)

    summary = await scan_staging_once()

    assert summary.scanned == 1
    assert summary.skipped == 1
    assert summary.enqueued == 0


async def test_expired_report_is_skipped_unless_full(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    async def _enqueue(path: Path, **_: Any) -> int:
        calls.append(path)
        return 1

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "latest_status", _no_queue_row)
    _make_report(staged, age_seconds=73 * 3600)

    incremental = await scan_staging_once()
    assert incremental.skipped == 1
    assert calls == []

    full = await scan_staging_once(full=True)
    assert full.enqueued == 1
    assert len(calls) == 1


async def test_scan_respects_max_reports(staged: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "ingest_scan_max_reports", 1)
    calls: list[Path] = []

    async def _enqueue(path: Path, **_: Any) -> int:
        calls.append(path)
        return 1

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "latest_status", _no_queue_row)
    _make_report(staged, batch_id="b-1", age_seconds=120)
    _make_report(staged, batch_id="b-2", age_seconds=60)

    summary = await scan_staging_once()

    assert summary.enqueued == 1
    assert summary.truncated is True
    assert len(calls) == 1


async def test_clean_path_outside_root_is_rejected(
    staged: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "clean.csv"
    outside.write_text("person_id\n", encoding="utf-8")
    hints: list[str | None] = []

    async def _reject(path: Path, **kwargs: Any) -> bool:
        hints.append(kwargs.get("reason"))
        return True

    async def _enqueue(path: Path, **_: Any) -> int:  # pragma: no cover
        raise AssertionError("路径越界不应入队")

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "record_rejected_report", _reject)
    _make_report(staged, clean_path=outside)

    summary = await scan_staging_once()

    assert summary.rejected == 1
    assert hints == [OUT_OF_ROOT_REASON]


async def test_broken_report_is_invalid_and_isolated(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    async def _enqueue(path: Path, **_: Any) -> int:
        calls.append(path)
        return 1

    monkeypatch.setattr(scanner_module, "enqueue", _enqueue)
    monkeypatch.setattr(scanner_module, "latest_status", _no_queue_row)
    broken_dir = staged / "dc_library" / "access_records" / "broken"
    broken_dir.mkdir(parents=True)
    broken = broken_dir / "report.json"
    broken.write_text("{not json", encoding="utf-8")
    old = time.time() - 120
    os.utime(broken, (old, old))
    good = _make_report(staged)

    summary = await scan_staging_once()

    assert summary.invalid == 1
    assert summary.enqueued == 1
    assert calls == [good]


async def test_enqueue_failure_counts_invalid(
    staged: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(path: Path, **_: Any) -> int:
        raise RuntimeError("db down")

    monkeypatch.setattr(scanner_module, "enqueue", _boom)
    monkeypatch.setattr(scanner_module, "latest_status", _no_queue_row)
    _make_report(staged)

    summary = await scan_staging_once()

    assert summary.invalid == 1
    assert summary.enqueued == 0


async def test_missing_root_returns_empty(staged: Path) -> None:
    staged.rmdir()
    summary = await scan_staging_once()
    assert summary == ScanSummary()
