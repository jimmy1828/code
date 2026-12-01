"""公寓源（dc_dorm）适配器：48 列导出 → 契约行。"""

from collections.abc import Mapping
from datetime import datetime

from app.shared.time import LOCAL_TZ
from ingest.adapters.base import AliasKey, ContractRow, empty_contract_row
from ingest.clean import format_access_time
from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation

SOURCE_SYSTEM = "dc_dorm"

DIRECTION_MAP: dict[str, str] = {"in": "1", "进": "1", "out": "2", "出": "2"}
AUTH_TYPE_MAP: dict[str, str] = {"刷脸": "1", "刷卡": "2", "校园卡": "2", "二维码": "3"}
RESULT_SUCCESS: frozenset[str] = frozenset({"", "0", "成功"})


def _parse_iso_local(value: str) -> datetime | None:
    """解析 ISO8601 时间；带时区时转 Asia/Shanghai 后去掉 tzinfo。"""
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return parsed


class DormAdapter:
    source_system = SOURCE_SYSTEM
    required_columns: tuple[str, ...] = (
        "ALARMINFOID",
        "ALARMTIME",
        "CHANNELCODE",
        "STUDENTCODE",
        "ENTRYTYPE",
        "ENTRYMODENAME",
        "STATUS",
    )

    def to_contract_row(
        self, source_row: Mapping[str, str], *, batch_id: str
    ) -> tuple[ContractRow, list[RuleViolation]]:
        row = empty_contract_row(batch_id=batch_id, source_system=self.source_system)
        violations: list[RuleViolation] = []

        row["raw_row_id"] = source_row.get("ALARMINFOID", "").strip() or None

        raw_time = source_row.get("ALARMTIME", "").strip()
        parsed_time = _parse_iso_local(raw_time)
        if parsed_time is None:
            violations.append(
                RuleViolation(ValidationCategory.STRUCTURE, None, "access_time", "时间格式无法解析")
            )
        else:
            row["access_time"] = format_access_time(parsed_time)

        gate_id = source_row.get("CHANNELCODE", "").strip()
        if not gate_id:
            violations.append(
                RuleViolation(
                    ValidationCategory.BUSINESS, None, "gate_id", "CHANNELCODE 为空，整批拒收"
                )
            )
        else:
            row["gate_id"] = gate_id

        student_code = source_row.get("STUDENTCODE", "").strip()
        row["person_id"] = student_code or None

        direction = self._direction(source_row)
        if direction is None:
            violations.append(
                RuleViolation(
                    ValidationCategory.BUSINESS, None, "direction", "ENTRYTYPE 不在 in/out/进/出"
                )
            )
        else:
            row["direction"] = direction

        auth_name = source_row.get("ENTRYMODENAME", "").strip()
        auth_type = AUTH_TYPE_MAP.get(auth_name)
        if auth_type is None:
            violations.append(
                RuleViolation(
                    ValidationCategory.BUSINESS, None, "auth_type", "ENTRYMODENAME 无对应认证方式"
                )
            )
        else:
            row["auth_type"] = auth_type

        status = source_row.get("STATUS", "").strip()
        if status in RESULT_SUCCESS:
            row["result"] = "0"
        else:
            violations.append(
                RuleViolation(ValidationCategory.BUSINESS, None, "result", "STATUS 取值未确认")
            )

        row["device_id"] = None
        return row, violations

    @staticmethod
    def _direction(source_row: Mapping[str, str]) -> str | None:
        entry_type = source_row.get("ENTRYTYPE", "").strip().lower()
        if entry_type:
            return DIRECTION_MAP.get(entry_type)
        return DIRECTION_MAP.get(source_row.get("ENTRYTYPENAME", "").strip())

    def lookup_aliases(self, source_row: Mapping[str, str]) -> list[AliasKey]:
        keys: list[AliasKey] = []
        student_code = source_row.get("STUDENTCODE", "").strip()
        if student_code:
            keys.append(AliasKey("dorm_person_no", student_code))
        return keys
