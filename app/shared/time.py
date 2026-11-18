"""时间工具：全系统统一使用 Asia/Shanghai 本地时间，写入 MySQL DATETIME。"""

from datetime import datetime
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Asia/Shanghai")


def now_local() -> datetime:
    """返回去掉 tzinfo 的本地时间，避免 MySQL DATETIME 与 UTC 混用。"""
    return datetime.now(LOCAL_TZ).replace(tzinfo=None)
