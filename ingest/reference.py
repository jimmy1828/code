"""引用数据查询：只读、参数化 SQL，禁止 import 任何 ORM 模型。

DbReferenceData 通过 app.core.db.get_session_factory() 读取 persons / access_points /
person_alias 三张表；批量 IN 查询一律用 bindparam(expanding=True)，不拼接 SQL 字符串。
"""

from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import bindparam, text

from app.core.db import get_session_factory


class ReferenceData(Protocol):
    async def person_ids_exist(self, ids: Sequence[str]) -> set[str]: ...

    async def gate_ids_exist(self, ids: Sequence[str]) -> set[str]: ...

    async def resolve_aliases(self, source_system: str, keys: Sequence[str]) -> dict[str, str]: ...

    async def alias_conflicts(
        self, source_system: str, keys: Sequence[str]
    ) -> dict[str, list[str]]: ...


class DbReferenceData:
    """只读引用数据实现。

    resolve_aliases 返回 {source_pk: person_id}；同一 source_pk 命中多个不同 person_id 时
    不返回该键（视为别名冲突），冲突明细由 alias_conflicts 单独查询，供调用方整批拒收或转人工。
    """

    async def person_ids_exist(self, ids: Sequence[str]) -> set[str]:
        if not ids:
            return set()
        stmt = text("SELECT person_id FROM persons WHERE person_id IN :ids").bindparams(
            bindparam("ids", expanding=True)
        )
        async with get_session_factory()() as session:
            result = await session.execute(stmt, {"ids": list(ids)})
        return {row[0] for row in result}

    async def gate_ids_exist(self, ids: Sequence[str]) -> set[str]:
        if not ids:
            return set()
        stmt = text("SELECT gate_id FROM access_points WHERE gate_id IN :ids").bindparams(
            bindparam("ids", expanding=True)
        )
        async with get_session_factory()() as session:
            result = await session.execute(stmt, {"ids": list(ids)})
        return {row[0] for row in result}

    async def resolve_aliases(self, source_system: str, keys: Sequence[str]) -> dict[str, str]:
        grouped = await self.alias_conflicts(source_system, keys)
        return {key: values[0] for key, values in grouped.items() if len(values) == 1}

    async def alias_conflicts(
        self, source_system: str, keys: Sequence[str]
    ) -> dict[str, list[str]]:
        """返回 {source_pk: [不同 person_id, ...]}；只有一个 person_id 时为正常映射。"""
        if not keys:
            return {}
        stmt = text(
            "SELECT source_pk, person_id FROM person_alias "
            "WHERE source_system = :source_system AND source_pk IN :keys"
        ).bindparams(bindparam("keys", expanding=True))
        params = {"source_system": source_system, "keys": list(keys)}
        async with get_session_factory()() as session:
            result = await session.execute(stmt, params)

        grouped: dict[str, list[str]] = {}
        for source_pk, person_id in result:
            persons = grouped.setdefault(source_pk, [])
            if person_id not in persons:
                persons.append(person_id)
        return grouped
