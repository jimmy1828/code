"""结构校验：必填列、必填字段、字段长度、单批行数上限。"""

from collections.abc import Mapping, Sequence

from ingest.adapters.base import CONTRACT_FIELDS, REQUIRED_CONTRACT_FIELDS, Adapter
from ingest.config import MAX_ROWS
from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation

FIELD_MAX_LENGTH: dict[str, int] = {
    "person_id": 32,
    "gate_id": 32,
    "batch_id": 64,
    "source_system": 32,
    "raw_row_id": 64,
    "device_id": 32,
}


def validate_structure(
    rows: Sequence[Mapping[str, str | None]],
    adapter: Adapter,
    declared_count: int,
) -> list[RuleViolation]:
    """结构校验（针对映射后的契约行）；返回空列表表示通过。

    源文件必需列（adapter.required_columns）由 pipeline 在映射前检查。
    """
    del declared_count  # 条数与声明一致性由 consistency 校验负责
    violations: list[RuleViolation] = []

    if len(rows) > MAX_ROWS:
        violations.append(
            RuleViolation(ValidationCategory.STRUCTURE, None, None, f"行数超过单批上限 {MAX_ROWS}")
        )

    if rows:
        present = set(rows[0].keys())
        # 源文件必需列（adapter.required_columns）由 pipeline 在映射前检查；
        # 此处检查契约行本身：11 列齐全、无契约外字段。
        for field in CONTRACT_FIELDS:
            if field not in present:
                violations.append(
                    RuleViolation(ValidationCategory.STRUCTURE, None, field, "契约字段缺失")
                )
        for column in sorted(present - set(CONTRACT_FIELDS)):
            violations.append(
                RuleViolation(ValidationCategory.STRUCTURE, None, column, "契约外多余字段")
            )

    for index, row in enumerate(rows, start=1):
        for field in REQUIRED_CONTRACT_FIELDS:
            value = row.get(field)
            if value is None or value == "":
                violations.append(
                    RuleViolation(ValidationCategory.STRUCTURE, index, field, "必填字段为空")
                )
        for field, limit in FIELD_MAX_LENGTH.items():
            value = row.get(field)
            if value is not None and len(value) > limit:
                violations.append(
                    RuleViolation(
                        ValidationCategory.STRUCTURE,
                        index,
                        field,
                        f"字段长度超过 {limit}",
                    )
                )

    return violations
