"""故障归属规则纯函数测试：只验证证据到归属的映射与阈值优先级。"""

from app.modules.diagnose.rules import (
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    DELAY_ALERT_SECONDS,
    VERDICT_DATA_QUALITY,
    VERDICT_DEVICE,
    VERDICT_INGESTION,
    VERDICT_NONE,
    VERDICT_UNKNOWN,
    GateEvidence,
    ReconcileEvidence,
    WindowEvidence,
    evaluate,
)


def _gate(status: int = 1, direction_mode: int = 3) -> GateEvidence:
    return GateEvidence(
        gate_id="LIB-MAIN",
        gate_name="图书馆正门",
        building_id="B01",
        status=status,
        direction_mode=direction_mode,
        device_id="DEV-01",
    )


def _window(
    record_count: int = 100,
    conflicts: int = 0,
    max_lag: int | None = 60,
    avg_lag: float | None = 30.0,
) -> WindowEvidence:
    return WindowEvidence(record_count, conflicts, max_lag, avg_lag)


def _reconcile(declared: int = 1000, accepted: int = 1000) -> ReconcileEvidence:
    return ReconcileEvidence(batch_count=1, declared_total=declared, accepted_total=accepted)


def test_maintenance_gate_wins_over_other_evidence() -> None:
    verdict = evaluate(
        _gate(status=3),
        _window(max_lag=DELAY_ALERT_SECONDS + 1),
        _reconcile(declared=1000, accepted=900),
    )
    assert verdict.code == VERDICT_DEVICE
    assert verdict.confidence == CONFIDENCE_HIGH


def test_disabled_gate_is_expected_even_with_delay() -> None:
    verdict = evaluate(_gate(status=2), _window(record_count=0, max_lag=99999), _reconcile())
    assert verdict.code == VERDICT_NONE
    assert verdict.confidence == CONFIDENCE_MEDIUM


def test_delay_over_threshold_is_ingestion_and_beats_missing() -> None:
    verdict = evaluate(
        _gate(status=1),
        _window(record_count=0, max_lag=DELAY_ALERT_SECONDS + 1),
        _reconcile(),
    )
    assert verdict.code == VERDICT_INGESTION
    assert verdict.confidence == CONFIDENCE_HIGH


def test_delay_at_threshold_does_not_alert() -> None:
    verdict = evaluate(_gate(), _window(max_lag=DELAY_ALERT_SECONDS), _reconcile())
    assert verdict.code == VERDICT_NONE


def test_reconcile_diff_over_half_percent_is_ingestion() -> None:
    verdict = evaluate(_gate(), _window(), _reconcile(declared=1000, accepted=994))
    assert verdict.code == VERDICT_INGESTION
    assert verdict.confidence == CONFIDENCE_HIGH


def test_reconcile_diff_at_half_percent_does_not_alert() -> None:
    verdict = evaluate(_gate(), _window(), _reconcile(declared=1000, accepted=995))
    assert verdict.code == VERDICT_NONE


def test_missing_records_without_other_evidence_is_unknown() -> None:
    verdict = evaluate(
        _gate(),
        _window(record_count=0, max_lag=None, avg_lag=None),
        ReconcileEvidence(batch_count=0, declared_total=0, accepted_total=0),
    )
    assert verdict.code == VERDICT_UNKNOWN
    assert verdict.confidence == CONFIDENCE_LOW


def test_direction_conflict_is_data_quality() -> None:
    verdict = evaluate(_gate(direction_mode=1), _window(conflicts=7), _reconcile())
    assert verdict.code == VERDICT_DATA_QUALITY
    assert verdict.confidence == CONFIDENCE_MEDIUM


def test_clean_window_is_none() -> None:
    verdict = evaluate(_gate(), _window(), _reconcile())
    assert verdict.code == VERDICT_NONE
    assert any("门点状态" in line for line in verdict.evidence)
