"""Casbin 策略管理服务。

- 策略只读写主库 `casbin_rule`，执行器缓存按策略内容自动失效（见 `policy.enforcer_for`）；
- 查询先成功写审计再返回数据（fail-closed）；
- 变更先记 ATTEMPT → commit → 补记 SUCCESS，审计或提交失败一律回滚；
- 角色与能力白名单校验、以及「谁能改策略」的判定都在本层完成，路由层不做权限判定。
"""

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.policy import (
    POLICY_MANAGE,
    POLICY_READ,
    capabilities_of,
    is_allowed,
    validate_policy,
)
from app.core.errors import (
    AuditUnavailableError,
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
)
from app.shared.principal import Principal

_LIST_SQL = text("SELECT v0, v1, v2 FROM casbin_rule WHERE ptype = 'p' ORDER BY v0, v1, v2")
_EXISTS_SQL = text(
    "SELECT COUNT(*) FROM casbin_rule "
    "WHERE ptype = 'p' AND v0 = :role AND v1 = :resource AND v2 = :action"
)
_INSERT_SQL = text(
    "INSERT INTO casbin_rule (ptype, v0, v1, v2) VALUES ('p', :role, :resource, :action)"
)
_DELETE_SQL = text(
    "DELETE FROM casbin_rule "
    "WHERE ptype = 'p' AND v0 = :role AND v1 = :resource AND v2 = :action"
)

DENIED_MESSAGE = "仅系统管理员可维护访问策略"


class AuditWriter(Protocol):
    """审计记录器（由路由层的 require_audit 提供，action 与主体已在依赖中确定）。"""

    async def record(
        self,
        *,
        result_cnt: int | None = None,
        target_id: str | None = None,
        query_cond: str | None = None,
        outcome: str | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class PolicyRule:
    role: str
    resource: str
    action: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "resource": self.resource, "action": self.action}


@dataclass(frozen=True, slots=True)
class PolicyList:
    total: int
    items: list[PolicyRule]

    def to_dict(self) -> dict[str, object]:
        return {"total": self.total, "items": [item.to_dict() for item in self.items]}


async def _load_rules(session: AsyncSession) -> list[PolicyRule]:
    rows = (await session.execute(_LIST_SQL)).all()
    return [
        PolicyRule(str(row[0]), str(row[1]), str(row[2]))
        for row in rows
        if row[0] is not None and row[1] is not None and row[2] is not None
    ]


def _tuples(rules: list[PolicyRule]) -> list[tuple[str, str, str]]:
    return [(rule.role, rule.resource, rule.action) for rule in rules]


async def _ensure_allowed(
    rules: list[PolicyRule],
    principal: Principal,
    capability: tuple[str, str],
    *,
    audit: AuditWriter,
    target_id: str,
    query_cond: str,
) -> None:
    if not is_allowed(
        _tuples(rules), role=principal.role, resource=capability[0], action=capability[1]
    ):
        await _write_audit(
            audit,
            target_id=target_id,
            outcome="REJECTED",
            result_cnt=0,
            query_cond=query_cond,
        )
        raise PermissionDeniedError(DENIED_MESSAGE)


async def _write_audit(
    audit: AuditWriter,
    *,
    target_id: str | None,
    outcome: str,
    result_cnt: int | None = None,
    query_cond: str | None = None,
) -> None:
    """审计写失败即抛 503（fail-closed），由调用方回滚主库事务。"""
    try:
        await audit.record(
            result_cnt=result_cnt,
            target_id=target_id,
            query_cond=query_cond,
            outcome=outcome,
        )
    except Exception as exc:
        raise AuditUnavailableError() from exc


def _normalize(*, role: str, resource: str, action: str) -> tuple[str, str, str]:
    return validate_policy(role=role.strip(), resource=resource.strip(), action=action.strip())


async def require_capability(
    session: AsyncSession,
    *,
    principal: Principal,
    resource: str,
    action: str,
    message: str,
) -> None:
    """按策略表判定角色能力，拒绝即抛 403。

    策略表是角色能力的唯一事实来源，业务模块不再硬编码角色集合；
    本函数只读不写审计，端点自身的 fail-closed 审计照常执行。
    """
    rules = await _load_rules(session)
    if not is_allowed(_tuples(rules), role=principal.role, resource=resource, action=action):
        raise PermissionDeniedError(message)


async def capabilities_for(session: AsyncSession, role: str) -> list[str]:
    """当前角色的能力清单，供 /auth/me 下发前端做菜单/按钮显隐。

    不单独写审计：调用方（/auth/me）已按 fail-closed 记录本次查询。
    """
    return capabilities_of(_tuples(await _load_rules(session)), role)


async def list_policies(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
) -> PolicyList:
    """策略清单：先成功写审计再返回（fail-closed）。"""
    rules = await _load_rules(session)
    await _ensure_allowed(
        rules,
        principal,
        POLICY_READ,
        audit=audit,
        target_id="casbin_rule",
        query_cond="scope=policies;reason=permission_denied",
    )

    await _write_audit(
        audit,
        target_id="casbin_rule",
        outcome="SUCCESS",
        result_cnt=len(rules),
        query_cond="scope=policies",
    )
    return PolicyList(total=len(rules), items=rules)


async def add_policy(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    role: str,
    resource: str,
    action: str,
) -> PolicyRule:
    """新增一条角色能力；重复授权视为参数错误，不做静默幂等。"""
    try:
        rule_role, rule_resource, rule_action = _normalize(
            role=role, resource=resource, action=action
        )
    except InvalidParamError:
        await _write_audit(
            audit,
            target_id="casbin_rule",
            outcome="REJECTED",
            result_cnt=0,
            query_cond="op=add_policy;reason=invalid_param",
        )
        raise
    query_cond = f"resource={rule_resource};action={rule_action}"
    await _ensure_allowed(
        await _load_rules(session),
        principal,
        POLICY_MANAGE,
        audit=audit,
        target_id=rule_role,
        query_cond=f"{query_cond};reason=permission_denied",
    )

    params = {"role": rule_role, "resource": rule_resource, "action": rule_action}
    if int((await session.scalar(_EXISTS_SQL, params)) or 0) > 0:
        raise InvalidParamError("该策略已存在")

    try:
        await session.execute(_INSERT_SQL, params)
        await _write_audit(audit, target_id=rule_role, outcome="ATTEMPT", query_cond=query_cond)
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 主库已提交，补记成功；补记失败则按审计不可用拒绝本次响应（数据已生效）
    await _write_audit(audit, target_id=rule_role, outcome="SUCCESS", query_cond=query_cond)
    return PolicyRule(rule_role, rule_resource, rule_action)


async def remove_policy(
    session: AsyncSession,
    *,
    principal: Principal,
    audit: AuditWriter,
    role: str,
    resource: str,
    action: str,
) -> PolicyRule:
    """删除一条角色能力；不存在按 404 处理，不做静默成功。"""
    try:
        rule_role, rule_resource, rule_action = _normalize(
            role=role, resource=resource, action=action
        )
    except InvalidParamError:
        await _write_audit(
            audit,
            target_id="casbin_rule",
            outcome="REJECTED",
            result_cnt=0,
            query_cond="op=remove_policy;reason=invalid_param",
        )
        raise
    query_cond = f"resource={rule_resource};action={rule_action}"
    await _ensure_allowed(
        await _load_rules(session),
        principal,
        POLICY_MANAGE,
        audit=audit,
        target_id=rule_role,
        query_cond=f"{query_cond};reason=permission_denied",
    )

    params = {"role": rule_role, "resource": rule_resource, "action": rule_action}
    try:
        result = await session.execute(_DELETE_SQL, params)
        if (getattr(result, "rowcount", 0) or 0) != 1:
            raise NotFoundError("策略不存在")
        await _write_audit(audit, target_id=rule_role, outcome="ATTEMPT", query_cond=query_cond)
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    # 主库已提交，补记成功；补记失败则按审计不可用拒绝本次响应（数据已生效）
    await _write_audit(audit, target_id=rule_role, outcome="SUCCESS", query_cond=query_cond)
    return PolicyRule(rule_role, rule_resource, rule_action)
