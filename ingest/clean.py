"""清洗工具：纯函数，无 IO，便于单测。"""

from collections.abc import Iterable, Mapping
from datetime import datetime

ACCESS_TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def strip_values(row: Mapping[str, str]) -> dict[str, str]:
    """去掉所有值的首尾空白；键保持原样。"""
    return {key: value.strip() for key, value in row.items()}


def parse_timestamp(value: str, fmt: str) -> datetime | None:
    """按给定格式解析时间，失败返回 None（由调用方转成 violation，不抛异常）。"""
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, fmt)
    except ValueError:
        return None


def format_access_time(dt: datetime) -> str:
    """输出 `yyyy-MM-dd HH:mm:ss.SSS`（毫秒，截断而非四舍五入）。"""
    return dt.strftime(ACCESS_TIME_FORMAT)[:-3]


def dedupe_identical(
    rows: Iterable[Mapping[str, str | None]],
) -> tuple[list[dict[str, str | None]], int]:
    """按完整行内容去重，返回 (去重后行, 重复数)。

    说明：公寓源存在逐字节完全一致的行（B7），这类行去重后保留一条，其余计入
    duplicated_count。同一 raw_row_id 但内容不同的行不属于重复，而是幂等键冲突，
    由一致性校验（ingest.validate.consistency）判定并整批拒收，此处不做处理。
    """
    seen: set[tuple[tuple[str, str | None], ...]] = set()
    unique: list[dict[str, str | None]] = []
    duplicated = 0
    for row in rows:
        key = tuple(sorted(row.items()))
        if key in seen:
            duplicated += 1
            continue
        seen.add(key)
        unique.append(dict(row))
    return unique, duplicated
