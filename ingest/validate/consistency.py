"""一致性校验：批内 raw_row_id 不重复、条数与声明一致。"""

from collections.abc import Mapping, Sequence

from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation


def validate_consistency(
    rows: Sequence[Mapping[str, str | None]], declared_count: int
) -> list[RuleViolation]:
    """一致性校验；返回空列表表示通过。"""
    violations: list[RuleViolation] = []

    first_seen: dict[str, int] = {}
    for index, row in enumerate(rows, start=1):
        raw_row_id = row.get("raw_row_id")
        if raw_row_id is None:
            continue
        if raw_row_id in first_seen:
            violations.append(
                RuleViolation(
                    ValidationCategory.CONSISTENCY,
                    index,
                    "raw_row_id",
                    f"批内 raw_row_id 重复（首次出现于第 {first_seen[raw_row_id]} 行）",
                )
            )
        else:
            first_seen[raw_row_id] = index

    if declared_count > 0 and len(rows) != declared_count:
        violations.append(
            RuleViolation(
                ValidationCategory.CONSISTENCY,
                None,
                None,
                f"实际条数 {len(rows)} 与声明条数 {declared_count} 不一致",
            )
        )

    return violations
