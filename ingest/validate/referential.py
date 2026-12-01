"""引用完整性校验：person_id 在 persons、gate_id 在 access_points 中存在。"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation


class ExistenceLookup(Protocol):
    async def person_ids_exist(self, ids: Sequence[str]) -> set[str]: ...

    async def gate_ids_exist(self, ids: Sequence[str]) -> set[str]: ...


async def validate_referential(
    rows: Sequence[Mapping[str, str | None]], reference: ExistenceLookup
) -> list[RuleViolation]:
    """引用完整性校验；返回空列表表示通过。"""
    violations: list[RuleViolation] = []

    person_ids = sorted({value for row in rows if (value := row.get("person_id"))})
    gate_ids = sorted({value for row in rows if (value := row.get("gate_id"))})

    known_persons = await reference.person_ids_exist(person_ids)
    known_gates = await reference.gate_ids_exist(gate_ids)

    for index, row in enumerate(rows, start=1):
        person_id = row.get("person_id")
        if person_id and person_id not in known_persons:
            violations.append(
                RuleViolation(
                    ValidationCategory.REFERENTIAL, index, "person_id", "persons 中不存在"
                )
            )
        gate_id = row.get("gate_id")
        if gate_id and gate_id not in known_gates:
            violations.append(
                RuleViolation(
                    ValidationCategory.REFERENTIAL, index, "gate_id", "access_points 中不存在"
                )
            )

    return violations
