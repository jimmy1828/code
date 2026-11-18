"""接入进程：与主应用分离部署，避免大批量同步拖慢前台查询。

流程：staging 原样落盘 → 四类校验 → 参数化批量写入 → 三方对账 → 水位监控。
"""

from ingest.validate import ValidationCategory

__all__ = ["ValidationCategory"]
