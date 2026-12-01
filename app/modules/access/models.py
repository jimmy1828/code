"""通行域模型。字段口径以 contracts/dataset_access_records.md、dataset_access_points.md 为准。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.db import Base


class AccessRecord(Base):
    """通行流水：唯一大表，按 access_time 月度 RANGE 分区。

    分区表要求主键包含分区键，因此主键为 (id, access_time)；幂等键是 (source_system, raw_row_id)。
    MySQL 要求分区表唯一键同样包含分区列，故 uk_src 物理上为
    (source_system, raw_row_id, access_time)；
    幂等冲突的判定与整批拒收在接入校验阶段完成，不依赖该唯一键逐行报错。
    """

    __tablename__ = "access_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    person_id: Mapped[str] = mapped_column(String(32), nullable=False)
    gate_id: Mapped[str] = mapped_column(String(32), nullable=False)
    access_time: Mapped[datetime] = mapped_column(
        mysql.DATETIME(fsp=3), primary_key=True, comment="通行时间，非入库时间"
    )
    direction: Mapped[int] = mapped_column(mysql.TINYINT, nullable=False, comment="1 进 / 2 出")
    auth_type: Mapped[int] = mapped_column(
        mysql.TINYINT, nullable=False, comment="1 人脸 / 2 刷卡 / 3 二维码"
    )
    result: Mapped[int] = mapped_column(mysql.TINYINT, nullable=False, comment="0 成功 / 1 拒绝")
    device_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="NULL 表示数据缺失"
    )
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    ingest_at: Mapped[datetime] = mapped_column(
        mysql.DATETIME(fsp=3), nullable=False, comment="本系统入库时间"
    )
    raw_row_id: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="源系统事件 ID；无事件 ID 时用文件行号"
    )

    __table_args__: Any = (
        UniqueConstraint("source_system", "raw_row_id", "access_time", name="uk_src"),
        Index("idx_person_time", "person_id", "access_time"),
        Index("idx_gate_time", "gate_id", "access_time"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )


class AccessPoint(Base):
    """门点台账：楼栋、楼层、方向、设备类型。"""

    __tablename__ = "access_points"

    gate_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    gate_name: Mapped[str] = mapped_column(String(64), nullable=False)
    building_id: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="数据范围判定使用楼栋编码"
    )
    building_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    floor: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="如 B1/1F，格式待确认"
    )
    area_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_type: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1人脸 2刷卡 3二维码 4混合"
    )
    direction_mode: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, comment="1单向进 2单向出 3双向"
    )
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False, comment="1启用 2停用 3维修")
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (Index("idx_ap_building", "building_id"),)
