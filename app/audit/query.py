"""审计日志查询：只读元数据、分页返回。

约定：
- 审计查询只对具备 `audit:read` 能力的角色开放（职责分离：审计独立于业务审批）；
  本层不 import `app.auth`，能力判定回调由 `app.main` 注入；
- 时间范围必填，跨度受配置阈值限制，禁止一次性全量拉取；
- 过滤条件全部参数化，SQL 片段只由固定字符串拼接，不含任何用户输入；
- 查询审计日志本身也写一条 `AUDIT_QUERY`，由路由层的 fail-closed 守卫执行。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.deps import AuditRecorder
from app.core.config import get_settings
from app.core.errors import InvalidParamError, PermissionDeniedError, RangeTooWideError
from app.shared.principal import Principal

# 能力判定回调：读取主库策略表（审计库只读实例上没有 casbin_rule），由 main 注入
CapabilityChecker = Callable[[AsyncSession, Principal], Awaitable[None]]

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_FILTER_LEN = 64

_COUNT_SQL = "SELECT COUNT(*) FROM audit_log"
_SELECT_SQL = (
    "SELECT id, user_id, user_role, action, outcome, target_id, query_cond, result_cnt, "
    "purpose, grant_id, client_ip, occurred_at FROM audit_log"
)
_ORDER_SQL = " ORDER BY occurred_at DESC, id DESC LIMIT :limit OFFSET :offset"


@dataclass(frozen=True, slots=True)
class AuditQuery:
    """审计日志过滤条件；`start`/`end` 为必填的本地时间半开区间。"""

    start: datetime
    end: datetime
    user_id: str | None = None
    action: str | None = None
    outcome: str | None = None
    target_id: str | None = None
    grant_id: int | None = None


@dataclass(frozen=True, slots=True)
class AuditLogView:
    log_id: int
    user_id: str
    user_role: str
    action: str
    outcome: str
    target_id: str | None
    query_cond: str | None
    result_cnt: int | None
    purpose: str | None
    grant_id: int | None
    client_ip: str
    occurred_at: datetime

    def to_dict(self) -> dict[str, object]:
        return {
            "log_id": self.log_id,
            "user_id": self.user_id,
            "user_role": self.user_role,
            "action": self.action,
            "outcome": self.outcome,
            "target_id": self.target_id,
            "query_cond": self.query_cond,
            "result_cnt": self.result_cnt,
            "purpose": self.purpose,
            "grant_id": self.grant_id,
            "client_ip": self.client_ip,
            "occurred_at": self.occurred_at.isoformat(sep=" "),
        }


@dataclass(frozen=True, slots=True)
class AuditLogPage:
    total: int
    page: int
    size: int
    items: list[AuditLogView]

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "page": self.page,
            "size": self.size,
            "items": [item.to_dict() for item in self.items],
        }


def _view(row: Any) -> AuditLogView:
    return AuditLogView(
        log_id=int(row[0]),
        user_id=row[1],
        user_role=row[2],
        action=row[3],
        outcome=row[4],
        target_id=row[5],
        query_cond=row[6],
        result_cnt=row[7],
        purpose=row[8],
        grant_id=row[9],
        client_ip=row[10],
        occurred_at=row[11],
    )


def _validate(query: AuditQuery, page: int, size: int) -> None:
    if query.end <= query.start:
        raise InvalidParamError("查询结束时间必须晚于开始时间")
    max_span = timedelta(days=get_settings().abac_max_span_days)
    if query.end - query.start > max_span:
        raise RangeTooWideError(f"审计查询时间跨度不得超过 {get_settings().abac_max_span_days} 天")
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise InvalidParamError(f"每页条数必须在 1 到 {MAX_PAGE_SIZE} 之间")
    if page < 1:
        raise InvalidParamError("页码必须从 1 开始")
    for name, value in (
        ("user_id", query.user_id),
        ("action", query.action),
        ("outcome", query.outcome),
        ("target_id", query.target_id),
    ):
        if value is not None and len(value) > MAX_FILTER_LEN:
            raise InvalidParamError(f"过滤条件 {name} 长度不得超过 {MAX_FILTER_LEN} 字符")
    if query.grant_id is not None and query.grant_id < 1:
        raise InvalidParamError("授权单编号必须为正整数")


def _clause(query: AuditQuery) -> tuple[str, dict[str, object]]:
    """只拼接固定片段，取值全部走绑定参数。"""
    clauses = ["occurred_at >= :start", "occurred_at < :end"]
    params: dict[str, object] = {"start": query.start, "end": query.end}
    optional = (
        ("user_id", query.user_id),
        ("action", query.action),
        ("outcome", query.outcome),
        ("target_id", query.target_id),
        ("grant_id", query.grant_id),
    )
    for column, value in optional:
        if value is not None:
            clauses.append(f"{column} = :{column}")
            params[column] = value
    return " WHERE " + " AND ".join(clauses), params


def _condition_summary(query: AuditQuery, page: int, size: int) -> str:
    """审计里只留条件摘要与分页，禁止出现命中记录的具体内容。"""
    parts = ["scope=audit_log"]
    for name, value in (
        ("user_id", query.user_id),
        ("action", query.action),
        ("outcome", query.outcome),
        ("target_id", query.target_id),
        ("grant_id", query.grant_id),
    ):
        if value is not None:
            parts.append(f"{name}={value}")
    parts.append(f"page={page}")
    parts.append(f"size={size}")
    return ";".join(parts)[:512]


async def list_audit_logs(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditRecorder,
    capability_checker: CapabilityChecker,
    policy_session: AsyncSession,
    query: AuditQuery,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> AuditLogPage:
    """按条件分页查询审计日志；先成功写审计再返回数据（fail-closed）。"""
    try:
        await capability_checker(policy_session, principal)
    except PermissionDeniedError:
        await audit.record(
            result_cnt=0,
            query_cond="scope=audit_log;reason=permission_denied",
            outcome="REJECTED",
        )
        raise
    _validate(query, page, size)

    where, params = _clause(query)
    total = int((await session.scalar(text(_COUNT_SQL + where), params)) or 0)
    rows = (
        await session.execute(
            text(_SELECT_SQL + where + _ORDER_SQL),
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()

    await audit.record(
        result_cnt=total,
        query_cond=_condition_summary(query, page, size),
        target_id=query.target_id,
    )
    return AuditLogPage(total=total, page=page, size=size, items=[_view(row) for row in rows])
