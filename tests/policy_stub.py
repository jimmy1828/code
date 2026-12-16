"""测试用 Casbin 策略桩。

第 5 步后各业务模块的权限判定统一查主库 `casbin_rule`（策略表是唯一事实来源），
测试里的假会话需要识别策略查询并返回固定策略集。本文件只放数据与判定函数，
假会话各自复用自身的 `_Result` 结构，避免引入额外依赖。
"""

POLICY_ROWS: list[tuple[str, str, str]] = [
    ("sys_admin", "person", "read"),
    ("sys_admin", "person", "consent"),
    ("sys_admin", "person", "export"),
    ("sys_admin", "person", "import"),
    ("sys_admin", "access", "read"),
    ("sys_admin", "diagnose", "read"),
    ("sys_admin", "grants", "read"),
    ("sys_admin", "grants", "apply"),
    ("sys_admin", "grants", "approve"),
    ("sys_admin", "grants", "extend"),
    ("sys_admin", "grants", "revoke"),
    ("sys_admin", "ops", "read"),
    ("sys_admin", "ops", "retry"),
    ("sys_admin", "audit", "read"),
    ("sys_admin", "policy", "read"),
    ("sys_admin", "policy", "manage"),
    ("security_admin", "person", "read"),
    ("security_admin", "person", "consent"),
    ("security_admin", "person", "export"),
    ("security_admin", "person", "import"),
    ("security_admin", "access", "read"),
    ("security_admin", "diagnose", "read"),
    ("security_admin", "grants", "read"),
    ("security_admin", "grants", "apply"),
    ("security_admin", "grants", "approve"),
    ("security_admin", "grants", "extend"),
    ("security_admin", "grants", "revoke"),
    ("security_admin", "ops", "read"),
    ("security_admin", "ops", "retry"),
    ("security_admin", "policy", "read"),
    ("audit_admin", "person", "read"),
    ("audit_admin", "person", "consent"),
    ("audit_admin", "person", "export"),
    ("audit_admin", "access", "read"),
    ("audit_admin", "diagnose", "read"),
    ("audit_admin", "grants", "read"),
    ("audit_admin", "grants", "apply"),
    ("audit_admin", "ops", "read"),
    ("audit_admin", "audit", "read"),
    ("audit_admin", "policy", "read"),
    ("dept_admin", "person", "read"),
    ("dept_admin", "person", "consent"),
    ("dept_admin", "person", "export"),
    ("dept_admin", "access", "read"),
    ("dept_admin", "diagnose", "read"),
    ("dept_admin", "grants", "read"),
    ("dept_admin", "grants", "apply"),
    ("building_admin", "access", "read"),
    ("building_admin", "diagnose", "read"),
    ("building_admin", "grants", "read"),
    ("building_admin", "grants", "apply"),
    ("viewer", "person", "read"),
    ("viewer", "access", "read"),
    ("viewer", "diagnose", "read"),
    ("viewer", "grants", "read"),
    ("viewer", "grants", "apply"),
]


def is_policy_sql(sql: str) -> bool:
    """是否为策略表查询（`policy_service._load_rules`）。"""
    return "FROM casbin_rule" in sql
