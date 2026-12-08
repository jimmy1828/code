"""人员全量对账：申报条数 ↔ 库内条数差异率与告警判定（纯函数，不触库）。

契约 `contracts/dataset_persons.md` §7：提供方每日 02:00 推送全量快照，
差异率 = |申报 − 入库| / 申报，超过 0.5% 告警。对账只比对条数，
不读取、不回显任何人员字段。
"""

import csv
import io
from dataclasses import dataclass

from app.core.errors import InvalidParamError
from app.modules.person.import_csv import MAX_IMPORT_BYTES

# 契约 §7 冻结阈值：差异率超过 0.5% 告警
RECONCILE_THRESHOLD = 0.005


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    declared_rows: int
    db_rows: int
    diff: int
    diff_ratio: float

    @property
    def threshold(self) -> float:
        return RECONCILE_THRESHOLD

    @property
    def alert(self) -> bool:
        return self.diff_ratio > RECONCILE_THRESHOLD

    def to_dict(self) -> dict[str, object]:
        return {
            "declared_rows": self.declared_rows,
            "db_rows": self.db_rows,
            "diff": self.diff,
            "diff_ratio": round(self.diff_ratio, 6),
            "threshold": self.threshold,
            "alert": self.alert,
        }


def count_person_rows(content: bytes) -> int:
    """统计全量快照的数据行数（表头不计，空行不计）；文件级错误即拒绝。"""
    if len(content) > MAX_IMPORT_BYTES:
        raise InvalidParamError(f"文件超过 {MAX_IMPORT_BYTES // (1024 * 1024)} MB 上限")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidParamError("文件必须为 UTF-8 编码") from exc

    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        next(reader)
    except StopIteration as exc:
        raise InvalidParamError("文件为空") from exc

    count = sum(1 for cells in reader if any(cell.strip() for cell in cells))
    if count == 0:
        raise InvalidParamError("文件中没有有效数据行")
    return count


def reconcile_counts(declared_rows: int, db_rows: int) -> ReconcileResult:
    """按契约 §2.8 计算差异率；申报为 0 时库内有数据视为 100% 差异。"""
    diff = abs(declared_rows - db_rows)
    if declared_rows == 0:
        ratio = 0.0 if db_rows == 0 else 1.0
    else:
        ratio = diff / declared_rows
    return ReconcileResult(
        declared_rows=declared_rows, db_rows=db_rows, diff=diff, diff_ratio=ratio
    )
