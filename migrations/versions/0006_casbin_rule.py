"""访问策略表：Casbin 策略存储与种子策略

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15

说明：
- 表结构沿用官方 Casbin adapter 的 `casbin_rule`（ptype + v0..v5），当前只写 `p` 行；
- 只存角色 → 资源 → 动作，不存数据范围阈值（ABAC 判定仍在 service 层）；
- 种子策略镜像现有 service 层硬编码的角色集合，迁移后行为不变；
- `sys_admin` 的兜底能力在 `app/auth/policy.py` 中硬编码，删空本表也不会锁死系统。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 角色 -> 能力（资源, 动作）；全部落在 app/auth/policy.py 的能力白名单内
SEED_POLICIES: dict[str, tuple[tuple[str, str], ...]] = {
    "sys_admin": (
        ("person", "read"),
        ("person", "export"),
        ("person", "import"),
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
        ("grants", "approve"),
        ("grants", "extend"),
        ("grants", "revoke"),
        ("ops", "read"),
        ("ops", "retry"),
        ("audit", "read"),
        ("policy", "read"),
        ("policy", "manage"),
    ),
    "security_admin": (
        ("person", "read"),
        ("person", "export"),
        ("person", "import"),
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
        ("grants", "approve"),
        ("grants", "extend"),
        ("grants", "revoke"),
        ("ops", "read"),
        ("ops", "retry"),
        ("policy", "read"),
    ),
    "audit_admin": (
        ("person", "read"),
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
        ("ops", "read"),
        ("audit", "read"),
        ("policy", "read"),
    ),
    "dept_admin": (
        ("person", "read"),
        ("person", "export"),
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
    ),
    "building_admin": (
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
    ),
    "viewer": (
        ("person", "read"),
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
    ),
}


def upgrade() -> None:
    op.create_table(
        "casbin_rule",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("ptype", sa.String(16), nullable=False, comment="策略类型，当前仅 p"),
        sa.Column("v0", sa.String(64), nullable=True, comment="角色"),
        sa.Column("v1", sa.String(64), nullable=True, comment="资源"),
        sa.Column("v2", sa.String(64), nullable=True, comment="动作"),
        sa.Column("v3", sa.String(64), nullable=True, comment="预留"),
        sa.Column("v4", sa.String(64), nullable=True, comment="预留"),
        sa.Column("v5", sa.String(64), nullable=True, comment="预留"),
        sa.PrimaryKeyConstraint("id", name="pk_casbin_rule"),
        sa.UniqueConstraint("ptype", "v0", "v1", "v2", name="uq_casbin_rule_ptype"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )

    op.bulk_insert(
        sa.table(
            "casbin_rule",
            sa.column("ptype", sa.String),
            sa.column("v0", sa.String),
            sa.column("v1", sa.String),
            sa.column("v2", sa.String),
        ),
        [
            {"ptype": "p", "v0": role, "v1": resource, "v2": action}
            for role, capabilities in SEED_POLICIES.items()
            for resource, action in capabilities
        ],
    )


def downgrade() -> None:
    op.drop_table("casbin_rule")
