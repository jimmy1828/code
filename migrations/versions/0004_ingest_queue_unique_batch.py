"""入库队列批次唯一约束：同一 batch_id 只允许一行

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03

说明：
- 扫描器与多 worker 可能并发入队，靠数据库唯一约束兜底，避免重复写流水；
- 升级前先人工核对重复行：SELECT batch_id, COUNT(*) FROM ingest_queue GROUP BY batch_id HAVING COUNT(*) > 1;
- 重复行只影响运维队列（可重建、非审计数据），保留 queue_id 最大的一行；
- MySQL 唯一约束自带索引，原普通索引 idx_queue_batch 冗余，一并删除。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DELETE q1 FROM ingest_queue q1 "
        "JOIN ingest_queue q2 "
        "  ON q1.batch_id = q2.batch_id AND q1.queue_id < q2.queue_id"
    )
    op.drop_index("idx_queue_batch", table_name="ingest_queue")
    op.create_unique_constraint("uk_queue_batch", "ingest_queue", ["batch_id"])


def downgrade() -> None:
    op.drop_constraint("uk_queue_batch", "ingest_queue", type_="unique")
    op.create_index("idx_queue_batch", "ingest_queue", ["batch_id"])
