"""接入层常量与配置读取（只读 app.core 配置，不建立数据库连接）。"""

from app.core.config import get_settings

SOURCE_CODES: tuple[str, ...] = ("dc_library", "dc_dorm", "dc_security")
DATASETS: tuple[str, ...] = ("access_records",)

# 单批上限（契约 TBD-01 / TBD-AR-06：20 万行 / 200 MB）
MAX_ROWS = 200_000
MAX_FILE_BYTES = 200 * 1024 * 1024

# person_alias.alias_type 允许取值
SESSION_ALIAS_TYPES: tuple[str, ...] = ("student_no", "staff_no", "card_no", "dorm_person_no")

# 图书馆无门点字段，空缺期固定门点（TBD-S-04）
LIBRARY_DEFAULT_GATE = "LIB-MAIN"

# 三方对账差异率告警阈值（契约 §2.8：超过 0.5% 告警）
RECONCILE_DIFF_ALERT = 0.005


def staging_dir() -> str:
    """staging 根目录，来自环境变量 GAMS_INGEST_STAGING_DIR。"""
    return get_settings().ingest_staging_dir
