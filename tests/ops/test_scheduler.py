"""调度装配单测：任务注册、月份计算、轮询失败不外抛。"""

from datetime import date
from typing import Any

import pytest

from app.modules.ops import scheduler as scheduler_module
from app.modules.ops.queue import QueueResult
from app.modules.ops.scheduler import (
    JOB_PARTITION,
    JOB_QUEUE,
    _upcoming_months,
    build_scheduler,
    poll_ingest_queue,
)


def test_scheduler_registers_two_jobs() -> None:
    scheduler = build_scheduler()
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert job_ids == {JOB_QUEUE, JOB_PARTITION}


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

    monkeypatch.setattr(scheduler_module, "get_session_factory", _boom)
    await scheduler_module.ensure_upcoming_partitions()
