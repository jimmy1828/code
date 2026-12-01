"""保卫处源（dc_security）适配器：18 列导出 → 契约行。"""

from collections.abc import Mapping

from ingest.adapters.base import AliasKey, ContractRow, empty_contract_row
from ingest.clean import format_access_time, parse_timestamp
from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation

SOURCE_SYSTEM = "dc_security"
SOURCE_TIME_FORMAT = "%Y%m%d%H%M%S"

DIRECTION_MAP: dict[str, str] = {"进": "1", "出": "2"}
AUTH_TYPE_MAP: dict[str, str] = {"196893": "1", "198914": "2"}


class SecurityAdapter:
    source_system = SOURCE_SYSTEM
    required_columns: tuple[str, ...] = ("SJID", "SJCSSJ", "MJDBM", "RYBM", "JCLX", "SJLX")

    def to_contract_row(
        self, source_row: Mapping[str, str], *, batch_id: str
    ) -> tuple[ContractRow, list[RuleViolation]]:
        row = empty_contract_row(batch_id=batch_id, source_system=self.source_system)
        violations: list[RuleViolation] = []

        row["raw_row_id"] = source_row.get("SJID", "").strip() or None

        parsed_time = parse_timestamp(source_row.get("SJCSSJ", ""), SOURCE_TIME_FORMAT)
        if parsed_time is None:
            violations.append(
                RuleViolation(ValidationCategory.STRUCTURE, None, "access_time", "时间格式无法解析")
            )
        else:
            row["access_time"] = format_access_time(parsed_time)

        gate_id = source_row.get("MJDBM", "").strip()
        if not gate_id:
            violations.append(
                RuleViolation(ValidationCategory.BUSINESS, None, "gate_id", "MJDBM 为空")
            )
        else:
            row["gate_id"] = gate_id

        row["person_id"] = source_row.get("RYBM", "").strip() or None

        direction = DIRECTION_MAP.get(source_row.get("JCLX", "").strip())
        if direction is None:
            violations.append(
                RuleViolation(ValidationCategory.BUSINESS, None, "direction", "JCLX 不在 进/出")
            )
        else:
            row["direction"] = direction

        auth_type = AUTH_TYPE_MAP.get(source_row.get("SJLX", "").strip())
        if auth_type is None:
            violations.append(
                RuleViolation(ValidationCategory.BUSINESS, None, "auth_type", "SJLX 不在已确认码表")
            )
        else:
            row["auth_type"] = auth_type

        # 保卫处只导出成功事件，result 恒 0（TBD-S-09）
        row["result"] = "0"
        # TSTAMP 为入库时间，不参与映射（TBD-S-08）
        row["device_id"] = None
        return row, violations

    def lookup_aliases(self, source_row: Mapping[str, str]) -> list[AliasKey]:
        keys: list[AliasKey] = []
        person_code = source_row.get("RYBM", "").strip()
        if person_code:
            keys.append(AliasKey("card_no", person_code))
        return keys
