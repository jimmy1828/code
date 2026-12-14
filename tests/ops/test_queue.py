"""入库队列单测：入队幂等、领取、成功/拒收/重试路径（apply_report 以桩替代）。"""

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.errors import IngestRejectedError
from app.modules.ops import queue as queue_module
from app.modules.ops.queue import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SUCCESS,
    enqueue,
    latest_status,
    process_next,
    process_pending,
    recover_stale_processing,
)
from app.modules.ops.service import ApplyResult


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _RowCount:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _Session:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def execute(self, stmt: Any, params: Any = None) -> _Rows:
        sql = str(stmt)
        if "SELECT queue_id, status FROM ingest_queue" in sql:
            return _Rows(self.state["latest"])
        if "SELECT queue_id, batch_id, staging_path, retry_count" in sql:
            rows = self.state["claims"]
            return _Rows([rows.pop(0)] if rows else [])
        if "retry_count = retry_count + 1" in sql:
            self.state["resets"].append(dict(params))
            return _Rows([])
        if "updated_at < :cutoff" in sql:
            self.state["recovered"].append(dict(params))
            return _RowCount(2)
        if "SET status = :status" in sql:
            self.state["finishes"].append(dict(params))
            return _Rows([])
        if "SET status = :processing" in sql:
            self.state["claimed"].append(dict(params))
            return _Rows([])
        raise AssertionError(f"unexpected sql: {sql}")

    def add(self, obj: Any) -> None:
        obj.queue_id = 7
        self.state["added"].append(obj)

    async def commit(self) -> None:
        self.state["commits"] += 1

    async def scalar(self, stmt: Any, params: Any = None) -> int:
        return 0


def _factory(state: dict[str, Any]) -> Any:
    class _Ctx:
        async def __aenter__(self) -> _Session:
            return _Session(state)

        async def __aexit__(self, *exc: object) -> bool:
            return False

    return lambda: _Ctx()


def _state(**kwargs: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "latest": [],
        "claims": [],
        "resets": [],
        "finishes": [],
        "claimed": [],
        "added": [],
        "commits": 0,
        "recovered": [],
        "rolled_back": False,
    }
    state.update(kwargs)
    return state


def _write_report(tmp_path: Path, *, batch_id: str = "dc_library-20261201-130000-0005") -> Path:
    clean = tmp_path / "clean.csv"
    clean.write_text(
        "person_id,gate_id,access_time,direction,auth_type,result,device_id,batch_id,"
        "source_system,ingest_at,raw_row_id\n",
        encoding="utf-8",
    )
    payload = {
        "batch_id": batch_id,
        "source_system": "dc_library",
        "dataset": "access_records",
        "declared_count": 0,
        "received_count": 0,
        "accepted_count": 0,
        "rejected_count": 0,
        "valid": True,
        "first_reason": None,
        "clean_path": str(clean),
    }
    path = tmp_path / "report.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


async def test_enqueue_creates_pending_row(tmp_path: Path) -> None:
    state = _state()
    queue_id = await enqueue(_write_report(tmp_path), session_factory=_factory(state))

    assert queue_id == 7
    row = state["added"][0]
    assert row.status == STATUS_PENDING
    assert row.retry_count == 0
    assert row.staging_path == str(tmp_path)
    assert state["commits"] == 1


async def test_enqueue_is_idempotent_for_active_batch(tmp_path: Path) -> None:
    state = _state(latest=[(5, STATUS_SUCCESS)])
    queue_id = await enqueue(_write_report(tmp_path), session_factory=_factory(state))

    assert queue_id == 5
    assert state["added"] == []


async def test_enqueue_resets_failed_row(tmp_path: Path) -> None:
    state = _state(latest=[(5, STATUS_FAILED)])
    queue_id = await enqueue(_write_report(tmp_path), session_factory=_factory(state))

    assert queue_id == 5
    assert state["added"] == []
    assert state["resets"][0]["pending"] == STATUS_PENDING


async def test_process_next_returns_none_on_empty_queue() -> None:
    result = await process_next(session_factory=_factory(_state()))
    assert result is None


async def test_process_next_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = _state(claims=[(11, "batch-a", str(tmp_path), 0)])
    applied = ApplyResult("batch-a", 3, 0, False)

    async def _fake_apply(path: Path, **_: Any) -> ApplyResult:
        assert path == tmp_path / "report.json"
        return applied

    monkeypatch.setattr(queue_module, "apply_report", _fake_apply)
    result = await process_next(session_factory=_factory(state))

    assert result is not None
    assert result.status == STATUS_SUCCESS
    assert result.applied == applied
    assert state["finishes"][0]["status"] == STATUS_SUCCESS
    assert state["claimed"][0]["processing"] == 2


async def test_process_next_rejected_is_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state(claims=[(12, "batch-b", str(tmp_path), 1)])

    async def _fake_apply(path: Path, **_: Any) -> ApplyResult:
        raise IngestRejectedError("脏批次")

    monkeypatch.setattr(queue_module, "apply_report", _fake_apply)
    result = await process_next(session_factory=_factory(state))

    assert result is not None
    assert result.status == STATUS_FAILED
    assert result.retry_count == 1
    assert state["finishes"][0]["status"] == STATUS_FAILED


async def test_process_next_transient_error_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state(claims=[(13, "batch-c", str(tmp_path), 0)])

    async def _fake_apply(path: Path, **_: Any) -> ApplyResult:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(queue_module, "apply_report", _fake_apply)
    result = await process_next(session_factory=_factory(state), max_retry=3)

    assert result is not None
    assert result.status == STATUS_PENDING
    assert result.retry_count == 1
    assert "RuntimeError" in (result.error or "")


async def test_process_next_transient_error_exhausted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state(claims=[(14, "batch-d", str(tmp_path), 2)])

    async def _fake_apply(path: Path, **_: Any) -> ApplyResult:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(queue_module, "apply_report", _fake_apply)
    result = await process_next(session_factory=_factory(state), max_retry=3)

    assert result is not None
    assert result.status == STATUS_FAILED
    assert result.retry_count == 3


async def test_process_pending_stops_when_queue_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state(claims=[(15, "batch-e", str(tmp_path), 0)])

    async def _fake_apply(path: Path, **_: Any) -> ApplyResult:
        return ApplyResult("batch-e", 1, 0, False)

    monkeypatch.setattr(queue_module, "apply_report", _fake_apply)
    results = await process_pending(limit=5, session_factory=_factory(state))

    assert len(results) == 1
    assert results[0].status == STATUS_SUCCESS


async def test_enqueue_survives_unique_conflict(tmp_path: Path) -> None:
    """并发插入撞唯一约束时回滚并返回既有 queue_id，不重复入队。"""
    state = _state()

    class _ConflictSession(_Session):
        def __init__(self) -> None:
            super().__init__(state)
            self.conflicted = False

        async def commit(self) -> None:
            if not self.conflicted:
                self.conflicted = True
                # 另一实例先插入成功：fallback 查询应能看到它
                state["latest"] = [(9, STATUS_PENDING)]
                raise IntegrityError("INSERT ingest_queue", {}, Exception("duplicate"))
            await super().commit()

        async def rollback(self) -> None:
            state["rolled_back"] = True

    class _Ctx:
        async def __aenter__(self) -> _ConflictSession:
            return _ConflictSession()

        async def __aexit__(self, *exc: object) -> bool:
            return False

    queue_id = await enqueue(_write_report(tmp_path), session_factory=lambda: _Ctx())

    assert queue_id == 9
    assert state["rolled_back"] is True


async def test_recover_stale_processing_resets_rows() -> None:
    state = _state()
    recovered = await recover_stale_processing(stale_minutes=30, session_factory=_factory(state))

    assert recovered == 2
    assert state["recovered"][0]["pending"] == STATUS_PENDING
    assert state["recovered"][0]["processing"] == 2


async def test_latest_status_none_when_absent() -> None:
    assert await latest_status("batch-x", session_factory=_factory(_state())) is None


async def test_latest_status_returns_existing_status() -> None:
    state = _state(latest=[(3, STATUS_FAILED)])
    assert await latest_status("batch-x", session_factory=_factory(state)) == STATUS_FAILED


def test_exception_brief_keeps_only_type() -> None:
    """异常摘要只保留类型：驱动异常的 parameters 里就是通行明细，禁止落库。"""
    exc = RuntimeError(
        "INSERT INTO access_records failed "
        "[parameters: ('p-0001', 3, '2026-12-14 08:00:00', 'IN')]"
    )
    assert queue_module._brief(exc) == "RuntimeError"
