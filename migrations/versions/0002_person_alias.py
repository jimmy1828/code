"""新增 person_alias：源系统人员标识到统一 person_id 的映射

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-24

说明：
- person_id 直接取学号/工号，本硕学号不合并，因此本表只做“源标识 → 学号/工号”翻译，
  不承担跨学号的人员合并。
- 唯一键 (source_system, alias_type, source_pk)：同一源的同一类标识只能指向一个人；
  旧卡号保留为别名，不删除、不设有效期。
- 源标识改绑（同一标识出现不同 person_id）由接入层整批拒收并转人工确认，
  不依赖数据库报错，也不自动覆盖。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "person_alias",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column(
            "alias_type",
            sa.String(16),
            nullable=False,
            comment="student_no/staff_no/card_no/dorm_person_no",
        ),
        sa.Column(
            "source_pk",
            sa.String(64),
            nullable=False,
            comment="源系统侧标识原值，如卡号、RYBM、图书馆 KH",
        ),
        sa.Column("person_id", sa.String(32), nullable=False, comment="学号或工号"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_person_alias"),
        sa.UniqueConstraint("source_system", "alias_type", "source_pk", name="uk_alias_source_pk"),
        sa.ForeignKeyConstraint(["person_id"], ["persons.person_id"], name="fk_alias_person"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_alias_person", "person_alias", ["person_id"])


def downgrade() -> None:
    op.drop_index("idx_alias_person", table_name="person_alias")
    op.drop_table("person_alias")
