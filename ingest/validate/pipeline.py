"""四类校验编排：结构 → 业务 → 一致性 → 引用完整性，任一类别非空即整批拒收。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ingest.adapters.base import Adapter
from ingest.validate import ValidationCategory
from ingest.validate.business import validate_business
from ingest.validate.consistency import validate_consistency
from ingest.validate.referential import ExistenceLookup, validate_referential
from ingest.validate.rules import RuleViolation
from ingest.validate.structure import validate_structure

MAX_REPORTED_VIOLATIONS = 20


@dataclass(frozen=True, slots=True)
class ValidationResult:
    ok: bool
    category: ValidationCategory | None
    violations: tuple[RuleViolation, ...]


async def run_validations(
    rows: Sequence[Mapping[str, str | None]],
    *,
    adapter: Adapter,
    declared_count: int,
    reference: ExistenceLookup,
) -> ValidationResult:
    """按顺序执行四类校验，遇到第一个非空类别即停止（整批拒收）。"""
    checks: list[tuple[ValidationCategory, list[RuleViolation]]] = [
        (ValidationCategory.STRUCTURE, validate_structure(rows, adapter, declared_count)),
        (ValidationCategory.BUSINESS, validate_business(rows)),
        (ValidationCategory.CONSISTENCY, validate_consistency(rows, declared_count)),
    ]

    for category, violations in checks:
        if violations:
            return ValidationResult(
                ok=False, category=category, violations=tuple(violations[:MAX_REPORTED_VIOLATIONS])
            )

    referential = await validate_referential(rows, reference)
    if referential:
        return ValidationResult(
            ok=False,
            category=ValidationCategory.REFERENTIAL,
            violations=tuple(referential[:MAX_REPORTED_VIOLATIONS]),
        )

    return ValidationResult(ok=True, category=None, violations=())
