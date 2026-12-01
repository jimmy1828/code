"""测试用引用数据实现（不连接数据库）。"""

from collections.abc import Sequence


class FakeReferenceData:
    def __init__(
        self,
        persons: set[str] | None = None,
        gates: set[str] | None = None,
        aliases: dict[tuple[str, str], str] | None = None,
        conflicts: dict[tuple[str, str], list[str]] | None = None,
    ) -> None:
        self.persons = persons if persons is not None else set()
        self.gates = gates if gates is not None else set()
        self.aliases = aliases or {}
        self.conflicts = conflicts or {}

    async def person_ids_exist(self, ids: Sequence[str]) -> set[str]:
        return {item for item in ids if item in self.persons}

    async def gate_ids_exist(self, ids: Sequence[str]) -> set[str]:
        return {item for item in ids if item in self.gates}

    async def resolve_aliases(self, source_system: str, keys: Sequence[str]) -> dict[str, str]:
        return {
            key: self.aliases[(source_system, key)]
            for key in keys
            if (source_system, key) in self.aliases
        }

    async def alias_conflicts(
        self, source_system: str, keys: Sequence[str]
    ) -> dict[str, list[str]]:
        return {
            key: self.conflicts[(source_system, key)]
            for key in keys
            if (source_system, key) in self.conflicts
        }
