"""人员主数据转换：源系统人员导出 → persons 契约口径（纯函数，不触库）。

源系统（人事、教务、一卡通）导出的列名与取值不统一，本模块负责：

- 表头别名映射：兼容中文列名与契约列名，未知列忽略；
- 枚举归一：`person_type` / `status` 的中文或数字取值统一为 1/2/3；
- 时间归一：兼容 ISO8601 带时区、`yyyy-MM-dd HH:mm:ss[.SSS]`、`yyyyMMddHHmmss`，
  带时区的先转 `Asia/Shanghai` 再截断到秒；
- `cert_hash` 统一小写；`person_id` 按 TBD-P-01 取学号/工号；
- 无法确定唯一正确值的行整行跳过并报告。

报告只回显行号、列名与原因，不回显姓名、证件哈希等字段值。
"""

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from zoneinfo import ZoneInfo

from app.core.errors import InvalidParamError
from app.modules.person.import_csv import MAX_IMPORT_BYTES, PersonImportRow

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
SOURCE_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y%m%d%H%M%S")
_LOCAL_ZONE = ZoneInfo("Asia/Shanghai")

# 表头别名：键为契约字段，值为可识别的源列名（英文契约名总是允许）
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "person_id": ("person_id", "人员标识", "统一人员标识", "人员编号"),
    "student_no": ("student_no", "学号"),
    "staff_no": ("staff_no", "工号", "职工号"),
    "cert_hash": ("cert_hash", "证件号哈希", "证件哈希"),
    "name": ("name", "姓名"),
    "dept_id": ("dept_id", "部门编码", "单位编码", "院系编码"),
    "dept_name": ("dept_name", "部门名称", "单位名称", "院系名称"),
    "person_type": ("person_type", "人员类型"),
    "status": ("status", "人员状态", "状态"),
    "source_system": ("source_system", "来源系统"),
    "created_at": ("created_at", "创建时间", "首次入库时间"),
    "updated_at": ("updated_at", "更新时间", "最后变更时间"),
}
_ALIAS_INDEX = {
    alias.lower(): field for field, aliases in HEADER_ALIASES.items() for alias in aliases
}

# 仅映射契约已冻结的枚举；未识别取值一律报错，不做猜测（TBD-P-03/P-04）
PERSON_TYPE_MAP: dict[str, int] = {
    "1": 1,
    "学生": 1,
    "本科生": 1,
    "研究生": 1,
    "2": 2,
    "教职工": 2,
    "教师": 2,
    "职工": 2,
    "3": 3,
    "访客": 3,
}
STATUS_MAP: dict[str, int] = {
    "1": 1,
    "在籍": 1,
    "在职": 1,
    "在籍在职": 1,
    "2": 2,
    "离校": 2,
    "离职": 2,
    "离校离职": 2,
    "3": 3,
    "停用": 3,
}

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
_CERT_HASH = re.compile(r"^[0-9a-f]{64}$")
_ALNUM = re.compile(r"^[A-Za-z0-9]{1,32}$")
_DEPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SOURCE_SYSTEM = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_REQUIRED_COLUMNS = ("name", "dept_id", "created_at", "updated_at")
_IDENTITY_COLUMNS = ("person_id", "student_no", "staff_no", "cert_hash")


@dataclass(frozen=True, slots=True)
class TransformIssue:
    line: int
    field: str
    reason: str


@dataclass(frozen=True, slots=True)
class TransformPlan:
    total_rows: int
    rows: list[PersonImportRow]
    issues: list[TransformIssue]


def _problem(line: int, field: str, reason: str) -> TransformIssue:
    return TransformIssue(line=line, field=field, reason=reason)


def _file_error(reason: str) -> InvalidParamError:
    return InvalidParamError(reason)


def _decode(content: bytes) -> str:
    if len(content) > MAX_IMPORT_BYTES:
        raise _file_error(f"文件超过 {MAX_IMPORT_BYTES // (1024 * 1024)} MB 上限")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _file_error("文件必须为 UTF-8 编码") from exc


def _header_index(header: list[str]) -> dict[str, int]:
    index: dict[str, int] = {}
    for position, cell in enumerate(header):
        field = _ALIAS_INDEX.get(cell.strip().lower())
        if field is None:
            continue
        if field in index:
            raise _file_error(f"表头重复映射字段 {field}")
        index[field] = position

    missing = [field for field in _REQUIRED_COLUMNS if field not in index]
    if missing:
        raise _file_error("缺少必需列：" + ",".join(missing))
    if not any(field in index for field in _IDENTITY_COLUMNS):
        raise _file_error("缺少人员标识列：person_id/student_no/staff_no/cert_hash")
    return index


def parse_local_time(value: str) -> datetime | None:
    """解析源时间并归一为 `Asia/Shanghai` naive 时间（秒精度），失败返回 None。"""
    text = value.strip()
    if not text:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    parsed: datetime | None
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        parsed = None
        for fmt in SOURCE_TIME_FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)
            except ValueError:
                continue
            break
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_LOCAL_ZONE).replace(tzinfo=None)
    return parsed.replace(microsecond=0)


def _transform_row(
    cells: list[str],
    index: dict[str, int],
    *,
    line: int,
    default_source_system: str,
) -> tuple[PersonImportRow | None, list[TransformIssue]]:
    def value(field: str) -> str | None:
        position = index.get(field)
        if position is None or position >= len(cells):
            return None
        text = cells[position].strip()
        return text or None

    issues: list[TransformIssue] = []

    def add(field: str, reason: str) -> None:
        issues.append(_problem(line, field, reason))

    student_no = value("student_no")
    staff_no = value("staff_no")
    cert_hash = value("cert_hash")
    person_id = value("person_id") or student_no or staff_no

    if person_id is None:
        if cert_hash is not None:
            add("person_id", "仅提供证件哈希，person_id 生成规则未冻结（TBD-P-01）")
        else:
            add("person_id", "person_id 与学号/工号均为空")
    elif not _ALNUM.match(person_id):
        add("person_id", "必须为 1-32 位字母数字")

    for field, value_text in (("student_no", student_no), ("staff_no", staff_no)):
        if value_text is None:
            continue
        if not _ALNUM.match(value_text):
            add(field, "必须为 1-32 位字母数字")
        elif value_text != person_id:
            add(field, "与 person_id 不一致")

    if cert_hash is not None:
        cert_hash = cert_hash.lower()
        if not _CERT_HASH.match(cert_hash):
            add("cert_hash", "必须为 64 位小写十六进制")

    name = value("name")
    if name is None:
        add("name", "必填字段为空")
    elif len(name) > MAX_LENGTHS["name"] or _CONTROL.search(name):
        add("name", "不超过 64 字符且不得含控制字符")

    dept_id = value("dept_id")
    if dept_id is None:
        add("dept_id", "必填字段为空")
    elif not _DEPT_ID.match(dept_id):
        add("dept_id", "必须为 1-32 位字母、数字、下划线或短横线")

    dept_name = value("dept_name")
    if dept_name is not None and (
        len(dept_name) > MAX_LENGTHS["dept_name"] or _CONTROL.search(dept_name)
    ):
        add("dept_name", "不超过 128 字符且不得含控制字符")

    source_system = value("source_system") or default_source_system
    if not _SOURCE_SYSTEM.match(source_system):
        add("source_system", "必须为 1-32 位字母、数字、下划线、点或短横线")

    person_type = PERSON_TYPE_MAP.get(value("person_type") or "")
    if person_type is None:
        add("person_type", "取值无法映射为 1/2/3")
    status = STATUS_MAP.get(value("status") or "")
    if status is None:
        add("status", "取值无法映射为 1/2/3")

    created_at: datetime | None = None
    updated_at: datetime | None = None
    raw_created = value("created_at")
    if raw_created is None:
        add("created_at", "必填时间缺失")
    else:
        created_at = parse_local_time(raw_created)
        if created_at is None:
            add("created_at", "时间格式无法解析")
    raw_updated = value("updated_at")
    if raw_updated is None:
        add("updated_at", "必填时间缺失")
    else:
        updated_at = parse_local_time(raw_updated)
        if updated_at is None:
            add("updated_at", "时间格式无法解析")
    if created_at is not None and updated_at is not None and updated_at < created_at:
        add("updated_at", "早于 created_at")

    if issues:
        return None, issues
    return (
        PersonImportRow(
            person_id=cast(str, person_id),
            student_no=student_no,
            staff_no=staff_no,
            cert_hash=cert_hash,
            name=cast(str, name),
            dept_id=cast(str, dept_id),
            dept_name=dept_name,
            person_type=cast(int, person_type),
            status=cast(int, status),
            source_system=source_system,
            created_at=cast(datetime, created_at),
            updated_at=cast(datetime, updated_at),
        ),
        [],
    )


def transform_persons_csv(content: bytes, *, default_source_system: str) -> TransformPlan:
    """把一份源系统人员导出转换为 persons 契约行；问题行整行跳过。"""
    text = _decode(content)
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise _file_error("文件为空") from exc
    index = _header_index(header)

    rows: list[PersonImportRow] = []
    issues: list[TransformIssue] = []
    seen: set[str] = set()
    total_rows = 0
    for line, cells in enumerate(reader, start=2):
        if not any(cell.strip() for cell in cells):
            continue
        total_rows += 1
        if len(cells) != len(header):
            issues.append(_problem(line, "row", "列数与表头不一致"))
            continue
        row, row_issues = _transform_row(
            cells, index, line=line, default_source_system=default_source_system
        )
        if row_issues:
            issues.extend(row_issues)
            continue
        if row is None:  # 有问题时返回 None，上面的分支已拦截
            continue
        if row.person_id in seen:
            issues.append(_problem(line, "person_id", "批次内重复"))
            continue
        seen.add(row.person_id)
        rows.append(row)

    if total_rows == 0:
        raise _file_error("文件中没有有效数据行")
    return TransformPlan(total_rows=total_rows, rows=rows, issues=issues)
