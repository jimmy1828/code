"""Casbin 策略单测：能力白名单、角色判定、审计 fail-closed、重复与缺失处理。"""

import pytest

from app.auth.policy import CAPABILITIES, is_allowed
from app.auth.policy_service import add_policy, capabilities_for, list_policies, remove_policy
from app.core.errors import (
    AuditUnavailableError,
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
)
from app.shared.principal import Principal

SEED = [
    ("sys_admin", "policy", "manage"),
    ("sys_admin", "policy", "read"),
    ("security_admin", "grants", "approve"),
    ("viewer", "person", "read"),
]


class _Result:
    def __init__(self, rows: list[tuple[object, ...]] | None = None, *, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class _Session:
    def __init__(
        self,
        rules: list[tuple[str, str, str]] | None = None,
        *,
        exists: int = 0,
        delete_rowcount: int = 1,
        commit_error: bool = False,
    ) -> None:
        self.rules = SEED if rules is None else rules
        self.exists = exists
        self.delete_rowcount = delete_rowcount
        self.commit_error = commit_error
        self.commits = 0
        self.rollbacks = 0
        self.inserted: list[dict[str, object]] = []
        self.deleted: list[dict[str, object]] = []

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        sql = str(stmt)
        if sql.startswith("SELECT v0, v1, v2 FROM casbin_rule"):
            return _Result(list(self.rules))
        if sql.startswith("INSERT INTO casbin_rule"):
            assert params is not None
            self.inserted.append(params)
            return _Result()

        if sql.startswith("DELETE FROM casbin_rule"):
            assert params is not None
            self.deleted.append(params)
            return _Result(rowcount=self.delete_rowcount)
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        return self.exists

    async def commit(self) -> None:
        self.commits += 1
        if self.commit_error:
            raise RuntimeError("commit failed")

    async def rollback(self) -> None:
        self.rollbacks += 1


class _Audit:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        if self.fail:
            raise RuntimeError("audit down")
        self.calls.append(kwargs)


def _admin(role: str = "sys_admin", user_id: str = "admin1") -> Principal:
    return Principal(user_id, role)


async def test_list_policies_audits_before_returning() -> None:
    session = _Session()
    audit = _Audit()

    result = await list_policies(session, principal=_admin(), audit=audit)  # type: ignore[arg-type]

    assert result.total == len(SEED)
    assert result.items[0].role == "sys_admin"
    assert len(audit.calls) == 1
    assert audit.calls[0]["outcome"] == "SUCCESS"
    assert audit.calls[0]["result_cnt"] == len(SEED)


async def test_list_policies_denied_for_role_without_capability() -> None:
    audit = _Audit()
    with pytest.raises(PermissionDeniedError):
        await list_policies(_Session(), principal=_admin("dept_admin"), audit=audit)  # type: ignore[arg-type]

    assert [call["outcome"] for call in audit.calls] == ["REJECTED"]
    assert audit.calls[0]["result_cnt"] == 0
    assert audit.calls[0]["target_id"] == "casbin_rule"


async def test_list_policies_audit_failure_is_fail_closed() -> None:
    with pytest.raises(AuditUnavailableError):
        await list_policies(_Session(), principal=_admin(), audit=_Audit(fail=True))  # type: ignore[arg-type]


async def test_list_policies_allowed_for_audit_admin_seeded_read() -> None:
    rules = [("audit_admin", "policy", "read")]
    result = await list_policies(
        _Session(rules),
        principal=_admin("audit_admin"),
        audit=_Audit(),  # type: ignore[arg-type]
    )
    assert result.total == 1


async def test_add_policy_inserts_and_audits_round_trip() -> None:
    session = _Session()
    audit = _Audit()

    rule = await add_policy(
        session,  # type: ignore[arg-type]
        principal=_admin(),
        audit=audit,
        role="dept_admin",
        resource="person",
        action="export",
    )

    assert rule.role == "dept_admin"
    assert session.inserted == [{"role": "dept_admin", "resource": "person", "action": "export"}]
    assert session.commits == 1
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]
    assert audit.calls[0]["target_id"] == "dept_admin"


async def test_add_policy_rejects_duplicate() -> None:
    session = _Session(exists=1)
    audit = _Audit()

    with pytest.raises(InvalidParamError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="viewer",
            resource="person",
            action="read",
        )

    assert session.inserted == []
    assert audit.calls == []


async def test_add_policy_rejects_unknown_role_and_capability() -> None:
    session = _Session()
    audit = _Audit()

    with pytest.raises(InvalidParamError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="root",
            resource="person",
            action="read",
        )
    with pytest.raises(InvalidParamError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="viewer",
            resource="person",
            action="delete",
        )
    with pytest.raises(InvalidParamError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="viewer",
            resource="*",
            action="*",
        )

    assert session.inserted == []
    assert len(audit.calls) == 3
    assert [call["outcome"] for call in audit.calls] == ["REJECTED", "REJECTED", "REJECTED"]
    assert all(call["result_cnt"] == 0 for call in audit.calls)
    assert audit.calls[0]["target_id"] == "casbin_rule"
    assert audit.calls[0]["query_cond"] == "op=add_policy;reason=invalid_param"


async def test_add_policy_invalid_param_audit_failure_is_fail_closed() -> None:
    session = _Session()
    with pytest.raises(AuditUnavailableError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=_Audit(fail=True),
            role="root",
            resource="person",
            action="read",
        )
    assert session.inserted == []


async def test_remove_policy_rejects_unknown_role_with_rejected_audit() -> None:
    session = _Session()
    audit = _Audit()

    with pytest.raises(InvalidParamError):
        await remove_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="",
            resource="person",
            action="read",
        )

    assert session.deleted == []
    assert len(audit.calls) == 1
    assert audit.calls[0]["outcome"] == "REJECTED"
    assert audit.calls[0]["result_cnt"] == 0
    assert audit.calls[0]["query_cond"] == "op=remove_policy;reason=invalid_param"


async def test_add_policy_denied_for_non_admin() -> None:
    session = _Session()
    audit = _Audit()

    with pytest.raises(PermissionDeniedError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin("viewer"),
            audit=audit,
            role="viewer",
            resource="person",
            action="read",
        )

    assert session.inserted == []
    assert [call["outcome"] for call in audit.calls] == ["REJECTED"]
    assert audit.calls[0]["result_cnt"] == 0
    assert audit.calls[0]["target_id"] == "viewer"


async def test_add_policy_denied_audit_failure_is_fail_closed() -> None:
    session = _Session()
    with pytest.raises(AuditUnavailableError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin("viewer"),
            audit=_Audit(fail=True),
            role="viewer",
            resource="person",
            action="read",
        )
    assert session.inserted == []


async def test_add_policy_commit_failure_leaves_only_attempt() -> None:
    session = _Session(commit_error=True)
    audit = _Audit()

    with pytest.raises(RuntimeError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="viewer",
            resource="person",
            action="read",
        )

    assert session.rollbacks == 1
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT"]


async def test_add_policy_audit_failure_rolls_back() -> None:
    session = _Session()

    with pytest.raises(AuditUnavailableError):
        await add_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=_Audit(fail=True),
            role="viewer",
            resource="person",
            action="read",
        )

    assert session.rollbacks == 1
    assert session.commits == 0


async def test_remove_policy_deletes_and_audits() -> None:
    session = _Session()
    audit = _Audit()

    rule = await remove_policy(
        session,  # type: ignore[arg-type]
        principal=_admin(),
        audit=audit,
        role="security_admin",
        resource="grants",
        action="approve",
    )

    assert rule.action == "approve"
    assert session.deleted == [
        {"role": "security_admin", "resource": "grants", "action": "approve"}
    ]
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]


async def test_remove_policy_missing_returns_not_found() -> None:
    session = _Session(delete_rowcount=0)
    audit = _Audit()

    with pytest.raises(NotFoundError):
        await remove_policy(
            session,  # type: ignore[arg-type]
            principal=_admin(),
            audit=audit,
            role="viewer",
            resource="person",
            action="read",
        )

    assert session.rollbacks == 1
    assert audit.calls == []


async def test_capabilities_for_follows_policy_rows() -> None:
    assert await capabilities_for(_Session(), "security_admin") == ["grants:approve"]  # type: ignore[arg-type]
    assert await capabilities_for(_Session(), "viewer") == ["person:read"]  # type: ignore[arg-type]
    assert await capabilities_for(_Session(), "sys_admin") == sorted(  # type: ignore[arg-type]
        f"{resource}:{action}" for resource, action in CAPABILITIES
    )


def test_is_allowed_follows_rules() -> None:
    rules = [("security_admin", "grants", "approve")]
    assert is_allowed(rules, role="security_admin", resource="grants", action="approve")
    assert not is_allowed(rules, role="viewer", resource="grants", action="approve")
    assert not is_allowed(rules, role="security_admin", resource="grants", action="revoke")


def test_is_allowed_rejects_unknown_capability_even_for_super_role() -> None:
    assert not is_allowed([], role="sys_admin", resource="person", action="delete")
    assert is_allowed([], role="sys_admin", resource="person", action="read")
