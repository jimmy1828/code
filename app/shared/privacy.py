"""展示脱敏规则：由 service 层调用，避免阈值下放到路由层。"""

from app.shared.principal import Principal
from app.shared.roles import DEPT_ADMIN, GLOBAL_ROLES


def masked_name(name: str) -> str:
    """保留首字符，其余替换为 `*`；单字符姓名原样返回。"""
    if len(name) <= 1:
        return name
    return name[0] + "*" * (len(name) - 1)


def mask_name_for(principal: Principal, dept_id: str | None) -> bool:
    """判断该登录主体是否需要对该姓名脱敏。

    - 全局角色：不脱敏；
    - 部门管理员：本部门不脱敏，跨部门或缺少部门上下文时脱敏；
    - 其余角色：一律脱敏。
    """
    if principal.role in GLOBAL_ROLES:
        return False
    if principal.role == DEPT_ADMIN:
        return dept_id is None or dept_id not in principal.dept_ids
    return True
