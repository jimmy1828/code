"""初始化核心表：人员/门点/通行流水（分区）/人脸引用/同意凭证/接入批次与队列/授权单

Revision ID: 0001
Revises:
Create Date: 2026-11-16

说明：
- 审计库 gams_audit 是独立实例（3307），其 audit_log 与只写账号、触发器由
  deploy/mysql/audit-init.sql 初始化，不在本迁移内创建。
- access_records 为按月 RANGE 分区大表，分区名按 p{YYYYMM} 命名；pmax 为兜底分区，
  新月份由 app/modules/ops/partitions.py 中的 REORGANIZE 逻辑预建。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ACCESS_RECORDS_DDL = """
CREATE TABLE access_records (
  id            BIGINT       NOT NULL AUTO_INCREMENT,
  person_id     VARCHAR(32)  NOT NULL,
  gate_id       VARCHAR(32)  NOT NULL,
  access_time   DATETIME(3)  NOT NULL COMMENT '通行时间，非入库时间',
  direction     TINYINT      NOT NULL COMMENT '1 进 / 2 出',
  auth_type     TINYINT      NOT NULL COMMENT '1 人脸 / 2 刷卡 / 3 二维码',
  result        TINYINT      NOT NULL COMMENT '0 成功 / 1 拒绝',
  device_id     VARCHAR(32)  NULL COMMENT 'NULL 表示数据缺失',
  batch_id      VARCHAR(64)  NOT NULL,
  source_system VARCHAR(32)  NOT NULL,
  ingest_at     DATETIME(3)  NOT NULL COMMENT '本系统入库时间',
  raw_row_id    VARCHAR(64)  NOT NULL COMMENT '源系统事件 ID；无事件 ID 时用文件行号',
  PRIMARY KEY (id, access_time),
  -- MySQL 要求分区表的唯一键必须包含分区列，故 uk_src 追加 access_time；
  -- 幂等判定仍以 (source_system, raw_row_id) 为准，冲突在接入校验阶段整批拒收。
  UNIQUE KEY uk_src (source_system, raw_row_id, access_time),
  KEY idx_person_time (person_id, access_time),
  KEY idx_gate_time (gate_id, access_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
PARTITION BY RANGE (TO_DAYS(access_time)) (
  PARTITION p202611 VALUES LESS THAN (TO_DAYS('2026-12-01')),
  PARTITION p202612 VALUES LESS THAN (TO_DAYS('2027-01-01')),
  PARTITION pmax    VALUES LESS THAN MAXVALUE
)
"""


def upgrade() -> None:
    op.create_table(
        "persons",
        sa.Column("person_id", sa.String(32), nullable=False, comment="统一人员标识"),
        sa.Column("student_no", sa.String(32), nullable=True),
        sa.Column("staff_no", sa.String(32), nullable=True),
        sa.Column("cert_hash", sa.String(64), nullable=True, comment="证件号 SHA-256，禁止存明文"),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("dept_id", sa.String(32), nullable=False, comment="权限判定使用 deptid"),
        sa.Column("dept_name", sa.String(128), nullable=True),
        sa.Column("person_type", sa.SmallInteger(), nullable=False, comment="1学生 2教职工 3访客"),
        sa.Column("status", sa.SmallInteger(), nullable=False, comment="1在籍在职 2离校离职 3停用"),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("person_id", name="pk_persons"),
        sa.UniqueConstraint("student_no", name="uq_persons_student_no"),
        sa.UniqueConstraint("staff_no", name="uq_persons_staff_no"),
        sa.UniqueConstraint("cert_hash", name="uq_persons_cert_hash"),
        sa.CheckConstraint(
            "student_no IS NOT NULL OR staff_no IS NOT NULL OR cert_hash IS NOT NULL",
            name="ck_persons_person_identity_present",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_persons_dept", "persons", ["dept_id"])

    op.create_table(
        "access_points",
        sa.Column("gate_id", sa.String(32), nullable=False),
        sa.Column("gate_name", sa.String(64), nullable=False),
        sa.Column("building_id", sa.String(32), nullable=False, comment="数据范围判定使用楼栋编码"),
        sa.Column("building_name", sa.String(64), nullable=True),
        sa.Column("floor", sa.String(16), nullable=True, comment="如 B1/1F，格式待确认"),
        sa.Column("area_code", sa.String(32), nullable=True),
        sa.Column("device_id", sa.String(32), nullable=True),
        sa.Column(
            "device_type", sa.SmallInteger(), nullable=False, comment="1人脸 2刷卡 3二维码 4混合"
        ),
        sa.Column(
            "direction_mode", sa.SmallInteger(), nullable=False, comment="1单向进 2单向出 3双向"
        ),
        sa.Column("status", sa.SmallInteger(), nullable=False, comment="1启用 2停用 3维修"),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("gate_id", name="pk_access_points"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_ap_building", "access_points", ["building_id"])

    op.create_table(
        "face_ref",
        sa.Column("person_id", sa.String(32), nullable=False),
        sa.Column(
            "feature_ref", sa.String(128), nullable=False, comment="指向人脸平台的特征标识，非本体"
        ),
        sa.Column("feature_version", sa.SmallInteger(), nullable=False, comment="算法版本"),
        sa.Column("captured_at", sa.Date(), nullable=False, comment="采集日期"),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column("status", sa.SmallInteger(), nullable=False, comment="1有效 2已撤回 3已失效"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("person_id", name="pk_face_ref"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_face_ref_captured", "face_ref", ["captured_at"])

    op.create_table(
        "consent",
        sa.Column("consent_id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("person_id", sa.String(32), nullable=False),
        sa.Column("purpose_code", sa.String(16), nullable=False, comment="通行/考勤/安全追溯"),
        sa.Column("consent_at", sa.DateTime(), nullable=False),
        sa.Column("withdraw_at", sa.DateTime(), nullable=True),
        sa.Column("evidence_ref", sa.String(128), nullable=False, comment="签署凭证存档引用"),
        sa.PrimaryKeyConstraint("consent_id", name="pk_consent"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_consent_person", "consent", ["person_id", "purpose_code"])

    op.create_table(
        "ingest_batch",
        sa.Column("batch_id", sa.String(64), nullable=False, comment="数据中心批次号"),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column("dataset", sa.String(32), nullable=False),
        sa.Column("declared_count", sa.Integer(), nullable=False, comment="上游声明条数"),
        sa.Column("received_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("accepted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "status",
            sa.SmallInteger(),
            nullable=False,
            comment="1待校验 2校验中 3校验通过 4入库中 5完成 6整批拒收",
        ),
        sa.Column("reject_reason", sa.String(512), nullable=True),
        sa.Column("staging_path", sa.String(512), nullable=True),
        sa.Column("started_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("finished_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.PrimaryKeyConstraint("batch_id", name="pk_ingest_batch"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_batch_source_time", "ingest_batch", ["source_system", "started_at"])

    op.create_table(
        "ingest_queue",
        sa.Column("queue_id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("batch_id", sa.String(64), nullable=False),
        sa.Column("dataset", sa.String(32), nullable=False),
        sa.Column("source_system", sa.String(32), nullable=False),
        sa.Column("staging_path", sa.String(512), nullable=False),
        sa.Column(
            "status",
            sa.SmallInteger(),
            nullable=False,
            comment="1待处理 2处理中 3成功 4失败",
        ),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(512), nullable=True),
        sa.Column("enqueued_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.PrimaryKeyConstraint("queue_id", name="pk_ingest_queue"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_queue_status_time", "ingest_queue", ["status", "enqueued_at"])
    op.create_index("idx_queue_batch", "ingest_queue", ["batch_id"])

    op.create_table(
        "auth_grant",
        sa.Column("grant_id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("applicant_id", sa.String(32), nullable=False),
        sa.Column(
            "grant_type",
            sa.SmallInteger(),
            nullable=False,
            comment="1跨部门查询 2批量导出 3短时连续多人查询",
        ),
        sa.Column(
            "scope_dept",
            sa.String(512),
            nullable=True,
            comment="授权范围编码，逗号分隔；编码体系待确认",
        ),
        sa.Column("max_rows", sa.Integer(), nullable=True, comment="单次返回条数上限"),
        sa.Column("valid_from", sa.DateTime(), nullable=False),
        sa.Column("valid_to", sa.DateTime(), nullable=False),
        sa.Column("approver_id", sa.String(32), nullable=True),
        sa.Column(
            "status",
            sa.SmallInteger(),
            nullable=False,
            comment="1待审批 2已批准 3已拒绝 4已过期 5已用完",
        ),
        sa.Column("purpose", sa.String(16), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.PrimaryKeyConstraint("grant_id", name="pk_auth_grant"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    op.create_index("idx_grant_applicant_time", "auth_grant", ["applicant_id", "created_at"])

    # 分区大表：手写 DDL（Alembic 不支持分区子句）
    op.execute(ACCESS_RECORDS_DDL)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS access_records")
    op.drop_table("auth_grant")
    op.drop_table("ingest_queue")
    op.drop_table("ingest_batch")
    op.drop_table("consent")
    op.drop_table("face_ref")
    op.drop_table("access_points")
    op.drop_table("persons")
