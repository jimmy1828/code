"""故障归属判定规则：纯函数，只消费证据，不访问数据库。

证据口径来自契约，阈值不得在路由层另设：
- 门点状态：`access_points.status` 3 维修中（contracts/dataset_access_points.md §4）
- 缺失：窗口内通行流水条数为 0（mapping_source_systems.md B3）
- 时延：`max(ingest_at - access_time)`，阈值 45 分钟（dataset_access_records.md §9）
- 对账差：声明条数 vs 入库条数，阈值 0.5%（dataset_access_records.md §9）
- 方向冲突：流水 `direction` 与 `access_points.direction_mode` 不一致（TBD-AP-04）
"""

from dataclasses import dataclass

GATE_STATUS_DISABLED = 2
GATE_STATUS_MAINTENANCE = 3

GATE_STATUS_TEXT: dict[int, str] = {1: "启用", 2: "停用", 3: "维修中"}
DIRECTION_MODE_TEXT: dict[int, str] = {1: "单向进", 2: "单向出", 3: "双向"}

# 契约冻结阈值：lag_minutes > 45 告警；三方对账差异 > 0.5% 告警
DELAY_ALERT_SECONDS = 45 * 60
RECONCILE_ALERT_RATIO = 0.005

VERDICT_DEVICE = "device"
VERDICT_INGESTION = "ingestion"
VERDICT_DATA_QUALITY = "data_quality"
VERDICT_NONE = "none"
VERDICT_UNKNOWN = "unknown"

VERDICT_TEXT: dict[str, str] = {
    VERDICT_DEVICE: "设备/门点故障",
    VERDICT_INGESTION: "接入链路故障",
    VERDICT_DATA_QUALITY: "数据质量问题",
    VERDICT_NONE: "未发现异常",
    VERDICT_UNKNOWN: "证据不足",
}

CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"


@dataclass(frozen=True, slots=True)
class GateEvidence:
    gate_id: str
    gate_name: str
    building_id: str
    status: int
    direction_mode: int
    device_id: str | None


@dataclass(frozen=True, slots=True)
class WindowEvidence:
    record_count: int
    direction_conflict_count: int
    max_ingest_lag_seconds: int | None
    avg_ingest_lag_seconds: float | None


@dataclass(frozen=True, slots=True)
class ReconcileEvidence:
    batch_count: int
    declared_total: int
    accepted_total: int

    @property
    def diff(self) -> int:
        return abs(self.declared_total - self.accepted_total)

    @property
    def diff_ratio(self) -> float:
        if self.declared_total <= 0:
            return 0.0
        return self.diff / self.declared_total

    @property
    def alert(self) -> bool:
        return self.diff_ratio > RECONCILE_ALERT_RATIO


@dataclass(frozen=True, slots=True)
class Verdict:
    code: str
    text: str
    confidence: str
    evidence: tuple[str, ...]


def _evidence_lines(
    gate: GateEvidence, window: WindowEvidence, reconcile: ReconcileEvidence
) -> list[str]:
    lines = [f"门点状态：{GATE_STATUS_TEXT.get(gate.status, '未知')}"]
    lines.append(
        f"窗口内通行流水：{window.record_count} 条，方向冲突 {window.direction_conflict_count} 条"
    )
    if window.max_ingest_lag_seconds is None:
        lines.append("窗口内无入库时延样本")
    else:
        lines.append(f"最大入库时延：{window.max_ingest_lag_seconds // 60} 分钟（阈值 45 分钟）")
    if reconcile.batch_count == 0:
        lines.append("窗口内无接入批次，无法对账")
    else:
        lines.append(
            f"接入对账差异：{reconcile.diff_ratio:.4%}（阈值 0.50%，"
            f"声明 {reconcile.declared_total} / 入库 {reconcile.accepted_total}）"
        )
    return lines


def evaluate(gate: GateEvidence, window: WindowEvidence, reconcile: ReconcileEvidence) -> Verdict:
    """按证据优先级给出归属；优先级：门点状态 → 时延 → 对账差 → 缺失 → 方向冲突。"""
    evidence = tuple(_evidence_lines(gate, window, reconcile))

    if gate.status == GATE_STATUS_MAINTENANCE:
        return Verdict(
            VERDICT_DEVICE,
            "门点处于维修中，判定为设备/门点故障",
            CONFIDENCE_HIGH,
            evidence,
        )
    if gate.status == GATE_STATUS_DISABLED:
        return Verdict(
            VERDICT_NONE,
            "门点已停用，不再产生新流水属预期",
            CONFIDENCE_MEDIUM,
            evidence,
        )
    if (
        window.max_ingest_lag_seconds is not None
        and window.max_ingest_lag_seconds > DELAY_ALERT_SECONDS
    ):
        return Verdict(
            VERDICT_INGESTION,
            "入库时延超过 45 分钟，判定为接入链路故障",
            CONFIDENCE_HIGH,
            evidence,
        )
    if reconcile.alert:
        return Verdict(
            VERDICT_INGESTION,
            "接入对账差异超过 0.5%，判定为接入数据不完整",
            CONFIDENCE_HIGH,
            evidence,
        )
    if window.record_count == 0:
        return Verdict(
            VERDICT_UNKNOWN,
            "门点启用但窗口内无流水，无法区分无人通行、设备离线或上游漏传",
            CONFIDENCE_LOW,
            evidence,
        )
    if window.direction_conflict_count > 0:
        return Verdict(
            VERDICT_DATA_QUALITY,
            "窗口内存在方向与门点台账冲突的流水，判定为数据质量问题",
            CONFIDENCE_MEDIUM,
            evidence,
        )
    return Verdict(VERDICT_NONE, "未发现异常证据", CONFIDENCE_LOW, evidence)
