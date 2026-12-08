"""人员主数据清洗规则（纯函数，不触库）。

只做确定性的规范化，不做推测性修复：

- 文本字段去掉首尾空白；
- 可空列的空字符串/纯空白转为 NULL；
- `cert_hash` 为 16 进制时统一转小写（契约要求小写 SHA-256）。

主键、枚举、时间倒挂、标识不一致、控制字符等无法唯一确定正确值的问题一律报告为
「不可自动修复」，该行整行跳过，不做部分修复。变更与问题只回显 `person_id`、列名
与动作，不回显字段值。
"""

import re
from dataclasses import dataclass

from app.modules.person.validate import PersonRecord

PERSON_TYPES = frozenset({1, 2, 3})
STATUSES = frozenset({1, 2, 3})
_CERT_HASH = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

TEXT_FIELDS = (
    "person_id",
    "student_no",
    "staff_no",
    "cert_hash",
    "name",
    "dept_id",
    "dept_name",
    "source_system",
)
NULLABLE_FIELDS = frozenset({"student_no", "staff_no", "cert_hash", "dept_name"})
# 允许自动更新的列：主键不可变更，枚举与时间字段不做推测修复
UPDATABLE_FIELDS = (
    "student_no",
    "staff_no",
    "cert_hash",
    "name",
    "dept_id",
    "dept_name",
    "source_system",
)
MAX_LENGTHS = {
    "person_id": 32,
    "student_no": 32,
    "staff_no": 32,
    "cert_hash": 64,
    "name": 64,
    "dept_id": 32,
    "dept_name": 128,
    "source_system": 32,
}

ACTION_TRIM = "trim"
ACTION_NULLIFY = "nullify"
ACTION_LOWER = "lower"


@dataclass(frozen=True, slots=True)
class CleaningChange:
    person_id: str
    field: str
    action: str


@dataclass(frozen=True, slots=True)
class CleaningIssue:
    person_id: str
    field: str
    reason: str


@dataclass(frozen=True, slots=True)
class CleanedPerson:
    person_id: str
    values: dict[str, str | None]


@dataclass(frozen=True, slots=True)
class CleaningPlan:
    cleaned: list[CleanedPerson]
    changes: list[CleaningChange]
    issues: list[CleaningIssue]


def _plan_row(
    row: PersonRecord,
) -> tuple[dict[str, str | None], list[CleaningChange], list[CleaningIssue]]:
    raw: dict[str, str | None] = {
        "person_id": row.person_id,
        "student_no": row.student_no,
        "staff_no": row.staff_no,
        "cert_hash": row.cert_hash,
        "name": row.name,
        "dept_id": row.dept_id,
        "dept_name": row.dept_name,
        "source_system": row.source_system,
    }
    cleaned: dict[str, str | None] = {}
    changes: list[CleaningChange] = []
    issues: list[CleaningIssue] = []

    for field in TEXT_FIELDS:
        value = raw[field]
        if value is None:
            cleaned[field] = None
            continue
        text = value.strip()
        if field in NULLABLE_FIELDS and text == "":
            cleaned[field] = None
            changes.append(CleaningChange(row.person_id, field, ACTION_NULLIFY))
            continue
        cleaned[field] = text
        if text != value:
            changes.append(CleaningChange(row.person_id, field, ACTION_TRIM))

    # 问题回显清洗后的 person_id；主键本身含空白时退回去空白后的值
    issue_id = cleaned["person_id"] or row.person_id.strip() or "?"

    def add(field: str, reason: str) -> None:
        issues.append(CleaningIssue(issue_id, field, reason))

    # 主键不允许自动变更：首尾空白只能由源系统修正
    if not cleaned["person_id"]:
        add("person_id", "必填字段为空")
    elif cleaned["person_id"] != row.person_id:
        add("person_id", "主键含首尾空白，不可自动修改")

    for field in ("name", "dept_id", "source_system"):
        if not cleaned[field]:
            add(field, "必填字段为空")

    for field, limit in MAX_LENGTHS.items():
        value = cleaned[field]
        if value is not None and len(value) > limit:
            add(field, f"超过 {limit} 字符，不可自动截断")

    for field in ("name", "dept_name", "dept_id", "source_system"):
        value = cleaned[field]
        if value and _CONTROL.search(value):
            add(field, "含控制字符，需源系统修正")

    cert_hash = cleaned["cert_hash"]
    if cert_hash is not None:
        lowered = cert_hash.lower()
        if not _CERT_HASH.match(lowered):
            add("cert_hash", "必须是 64 位十六进制")
        elif lowered != cert_hash:
            cleaned["cert_hash"] = lowered
            changes.append(CleaningChange(row.person_id, "cert_hash", ACTION_LOWER))

    if (
        cleaned["student_no"] is None
        and cleaned["staff_no"] is None
        and cleaned["cert_hash"] is None
    ):
        add("person_id", "学号/工号/证件哈希三路标识全为空")

    for field in ("student_no", "staff_no"):
        value = cleaned[field]
        if value is not None and value != cleaned["person_id"]:
            add(field, "与 person_id 不一致")

    if row.person_type not in PERSON_TYPES:
        add("person_type", "不在枚举 1/2/3 内")
    if row.status not in STATUSES:
        add("status", "不在枚举 1/2/3 内")

    if row.updated_at < row.created_at:
        add("updated_at", "早于 created_at")

    if issues:
        return {}, [], issues
    return {field: cleaned[field] for field in UPDATABLE_FIELDS}, changes, []


def plan_cleaning(rows: list[PersonRecord]) -> CleaningPlan:
    """为一批人员生成清洗计划；有问题的行整行跳过并报告。"""
    normalized: dict[str, dict[str, str | None]] = {}
    cleaned: dict[str, CleanedPerson] = {}
    changes: list[CleaningChange] = []
    issues: list[CleaningIssue] = []

    for row in rows:
        values, row_changes, row_issues = _plan_row(row)
        if row_issues:
            issues.extend(row_issues)
            continue
        normalized[row.person_id] = values
        if not row_changes:
            continue
        cleaned[row.person_id] = CleanedPerson(row.person_id, values)
        changes.extend(row_changes)

    # 清洗可能把本不相同的值归一成相同值：批内重复一律转人工，避免唯一键冲突。
    # 未发生变更的行也要参与比对，否则「规范化值撞上既有值」会被漏掉。
    duplicates: dict[str, set[str]] = {}
    for field in ("student_no", "staff_no", "cert_hash"):
        seen: dict[str, str] = {}
        for person_id, values in normalized.items():
            value = values[field]
            if value is None:
                continue
            first = seen.get(value)
            if first is None:
                seen[value] = person_id
                continue
            duplicates.setdefault(field, set()).update({first, person_id})

    if duplicates:
        removed = set().union(*duplicates.values())
        for person_id in removed:
            cleaned.pop(person_id, None)
        changes = [change for change in changes if change.person_id not in removed]
        for field, person_ids in duplicates.items():
            for person_id in sorted(person_ids):
                issues.append(CleaningIssue(person_id, field, "清洗后在本批出现重复值"))

    return CleaningPlan(cleaned=list(cleaned.values()), changes=changes, issues=issues)
