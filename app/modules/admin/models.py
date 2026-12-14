"""授权单：限时、限量、限范围，敏感操作必须凭单执行。"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, SmallInteger, String
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.db import Base


class AuthGrant(Base):
    __tablename__ = "auth_grant"

    grant_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    applicant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    grant_type: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1跨部门查询 2批量导出 3短时连续多人查询"
    )
    scope_dept: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="授权范围编码，逗号分隔；编码体系待确认"
    )
    max_rows: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="单次返回条数上限")
    valid_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    valid_to: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    approver_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1待审批 2已批准 3已拒绝 4已过期 5已用完 6已撤销"
    )
    purpose: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=3), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(
        mysql.DATETIME(fsp=3), nullable=True, comment="审批时间（批准或拒绝）"
    )
    decision_note: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="审批意见，拒绝时必填"
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        mysql.DATETIME(fsp=3), nullable=True, comment="撤销时间；仅已批准授权单可撤销"
    )
    revoked_by: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="撤销操作人")
    revoke_reason: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="撤销原因"
    )

    __table_args__ = (Index("idx_grant_applicant_time", "applicant_id", "created_at"),)
