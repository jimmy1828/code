"""通行流水查询：时间段校验、数据范围判定（ABAC 只在本层）与分页取数。

跨模块协作通过注入的 resolve_person / grant_checker 完成，禁止 import 其他模块 ORM。
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.policy_service import require_capability
from app.core.errors import (
    InvalidParamError,
    NotFoundError,
    RangeTooWideError,
    ScopeNotAllowedError,
)
from app.shared.principal import Principal
from app.shared.privacy import mask_name_for, masked_name
from app.shared.roles import GLOBAL_ROLES

MAX_RANGE_DAYS = 90
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50
MIN_KEYWORD_LEN = 2
MAX_KEYWORD_LEN = 64
MAX_MATCHED_PERSONS = 500
MAX_MATCHED_GATES = 200
TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

_RECORD_SELECT = (
    "SELECT r.person_id, r.gate_id, p.gate_name, r.access_time, r.direction, "
    "r.auth_type, r.result, r.device_id, r.source_system "
    "FROM access_records r LEFT JOIN access_points p ON p.gate_id = r.gate_id "
)
_PERSON_RECORDS_SQL = text(
    _RECORD_SELECT
    + "WHERE r.person_id = :person_id AND r.access_time >= :start AND r.access_time < :end "
    "ORDER BY r.access_time DESC LIMIT :limit OFFSET :offset"
)
_PERSON_COUNT_SQL = text(
    "SELECT COUNT(*) FROM access_records r "
    "WHERE r.person_id = :person_id AND r.access_time >= :start AND r.access_time < :end"
)
_GATE_RECORDS_SQL = text(
    _RECORD_SELECT
    + "WHERE r.gate_id = :gate_id AND r.access_time >= :start AND r.access_time < :end "
    "ORDER BY r.access_time DESC LIMIT :limit OFFSET :offset"
)
_GATE_COUNT_SQL = text(
    "SELECT COUNT(*) FROM access_records r "
    "WHERE r.gate_id = :gate_id AND r.access_time >= :start AND r.access_time < :end"
)
_GATE_INFO_SQL = text(
    "SELECT gate_id, gate_name, building_id FROM access_points WHERE gate_id = :gate_id"
)
# 按人员信息（ID/姓名/工号/单位名）解析出的人员集合查询流水，IN 列表使用 expanding 绑定
_PERSONS_RECORDS_SQL = text(
    _RECORD_SELECT
    + "WHERE r.person_id IN :person_ids AND r.access_time >= :start AND r.access_time < :end "
    "ORDER BY r.access_time DESC LIMIT :limit OFFSET :offset"
).bindparams(bindparam("person_ids", expanding=True))
_PERSONS_COUNT_SQL = text(
    "SELECT COUNT(*) FROM access_records r "
    "WHERE r.person_id IN :person_ids AND r.access_time >= :start AND r.access_time < :end"
).bindparams(bindparam("person_ids", expanding=True))
# 按门点ID/名称模糊匹配门点台账，精确命中门点ID的排前
_GATES_SEARCH_SQL = text(
    "SELECT gate_id, gate_name, building_id FROM access_points "
    "WHERE gate_id LIKE :pattern ESCAPE '!' OR gate_name LIKE :pattern ESCAPE '!' "
    "ORDER BY CASE WHEN gate_id = :keyword THEN 0 ELSE 1 END, gate_id LIMIT :limit"
)
_GATE_IDS_RECORDS_SQL = text(
    _RECORD_SELECT
    + "WHERE r.gate_id IN :gate_ids AND r.access_time >= :start AND r.access_time < :end "
    "ORDER BY r.access_time DESC LIMIT :limit OFFSET :offset"
).bindparams(bindparam("gate_ids", expanding=True))
_GATE_IDS_COUNT_SQL = text(
    "SELECT COUNT(*) FROM access_records r "
    "WHERE r.gate_id IN :gate_ids AND r.access_time >= :start AND r.access_time < :end"
).bindparams(bindparam("gate_ids", expanding=True))


@dataclass(frozen=True, slots=True)
class PersonBrief:
    person_id: str
    name: str
    dept_id: str


@dataclass(frozen=True, slots=True)
class GateBrief:
    gate_id: str
    gate_name: str
    building_id: str


@dataclass(frozen=True, slots=True)
class DataScope:
    dept_ids: frozenset[str] = frozenset()
    building_ids: frozenset[str] = frozenset()
    global_access: bool = False


@dataclass(frozen=True, slots=True)
class QueryResult:
    total: int
    page: int
    size: int
    items: list[dict[str, object]]
    grant_id: int | None
    person: PersonBrief | None = None
    gate: GateBrief | None = None
    persons: tuple[PersonBrief, ...] = ()
    gates: tuple[GateBrief, ...] = ()

    def to_dict(self, *, mask_name: bool = True) -> dict[str, object]:
        data: dict[str, object] = {
            "total": self.total,
            "page": self.page,
            "size": self.size,
            "items": self.items,
        }
        if self.grant_id is not None:
            data["grant_id"] = self.grant_id
        if self.person is not None:
            data["person"] = {
                "person_id": self.person.person_id,
                "name": masked_name(self.person.name) if mask_name else self.person.name,
                "dept_id": self.person.dept_id,
            }
        if self.persons:
            data["persons"] = [
                {
                    "person_id": item.person_id,
                    "name": masked_name(item.name) if mask_name else item.name,
                    "dept_id": item.dept_id,
                }
                for item in self.persons
            ]
        if self.gate is not None:
            data["gate"] = {
                "gate_id": self.gate.gate_id,
                "gate_name": self.gate.gate_name,
                "building_id": self.gate.building_id,
            }
        if self.gates:
            data["gates"] = [
                {
                    "gate_id": item.gate_id,
                    "gate_name": item.gate_name,
                    "building_id": item.building_id,
                }
                for item in self.gates
            ]
        return data


PersonResolver = Callable[[AsyncSession, str], Awaitable[PersonBrief | None]]
PersonKeywordResolver = Callable[[AsyncSession, str, int], Awaitable[list[PersonBrief]]]
GrantChecker = Callable[[AsyncSession, str, frozenset[str]], Awaitable[int | None]]


def scope_from_principal(principal: Principal) -> DataScope:
    return DataScope(
        dept_ids=frozenset(principal.dept_ids),
        building_ids=frozenset(principal.building_ids),
        global_access=principal.role in GLOBAL_ROLES,
    )


def needs_name_mask(principal: Principal) -> bool:
    """流水查询不携带部门上下文，等价于跨部门口径。"""
    return mask_name_for(principal, None)


def _validate_window(start: datetime, end: datetime, page: int, size: int) -> None:
    if end <= start:
        raise InvalidParamError("结束时间必须晚于开始时间")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise RangeTooWideError(f"查询跨度不得超过 {MAX_RANGE_DAYS} 天")
    if page < 1:
        raise InvalidParamError("页码必须大于等于 1")
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise InvalidParamError(f"每页条数必须在 1 到 {MAX_PAGE_SIZE} 之间")


async def _grant_for(
    session: AsyncSession,
    *,
    principal: Principal,
    scope: DataScope,
    targets: frozenset[str],
    allowed_by_scope: bool,
    grant_checker: GrantChecker,
) -> int | None:
    if scope.global_access or allowed_by_scope:
        return None
    grant_id = await grant_checker(session, principal.user_id, targets)
    if grant_id is None:
        raise ScopeNotAllowedError()
    return grant_id


async def get_gate_brief(session: AsyncSession, gate_id: str) -> GateBrief | None:
    row = (await session.execute(_GATE_INFO_SQL, {"gate_id": gate_id})).first()
    if row is None:
        return None
    return GateBrief(gate_id=row[0], gate_name=row[1], building_id=row[2])


def _escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


async def search_gate_briefs(session: AsyncSession, keyword: str, limit: int) -> list[GateBrief]:
    """按门点ID/名称模糊匹配门点台账，供按门点关键词查询使用。"""
    rows = (
        await session.execute(
            _GATES_SEARCH_SQL,
            {
                "keyword": keyword,
                "pattern": f"%{_escape_like(keyword)}%",
                "limit": limit,
            },
        )
    ).all()
    return [GateBrief(gate_id=row[0], gate_name=row[1], building_id=row[2]) for row in rows]


def _records(rows: Sequence[Row[Any]]) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    for row in rows:
        access_time = row[3]
        items.append(
            {
                "person_id": row[0],
                "gate_id": row[1],
                "gate_name": row[2],
                "access_time": access_time.strftime(TIME_FORMAT)[:-3]
                if isinstance(access_time, datetime)
                else str(access_time),
                "direction": row[4],
                "auth_type": row[5],
                "result": row[6],
                "device_id": row[7],
                "source_system": row[8],
            }
        )
    return items


async def query_by_person(
    session: AsyncSession,
    *,
    person_id: str,
    start: datetime,
    end: datetime,
    principal: Principal,
    resolve_person: PersonResolver,
    grant_checker: GrantChecker,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> QueryResult:
    await require_capability(
        session, principal=principal, resource="access", action="read", message="无权查询通行流水"
    )
    _validate_window(start, end, page, size)
    person = await resolve_person(session, person_id)
    if person is None:
        raise NotFoundError("人员不存在")

    scope = scope_from_principal(principal)
    grant_id = await _grant_for(
        session,
        principal=principal,
        scope=scope,
        targets=frozenset({person.dept_id}),
        allowed_by_scope=person.dept_id in scope.dept_ids,
        grant_checker=grant_checker,
    )

    params = {"person_id": person_id, "start": start, "end": end}
    total = int((await session.scalar(_PERSON_COUNT_SQL, params)) or 0)
    rows = (
        await session.execute(
            _PERSON_RECORDS_SQL,
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()
    return QueryResult(
        total=total,
        page=page,
        size=size,
        items=_records(rows),
        grant_id=grant_id,
        person=person,
    )


def _validate_keyword(keyword: str) -> str:
    value = keyword.strip()
    if len(value) < MIN_KEYWORD_LEN:
        raise InvalidParamError(f"关键词至少 {MIN_KEYWORD_LEN} 个字符")
    if len(value) > MAX_KEYWORD_LEN:
        raise InvalidParamError(f"关键词不得超过 {MAX_KEYWORD_LEN} 个字符")
    return value


async def query_by_person_keyword(
    session: AsyncSession,
    *,
    keyword: str,
    start: datetime,
    end: datetime,
    principal: Principal,
    resolve_persons: PersonKeywordResolver,
    grant_checker: GrantChecker,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> QueryResult:
    """按人员ID/姓名/学号/工号/单位名解析匹配人员并汇总其通行流水。"""
    await require_capability(
        session, principal=principal, resource="access", action="read", message="无权查询通行流水"
    )
    value = _validate_keyword(keyword)
    _validate_window(start, end, page, size)

    # 多取 1 条用于判断是否超过上限，避免超大 IN 列表拖垮查询
    matched = await resolve_persons(session, value, MAX_MATCHED_PERSONS + 1)
    if len(matched) > MAX_MATCHED_PERSONS:
        raise InvalidParamError(f"关键词匹配人员超过 {MAX_MATCHED_PERSONS} 人，请补充更精确条件")
    persons = tuple(matched)
    if not persons:
        return QueryResult(total=0, page=page, size=size, items=[], grant_id=None)

    scope = scope_from_principal(principal)
    matched_depts = frozenset(item.dept_id for item in persons)
    outside = matched_depts - scope.dept_ids
    grant_id = await _grant_for(
        session,
        principal=principal,
        scope=scope,
        targets=outside,
        allowed_by_scope=not outside,
        grant_checker=grant_checker,
    )

    params: dict[str, object] = {
        "person_ids": [item.person_id for item in persons],
        "start": start,
        "end": end,
    }
    total = int((await session.scalar(_PERSONS_COUNT_SQL, params)) or 0)
    rows = (
        await session.execute(
            _PERSONS_RECORDS_SQL,
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()
    return QueryResult(
        total=total,
        page=page,
        size=size,
        items=_records(rows),
        grant_id=grant_id,
        persons=persons,
    )


async def query_by_gate(
    session: AsyncSession,
    *,
    gate_id: str,
    start: datetime,
    end: datetime,
    principal: Principal,
    grant_checker: GrantChecker,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> QueryResult:
    await require_capability(
        session, principal=principal, resource="access", action="read", message="无权查询通行流水"
    )
    _validate_window(start, end, page, size)
    gate = await get_gate_brief(session, gate_id)
    if gate is None:
        raise NotFoundError("门点不存在")

    scope = scope_from_principal(principal)
    grant_id = await _grant_for(
        session,
        principal=principal,
        scope=scope,
        targets=frozenset({gate.building_id}),
        allowed_by_scope=gate.building_id in scope.building_ids,
        grant_checker=grant_checker,
    )

    params = {"gate_id": gate_id, "start": start, "end": end}
    total = int((await session.scalar(_GATE_COUNT_SQL, params)) or 0)
    rows = (
        await session.execute(
            _GATE_RECORDS_SQL,
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()
    return QueryResult(
        total=total,
        page=page,
        size=size,
        items=_records(rows),
        grant_id=grant_id,
        gate=gate,
    )


async def query_by_gate_keyword(
    session: AsyncSession,
    *,
    keyword: str,
    start: datetime,
    end: datetime,
    principal: Principal,
    grant_checker: GrantChecker,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
) -> QueryResult:
    """按门点ID或名称解析匹配门点并汇总其通行流水。"""
    await require_capability(
        session, principal=principal, resource="access", action="read", message="无权查询通行流水"
    )
    value = _validate_keyword(keyword)
    _validate_window(start, end, page, size)

    # 多取 1 条用于判断是否超过上限，避免超大 IN 列表拖垮查询
    matched = await search_gate_briefs(session, value, MAX_MATCHED_GATES + 1)
    if len(matched) > MAX_MATCHED_GATES:
        raise InvalidParamError(f"关键词匹配门点超过 {MAX_MATCHED_GATES} 个，请补充更精确条件")
    gates = tuple(matched)
    if not gates:
        return QueryResult(total=0, page=page, size=size, items=[], grant_id=None)

    scope = scope_from_principal(principal)
    matched_buildings = frozenset(item.building_id for item in gates)
    outside = matched_buildings - scope.building_ids
    grant_id = await _grant_for(
        session,
        principal=principal,
        scope=scope,
        targets=outside,
        allowed_by_scope=not outside,
        grant_checker=grant_checker,
    )

    params: dict[str, object] = {
        "gate_ids": [item.gate_id for item in gates],
        "start": start,
        "end": end,
    }
    total = int((await session.scalar(_GATE_IDS_COUNT_SQL, params)) or 0)
    rows = (
        await session.execute(
            _GATE_IDS_RECORDS_SQL,
            {**params, "limit": size, "offset": (page - 1) * size},
        )
    ).all()
    return QueryResult(
        total=total,
        page=page,
        size=size,
        items=_records(rows),
        grant_id=grant_id,
        gates=gates,
    )


# ---- 故障归属判定只读证据（diagnose 通过 main 注入调用，不反向依赖） ----

_GATE_DIAGNOSTIC_SQL = text(
    "SELECT gate_id, gate_name, building_id, status, direction_mode, device_id "
    "FROM access_points WHERE gate_id = :gate_id"
)
# 方向冲突口径见 contracts/dataset_access_points.md TBD-AP-04：
# direction_mode 1 仅进 / 2 仅出 / 3 双向，与流水 direction 不一致即冲突。
_GATE_WINDOW_STAT_SQL = text(
    "SELECT COUNT(*), "
    "COALESCE(SUM(CASE WHEN p.direction_mode IN (1, 2) "
    "AND r.direction <> p.direction_mode THEN 1 ELSE 0 END), 0), "
    "MAX(TIMESTAMPDIFF(SECOND, r.access_time, r.ingest_at)), "
    "AVG(TIMESTAMPDIFF(SECOND, r.access_time, r.ingest_at)) "
    "FROM access_records r JOIN access_points p ON p.gate_id = r.gate_id "
    "WHERE r.gate_id = :gate_id AND r.access_time >= :start AND r.access_time < :end"
)


@dataclass(frozen=True, slots=True)
class GateDiagnostic:
    gate_id: str
    gate_name: str
    building_id: str
    status: int
    direction_mode: int
    device_id: str | None


@dataclass(frozen=True, slots=True)
class GateWindowStat:
    record_count: int
    direction_conflict_count: int
    max_ingest_lag_seconds: int | None
    avg_ingest_lag_seconds: float | None


async def get_gate_diagnostic(session: AsyncSession, gate_id: str) -> GateDiagnostic | None:
    """门点台账快照：状态、方向模式与主设备，仅用于诊断证据。"""
    row = (await session.execute(_GATE_DIAGNOSTIC_SQL, {"gate_id": gate_id})).first()
    if row is None:
        return None
    return GateDiagnostic(
        gate_id=row[0],
        gate_name=row[1],
        building_id=row[2],
        status=int(row[3]),
        direction_mode=int(row[4]),
        device_id=row[5],
    )


async def get_gate_window_stat(
    session: AsyncSession, gate_id: str, start: datetime, end: datetime
) -> GateWindowStat:
    """窗口内门点流水聚合：条数、方向冲突与入库时延（秒）。"""
    row = (
        await session.execute(
            _GATE_WINDOW_STAT_SQL,
            {"gate_id": gate_id, "start": start, "end": end},
        )
    ).first()
    if row is None:  # pragma: no cover - 聚合查询恒返回一行
        return GateWindowStat(0, 0, None, None)
    max_lag = row[2]
    avg_lag = row[3]
    return GateWindowStat(
        record_count=int(row[0] or 0),
        direction_conflict_count=int(row[1] or 0),
        max_ingest_lag_seconds=int(max_lag) if max_lag is not None else None,
        avg_ingest_lag_seconds=float(avg_lag) if avg_lag is not None else None,
    )
