"""图书馆源（dc_library）适配器：8 列（含 RZLX）导出 → 契约行。"""

from collections.abc import Mapping

from ingest.adapters.base import AliasKey, ContractRow, empty_contract_row
from ingest.clean import format_access_time, parse_timestamp
from ingest.config import LIBRARY_DEFAULT_GATE
from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation

SOURCE_SYSTEM = "dc_library"
SOURCE_TIME_FORMAT = "%Y%m%d%H%M%S"

DIRECTION_MAP: dict[str, str] = {"0": "1", "1": "2"}
AUTH_TYPE_MAP: dict[str, str] = {"人脸识别": "1", "校园卡": "2", "二维码": "3"}


class LibraryAdapter:
    source_system = SOURCE_SYSTEM
    required_columns: tuple[str, ...] = ("BIANH", "SJ", "LX", "KH", "RZLX")

    def to_contract_row(
        self, source_row: Mapping[str, str], *, batch_id: str
    ) -> tuple[ContractRow, list[RuleViolation]]:
        row = empty_contract_row(batch_id=batch_id, source_system=self.source_system)
        violations: list[RuleViolation] = []

        row["raw_row_id"] = source_row.get("BIANH", "").strip() or None

        parsed_time = parse_timestamp(source_row.get("SJ", ""), SOURCE_TIME_FORMAT)
        if parsed_time is None:
            violations.append(
                RuleViolation(ValidationCategory.STRUCTURE, None, "access_time", "时间格式无法解析")
            )
        else:
            row["access_time"] = format_access_time(parsed_time)

        # 图书馆无门点字段，空缺期固定 LIB-MAIN（TBD-S-04）
        row["gate_id"] = LIBRARY_DEFAULT_GATE

        row["person_id"] = source_row.get("KH", "").strip() or None

        direction = DIRECTION_MAP.get(source_row.get("LX", "").strip())
        if direction is None:
            violations.append(
                RuleViolation(
                    ValidationCategory.BUSINESS,
                    None,
                    "direction",
                    "LX 不在 0/1（疑似人员类型脏值）",
                )
            )
        else:
            row["direction"] = direction

        auth_type = AUTH_TYPE_MAP.get(source_row.get("RZLX", "").strip())
        if auth_type is None:
            violations.append(
                RuleViolation(
                    ValidationCategory.BUSINESS, None, "auth_type", "RZLX 为未知或空，整批拒收"
                )
            )
        else:
            row["auth_type"] = auth_type

        # 图书馆只导出成功事件，result 恒 0
        row["result"] = "0"
        row["device_id"] = None
        return row, violations

    def lookup_aliases(self, source_row: Mapping[str, str]) -> list[AliasKey]:
        keys: list[AliasKey] = []
        card_no = source_row.get("KH", "").strip()
        if card_no:
            keys.append(AliasKey("card_no", card_no))
        return keys
