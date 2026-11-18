"""接入批次与待入库队列（替代消息队列，配合定时轮询）。"""

from datetime import datetime

from sqlalchemy import BigInteger, Index, Integer, SmallInteger, String
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.db import Base


class IngestBatch(Base):
    """一次接入的批次与血缘记录；任一校验项不通过则整批拒收。"""

    __tablename__ = "ingest_batch"

    batch_id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="数据中心批次号")
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    dataset: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="数据集名，见 contracts/"
    )
    declared_count: Mapped[int] = mapped_column(Integer, nullable=False, comment="上游声明条数")
    received_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        comment="1待校验 2校验中 3校验通过 4入库中 5完成 6整批拒收",
    )
    reject_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    staging_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    started_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=3), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=3), nullable=True)

    __table_args__ = (Index("idx_batch_source_time", "source_system", "started_at"),)


class IngestQueue(Base):
    """待入库队列：落盘后的批次排队等待批量写入，失败可重试。"""

    __tablename__ = "ingest_queue"

    queue_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset: Mapped[str] = mapped_column(String(32), nullable=False)
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    staging_path: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        comment="1待处理 2处理中 3成功 4失败",
    )
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enqueued_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=3), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(mysql.DATETIME(fsp=3), nullable=False)

    __table_args__ = (
        Index("idx_queue_status_time", "status", "enqueued_at"),
        Index("idx_queue_batch", "batch_id"),
    )
