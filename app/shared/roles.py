"""跨模块共享的角色常量。

本文件只定义身份口径；具体数据范围（ABAC）阈值仍只能在各模块 service 层使用。
"""

# 全局角色：跨部门可见，且不触发跨部门授权单校验
GLOBAL_ROLES = frozenset({"sys_admin", "security_admin", "audit_admin"})
# 部门管理员：本部门可见，跨部门需授权单；姓名跨部门脱敏
DEPT_ADMIN = "dept_admin"
