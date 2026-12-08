"""人员主数据 CSV 导入：解析与契约校验（纯函数，不触库）。

契约见 `contracts/dataset_persons.md`：12 列固定顺序，整批校验，任一行不合法即整批拒收。
校验问题只回显行号与字段名，不回显字段值，避免把证件哈希/姓名写进响应与日志。
"""

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime

from app.core.errors import ImportRejectedError

COLUMNS = (
    "person_id",
    "student_no",
    "staff_no",
    "cert_hash",
    "name",
    "dept_id",
    "dept_name",
    "person_type",
    "status",
    "source_system",
    "created_at",
    "updated_at",
)

MAX_IMPORT_ROWS = 50000
MAX_IMPORT_BYTES = 50 * 1024 * 1024
MAX_PROBLEMS_REPORTED = 50
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
PERSON_TYPES = frozenset({1, 2, 3})
STATUSES = frozenset({1, 2, 3})
_CERT_HASH = re.compile(r"^[0-9a-f]{64}$")
_ALNUM = re.compile(r"^[A-Za-z0-9]{1,32}$")
_DEPT_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SOURCE_SYSTEM = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class PersonImportRow:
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


def _problem(line: int, field: str, reason: str) -> dict[str, object]:
    return {"line": line, "field": field, "reason": reason}


def _file_error(reason: str) -> ImportRejectedError:
    return ImportRejectedError(data={"problems": [_problem(0, "file", reason)]})


def _parse_int(value: str, *, field: str, allowed: frozenset[int], line: int) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise ImportRejectedError(data={"problems": [_problem(line, field, "必须为整数")]}) from exc
    if number not in allowed:
        raise ImportRejectedError(data={"problems": [_problem(line, field, "取值不在枚举范围内")]})
    return number


def _parse_time(value: str, *, field: str, line: int) -> datetime:
    try:
        return datetime.strptime(value, TIME_FORMAT)
    except ValueError as exc:
        raise ImportRejectedError(
            data={"problems": [_problem(line, field, "时间格式应为 yyyy-MM-dd HH:mm:ss")]}
        ) from exc


def _optional(value: str) -> str | None:
    return value if value != "" else None


def _parse_row(raw: list[str], *, line: int) -> PersonImportRow:
    if len(raw) != len(COLUMNS):
        raise ImportRejectedError(
            data={"problems": [_problem(line, "row", f"列数应为 {len(COLUMNS)}")]}
        )
    cells = dict(zip(COLUMNS, (cell.strip() for cell in raw), strict=True))

    person_id = cells["person_id"]
    if not _ALNUM.match(person_id):
        raise ImportRejectedError(
            data={"problems": [_problem(line, "person_id", "必须为 1-32 位字母数字")]}
        )
    for field in ("student_no", "staff_no"):
        value = cells[field]
        if value and not _ALNUM.match(value):
            raise ImportRejectedError(
                data={"problems": [_problem(line, field, "必须为 1-32 位字母数字")]}
            )
    cert_hash = _optional(cells["cert_hash"])
    if cert_hash is not None and not _CERT_HASH.match(cert_hash):
        raise ImportRejectedError(
            data={"problems": [_problem(line, "cert_hash", "必须为 64 位小写十六进制")]}
        )
    if not (cells["student_no"] or cells["staff_no"] or cert_hash):
        raise ImportRejectedError(
            data={"problems": [_problem(line, "student_no", "学号/工号/证件哈希至少一项非空")]}
        )

    name = cells["name"]
    if not name or len(name) > 64 or _CONTROL.search(name):
        raise ImportRejectedError(
            data={"problems": [_problem(line, "name", "必填、不超过 64 字符且不得含控制字符")]}
        )
    dept_id = cells["dept_id"]
    if not _DEPT_ID.match(dept_id):
        raise ImportRejectedError(
            data={
                "problems": [_problem(line, "dept_id", "必须为 1-32 位字母、数字、下划线或短横线")]
            }
        )
    dept_name = _optional(cells["dept_name"])
    if dept_name is not None and (len(dept_name) > 128 or _CONTROL.search(dept_name)):
        raise ImportRejectedError(
            data={"problems": [_problem(line, "dept_name", "不超过 128 字符且不得含控制字符")]}
        )
    source_system = cells["source_system"]
    if not _SOURCE_SYSTEM.match(source_system):
        raise ImportRejectedError(
            data={
                "problems": [
                    _problem(line, "source_system", "必须为 1-32 位字母、数字、下划线、点或短横线")
                ]
            }
        )

    created_at = _parse_time(cells["created_at"], field="created_at", line=line)
    updated_at = _parse_time(cells["updated_at"], field="updated_at", line=line)
    if updated_at < created_at:
        raise ImportRejectedError(
            data={"problems": [_problem(line, "updated_at", "不得早于 created_at")]}
        )

    return PersonImportRow(
        person_id=person_id,
        student_no=_optional(cells["student_no"]),
        staff_no=_optional(cells["staff_no"]),
        cert_hash=cert_hash,
        name=name,
        dept_id=dept_id,
        dept_name=dept_name,
        person_type=_parse_int(
            cells["person_type"], field="person_type", allowed=PERSON_TYPES, line=line
        ),
        status=_parse_int(cells["status"], field="status", allowed=STATUSES, line=line),
        source_system=source_system,
        created_at=created_at,
        updated_at=updated_at,
    )


def parse_persons_csv(content: bytes) -> list[PersonImportRow]:
    """解析并校验整份 CSV；任一行不合法即抛 `ImportRejectedError`（整批拒收）。"""
    if len(content) > MAX_IMPORT_BYTES:
        raise _file_error(f"文件超过 {MAX_IMPORT_BYTES // (1024 * 1024)} MB 上限")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _file_error("文件必须为 UTF-8 编码") from exc

    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise _file_error("文件为空") from exc
    if tuple(cell.strip() for cell in header) != COLUMNS:
        raise _file_error("表头与契约字段顺序不一致")

    rows: list[PersonImportRow] = []
    seen: set[str] = set()
    problems: list[dict[str, object]] = []
    for line, raw in enumerate(reader, start=2):
        if not any(cell.strip() for cell in raw):
            continue  # 跳过纯空行
        if len(rows) >= MAX_IMPORT_ROWS:
            raise _file_error(f"单批不得超过 {MAX_IMPORT_ROWS} 行，请拆分后重传")
        try:
            row = _parse_row(raw, line=line)
        except ImportRejectedError as exc:
            details = (exc.data or {}).get("problems", [])
            problems.extend(details if isinstance(details, list) else [])
            if len(problems) >= MAX_PROBLEMS_REPORTED:
                break
            continue
        if row.person_id in seen:
            problems.append(_problem(line, "person_id", "批次内重复"))
            if len(problems) >= MAX_PROBLEMS_REPORTED:
                break
            continue
        seen.add(row.person_id)
        rows.append(row)

    if problems:
        raise ImportRejectedError(data={"problems": problems[:MAX_PROBLEMS_REPORTED]})
    if not rows:
        raise _file_error("文件中没有有效数据行")
    return rows
