"""授权单服务：申请、审批/拒绝、查询，以及跨部门查询时的范围覆盖判定。

- 状态机：1 待审批 → 2 已批准 / 3 已拒绝，其余状态不可再流转；
- 审批/拒绝只允许 sys_admin / security_admin，且禁止自批；
- 变更类操作先写审计再 commit，审计失败回滚（fail-closed）；
- 列表查询先成功写审计再返回数据（fail-closed）。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.policy_service import require_capability
from app.core.errors import (
    AuditUnavailableError,
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
)
from app.shared.principal import Principal
from app.shared.time import now_local

GRANT_TYPE_CROSS_DEPT = 1
GRANT_TYPE_EXPORT = 2
GRANT_TYPE_BURST = 3
GRANT_TYPES = frozenset({GRANT_TYPE_CROSS_DEPT, GRANT_TYPE_EXPORT, GRANT_TYPE_BURST})

GRANT_STATUS_PENDING = 1
GRANT_STATUS_APPROVED = 2
GRANT_STATUS_REJECTED = 3
GRANT_STATUS_REVOKED = 6
GRANT_STATUSES = frozenset(
    {GRANT_STATUS_PENDING, GRANT_STATUS_APPROVED, GRANT_STATUS_REJECTED, 4, 5, GRANT_STATUS_REVOKED}
)

MAX_VALID_DAYS = 90
MAX_SCOPE_TOKENS = 32
MAX_SCOPE_LEN = 512
MAX_PURPOSE_LEN = 16
MAX_NOTE_LEN = 255
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50

_ACTIVE_GRANTS_SQL = text(
    "SELECT grant_id, scope_dept, max_rows FROM auth_grant "
    "WHERE applicant_id = :user_id AND grant_type = :grant_type AND status = :status "
    "AND valid_from <= :now AND valid_to >= :now"
)
_INSERT_SQL = text(
    "INSERT INTO auth_grant "
    "(applicant_id, grant_type, scope_dept, max_rows, valid_from, valid_to, status, purpose, "
    "created_at) "
    "VALUES (:applicant_id, :grant_type, :scope_dept, :max_rows, :valid_from, :valid_to, "
    ":status, :purpose, :created_at)"
)
_GET_SQL = text(
    "SELECT grant_id, applicant_id, grant_type, scope_dept, max_rows, valid_from, valid_to, "
    "approver_id, status, purpose, created_at, decided_at, decision_note, "
    "revoked_at, revoked_by, revoke_reason "
    "FROM auth_grant WHERE grant_id = :grant_id"
)
_DECIDE_SQL = text(
    "UPDATE auth_grant SET status = :status, approver_id = :approver_id, "
    "decided_at = :decided_at, decision_note = :note "
    "WHERE grant_id = :grant_id AND status = :pending"
)
_LIST_SQL = text(
    "SELECT grant_id, applicant_id, grant_type, scope_dept, max_rows, valid_from, valid_to, "
    "approver_id, status, purpose, created_at, decided_at, decision_note, "
    "revoked_at, revoked_by, revoke_reason "
    "FROM auth_grant WHERE applicant_id = :user_id "
    "ORDER BY created_at DESC, grant_id DESC LIMIT :limit OFFSET :offset"
)
_LIST_BY_STATUS_SQL = text(
    "SELECT grant_id, applicant_id, grant_type, scope_dept, max_rows, valid_from, valid_to, "
    "approver_id, status, purpose, created_at, decided_at, decision_note, "
    "revoked_at, revoked_by, revoke_reason "
    "FROM auth_grant WHERE applicant_id = :user_id AND status = :status "
    "ORDER BY created_at DESC, grant_id DESC LIMIT :limit OFFSET :offset"
)
_COUNT_SQL = text("SELECT COUNT(*) FROM auth_grant WHERE applicant_id = :user_id")
_COUNT_BY_STATUS_SQL = text(
    "SELECT COUNT(*) FROM auth_grant WHERE applicant_id = :user_id AND status = :status"
)
_PENDING_LIST_SQL = text(
    "SELECT grant_id, applicant_id, grant_type, scope_dept, max_rows, valid_from, valid_to, "
    "approver_id, status, purpose, created_at, decided_at, decision_note, "
    "revoked_at, revoked_by, revoke_reason "
    "FROM auth_grant WHERE status = :pending "
    "ORDER BY created_at ASC, grant_id ASC LIMIT :limit OFFSET :offset"
)
_PENDING_COUNT_SQL = text("SELECT COUNT(*) FROM auth_grant WHERE status = :pending")
_REVOKE_SQL = text(
    "UPDATE auth_grant SET status = :revoked, revoked_at = :revoked_at, "
    "revoked_by = :revoked_by, revoke_reason = :reason "
    "WHERE grant_id = :grant_id AND status = :approved"
)
_EXTEND_SQL = text(
    "UPDATE auth_grant SET valid_to = :valid_to "
    "WHERE grant_id = :grant_id AND status = :approved"
)


class AuditWriter(Protocol):
    """审计记录器（由路由层的 require_audit 提供，action/主体已在依赖中确定）。"""

    async def record(
        self,
        *,
        result_cnt: int | None = None,
        target_id: str | None = None,
        query_cond: str | None = None,
        grant_id: int | None = None,
        outcome: str | None = None,
    ) -> None: ...


def _tokens(scope_dept: str | None) -> frozenset[str]:
    if not scope_dept:
        return frozenset()
    return frozenset(token.strip() for token in scope_dept.split(",") if token.strip())


@dataclass(frozen=True, slots=True)
class GrantAllowance:
    """命中的授权单及其条数额度；`max_rows` 为空表示未限制。"""

    grant_id: int
    max_rows: int | None


async def find_grant_allowance(
    session: AsyncSession,
    *,
    user_id: str,
    targets: frozenset[str],
    grant_type: int = GRANT_TYPE_CROSS_DEPT,
) -> GrantAllowance | None:
    """返回覆盖全部目标范围的授权单；未覆盖或未配置范围一律视为不覆盖。"""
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
    for grant_id, scope_dept, max_rows in rows:
        if targets <= _tokens(scope_dept):
            return GrantAllowance(int(grant_id), max_rows)
    return None


async def find_grant(
    session: AsyncSession,
    *,
    user_id: str,
    targets: frozenset[str],
    grant_type: int = GRANT_TYPE_CROSS_DEPT,
) -> int | None:
    """返回覆盖全部目标范围的授权单 ID；未覆盖或未配置范围一律视为不覆盖。"""
    allowance = await find_grant_allowance(
        session, user_id=user_id, targets=targets, grant_type=grant_type
    )
    return allowance.grant_id if allowance is not None else None


@dataclass(frozen=True, slots=True)
class GrantView:
    grant_id: int
    applicant_id: str
    grant_type: int
    scope_dept: str | None
    max_rows: int | None
    valid_from: datetime
    valid_to: datetime
    approver_id: str | None
    status: int
    purpose: str | None
    created_at: datetime
    decided_at: datetime | None
    decision_note: str | None
    revoked_at: datetime | None
    revoked_by: str | None
    revoke_reason: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "grant_id": self.grant_id,
            "applicant_id": self.applicant_id,
            "grant_type": self.grant_type,
            "scope_dept": [
                token.strip() for token in (self.scope_dept or "").split(",") if token.strip()
            ],
            "max_rows": self.max_rows,
            "valid_from": self.valid_from.isoformat(sep=" "),
            "valid_to": self.valid_to.isoformat(sep=" "),
            "approver_id": self.approver_id,
            "status": self.status,
            "purpose": self.purpose,
            "created_at": self.created_at.isoformat(sep=" "),
            "decided_at": self.decided_at.isoformat(sep=" ") if self.decided_at else None,
            "decision_note": self.decision_note,
            "revoked_at": self.revoked_at.isoformat(sep=" ") if self.revoked_at else None,
            "revoked_by": self.revoked_by,
            "revoke_reason": self.revoke_reason,
        }


@dataclass(frozen=True, slots=True)
class GrantPage:
    total: int
    page: int
    size: int
    items: list[GrantView]

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "page": self.page,
            "size": self.size,
            "items": [item.to_dict() for item in self.items],
        }


def _view(row: Any) -> GrantView:
    return GrantView(
        grant_id=int(row[0]),
        applicant_id=row[1],
        grant_type=int(row[2]),
        scope_dept=row[3],
        max_rows=row[4],
        valid_from=row[5],
        valid_to=row[6],
        approver_id=row[7],
        status=int(row[8]),
        purpose=row[9],
        created_at=row[10],
        decided_at=row[11],
        decision_note=row[12],
        revoked_at=row[13],
        revoked_by=row[14],
        revoke_reason=row[15],
    )


def normalize_scope(scope_dept: list[str]) -> str:
    """范围编码去空白、去重并保持顺序，统一以逗号分隔存储。"""
    tokens: list[str] = []
    for raw in scope_dept:
        token = raw.strip()
        if not token:
            continue
        if len(token) > 32:
            raise InvalidParamError("范围编码长度不得超过 32 字符")
        if token not in tokens:
            tokens.append(token)
    if not tokens:
        raise InvalidParamError("授权范围不能为空")
    if len(tokens) > MAX_SCOPE_TOKENS:
        raise InvalidParamError(f"授权范围编码不得超过 {MAX_SCOPE_TOKENS} 个")
    joined = ",".join(tokens)
    if len(joined) > MAX_SCOPE_LEN:
        raise InvalidParamError("授权范围编码总长度超过上限")
    return joined


def _validate_application(
    *,
    grant_type: int,
    max_rows: int | None,
    valid_from: datetime,
    valid_to: datetime,
    purpose: str | None,
) -> None:
    if grant_type not in GRANT_TYPES:
        raise InvalidParamError("授权类型必须为 1、2 或 3")
    if valid_to <= valid_from:
        raise InvalidParamError("生效截止时间必须晚于生效开始时间")
    if valid_to - valid_from > timedelta(days=MAX_VALID_DAYS):
        raise InvalidParamError(f"授权有效期不得超过 {MAX_VALID_DAYS} 天")
    if max_rows is not None and max_rows <= 0:
        raise InvalidParamError("条数上限必须为正整数")
    if purpose is not None and len(purpose) > MAX_PURPOSE_LEN:
        raise InvalidParamError(f"用途编码长度不得超过 {MAX_PURPOSE_LEN} 字符")


async def _write_audit(
    audit: AuditWriter,
    *,
    target_id: str | None,
    outcome: str,
    result_cnt: int | None = None,
    query_cond: str | None = None,
    grant_id: int | None = None,
) -> None:
    """审计写失败即抛 503（fail-closed），由调用方回滚主库事务。"""
    try:
        await audit.record(
            result_cnt=result_cnt,
            target_id=target_id,
            query_cond=query_cond,
            grant_id=grant_id,
            outcome=outcome,
        )
    except Exception as exc:
        raise AuditUnavailableError() from exc


async def apply_grant(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_type: int,
    scope_dept: list[str],
    valid_from: datetime,
    valid_to: datetime,
    max_rows: int | None = None,
    purpose: str | None = None,
) -> GrantView:
    """提交授权申请，初始状态为待审批。"""
    try:
        await require_capability(
            session,
            principal=principal,
            resource="grants",
            action="apply",
            message="无权提交授权申请",
        )
    except PermissionDeniedError:
        await _write_audit(
            audit,
            target_id=principal.user_id,
            outcome="REJECTED",
            result_cnt=0,
            query_cond="op=apply_grant;reason=permission_denied",
        )
        raise
    try:
        scope = normalize_scope(scope_dept)
        _validate_application(
            grant_type=grant_type,
            max_rows=max_rows,
            valid_from=valid_from,
            valid_to=valid_to,
            purpose=purpose,
        )
    except InvalidParamError:
        await _write_audit(
            audit,
            target_id=principal.user_id,
            outcome="REJECTED",
            result_cnt=0,
            query_cond="op=apply_grant;reason=invalid_param",
        )
        raise
    created_at = now_local()
    try:
        result = await session.execute(
            _INSERT_SQL,
            {
                "applicant_id": principal.user_id,
                "grant_type": grant_type,
                "scope_dept": scope,
                "max_rows": max_rows,
                "valid_from": valid_from,
                "valid_to": valid_to,
                "status": GRANT_STATUS_PENDING,
                "purpose": purpose,
                "created_at": created_at,
            },
        )
        grant_id = int(getattr(result, "lastrowid", None) or 0)
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="ATTEMPT",
            query_cond=f"grant_type={grant_type};scope_cnt={len(_tokens(scope))}",
            grant_id=grant_id,
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 主库已提交，补记成功；补记失败则按审计不可用拒绝本次响应（数据已生效）
    await _write_audit(
        audit,
        target_id=str(grant_id),
        outcome="SUCCESS",
        query_cond=f"grant_type={grant_type};scope_cnt={len(_tokens(scope))}",
        grant_id=grant_id,
    )

    row = (await session.execute(_GET_SQL, {"grant_id": grant_id})).first()
    if row is None:  # pragma: no cover - 刚插入即丢失属于存储异常
        raise NotFoundError("授权单不存在")
    return _view(row)


async def _decide(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_id: int,
    status: int,
    note: str | None,
) -> GrantView:
    try:
        await require_capability(
            session,
            principal=principal,
            resource="grants",
            action="approve",
            message="仅系统管理员或安全管理员可审批授权单",
        )
    except PermissionDeniedError:
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="REJECTED",
            result_cnt=0,
            query_cond=f"status={status};reason=permission_denied",
            grant_id=grant_id,
        )
        raise
    if note is not None and len(note) > MAX_NOTE_LEN:
        raise InvalidParamError(f"审批意见不得超过 {MAX_NOTE_LEN} 字符")

    row = (await session.execute(_GET_SQL, {"grant_id": grant_id})).first()
    if row is None:
        raise NotFoundError("授权单不存在")
    current = _view(row)
    if current.applicant_id == principal.user_id:
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="REJECTED",
            result_cnt=0,
            query_cond=f"status={status};reason=self_approval",
            grant_id=grant_id,
        )
        raise PermissionDeniedError("不得审批本人提交的授权单")
    if current.status != GRANT_STATUS_PENDING:
        raise InvalidParamError("该授权单已处理，不能重复审批")

    decided_at = now_local()
    try:
        result = await session.execute(
            _DECIDE_SQL,
            {
                "status": status,
                "approver_id": principal.user_id,
                "decided_at": decided_at,
                "note": note,
                "grant_id": grant_id,
                "pending": GRANT_STATUS_PENDING,
            },
        )
        if (getattr(result, "rowcount", 0) or 0) != 1:
            # 并发下已被他人处理：由外层统一回滚后按冲突处理
            raise InvalidParamError("该授权单已处理，不能重复审批")
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="ATTEMPT",
            query_cond=f"status={status}",
            grant_id=grant_id,
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 主库已提交，补记成功；补记失败则按审计不可用拒绝本次响应（数据已生效）
    await _write_audit(
        audit,
        target_id=str(grant_id),
        outcome="SUCCESS",
        query_cond=f"status={status}",
        grant_id=grant_id,
    )

    updated = (await session.execute(_GET_SQL, {"grant_id": grant_id})).first()
    if updated is None:  # pragma: no cover
        raise NotFoundError("授权单不存在")
    return _view(updated)


async def approve_grant(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_id: int,
    note: str | None = None,
) -> GrantView:
    return await _decide(
        session,
        principal=principal,
        audit=audit,
        grant_id=grant_id,
        status=GRANT_STATUS_APPROVED,
        note=note,
    )


async def reject_grant(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_id: int,
    note: str,
) -> GrantView:
    if not note.strip():
        raise InvalidParamError("拒绝时必须填写审批意见")
    return await _decide(
        session,
        principal=principal,
        audit=audit,
        grant_id=grant_id,
        status=GRANT_STATUS_REJECTED,
        note=note.strip(),
    )


async def list_my_grants(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    status: int | None = None,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> GrantPage:
    """本人授权单，按创建时间倒序；先成功写审计再返回。"""
    if status is not None and status not in GRANT_STATUSES:
        raise InvalidParamError("授权单状态取值不合法")
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise InvalidParamError(f"每页条数必须在 1 到 {MAX_PAGE_SIZE} 之间")

    params: dict[str, object] = {"user_id": principal.user_id}
    if status is not None:
        params["status"] = status
        total = int((await session.scalar(_COUNT_BY_STATUS_SQL, params)) or 0)
        rows = (
            await session.execute(
                _LIST_BY_STATUS_SQL,
                {**params, "limit": size, "offset": (page - 1) * size},
            )
        ).all()
    else:
        total = int((await session.scalar(_COUNT_SQL, params)) or 0)
        rows = (
            await session.execute(_LIST_SQL, {**params, "limit": size, "offset": (page - 1) * size})
        ).all()

    await _write_audit(
        audit,
        target_id=principal.user_id,
        outcome="SUCCESS",
        result_cnt=total,
        query_cond=f"scope=mine;status={status};page={page};size={size}",
    )
    return GrantPage(total=total, page=page, size=size, items=[_view(row) for row in rows])


async def list_pending_grants(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> GrantPage:
    """待审批授权单，按创建时间正序（先到先审）；先成功写审计再返回。"""
    try:
        await require_capability(
            session,
            principal=principal,
            resource="grants",
            action="approve",
            message="仅系统管理员或安全管理员可查看待审批授权单",
        )
    except PermissionDeniedError:
        await _write_audit(
            audit,
            target_id=principal.user_id,
            outcome="REJECTED",
            result_cnt=0,
            query_cond=f"scope=pending;page={page};size={size};reason=permission_denied",
        )
        raise
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise InvalidParamError(f"每页条数必须在 1 到 {MAX_PAGE_SIZE} 之间")

    params: dict[str, object] = {"pending": GRANT_STATUS_PENDING}
    total = int((await session.scalar(_PENDING_COUNT_SQL, params)) or 0)
    rows = (
        await session.execute(
            _PENDING_LIST_SQL,
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()

    await _write_audit(
        audit,
        target_id=principal.user_id,
        outcome="SUCCESS",
        result_cnt=total,
        query_cond=f"scope=pending;page={page};size={size}",
    )
    return GrantPage(total=total, page=page, size=size, items=[_view(row) for row in rows])


async def _load(session: AsyncSession, grant_id: int) -> GrantView:
    row = (await session.execute(_GET_SQL, {"grant_id": grant_id})).first()
    if row is None:
        raise NotFoundError("授权单不存在")
    return _view(row)


async def _ensure_owner_or_approver(
    session: AsyncSession,
    principal: Principal,
    view: GrantView,
    *,
    resource: str,
    action: str,
    audit: AuditWriter,
    query_cond: str,
) -> None:
    """本人可查看/撤销自己的授权单；其余人按策略表中的审批类能力放行。"""
    if principal.user_id == view.applicant_id:
        return
    try:
        await require_capability(
            session,
            principal=principal,
            resource=resource,
            action=action,
            message="仅申请人本人或审批角色可执行该操作",
        )
    except PermissionDeniedError:
        await _write_audit(
            audit,
            target_id=str(view.grant_id),
            outcome="REJECTED",
            result_cnt=0,
            query_cond=f"{query_cond};reason=permission_denied",
            grant_id=view.grant_id,
        )
        raise


async def get_grant(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_id: int,
) -> GrantView:
    """授权单详情：先成功写审计再返回（fail-closed）。"""
    view = await _load(session, grant_id)
    await _ensure_owner_or_approver(
        session,
        principal,
        view,
        resource="grants",
        action="approve",
        audit=audit,
        query_cond="scope=grant_detail",
    )

    await _write_audit(
        audit,
        target_id=str(grant_id),
        outcome="SUCCESS",
        result_cnt=1,
        query_cond="scope=grant_detail",
    )
    return view


async def revoke_grant(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_id: int,
    reason: str,
) -> GrantView:
    """撤销已批准的授权单：本人或审批角色可撤销，原因必填，撤销后立即失效。"""
    note = reason.strip()
    if not note:
        raise InvalidParamError("撤销时必须填写撤销原因")
    if len(note) > MAX_NOTE_LEN:
        raise InvalidParamError(f"撤销原因不得超过 {MAX_NOTE_LEN} 字符")

    current = await _load(session, grant_id)
    await _ensure_owner_or_approver(
        session,
        principal,
        current,
        resource="grants",
        action="revoke",
        audit=audit,
        query_cond=f"status={GRANT_STATUS_REVOKED}",
    )
    if current.status != GRANT_STATUS_APPROVED:
        raise InvalidParamError("仅已批准的授权单可撤销")

    try:
        result = await session.execute(
            _REVOKE_SQL,
            {
                "revoked": GRANT_STATUS_REVOKED,
                "revoked_at": now_local(),
                "revoked_by": principal.user_id,
                "reason": note,
                "grant_id": grant_id,
                "approved": GRANT_STATUS_APPROVED,
            },
        )
        if (getattr(result, "rowcount", 0) or 0) != 1:
            raise InvalidParamError("该授权单状态已变化，不能撤销")
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="ATTEMPT",
            query_cond=f"status={GRANT_STATUS_REVOKED}",
            grant_id=grant_id,
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 主库已提交，补记成功；补记失败则按审计不可用拒绝本次响应（撤销已生效）
    await _write_audit(
        audit,
        target_id=str(grant_id),
        outcome="SUCCESS",
        query_cond=f"status={GRANT_STATUS_REVOKED}",
        grant_id=grant_id,
    )
    return await _load(session, grant_id)


async def extend_grant(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    grant_id: int,
    valid_to: datetime,
) -> GrantView:
    """延期已批准的授权单：只能延后不能缩短，延长后总有效期仍受上限约束。"""
    try:
        await require_capability(
            session,
            principal=principal,
            resource="grants",
            action="extend",
            message="仅系统管理员或安全管理员可延期授权单",
        )
    except PermissionDeniedError:
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="REJECTED",
            result_cnt=0,
            query_cond="op=extend_grant;reason=permission_denied",
            grant_id=grant_id,
        )
        raise

    current = await _load(session, grant_id)
    if current.status != GRANT_STATUS_APPROVED:
        raise InvalidParamError("仅已批准的授权单可延期")
    if valid_to <= current.valid_to:
        raise InvalidParamError("延期后的截止时间必须晚于当前截止时间")
    if valid_to - current.valid_from > timedelta(days=MAX_VALID_DAYS):
        raise InvalidParamError(f"授权有效期不得超过 {MAX_VALID_DAYS} 天")

    try:
        result = await session.execute(
            _EXTEND_SQL,
            {
                "valid_to": valid_to,
                "grant_id": grant_id,
                "approved": GRANT_STATUS_APPROVED,
            },
        )
        if (getattr(result, "rowcount", 0) or 0) != 1:
            raise InvalidParamError("该授权单状态已变化，不能延期")
        await _write_audit(
            audit,
            target_id=str(grant_id),
            outcome="ATTEMPT",
            query_cond=f"valid_to={valid_to.isoformat(sep=' ', timespec='minutes')}",
            grant_id=grant_id,
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 主库已提交，补记成功；补记失败则按审计不可用拒绝本次响应（延期已生效）
    await _write_audit(
        audit,
        target_id=str(grant_id),
        outcome="SUCCESS",
        query_cond=f"valid_to={valid_to.isoformat(sep=' ', timespec='minutes')}",
        grant_id=grant_id,
    )
    return await _load(session, grant_id)
