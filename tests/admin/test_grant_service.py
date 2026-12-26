"""授权单服务单测：申请校验、状态机、角色与自批限制、审计 fail-closed。"""

from datetime import datetime, timedelta

import pytest
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.core.errors import (
    AuditUnavailableError,
    InvalidParamError,
    NotFoundError,
    PermissionDeniedError,
)
from app.modules.admin.service import (
    GRANT_STATUS_APPROVED,
    GRANT_STATUS_PENDING,
    GRANT_STATUS_REJECTED,
    GRANT_STATUS_REVOKED,
    apply_grant,
    approve_grant,
    extend_grant,
    get_grant,
    list_my_grants,
    normalize_scope,
    reject_grant,
    revoke_grant,
)
from app.shared.principal import Principal

NOW = datetime(2026, 12, 2, 10, 0, 0)


class _Result:
    def __init__(
        self, rows: list[tuple[object, ...]] | None = None, lastrowid: int = 0, rowcount: int = 0
    ) -> None:
        self._rows = rows or []
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


def _row(
    *,
    grant_id: int = 1,
    applicant_id: str = "u1",
    status: int = GRANT_STATUS_PENDING,
    scope_dept: str | None = "D01,D02",
) -> tuple[object, ...]:
    return (
        grant_id,
        applicant_id,
        1,
        scope_dept,
        100,
        NOW,
        NOW + timedelta(days=7),
        None,
        status,
        "TRACE",
        NOW,
        None,
        None,
        None,
        None,
        None,
    )


class _Session:
    def __init__(
        self,
        *,
        row: tuple[object, ...] | None = None,
        rows: list[tuple[object, ...]] | None = None,
        total: int = 0,
        update_rowcount: int = 1,
        commit_error: bool = False,
    ) -> None:
        self.row = row
        self.rows = rows or []
        self.total = total
        self.update_rowcount = update_rowcount
        self.commit_error = commit_error
        self.commits = 0
        self.rollbacks = 0
        self.executed: list[tuple[str, dict[str, object] | None]] = []

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        self.executed.append((sql, params))
        if sql.startswith("INSERT INTO auth_grant"):
            return _Result(lastrowid=42)
        if sql.startswith("UPDATE auth_grant"):
            return _Result(rowcount=self.update_rowcount)
        if "SELECT" in sql and "FROM auth_grant" in sql and "LIMIT" in sql:
            return _Result(self.rows)
        if "FROM auth_grant WHERE grant_id" in sql:
            return _Result([self.row] if self.row else [])
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        return self.total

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


def _applicant() -> Principal:
    return Principal("u1", "dept_admin", dept_ids=("D01",))


def _approver(role: str = "sys_admin", user_id: str = "admin1") -> Principal:
    return Principal(user_id, role)


def test_normalize_scope_trims_and_dedups() -> None:
    assert normalize_scope([" D02 ", "D01", "D02", ""]) == "D02,D01"


def test_normalize_scope_rejects_empty() -> None:
    with pytest.raises(InvalidParamError):
        normalize_scope(["  "])


async def test_apply_inserts_pending_and_audits() -> None:
    session = _Session(row=_row(grant_id=42))
    audit = _Audit()
    view = await apply_grant(
        session,  # type: ignore[arg-type]
        principal=_applicant(),
        audit=audit,
        grant_type=1,
        scope_dept=["D01", "D02"],
        valid_from=NOW,
        valid_to=NOW + timedelta(days=7),
        max_rows=100,
        purpose="TRACE",
    )

    assert view.grant_id == 42
    assert session.commits == 1
    insert_params = session.executed[0][1]
    assert insert_params is not None
    assert insert_params["status"] == GRANT_STATUS_PENDING
    assert insert_params["scope_dept"] == "D01,D02"
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]
    assert audit.calls[0]["grant_id"] == 42


async def test_apply_commit_failure_leaves_only_attempt() -> None:
    session = _Session(row=_row(grant_id=42), commit_error=True)
    audit = _Audit()
    with pytest.raises(RuntimeError):
        await apply_grant(
            session,  # type: ignore[arg-type]
            principal=_applicant(),
            audit=audit,
            grant_type=1,
            scope_dept=["D01"],
            valid_from=NOW,
            valid_to=NOW + timedelta(days=1),
        )
    assert session.rollbacks == 1
    assert session.commits == 1
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT"]


async def test_apply_rejects_invalid_type() -> None:
    audit = _Audit()
    with pytest.raises(InvalidParamError):
        await apply_grant(
            _Session(),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=audit,
            grant_type=9,
            scope_dept=["D01"],
            valid_from=NOW,
            valid_to=NOW + timedelta(days=1),
        )
    assert audit.calls == [
        {
            "target_id": "u1",
            "outcome": "REJECTED",
            "result_cnt": 0,
            "query_cond": "op=apply_grant;reason=invalid_param",
            "grant_id": None,
        }
    ]


async def test_apply_rejects_inverted_window() -> None:
    audit = _Audit()
    with pytest.raises(InvalidParamError):
        await apply_grant(
            _Session(),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=audit,
            grant_type=1,
            scope_dept=["D01"],
            valid_from=NOW,
            valid_to=NOW,
        )
    assert [call["outcome"] for call in audit.calls] == ["REJECTED"]
    assert audit.calls[0]["result_cnt"] == 0


@pytest.mark.parametrize(
    ("scope_dept", "max_rows", "valid_to"),
    [
        ([], 100, NOW + timedelta(days=1)),
        (["D01"], 0, NOW + timedelta(days=1)),
        (["D01"], 100, NOW + timedelta(days=91)),
    ],
)
async def test_apply_invalid_params_write_rejected_audit(
    scope_dept: list[str], max_rows: int, valid_to: datetime
) -> None:
    audit = _Audit()
    with pytest.raises(InvalidParamError):
        await apply_grant(
            _Session(),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=audit,
            grant_type=1,
            scope_dept=scope_dept,
            valid_from=NOW,
            valid_to=valid_to,
            max_rows=max_rows,
        )
    assert len(audit.calls) == 1
    assert audit.calls[0]["outcome"] == "REJECTED"
    assert audit.calls[0]["result_cnt"] == 0


async def test_apply_invalid_param_audit_failure_is_fail_closed() -> None:
    with pytest.raises(AuditUnavailableError):
        await apply_grant(
            _Session(),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(fail=True),
            grant_type=9,
            scope_dept=["D01"],
            valid_from=NOW,
            valid_to=NOW + timedelta(days=1),
        )


async def test_apply_rolls_back_when_audit_fails() -> None:
    session = _Session(row=_row(grant_id=42))
    with pytest.raises(AuditUnavailableError):
        await apply_grant(
            session,  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(fail=True),
            grant_type=1,
            scope_dept=["D01"],
            valid_from=NOW,
            valid_to=NOW + timedelta(days=1),
        )
    assert session.rollbacks == 1
    assert session.commits == 0


async def test_approve_requires_approver_role() -> None:
    with pytest.raises(PermissionDeniedError):
        await approve_grant(
            _Session(row=_row()),  # type: ignore[arg-type]
            principal=_approver("dept_admin"),
            audit=_Audit(),
            grant_id=1,
        )


async def test_approve_forbids_self_approval() -> None:
    with pytest.raises(PermissionDeniedError):
        await approve_grant(
            _Session(row=_row(applicant_id="admin1")),  # type: ignore[arg-type]
            principal=_approver("sys_admin", "admin1"),
            audit=_Audit(),
            grant_id=1,
        )


async def test_approve_missing_grant_is_404() -> None:
    with pytest.raises(NotFoundError):
        await approve_grant(
            _Session(row=None),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=99,
        )


async def test_approve_already_decided_is_rejected() -> None:
    with pytest.raises(InvalidParamError):
        await approve_grant(
            _Session(row=_row(status=GRANT_STATUS_APPROVED)),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
        )


async def test_approve_success_updates_and_audits() -> None:
    session = _Session(row=_row())
    audit = _Audit()
    view = await approve_grant(
        session,  # type: ignore[arg-type]
        principal=_approver(),
        audit=audit,
        grant_id=1,
        note="同意",
    )

    assert view.grant_id == 1
    assert session.commits == 1
    update_params = session.executed[1][1]
    assert update_params is not None
    assert update_params["status"] == GRANT_STATUS_APPROVED
    assert update_params["approver_id"] == "admin1"
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]
    assert audit.calls[0]["grant_id"] == 1


async def test_approve_concurrent_conflict_rolls_back() -> None:
    session = _Session(row=_row(), update_rowcount=0)
    with pytest.raises(InvalidParamError):
        await approve_grant(
            session,  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
        )
    assert session.rollbacks == 1
    assert session.commits == 0


async def test_reject_requires_note() -> None:
    with pytest.raises(InvalidParamError):
        await reject_grant(
            _Session(row=_row()),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
            note="  ",
        )


async def test_reject_success() -> None:
    session = _Session(row=_row())
    audit = _Audit()
    view = await reject_grant(
        session,  # type: ignore[arg-type]
        principal=_approver("security_admin"),
        audit=audit,
        grant_id=1,
        note="范围过大",
    )
    assert view.grant_id == 1
    update_params = session.executed[1][1]
    assert update_params is not None
    assert update_params["status"] == GRANT_STATUS_REJECTED
    assert update_params["note"] == "范围过大"
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]


async def test_list_my_grants_audits_before_returning() -> None:
    session = _Session(rows=[_row()], total=1)
    audit = _Audit()
    page = await list_my_grants(
        session,  # type: ignore[arg-type]
        principal=_applicant(),
        audit=audit,
        page=1,
        size=10,
    )
    assert page.total == 1
    assert len(page.items) == 1
    assert audit.calls[0]["result_cnt"] == 1
    assert audit.calls[0]["target_id"] == "u1"
    assert audit.calls[0]["outcome"] == "SUCCESS"


async def test_list_my_grants_audit_failure_blocks_data() -> None:
    with pytest.raises(AuditUnavailableError):
        await list_my_grants(
            _Session(rows=[_row()], total=1),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(fail=True),
        )


async def test_list_my_grants_rejects_bad_status() -> None:
    with pytest.raises(InvalidParamError):
        await list_my_grants(
            _Session(),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(),
            status=99,
        )


async def test_get_grant_denies_stranger() -> None:
    with pytest.raises(PermissionDeniedError):
        await get_grant(
            _Session(row=_row(applicant_id="u2")),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(),
            grant_id=1,
        )


async def test_get_grant_returns_after_audit() -> None:
    audit = _Audit()
    view = await get_grant(
        _Session(row=_row()),  # type: ignore[arg-type]
        principal=_applicant(),
        audit=audit,
        grant_id=1,
    )

    assert view.grant_id == 1
    assert audit.calls[0]["target_id"] == "1"
    assert audit.calls[0]["outcome"] == "SUCCESS"
    assert audit.calls[0]["result_cnt"] == 1


async def test_get_grant_missing_is_404() -> None:
    with pytest.raises(NotFoundError):
        await get_grant(
            _Session(row=None),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=99,
        )


async def test_revoke_requires_reason() -> None:
    with pytest.raises(InvalidParamError):
        await revoke_grant(
            _Session(row=_row(status=GRANT_STATUS_APPROVED)),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(),
            grant_id=1,
            reason="   ",
        )


async def test_revoke_rejects_pending_grant() -> None:
    with pytest.raises(InvalidParamError):
        await revoke_grant(
            _Session(row=_row(status=GRANT_STATUS_PENDING)),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
            reason="重复申请",
        )


async def test_revoke_by_stranger_is_denied() -> None:
    with pytest.raises(PermissionDeniedError):
        await revoke_grant(
            _Session(row=_row(applicant_id="u2", status=GRANT_STATUS_APPROVED)),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(),
            grant_id=1,
            reason="不再需要",
        )


async def test_revoke_success_marks_status_and_audits() -> None:
    session = _Session(row=_row(status=GRANT_STATUS_APPROVED))
    audit = _Audit()
    view = await revoke_grant(
        session,  # type: ignore[arg-type]
        principal=_applicant(),
        audit=audit,
        grant_id=1,
        reason="申请人主动撤回",
    )

    assert view.grant_id == 1
    assert session.commits == 1
    update_params = session.executed[1][1]
    assert update_params is not None
    assert update_params["revoked"] == GRANT_STATUS_REVOKED
    assert update_params["revoked_by"] == "u1"
    assert update_params["reason"] == "申请人主动撤回"
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]
    assert audit.calls[1]["grant_id"] == 1


async def test_revoke_audit_failure_rolls_back() -> None:
    session = _Session(row=_row(status=GRANT_STATUS_APPROVED))
    with pytest.raises(AuditUnavailableError):
        await revoke_grant(
            session,  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(fail=True),
            grant_id=1,
            reason="生变",
        )
    assert session.rollbacks == 1
    assert session.commits == 0


async def test_revoke_concurrent_conflict_rolls_back() -> None:
    session = _Session(row=_row(status=GRANT_STATUS_APPROVED), update_rowcount=0)
    with pytest.raises(InvalidParamError):
        await revoke_grant(
            session,  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
            reason="生变",
        )
    assert session.commits == 0


async def test_extend_requires_approver_role() -> None:
    with pytest.raises(PermissionDeniedError):
        await extend_grant(
            _Session(row=_row(status=GRANT_STATUS_APPROVED)),  # type: ignore[arg-type]
            principal=_applicant(),
            audit=_Audit(),
            grant_id=1,
            valid_to=NOW + timedelta(days=10),
        )


async def test_extend_rejects_shorter_deadline() -> None:
    with pytest.raises(InvalidParamError):
        await extend_grant(
            _Session(row=_row(status=GRANT_STATUS_APPROVED)),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
            valid_to=NOW + timedelta(days=1),
        )


async def test_extend_rejects_beyond_max_days() -> None:
    with pytest.raises(InvalidParamError):
        await extend_grant(
            _Session(row=_row(status=GRANT_STATUS_APPROVED)),  # type: ignore[arg-type]
            principal=_approver(),
            audit=_Audit(),
            grant_id=1,
            valid_to=NOW + timedelta(days=120),
        )


async def test_extend_success_updates_valid_to_and_audits() -> None:
    session = _Session(row=_row(status=GRANT_STATUS_APPROVED))
    audit = _Audit()
    view = await extend_grant(
        session,  # type: ignore[arg-type]
        principal=_approver(),
        audit=audit,
        grant_id=1,
        valid_to=NOW + timedelta(days=14),
    )

    assert view.grant_id == 1
    assert session.commits == 1
    update_params = session.executed[1][1]
    assert update_params is not None
    assert update_params["valid_to"] == NOW + timedelta(days=14)
    assert [call["outcome"] for call in audit.calls] == ["ATTEMPT", "SUCCESS"]
