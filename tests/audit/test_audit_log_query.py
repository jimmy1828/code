"""审计日志查询服务单测：角色门禁、时间跨度、参数化过滤与 fail-closed。"""

from datetime import datetime, timedelta

import pytest

from app.audit.query import AuditQuery, list_audit_logs
from app.core.errors import InvalidParamError, PermissionDeniedError, RangeTooWideError
from app.shared.principal import Principal

NOW = datetime(2026, 12, 14, 10, 0, 0)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self._rows = rows or []

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)


def _row(log_id: int = 1) -> tuple[object, ...]:
    return (
        log_id,
        "u1",
        "dept_admin",
        "QUERY",
        "SUCCESS",
        "P001",
        "scope=person;page=1",
        3,
        None,
        None,
        "10.0.0.1",
        NOW,
    )


class _Session:
    def __init__(self, *, rows: list[tuple[object, ...]] | None = None, total: int = 0) -> None:
        self.rows = rows or []
        self.total = total
        self.count: tuple[str, dict[str, object]] | None = None
        self.query: tuple[str, dict[str, object]] | None = None

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        self.count = (str(stmt), params or {})
        return self.total

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        self.query = (str(stmt), params or {})
        return _Result(self.rows)


class _Audit:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        if self.fail:
            raise RuntimeError("audit down")
        self.calls.append(kwargs)


def _query(**overrides: object) -> AuditQuery:
    base: dict[str, object] = {"start": NOW - timedelta(days=1), "end": NOW}
    base.update(overrides)
    return AuditQuery(**base)  # type: ignore[arg-type]


async def _allow(session: object, principal: Principal) -> None:
    """能力判定替身：放行。"""


async def _deny(session: object, principal: Principal) -> None:
    """能力判定替身：拒绝（模拟策略表未授予 audit:read）。"""
    raise PermissionDeniedError("仅审计管理员或系统管理员可查询审计日志")


POLICY_SESSION = object()  # type: ignore[var-annotated]  # 判定已由替身接管，不触达主库


async def test_denies_non_audit_role() -> None:
    audit = _Audit()
    with pytest.raises(PermissionDeniedError):
        await list_audit_logs(
            _Session(),  # type: ignore[arg-type]
            principal=Principal("u1", "dept_admin"),
            audit=audit,  # type: ignore[arg-type]
            capability_checker=_deny,
            policy_session=POLICY_SESSION,  # type: ignore[arg-type]
            query=_query(),
        )

    assert [call["outcome"] for call in audit.calls] == ["REJECTED"]
    assert audit.calls[0]["result_cnt"] == 0
    assert audit.calls[0]["query_cond"] == "scope=audit_log;reason=permission_denied"


async def test_rejects_inverted_range() -> None:
    with pytest.raises(InvalidParamError):
        await list_audit_logs(
            _Session(),  # type: ignore[arg-type]
            principal=Principal("a1", "audit_admin"),
            audit=_Audit(),  # type: ignore[arg-type]
            capability_checker=_allow,
            policy_session=POLICY_SESSION,  # type: ignore[arg-type]
            query=_query(start=NOW, end=NOW),
        )


async def test_rejects_range_beyond_limit() -> None:
    with pytest.raises(RangeTooWideError):
        await list_audit_logs(
            _Session(),  # type: ignore[arg-type]
            principal=Principal("a1", "audit_admin"),
            audit=_Audit(),  # type: ignore[arg-type]
            capability_checker=_allow,
            policy_session=POLICY_SESSION,  # type: ignore[arg-type]
            query=_query(start=NOW - timedelta(days=90), end=NOW),
        )


async def test_rejects_bad_page_size() -> None:
    with pytest.raises(InvalidParamError):
        await list_audit_logs(
            _Session(),  # type: ignore[arg-type]
            principal=Principal("a1", "sys_admin"),
            audit=_Audit(),  # type: ignore[arg-type]
            capability_checker=_allow,
            policy_session=POLICY_SESSION,  # type: ignore[arg-type]
            query=_query(),
            size=999,
        )


async def test_filters_are_parameterized_and_audit_written() -> None:
    session = _Session(rows=[_row()], total=1)
    audit = _Audit()
    page = await list_audit_logs(
        session,  # type: ignore[arg-type]
        principal=Principal("a1", "audit_admin"),
        audit=audit,  # type: ignore[arg-type]
        capability_checker=_allow,
        policy_session=POLICY_SESSION,  # type: ignore[arg-type]
        query=_query(user_id="u1", action="QUERY", outcome="SUCCESS", grant_id=7),
        page=2,
        size=10,
    )

    assert page.total == 1
    assert page.items[0].log_id == 1
    assert page.items[0].to_dict()["occurred_at"] == "2026-12-14 10:00:00"
    assert session.query is not None
    sql, params = session.query
    assert "user_id = :user_id" in sql
    assert "action = :action" in sql
    assert "grant_id = :grant_id" in sql
    assert params["user_id"] == "u1"
    assert params["limit"] == 10
    assert params["offset"] == 10
    # 用户输入不出现在 SQL 文本里，只以绑定参数出现
    assert "u1" not in sql
    assert audit.calls[0]["result_cnt"] == 1
    assert audit.calls[0]["target_id"] is None
    summary = audit.calls[0]["query_cond"]
    assert isinstance(summary, str)
    assert "page=2" in summary


async def test_audit_failure_blocks_data() -> None:
    with pytest.raises(RuntimeError):
        await list_audit_logs(
            _Session(rows=[_row()], total=1),  # type: ignore[arg-type]
            principal=Principal("a1", "audit_admin"),
            audit=_Audit(fail=True),  # type: ignore[arg-type]
            capability_checker=_allow,
            policy_session=POLICY_SESSION,  # type: ignore[arg-type]
            query=_query(),
        )
