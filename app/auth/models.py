"""Casbin 策略表模型。

- 表结构与官方 adapter 一致（`casbin_rule` + v0..v5），便于后续替换持久化实现；
- 建表与种子策略只走 Alembic 迁移，禁止 `create_all()`；
- 当前只存 `p`（角色 → 资源 → 动作）行，`g` 继承列保留但未启用。
"""

from sqlalchemy import BigInteger, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.db import Base


class CasbinRule(Base):
    __tablename__ = "casbin_rule"
    __table_args__ = (UniqueConstraint("ptype", "v0", "v1", "v2", name="uq_casbin_rule_ptype"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ptype: Mapped[str] = mapped_column(String(16), nullable=False, comment="策略类型，当前仅 p")
    v0: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="角色")
    v1: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="资源")
    v2: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="动作")
    v3: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="预留")
    v4: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="预留")
    v5: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="预留")
