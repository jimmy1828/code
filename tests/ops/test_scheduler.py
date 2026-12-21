"""调度装配单测：任务注册、月份计算、轮询失败不外抛。"""

from datetime import date
from typing import Any

import pytest

from app.modules.ops import scheduler as scheduler_module
from app.modules.ops.queue import QueueResult
from app.modules.ops.scanner import ScanSummary
from app.modules.ops.scheduler import (
    JOB_PARTITION,
    JOB_QUEUE,
    JOB_SCAN,
    _upcoming_months,
    build_scheduler,
    poll_ingest_queue,
    scan_staging_job,
)


def test_scheduler_registers_three_jobs() -> None:
    scheduler = build_scheduler()
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert job_ids == {JOB_QUEUE, JOB_PARTITION, JOB_SCAN}


def test_scheduler_skips_scan_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = scheduler_module.get_settings()
    monkeypatch.setattr(settings, "ingest_scan_enabled", False)
    scheduler = build_scheduler()
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert job_ids == {JOB_QUEUE, JOB_PARTITION}


async def test_scan_job_swallows_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(**_: Any) -> ScanSummary:
        raise RuntimeError("staging unavailable")

    monkeypatch.setattr(scheduler_module, "scan_staging_once", _boom)
    await scan_staging_job()


async def test_scan_job_logs_invalid(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _fake(**_: Any) -> ScanSummary:
        return ScanSummary(scanned=2, enqueued=1, invalid=1)

    monkeypatch.setattr(scheduler_module, "scan_staging_once", _fake)
    with caplog.at_level("WARNING", logger="gams.ops"):
        await scan_staging_job()
    assert "invalid=1" in caplog.text


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 12, 2), [(2026, 12), (2027, 1)]),
        (date(2026, 1, 31), [(2026, 1), (2026, 2)]),
        (date(2026, 11, 30), [(2026, 11), (2026, 12)]),
    ],
)
def test_upcoming_months_crosses_year(today: date, expected: list[tuple[int, int]]) -> None:
    assert _upcoming_months(today) == expected


async def test_poll_swallows_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(**_: Any) -> list[QueueResult]:
        raise RuntimeError("db down")

    monkeypatch.setattr(scheduler_module, "process_pending", _boom)
    await poll_ingest_queue()


async def test_poll_logs_failed_batches(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _fake(**_: Any) -> list[QueueResult]:
        return [QueueResult(1, "batch-x", 4, 3, None, "RuntimeError: boom")]

    monkeypatch.setattr(scheduler_module, "process_pending", _fake)
    with caplog.at_level("WARNING", logger="gams.ops"):
        await poll_ingest_queue()
    assert "batch-x" in caplog.text


async def test_ensure_partitions_swallows_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> Any:
        raise RuntimeError("no db")

    monkeypatch.setattr(scheduler_module, "get_ddl_session_factory", _boom)
    await scheduler_module.ensure_upcoming_partitions()


async def test_ensure_partitions_uses_ddl_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """分区 DDL 必须走迁移账号（gams_app 仅有 DML），且启动即会执行一次。"""
    executed: list[str] = []

    class _Session:
        async def scalar(self, stmt: Any, params: Any = None) -> int:
            return 0

        async def execute(self, stmt: Any, params: Any = None) -> None:
            executed.append(str(stmt))

        async def commit(self) -> None:
            pass

    class _Factory:
        def __call__(self) -> Any:
            session = _Session()

            class _Ctx:
                async def __aenter__(self) -> _Session:
                    return session

                async def __aexit__(self, *exc: object) -> bool:
                    return False

            return _Ctx()

    monkeypatch.setattr(scheduler_module, "get_ddl_session_factory", lambda: _Factory())
    await scheduler_module.ensure_upcoming_partitions()

    assert len(executed) == 2
    assert all("REORGANIZE PARTITION pmax" in sql for sql in executed)

    scheduler = build_scheduler()
    assert scheduler.get_job(JOB_PARTITION) is not None
    assert scheduler.get_job(JOB_PARTITION).next_run_time is not None
