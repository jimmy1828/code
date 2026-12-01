"""适配器公共契约：源行 → 契约行（11 列）的映射接口。"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from ingest.validate.rules import RuleViolation

# 契约 access_records 字段顺序（与 contracts/dataset_access_records.md §3 一致）
CONTRACT_FIELDS: tuple[str, ...] = (
    "person_id",
    "gate_id",
    "access_time",
    "direction",
    "auth_type",
    "result",
    "device_id",
    "batch_id",
    "source_system",
    "ingest_at",
    "raw_row_id",
)

# 适配器必须产出的字段；ingest_at 由本系统写入，接入层固定留空
REQUIRED_CONTRACT_FIELDS: tuple[str, ...] = (
    "person_id",
    "gate_id",
    "access_time",
    "direction",
    "auth_type",
    "result",
    "batch_id",
    "source_system",
    "raw_row_id",
)

ContractRow = dict[str, str | None]


@dataclass(frozen=True, slots=True)
class AliasKey:
    """源系统人员标识，用于到 person_alias 翻译。"""

    alias_type: str
    source_pk: str


class Adapter(Protocol):
    source_system: str
    required_columns: tuple[str, ...]

    def to_contract_row(
        self, source_row: Mapping[str, str], *, batch_id: str
    ) -> tuple[ContractRow, list[RuleViolation]]:
        """把一条源行映射成契约行；无法映射的字段以 violation 返回，不抛异常。"""
        ...

    def lookup_aliases(self, source_row: Mapping[str, str]) -> list[AliasKey]:
        """返回该源行可用于 person_alias 翻译的 (alias_type, source_pk) 候选。"""
        ...


def empty_contract_row(*, batch_id: str, source_system: str) -> ContractRow:
    """构造全空的契约行骨架。"""
    row: ContractRow = dict.fromkeys(CONTRACT_FIELDS, None)
    row["batch_id"] = batch_id
    row["source_system"] = source_system
    row["ingest_at"] = None
    return row
