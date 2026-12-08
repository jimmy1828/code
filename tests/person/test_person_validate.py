"""人员质量巡检规则单元测试（不依赖数据库）。"""

from dataclasses import replace
from datetime import datetime

from app.modules.person.validate import PersonRecord, validate_rows

BASE = PersonRecord(
    person_id="P001",
    student_no="P001",
    staff_no=None,
    cert_hash="a" * 64,
    name="张三",
    dept_id="D01",
    dept_name="计算机学院",
    person_type=1,
    status=1,
    source_system="dc_person",
    created_at=datetime(2026, 12, 1, 8, 0, 0),
    updated_at=datetime(2026, 12, 2, 9, 0, 0),
)


def _fields(record: PersonRecord) -> list[str]:
    return [issue.field for issue in validate_rows([record])]


def test_valid_row_has_no_issue() -> None:
    assert validate_rows([BASE]) == []


def test_enum_out_of_range_is_error() -> None:
    issues = validate_rows([replace(BASE, person_type=9, status=0)])
    assert {issue.field for issue in issues} == {"person_type", "status"}
    assert {issue.severity for issue in issues} == {"ERROR"}


def test_updated_at_before_created_at_is_error() -> None:
    assert _fields(replace(BASE, updated_at=datetime(2026, 11, 30, 8, 0, 0))) == ["updated_at"]


def test_cert_hash_must_be_lowercase_hex() -> None:
    assert _fields(replace(BASE, cert_hash="A" * 64)) == ["cert_hash"]
    assert _fields(replace(BASE, cert_hash="abc")) == ["cert_hash"]


def test_student_and_staff_no_must_match_person_id() -> None:
    record = replace(BASE, student_no="S001", staff_no="T001")
    assert _fields(record) == ["student_no", "staff_no"]


def test_all_identity_blank_is_error() -> None:
    record = replace(BASE, student_no=None, staff_no=None, cert_hash=None)
    assert _fields(record) == ["person_id"]


def test_blank_dept_name_is_warn() -> None:
    issues = validate_rows([replace(BASE, dept_name="")])
    assert [(issue.field, issue.severity) for issue in issues] == [("dept_name", "WARN")]
