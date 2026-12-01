"""三方对账：声明条数 ↔ 接收条数差异率与告警判定。"""

from dataclasses import dataclass

from ingest.config import RECONCILE_DIFF_ALERT


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    declared: int
    received: int
    accepted: int
    rejected: int
    duplicated: int
    diff_ratio: float
    alert: bool


def reconcile(
    declared: int, received: int, accepted: int, rejected: int, duplicated: int
) -> ReconcileResult:
    """diff_ratio = |declared - received| / declared；declared=0 时为 0.0。"""
    diff_ratio = abs(declared - received) / declared if declared else 0.0
    return ReconcileResult(
        declared=declared,
        received=received,
        accepted=accepted,
        rejected=rejected,
        duplicated=duplicated,
        diff_ratio=diff_ratio,
        alert=diff_ratio > RECONCILE_DIFF_ALERT,
    )
