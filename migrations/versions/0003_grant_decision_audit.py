"""授权单审批留痕：记录审批时间与审批意见

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02

说明：
- 审批/拒绝属于授权状态流转，除写审计库外，主库授权单本身也需可追溯「谁、何时、为何」；
- 两列均可空，历史数据与待审批单不受影响。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "auth_grant",
        sa.Column(
            "decided_at",
            mysql.DATETIME(fsp=3),
            nullable=True,
            comment="审批时间（批准或拒绝）",
        ),
    )
    op.add_column(
        "auth_grant",
        sa.Column(
            "decision_note",
            sa.String(255),
            nullable=True,
            comment="审批意见，拒绝时必填",
        ),
    )


def downgrade() -> None:
    op.drop_column("auth_grant", "decision_note")
    op.drop_column("auth_grant", "decided_at")
