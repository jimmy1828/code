"""人员域模型。字段口径以 contracts/ 下 persons/face_status/consent 三份契约。"""

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, Index, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.db import Base


class Person(Base):
    """统一人员主数据：学号 / 工号 / 证件哈希三路唯一标识。"""

    __tablename__ = "persons"

    person_id: Mapped[str] = mapped_column(String(32), primary_key=True, comment="统一人员标识")
    student_no: Mapped[str | None] = mapped_column(String(32), nullable=True, unique=True)
    staff_no: Mapped[str | None] = mapped_column(String(32), nullable=True, unique=True)
    cert_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, comment="证件号 SHA-256，禁止存明文"
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="待确认：是否脱敏展示")
    dept_id: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="权限判定使用 deptid 而非名称"
    )
    dept_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    person_type: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1学生 2教职工 3访客"
    )
    status: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1在籍在职 2离校离职 3停用"
    )
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "student_no IS NOT NULL OR staff_no IS NOT NULL OR cert_hash IS NOT NULL",
            name="person_identity_present",
        ),
        Index("idx_persons_dept", "dept_id"),
    )


class FaceRef(Base):
    """人脸特征值引用：只存引用与采集日期，不存特征本体、不存图片。"""

    __tablename__ = "face_ref"

    person_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    feature_ref: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="指向人脸平台的特征标识"
    )
    feature_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, comment="算法版本")
    captured_at: Mapped[date] = mapped_column(Date, nullable=False)
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1有效 2已撤回 3已失效"
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (Index("idx_face_ref_captured", "captured_at"),)


class Consent(Base):
    """同意凭证：只追加，撤回以新增记录表达，禁止删除。"""

    __tablename__ = "consent"

    consent_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    person_id: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose_code: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="通行/考勤/安全追溯"
    )
    consent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    withdraw_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    evidence_ref: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="签署凭证存档引用"
    )

    __table_args__ = (Index("idx_consent_person", "person_id", "purpose_code"),)
