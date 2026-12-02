"""审计库 ORM 模型（独立数据库 gams_audit）。

只记元数据：谁、何时、以何种目的、查了什么条件、返回多少条、依据哪张授权单。
禁止记录返回内容、证件号、人脸特征值。
"""

from datetime import datetime

from sqlalchemy import BigInteger, Index, Integer, String
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class AuditBase(DeclarativeBase):
    pass


class AuditLog(AuditBase):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(32), nullable=False)
    user_role: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="QUERY/VERIFY/EXPORT/TRACE/GRANT_APPLY/GRANT_APPROVE/GRANT_REJECT",
    )
    outcome: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="SUCCESS",
        server_default="SUCCESS",
        comment="ATTEMPT（已发起）/ SUCCESS（变更已提交或数据已返回）",
    )
    target_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    query_cond: Mapped[str | None] = mapped_column(String(512), nullable=True)
    result_cnt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    purpose: Mapped[str | None] = mapped_column(String(16), nullable=True)
    grant_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    client_ip: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=3), nullable=False)

    __table_args__ = (
        Index("idx_user_time", "user_id", "occurred_at"),
        Index("idx_target_time", "target_id", "occurred_at"),
    )
