"""人员域服务接口：跨模块只能通过这些函数协作，不直接引用 ORM 模型。"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.person.models import Person


@dataclass(frozen=True, slots=True)
class PersonBrief:
    person_id: str
    name: str
    dept_id: str


async def get_person_brief(session: AsyncSession, person_id: str) -> PersonBrief | None:
    """只取查询展示与数据范围判定所需的最小字段。"""
    stmt = select(Person.person_id, Person.name, Person.dept_id).where(
        Person.person_id == person_id
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return PersonBrief(person_id=row[0], name=row[1], dept_id=row[2])
