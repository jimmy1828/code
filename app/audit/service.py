"""审计写入服务。

约定：
- 只允许 INSERT，不使用 ORM 的 update/delete；
- 写入失败必须向上抛出，由 AuditRecorder 转成 fail-closed 的 503。
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.audit.db import get_audit_session_factory
from app.audit.models import AuditLog
from app.shared.time import now_local


@dataclass(frozen=True, slots=True)
class AuditEntry:
    user_id: str
    user_role: str
    action: str
    client_ip: str
    outcome: str = "SUCCESS"
    target_id: str | None = None
    query_cond: str | None = None
    result_cnt: int | None = None
    purpose: str | None = None
    grant_id: int | None = None
    occurred_at: datetime | None = None


class AuditService(Protocol):
    async def write(self, entry: AuditEntry) -> None: ...


class SqlAuditService:
    """写入独立审计库；任何异常都向上抛出，不做静默降级。"""

    async def write(self, entry: AuditEntry) -> None:
        factory = get_audit_session_factory()
        async with factory() as session:
            session.add(
                AuditLog(
                    user_id=entry.user_id,
                    user_role=entry.user_role,
                    action=entry.action,
                    outcome=entry.outcome,
                    target_id=entry.target_id,
                    query_cond=entry.query_cond,
                    result_cnt=entry.result_cnt,
                    purpose=entry.purpose,
                    grant_id=entry.grant_id,
                    client_ip=entry.client_ip,
                    occurred_at=entry.occurred_at or now_local(),
                )
            )
            await session.commit()
