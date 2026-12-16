"""Casbin 策略：能力目录、模型定义与执行器。

模型等价于官方 RBAC 配置（直接在代码中定义，避免依赖打包非 Python 资源文件）：

    [request_definition]
    r = sub, obj, act
    [policy_definition]
    p = sub, obj, act
    [role_definition]
    g = _, _
    [policy_effect]
    e = some(where (p.eft == allow))
    [matchers]
    m = g(r.sub, p.sub) && r.obj == p.obj && r.act == p.act

能力 =（资源, 动作）二元组。角色到能力的对应关系只存在主库 `casbin_rule` 表，
本文件只提供目录、模型与执行器；读写数据库见 `policy_service`，接口见 `policy_router`。

sys_admin 的兜底能力在 `is_allowed` 中硬编码：即便策略表被误删也不会锁死系统。
"""

from collections.abc import Iterable
from typing import Any

import casbin
from casbin.model import Model

from app.core.errors import InvalidParamError

ROLES = frozenset(
    {"sys_admin", "security_admin", "audit_admin", "dept_admin", "building_admin", "viewer"}
)

SUPER_ROLE = "sys_admin"

# 可授权能力白名单：新增能力必须同时补前端字典与种子策略，不接受 `*` 通配
CAPABILITIES: frozenset[tuple[str, str]] = frozenset(
    {
        ("person", "read"),
        ("person", "consent"),
        ("person", "export"),
        ("person", "import"),
        ("access", "read"),
        ("diagnose", "read"),
        ("grants", "read"),
        ("grants", "apply"),
        ("grants", "approve"),
        ("grants", "extend"),
        ("grants", "revoke"),
        ("ops", "read"),
        ("ops", "retry"),
        ("audit", "read"),
        ("policy", "read"),
        ("policy", "manage"),
    }
)

POLICY_READ = ("policy", "read")
POLICY_MANAGE = ("policy", "manage")

_cached_rules: frozenset[tuple[str, str, str]] | None = None
_cached_enforcer: Any = None


def validate_policy(*, role: str, resource: str, action: str) -> tuple[str, str, str]:
    """角色与能力必须命中白名单，防止通过未知角色或通配符提权。"""
    if role not in ROLES:
        raise InvalidParamError("角色不在允许范围内")
    if (resource, action) not in CAPABILITIES:
        raise InvalidParamError("能力不在允许范围内")
    return role, resource, action


def _new_enforcer() -> Any:
    model = Model()
    model.add_def("r", "r", "sub, obj, act")
    model.add_def("p", "p", "sub, obj, act")
    model.add_def("g", "g", "_, _")
    model.add_def("e", "e", "some(where (p.eft == allow))")
    model.add_def("m", "m", "g(r.sub, p.sub) && r.obj == p.obj && r.act == p.act")
    return casbin.Enforcer(model)


def enforcer_for(rules: Iterable[tuple[str, str, str]]) -> Any:
    """按策略内容缓存执行器：内容一变即重建，写入后无需显式失效。"""
    global _cached_enforcer, _cached_rules
    snapshot = frozenset(rules)
    if _cached_enforcer is not None and _cached_rules == snapshot:
        return _cached_enforcer
    enforcer = _new_enforcer()
    for role, resource, action in snapshot:
        enforcer.add_policy(role, resource, action)
    _cached_enforcer = enforcer
    _cached_rules = snapshot
    return enforcer


def is_allowed(
    rules: Iterable[tuple[str, str, str]], *, role: str, resource: str, action: str
) -> bool:
    """判定角色是否具备某项能力；不在能力目录内一律拒绝。"""
    if (resource, action) not in CAPABILITIES:
        return False
    if role == SUPER_ROLE:
        return True
    return bool(enforcer_for(rules).enforce(role, resource, action))


def capabilities_of(rules: Iterable[tuple[str, str, str]], role: str) -> list[str]:
    """角色当前具备的能力清单（`资源:动作`），供 /auth/me 下发前端做界面门禁。

    只是界面显隐依据，服务端仍按各自 service 层的判定执行，前端清单不可信。
    """
    snapshot = tuple(rules)
    return sorted(
        f"{resource}:{action}"
        for resource, action in CAPABILITIES
        if is_allowed(snapshot, role=role, resource=resource, action=action)
    )
