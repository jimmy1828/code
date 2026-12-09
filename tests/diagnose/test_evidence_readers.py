"""诊断证据读取单测：access/ops 只读聚合与 main 注入适配器，不依赖真实数据库。"""

from datetime import datetime
from decimal import Decimal
from typing import Any

import app.main as main_module
from app.modules.access.service import (
    GateDiagnostic,
    GateWindowStat,
    get_gate_diagnostic,
    get_gate_window_stat,
)
from app.modules.ops.service import ReconcileStat, list_reconcile_stats

START = datetime(2026, 12, 1, 0, 0, 0)
END = datetime(2026, 12, 2, 0, 0, 0)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.statements: list[str] = []
        self.params: list[Any] = []

    async def execute(self, stmt: object, params: Any = None) -> _Result:
        self.statements.append(str(stmt))
        self.params.append(params)
        return _Result(self.rows)


async def test_get_gate_diagnostic_maps_row() -> None:
    session = _Session([("LIB-MAIN", "图书馆正门", "B01", 3, 1, None)])
    snapshot = await get_gate_diagnostic(session, "LIB-MAIN")  # type: ignore[arg-type]

    assert snapshot == GateDiagnostic("LIB-MAIN", "图书馆正门", "B01", 3, 1, None)
    assert "FROM access_points WHERE gate_id" in session.statements[0]
    assert session.params[0] == {"gate_id": "LIB-MAIN"}


async def test_get_gate_diagnostic_returns_none_when_missing() -> None:
    snapshot = await get_gate_diagnostic(_Session([]), "LIB-MAIN")  # type: ignore[arg-type]
    assert snapshot is None


async def test_get_gate_window_stat_maps_aggregates() -> None:
    session = _Session([(10, 2, 3600, Decimal("1200.5"))])
    stat = await get_gate_window_stat(  # type: ignore[arg-type]
        session, "LIB-MAIN", START, END
    )

    assert stat == GateWindowStat(10, 2, 3600, 1200.5)
    assert "TIMESTAMPDIFF" in session.statements[0]
    assert session.params[0] == {"gate_id": "LIB-MAIN", "start": START, "end": END}


async def test_get_gate_window_stat_handles_empty_samples() -> None:
    stat = await get_gate_window_stat(_Session([(0, 0, None, None)]), "LIB-MAIN", START, END)  # type: ignore[arg-type]
    assert stat == GateWindowStat(0, 0, None, None)


async def test_list_reconcile_stats_maps_batches() -> None:
    session = _Session([("b1", "dc_library", 1000, 990), ("b2", "dc_door", 200, 200)])
    stats = await list_reconcile_stats(  # type: ignore[arg-type]
        session, start=START, end=END
    )

    assert stats == [
        ReconcileStat("b1", "dc_library", 1000, 990),
        ReconcileStat("b2", "dc_door", 200, 200),
    ]
    assert "FROM ingest_batch" in session.statements[0]
    assert "started_at" in session.statements[0]


async def test_read_gate_evidence_maps_snapshot(monkeypatch: Any) -> None:
    async def fake_reader(session: Any, gate_id: str) -> GateDiagnostic:
        return GateDiagnostic("LIB-MAIN", "图书馆正门", "B01", 1, 3, "DEV-01")

    monkeypatch.setattr(main_module, "get_gate_diagnostic", fake_reader)
    evidence = await main_module.read_gate_evidence(object(), "LIB-MAIN")  # type: ignore[arg-type]

    assert evidence is not None
    assert evidence.gate_id == "LIB-MAIN"
    assert evidence.status == 1
    assert evidence.direction_mode == 3


async def test_read_gate_evidence_returns_none(monkeypatch: Any) -> None:
    async def fake_reader(session: Any, gate_id: str) -> None:
        return None

    monkeypatch.setattr(main_module, "get_gate_diagnostic", fake_reader)
    assert await main_module.read_gate_evidence(object(), "NOPE") is None  # type: ignore[arg-type]


async def test_read_window_evidence_maps_stat(monkeypatch: Any) -> None:
    async def fake_reader(
        session: Any, gate_id: str, start: datetime, end: datetime
    ) -> GateWindowStat:
        return GateWindowStat(100, 3, 300, 120.5)

    monkeypatch.setattr(main_module, "get_gate_window_stat", fake_reader)
    evidence = await main_module.read_window_evidence(object(), "LIB-MAIN", START, END)  # type: ignore[arg-type]

    assert evidence.record_count == 100
    assert evidence.direction_conflict_count == 3
    assert evidence.max_ingest_lag_seconds == 300
    assert evidence.avg_ingest_lag_seconds == 120.5


async def test_read_reconcile_evidence_sums_counts(monkeypatch: Any) -> None:
    async def fake_reader(session: Any, start: datetime, end: datetime) -> list[ReconcileStat]:
        return [
            ReconcileStat("b1", "dc_library", 1000, 990),
            ReconcileStat("b2", "dc_door", 200, 200),
        ]

    monkeypatch.setattr(main_module, "list_reconcile_stats", fake_reader)
    evidence = await main_module.read_reconcile_evidence(object(), START, END)  # type: ignore[arg-type]

    assert evidence.batch_count == 2
    assert evidence.declared_total == 1200
    assert evidence.accepted_total == 1190
    assert evidence.diff == 10


async def test_read_reconcile_evidence_empty_window(monkeypatch: Any) -> None:
    async def fake_reader(session: Any, start: datetime, end: datetime) -> list[ReconcileStat]:
        return []

    monkeypatch.setattr(main_module, "list_reconcile_stats", fake_reader)
    evidence = await main_module.read_reconcile_evidence(object(), START, END)  # type: ignore[arg-type]

    assert evidence.batch_count == 0
    assert evidence.diff_ratio == 0.0
    assert evidence.alert is False
