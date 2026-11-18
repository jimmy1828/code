"""校验规则定义。规则内容以 contracts/ 中的字段约束与枚举全表为准。"""

from dataclasses import dataclass

from ingest.validate import ValidationCategory


@dataclass(frozen=True, slots=True)
class RuleViolation:
    category: ValidationCategory
    row_number: int | None
    field: str | None
    reason: str
