"""业务校验：枚举取值与时间合理区间。"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from app.shared.time import now_local
from ingest.clean import ACCESS_TIME_FORMAT
from ingest.validate import ValidationCategory
from ingest.validate.rules import RuleViolation

DIRECTIONS = frozenset({"1", "2"})
AUTH_TYPES = frozenset({"1", "2", "3"})
RESULTS = frozenset({"0", "1"})

# 合理区间：最近 90 天（TBD-AR-02）至当前时间 + 5 分钟（时钟偏差容忍）
EARLIEST_OFFSET = timedelta(days=90)
LATEST_OFFSET = timedelta(minutes=5)


def validate_business(rows: Sequence[Mapping[str, str | None]]) -> list[RuleViolation]:
    """业务校验；返回空列表表示通过。"""
    violations: list[RuleViolation] = []
    now = now_local()
    earliest = now - EARLIEST_OFFSET
    latest = now + LATEST_OFFSET

    for index, row in enumerate(rows, start=1):
        for field, allowed in (
            ("direction", DIRECTIONS),
            ("auth_type", AUTH_TYPES),
            ("result", RESULTS),
        ):
            value = row.get(field)
            if value is not None and value not in allowed:
                violations.append(
                    RuleViolation(ValidationCategory.BUSINESS, index, field, "取值不在枚举内")
                )

        raw_time = row.get("access_time")
        if raw_time is None:
            continue
        parsed = _parse_access_time(raw_time)
        if parsed is None:
            violations.append(
                RuleViolation(ValidationCategory.BUSINESS, index, "access_time", "时间格式无法解析")
            )
        elif parsed < earliest or parsed > latest:
            violations.append(
                RuleViolation(ValidationCategory.BUSINESS, index, "access_time", "时间超出合理区间")
            )

    return violations


def _parse_access_time(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, ACCESS_TIME_FORMAT)
    except ValueError:
        return None
