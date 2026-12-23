"""查询服务单测：时间窗、数据范围、授权单与脱敏。"""

from datetime import datetime, timedelta

import pytest
from tests.policy_stub import POLICY_ROWS, is_policy_sql

from app.audit.deps import Principal
from app.core.errors import (
    InvalidParamError,
    NotFoundError,
    RangeTooWideError,
    ScopeNotAllowedError,
)
from app.modules.access.service import (
    MAX_MATCHED_GATES,
    MAX_MATCHED_PERSONS,
    MAX_PAGE_SIZE,
    GateBrief,
    PersonBrief,
    query_by_gate,
    query_by_gate_keyword,
    query_by_person,
    query_by_person_keyword,
)

NOW = datetime(2026, 12, 1, 12, 0, 0)


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def first(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(
        self,
        *,
        gate: tuple[object, ...] | None = None,
        gates: list[tuple[object, ...]] | None = None,
        records: list[tuple[object, ...]] | None = None,
        total: int = 0,
    ) -> None:
        self.gate = gate
        self.gates = gates or []
        self.records = records or []
        self.total = total
        self.executed: list[dict[str, object]] = []

    async def execute(self, stmt: object, params: dict[str, object] | None = None) -> _Result:
        sql = str(stmt)
        if is_policy_sql(sql):
            return _Result(POLICY_ROWS)
        self.executed.append(params or {})
        if "FROM access_points" in sql and "LIKE" in sql:
            return _Result(self.gates)
        if "FROM access_points WHERE gate_id" in sql:
            return _Result([self.gate] if self.gate else [])
        if "LEFT JOIN access_points" in sql:
            return _Result(self.records)
        raise AssertionError(f"unexpected sql: {sql}")

    async def scalar(self, stmt: object, params: dict[str, object] | None = None) -> int:
        return self.total


def _person(dept_id: str = "D01") -> PersonBrief:
    return PersonBrief(person_id="2023010101", name="张三", dept_id=dept_id)


async def _resolve_person(session: object, person_id: str) -> PersonBrief | None:
    return _person() if person_id == "2023010101" else None


async def _no_grant(session: object, user_id: str, targets: frozenset[str]) -> int | None:
    return None


async def _grant(session: object, user_id: str, targets: frozenset[str]) -> int | None:
    return 88


async def _resolve_persons(session: object, keyword: str, limit: int) -> list[PersonBrief]:
    return [PersonBrief("2023010101", "张三", "D01"), PersonBrief("2023010102", "李四", "D01")][
        :limit
    ]


async def _resolve_none(session: object, keyword: str, limit: int) -> list[PersonBrief]:
    return []


async def _resolve_many(session: object, keyword: str, limit: int) -> list[PersonBrief]:
    return [PersonBrief(f"P{index:04d}", "张三", "D01") for index in range(MAX_MATCHED_PERSONS + 1)]


_RECORD = ("2023010101", "LIB-MAIN", "图书馆正门", NOW, 1, 2, 0, None, "dc_library")


async def test_rejects_too_wide_range() -> None:
    session = _Session()
    with pytest.raises(RangeTooWideError):
        await query_by_person(
            session,  # type: ignore[arg-type]
            person_id="2023010101",
            start=NOW - timedelta(days=91),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            resolve_person=_resolve_person,
            grant_checker=_no_grant,
        )


async def test_rejects_invalid_page_size() -> None:
    session = _Session()
    with pytest.raises(InvalidParamError):
        await query_by_person(
            session,  # type: ignore[arg-type]
            person_id="2023010101",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            resolve_person=_resolve_person,
            grant_checker=_no_grant,
            size=MAX_PAGE_SIZE + 1,
        )


async def test_unknown_person_raises_not_found() -> None:
    session = _Session()
    with pytest.raises(NotFoundError):
        await query_by_person(
            session,  # type: ignore[arg-type]
            person_id="missing",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            resolve_person=_resolve_person,
            grant_checker=_no_grant,
        )


async def test_same_dept_returns_masked_name() -> None:
    session = _Session(records=[_RECORD], total=1)
    result = await query_by_person(
        session,  # type: ignore[arg-type]
        person_id="2023010101",
        start=NOW - timedelta(days=1),
        end=NOW + timedelta(days=1),
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        resolve_person=_resolve_person,
        grant_checker=_no_grant,
    )

    data = result.to_dict()
    assert data["total"] == 1
    assert data["person"] == {  # type: ignore[index]
        "person_id": "2023010101",
        "name": "张*",
        "dept_id": "D01",
    }
    assert data["items"][0]["access_time"] == "2026-12-01 12:00:00.000"  # type: ignore[index]


async def test_cross_dept_without_grant_is_denied() -> None:
    session = _Session(records=[_RECORD], total=1)
    with pytest.raises(ScopeNotAllowedError):
        await query_by_person(
            session,  # type: ignore[arg-type]
            person_id="2023010101",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
            resolve_person=_resolve_person,
            grant_checker=_no_grant,
        )


async def test_cross_dept_with_grant_records_grant_id() -> None:
    session = _Session(records=[_RECORD], total=1)
    result = await query_by_person(
        session,  # type: ignore[arg-type]
        person_id="2023010101",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
        resolve_person=_resolve_person,
        grant_checker=_grant,
    )

    assert result.grant_id == 88


async def test_keyword_too_short_rejected() -> None:
    session = _Session()
    with pytest.raises(InvalidParamError):
        await query_by_person_keyword(
            session,  # type: ignore[arg-type]
            keyword="张",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            resolve_persons=_resolve_none,
            grant_checker=_no_grant,
        )


async def test_keyword_no_match_returns_empty() -> None:
    session = _Session()
    result = await query_by_person_keyword(
        session,  # type: ignore[arg-type]
        keyword="不存在",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "sys_admin"),
        resolve_persons=_resolve_none,
        grant_checker=_no_grant,
    )

    assert result.total == 0
    assert result.items == []
    assert "persons" not in result.to_dict()


async def test_keyword_too_many_persons_rejected() -> None:
    session = _Session()
    with pytest.raises(InvalidParamError):
        await query_by_person_keyword(
            session,  # type: ignore[arg-type]
            keyword="大学",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            resolve_persons=_resolve_many,
            grant_checker=_no_grant,
        )


async def test_keyword_same_dept_masks_matched_names() -> None:
    session = _Session(records=[_RECORD], total=2)
    result = await query_by_person_keyword(
        session,  # type: ignore[arg-type]
        keyword="计算机学院",
        start=NOW - timedelta(days=1),
        end=NOW + timedelta(days=1),
        principal=Principal("u1", "dept_admin", dept_ids=("D01",)),
        resolve_persons=_resolve_persons,
        grant_checker=_no_grant,
    )

    data = result.to_dict()
    assert data["total"] == 2  # type: ignore[index]
    assert [item["name"] for item in data["persons"]] == ["张*", "李*"]  # type: ignore[index]
    assert result.grant_id is None


async def test_keyword_cross_dept_requires_grant() -> None:
    session = _Session(records=[_RECORD], total=2)
    with pytest.raises(ScopeNotAllowedError):
        await query_by_person_keyword(
            session,  # type: ignore[arg-type]
            keyword="计算机学院",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
            resolve_persons=_resolve_persons,
            grant_checker=_no_grant,
        )

    granted = await query_by_person_keyword(
        session,  # type: ignore[arg-type]
        keyword="计算机学院",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "dept_admin", dept_ids=("D02",)),
        resolve_persons=_resolve_persons,
        grant_checker=_grant,
    )
    assert granted.grant_id == 88


async def test_gate_scope_enforced_by_building() -> None:
    session = _Session(gate=("LIB-MAIN", "图书馆正门", "B01"), records=[_RECORD], total=1)
    with pytest.raises(ScopeNotAllowedError):
        await query_by_gate(
            session,  # type: ignore[arg-type]
            gate_id="LIB-MAIN",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "building_admin", building_ids=("B02",)),
            grant_checker=_no_grant,
        )


async def test_gate_brief_returned_when_in_scope() -> None:
    session = _Session(gate=("LIB-MAIN", "图书馆正门", "B01"), records=[_RECORD], total=1)
    result = await query_by_gate(
        session,  # type: ignore[arg-type]
        gate_id="LIB-MAIN",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "building_admin", building_ids=("B01",)),
        grant_checker=_no_grant,
    )

    data = result.to_dict()
    assert data["gate"] == {  # type: ignore[index]
        "gate_id": "LIB-MAIN",
        "gate_name": "图书馆正门",
        "building_id": "B01",
    }
    assert isinstance(result.gate, GateBrief)


async def test_gate_keyword_too_short_rejected() -> None:
    session = _Session()
    with pytest.raises(InvalidParamError):
        await query_by_gate_keyword(
            session,  # type: ignore[arg-type]
            keyword="图",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            grant_checker=_no_grant,
        )


async def test_gate_keyword_no_match_returns_empty() -> None:
    session = _Session(gates=[])
    result = await query_by_gate_keyword(
        session,  # type: ignore[arg-type]
        keyword="不存在的门点",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "sys_admin"),
        grant_checker=_no_grant,
    )
    assert result.total == 0
    assert result.gates == ()
    assert "gates" not in result.to_dict()


async def test_gate_keyword_too_many_gates_rejected() -> None:
    session = _Session(
        gates=[(f"G{index:04d}", f"门点{index}", "B01") for index in range(MAX_MATCHED_GATES + 1)]
    )
    with pytest.raises(InvalidParamError):
        await query_by_gate_keyword(
            session,  # type: ignore[arg-type]
            keyword="门点",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "sys_admin"),
            grant_checker=_no_grant,
        )


async def test_gate_keyword_returns_matched_gates() -> None:
    session = _Session(
        gates=[("LIB-MAIN", "图书馆正门", "B01"), ("LIB-SIDE", "图书馆侧门", "B01")],
        records=[_RECORD],
        total=3,
    )
    result = await query_by_gate_keyword(
        session,  # type: ignore[arg-type]
        keyword="图书馆",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "building_admin", building_ids=("B01",)),
        grant_checker=_no_grant,
    )
    data = result.to_dict()
    assert data["total"] == 3  # type: ignore[index]
    assert data["gates"] == [  # type: ignore[index]
        {"gate_id": "LIB-MAIN", "gate_name": "图书馆正门", "building_id": "B01"},
        {"gate_id": "LIB-SIDE", "gate_name": "图书馆侧门", "building_id": "B01"},
    ]
    assert result.grant_id is None


async def test_gate_keyword_cross_building_requires_grant() -> None:
    session = _Session(gates=[("LIB-MAIN", "图书馆正门", "B01")], records=[_RECORD], total=1)
    with pytest.raises(ScopeNotAllowedError):
        await query_by_gate_keyword(
            session,  # type: ignore[arg-type]
            keyword="LIB-MAIN",
            start=NOW - timedelta(days=1),
            end=NOW,
            principal=Principal("u1", "building_admin", building_ids=("B02",)),
            grant_checker=_no_grant,
        )

    granted = await query_by_gate_keyword(
        session,  # type: ignore[arg-type]
        keyword="LIB-MAIN",
        start=NOW - timedelta(days=1),
        end=NOW,
        principal=Principal("u1", "building_admin", building_ids=("B02",)),
        grant_checker=_grant,
    )
    assert granted.grant_id == 88
