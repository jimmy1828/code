"""人员主数据质量巡检规则（只读，不改数据）。

口径以 `contracts/dataset_persons.md` §3/§4/§5/§6 为准。字段长度、唯一键、三路标识
非空等由 DDL（VARCHAR 长度 / UNIQUE / CHECK）兜底，正常库内不会出现，因此这里只巡检
DDL 无法表达的质量问题：枚举越界、时间倒挂、空字符串、哈希格式、person_id 与学号/工号
一致性。问题只回显 `person_id` 与列名，不回显证件哈希、姓名等字段值。
"""

import re
from dataclasses import dataclass
from datetime import datetime

PERSON_TYPES = frozenset({1, 2, 3})
STATUSES = frozenset({1, 2, 3})
# 契约：cert_hash 为 64 位小写十六进制（SHA-256）
_CERT_HASH = re.compile(r"^[0-9a-f]{64}$")
# 可选列允许 NULL，也允许空字符串；其余列为空字符串即视为缺失
# （dept_name 缺失只降级为 WARN，不阻断业务）


@dataclass(frozen=True, slots=True)
class PersonRecord:
    """巡检所需的最小字段集合（含 cert_hash，仅在内存中用于格式判定）。"""

    person_id: str
    student_no: str | None
    staff_no: str | None
    cert_hash: str | None
    name: str
    dept_id: str
    dept_name: str | None
    person_type: int
    status: int
    source_system: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    person_id: str
    field: str
    reason: str
    severity: str


def _blank(value: str | None) -> bool:
    return value is None or value.strip() == ""


def _check_row(row: PersonRecord) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    def add(field: str, reason: str, severity: str) -> None:
        issues.append(ValidationIssue(row.person_id, field, reason, severity))

    required: dict[str, str] = {
        "person_id": row.person_id,
        "name": row.name,
        "dept_id": row.dept_id,
        "source_system": row.source_system,
    }
    for field, value in required.items():
        if _blank(value):
            add(field, "必填字段为空", "ERROR")

    if _blank(row.dept_name):
        add("dept_name", "部门名称为空", "WARN")

    if _blank(row.student_no) and _blank(row.staff_no) and _blank(row.cert_hash):
        add("person_id", "学号/工号/证件哈希三路标识全为空", "ERROR")

    if not _blank(row.cert_hash) and not _CERT_HASH.match(row.cert_hash or ""):
        add("cert_hash", "必须是 64 位小写十六进制", "ERROR")

    if row.person_type not in PERSON_TYPES:
        add("person_type", "不在枚举 1/2/3 内", "ERROR")
    if row.status not in STATUSES:
        add("status", "不在枚举 1/2/3 内", "ERROR")

    # 契约 §5：person_id 直接取学号/工号，二者必须一致
    if not _blank(row.student_no) and row.student_no != row.person_id:
        add("student_no", "与 person_id 不一致", "ERROR")
    if not _blank(row.staff_no) and row.staff_no != row.person_id:
        add("staff_no", "与 person_id 不一致", "ERROR")

    if row.updated_at < row.created_at:
        add("updated_at", "早于 created_at", "ERROR")

    return issues


def validate_rows(rows: list[PersonRecord]) -> list[ValidationIssue]:
    """逐行巡检，返回全部问题；空列表表示本批数据全部合规。"""
    issues: list[ValidationIssue] = []
    for row in rows:
        issues.extend(_check_row(row))
    return issues
