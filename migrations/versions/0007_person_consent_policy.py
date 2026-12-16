"""补齐人员合规能力：同意凭证查询与审计管理员的导出权限

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-16

说明：
- 业务模块改为统一查 `casbin_rule` 后，同意凭证不能再复用 `person:read`
  （否则 `viewer` 会顺带获得合规数据），故新增独立能力 `person:consent`；
- 与迁移前硬编码集合保持一致：`person:consent` 授予全局角色与部门管理员，
  `audit_admin` 原先可批量导出人员，补上 `person:export`；
- 只追加策略行，不改表结构；降级时按同样的三元组精确删除。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_POLICIES: tuple[tuple[str, str, str], ...] = (
    ("sys_admin", "person", "consent"),
    ("security_admin", "person", "consent"),
    ("audit_admin", "person", "consent"),
    ("dept_admin", "person", "consent"),
    ("audit_admin", "person", "export"),
)


def _table() -> sa.Table:
    return sa.table(
        "casbin_rule",
        sa.column("ptype", sa.String),
        sa.column("v0", sa.String),
        sa.column("v1", sa.String),
        sa.column("v2", sa.String),
    )


def upgrade() -> None:
    op.bulk_insert(
        _table(),
        [
            {"ptype": "p", "v0": role, "v1": resource, "v2": action}
            for role, resource, action in NEW_POLICIES
        ],
    )


def downgrade() -> None:
    table = _table()
    for role, resource, action in NEW_POLICIES:
        op.execute(
            table.delete().where(
                sa.and_(
                    table.c.ptype == "p",
                    table.c.v0 == role,
                    table.c.v1 == resource,
                    table.c.v2 == action,
                )
            )
        )
