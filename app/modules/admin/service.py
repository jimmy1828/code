"""授权单服务：跨部门查询必须凭有效授权单，范围覆盖按 fail-closed 判定。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.time import now_local

GRANT_TYPE_CROSS_DEPT = 1
GRANT_STATUS_APPROVED = 2

_ACTIVE_GRANTS_SQL = text(
    "SELECT grant_id, scope_dept, max_rows FROM auth_grant "
    "WHERE applicant_id = :user_id AND grant_type = :grant_type AND status = :status "
    "AND valid_from <= :now AND valid_to >= :now"
)


def _tokens(scope_dept: str | None) -> frozenset[str]:
    if not scope_dept:
        return frozenset()
    return frozenset(token.strip() for token in scope_dept.split(",") if token.strip())


async def find_grant(
    session: AsyncSession,
    *,
    user_id: str,
    targets: frozenset[str],
    grant_type: int = GRANT_TYPE_CROSS_DEPT,
) -> int | None:
    """返回覆盖全部目标范围的授权单 ID；未覆盖或未配置范围一律视为不覆盖。"""
    if not targets:
        return None
    rows = (
        await session.execute(
            _ACTIVE_GRANTS_SQL,
            {
                "user_id": user_id,
                "grant_type": grant_type,
                "status": GRANT_STATUS_APPROVED,
                "now": now_local(),
            },
        )
    ).all()
    for grant_id, scope_dept, _max_rows in rows:
        if targets <= _tokens(scope_dept):
            return int(grant_id)
    return None
