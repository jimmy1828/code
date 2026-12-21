"""写库侧单测：用假 Session 验证报告解析、幂等与重复计数，不依赖真实 MySQL。"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import IngestRejectedError, InvalidParamError
from app.modules.ops import service as service_module
from app.modules.ops.service import (
    STATUS_DONE,
    STATUS_REJECTED,
    apply_report,
    record_rejected_report,
)


class _Result:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _Session:
    def __init__(
        self,
        *,
        existing: Any = None,
        existing_keys: list[tuple[str, datetime]] | None = None,
    ) -> None:
        self.existing = existing
        self.existing_keys = list(existing_keys or [])
        self.chunks: list[list[dict[str, Any]]] = []
        self.selects: list[dict[str, Any]] = []
        self.added: list[Any] = []
        self.committed = False
        self.rolled_back = False

    async def get(self, model: Any, pk: str) -> Any:
        return self.existing

    def add(self, obj: Any) -> None:
        if self.existing is None:
            self.existing = obj
        self.added.append(obj)

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        if isinstance(params, list):
            self.chunks.append(params)
            return _Result(len(params))
        assert isinstance(params, dict)
        self.selects.append(params)
        return self.existing_keys

    async def scalar(self, stmt: Any, params: Any = None) -> int:
        # 分区已存在，跳过 REORGANIZE DDL
        return 1

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


def _factory(session: _Session) -> Any:
    class _Ctx:
        async def __aenter__(self) -> _Session:
            return session

        async def __aexit__(self, *exc: object) -> bool:
            return False

    return lambda: _Ctx()


def _write_batch(
    tmp_path: Path,
    *,
    rows: int = 2,
    accepted_count: int | None = None,
    valid: bool = True,
    dataset: str = "access_records",
) -> Path:
    clean = tmp_path / "clean.csv"
    header = (
        "person_id,gate_id,access_time,direction,auth_type,result,device_id,"
        "batch_id,source_system,ingest_at,raw_row_id"
    )
    lines = [header]
    for index in range(rows):
        lines.append(
            f"2023010101,LIB-MAIN,2026-11-16 08:0{index}:00.000,1,1,0,,"
            f"dc_library-20261116-0800-0001,dc_library,2026-11-16 08:10:00.000,{index + 1}"
        )
    clean.write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = {
        "batch_id": "dc_library-20261116-0800-0001",
        "source_system": "dc_library",
        "dataset": dataset,
        "declared_count": rows,
        "received_count": rows,
        "accepted_count": rows if accepted_count is None else accepted_count,
        "rejected_count": 0,
        "valid": valid,
        "first_reason": None if valid else "CONSISTENCY:raw_row_id:重复",
        "clean_path": str(clean),
        "staging_path": str(tmp_path),
    }
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return path


async def test_apply_writes_rows_and_completes_batch(tmp_path: Path) -> None:
    session = _Session()
    report_path = _write_batch(tmp_path)

    result = await apply_report(report_path, session_factory=_factory(session))

    assert result.inserted_count == 2
    assert result.duplicated_count == 0
    assert result.skipped is False
    assert session.committed is True
    assert session.existing.status == STATUS_DONE
    assert session.existing.finished_at is not None
    params = session.chunks[0][0]
    assert params["gate_id"] == "LIB-MAIN"
    assert params["direction"] == 1
    assert isinstance(params["access_time"], datetime)
    assert params["ingest_at"] == session.chunks[0][1]["ingest_at"]


async def test_duplicate_rows_are_counted_not_failed(tmp_path: Path) -> None:
    session = _Session(
        existing_keys=[
            ("1", datetime(2026, 11, 16, 8, 0, 0)),
            ("2", datetime(2026, 11, 16, 8, 1, 0)),
        ]
    )
    report_path = _write_batch(tmp_path)

    result = await apply_report(report_path, session_factory=_factory(session))

    assert result.inserted_count == 0
    assert result.duplicated_count == 2
    assert session.existing.status == STATUS_DONE
    assert session.selects[0]["source_system"] == "dc_library"


async def test_rejected_report_is_refused(tmp_path: Path) -> None:
    session = _Session()
    report_path = _write_batch(tmp_path, valid=False)

    with pytest.raises(IngestRejectedError):
        await apply_report(report_path, session_factory=_factory(session))

    assert session.chunks == []


async def test_unknown_dataset_is_refused(tmp_path: Path) -> None:
    session = _Session()
    report_path = _write_batch(tmp_path, dataset="persons")

    with pytest.raises(InvalidParamError):
        await apply_report(report_path, session_factory=_factory(session))


async def test_completed_batch_is_skipped(tmp_path: Path) -> None:
    class _Done:
        status = STATUS_DONE

    session = _Session(existing=_Done())
    report_path = _write_batch(tmp_path)

    result = await apply_report(report_path, session_factory=_factory(session))

    assert result.skipped is True
    assert result.inserted_count == 0
    assert session.chunks == []


async def test_clean_rows_must_match_accepted_count(tmp_path: Path) -> None:
    session = _Session()
    report_path = _write_batch(tmp_path, rows=2, accepted_count=3)

    with pytest.raises(IngestRejectedError):
        await apply_report(report_path, session_factory=_factory(session))


async def test_record_rejected_creates_batch(tmp_path: Path) -> None:
    session = _Session()
    report_path = _write_batch(tmp_path, valid=False)

    recorded = await record_rejected_report(report_path, session_factory=_factory(session))

    assert recorded is True
    assert session.committed is True
    batch = session.added[0]
    assert batch.status == STATUS_REJECTED
    assert batch.reject_reason == "CONSISTENCY:raw_row_id:重复"
    assert batch.finished_at is not None


async def test_record_rejected_reason_is_capped(tmp_path: Path) -> None:
    session = _Session()
    report_path = _write_batch(tmp_path, valid=False)

    await record_rejected_report(report_path, session_factory=_factory(session), reason="x" * 900)

    assert len(session.added[0].reject_reason) == 512


async def test_record_rejected_never_downgrades_done_batch(tmp_path: Path) -> None:
    class _Done:
        def __init__(self) -> None:
            self.status = STATUS_DONE
            self.reject_reason = None

    session = _Session(existing=_Done())
    report_path = _write_batch(tmp_path, valid=False)

    recorded = await record_rejected_report(report_path, session_factory=_factory(session))

    assert recorded is False
    assert session.existing.status == STATUS_DONE
    assert session.existing.reject_reason is None
    assert session.committed is False


async def test_record_rejected_ignores_malformed_report(tmp_path: Path) -> None:
    session = _Session()
    path = tmp_path / "report.json"
    path.write_text("{not json", encoding="utf-8")

    assert await record_rejected_report(path, session_factory=_factory(session)) is False
    assert session.committed is False


async def test_missing_partition_is_created_with_ddl_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Session()
    created: list[tuple[int, int]] = []

    async def _missing(stmt: Any, params: Any = None) -> int:
        return 0

    async def _ensure(year: int, month: int) -> bool:
        created.append((year, month))
        return True

    monkeypatch.setattr(session, "scalar", _missing)
    monkeypatch.setattr(service_module, "ensure_month_partition_ddl", _ensure)
    report_path = _write_batch(tmp_path)

    result = await apply_report(report_path, session_factory=_factory(session))

    assert result.inserted_count == 2
    assert created == [(2026, 11)]
