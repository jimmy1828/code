"""授权单撤销留痕：新增撤销人、撤销时间与撤销原因

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14

说明：
- 撤销后才需要这三列，历史授权单保持 NULL；
- `status` 增加取值 6（已撤销），撤销后授权单立即失效；
- 延期不新增列：直接更新 `valid_to`，变更明细以审计库记录为准。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "auth_grant",
        sa.Column(
            "revoked_at",
            mysql.DATETIME(fsp=3),
            nullable=True,
            comment="撤销时间；仅已批准授权单可撤销",
        ),
    )
    op.add_column(
        "auth_grant",
        sa.Column("revoked_by", sa.String(32), nullable=True, comment="撤销操作人"),
    )
    op.add_column(
        "auth_grant",
        sa.Column("revoke_reason", sa.String(255), nullable=True, comment="撤销原因"),
    )
    op.alter_column(
        "auth_grant",
        "status",
        existing_type=sa.SmallInteger(),
        existing_nullable=False,
        comment="1待审批 2已批准 3已拒绝 4已过期 5已用完 6已撤销",
    )


def downgrade() -> None:
    op.alter_column(
        "auth_grant",
        "status",
        existing_type=sa.SmallInteger(),
        existing_nullable=False,
        comment="1待审批 2已批准 3已拒绝 4已过期 5已用完",
    )
    op.drop_column("auth_grant", "revoke_reason")
    op.drop_column("auth_grant", "revoked_by")
    op.drop_column("auth_grant", "revoked_at")
