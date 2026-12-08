"""人员数据转换规则：表头别名、枚举归一、时间归一、person_id 推导与问题报告。"""

import pytest

from app.core.errors import InvalidParamError
from app.modules.person.transform import parse_local_time, transform_persons_csv

HEADER = (
    "person_id,student_no,staff_no,cert_hash,name,dept_id,dept_name,"
    "person_type,status,source_system,created_at,updated_at"
)
CN_HEADER = (
    "学号,工号,姓名,部门编码,部门名称,证件号哈希,人员类型,人员状态,来源系统,创建时间,更新时间"
)
HASH_UPPER = "A" * 64
VALID = (
    "S001,,S001,,张三,D01,计算机学院,学生,在籍,dc_person," "2026-09-01 08:00:00,2026-09-02 09:00:00"
)


def _csv(header: str, *rows: str) -> bytes:
    return ("\ufeff" + "\n".join([header, *rows])).encode("utf-8")


def test_chinese_header_maps_contract_fields_and_normalizes_values() -> None:
    row = (
        "S001,,张三,D01,计算机学院,"
        + HASH_UPPER
        + ",学生,在籍,dc_person,2026-09-01 08:00:00,2026-09-02 09:00:00"
    )

    plan = transform_persons_csv(_csv(CN_HEADER, row), default_source_system="dc_person")

    assert plan.total_rows == 1
    assert plan.issues == []
    person = plan.rows[0]
    assert person.person_id == "S001"
    assert person.student_no == "S001"
    assert person.staff_no is None
    assert person.cert_hash == "a" * 64
    assert person.person_type == 1
    assert person.status == 1
    assert person.created_at.isoformat() == "2026-09-01T08:00:00"


def test_person_id_falls_back_to_staff_no() -> None:
    row = "T001,,李四,D02,,,教职工,在职,dc_hr,2026-09-01 08:00:00,2026-09-01 08:00:00"

    plan = transform_persons_csv(_csv(CN_HEADER, row), default_source_system="dc_hr")

    assert plan.rows[0].person_id == "T001"
    assert plan.rows[0].person_type == 2
    assert plan.rows[0].status == 1


def test_time_normalization_supports_iso_offset_and_compact_format() -> None:
    rows = (
        "S001,S001,,,张三,D01,,学生,在籍,dc_person,2026-09-01T00:30:00+00:00,2026-09-02T01:00:00Z",
        "S002,S002,,,李四,D02,,学生,在籍,dc_person,20260901083000,20260902083000",
    )

    plan = transform_persons_csv(_csv(HEADER, *rows), default_source_system="dc_person")

    assert plan.issues == []
    assert plan.rows[0].created_at.isoformat() == "2026-09-01T08:30:00"
    assert plan.rows[0].updated_at.isoformat() == "2026-09-02T09:00:00"
    assert plan.rows[1].created_at.isoformat() == "2026-09-01T08:30:00"


def test_cert_hash_only_person_is_reported_as_unfrozen_rule() -> None:
    row = (
        ",,,"
        + HASH_UPPER
        + ",张三,D01,,学生,在籍,dc_person,2026-09-01 08:00:00,2026-09-01 08:00:00"
    )

    plan = transform_persons_csv(_csv(HEADER, row), default_source_system="dc_person")

    assert plan.rows == []
    assert [(issue.field, issue.reason) for issue in plan.issues] == [
        ("person_id", "仅提供证件哈希，person_id 生成规则未冻结（TBD-P-01）")
    ]


def test_conflicting_student_and_staff_numbers_are_skipped() -> None:
    row = "S001,S001,T001,,张三,D01,,学生,在籍,dc_person,2026-09-01 08:00:00,2026-09-01 08:00:00"

    plan = transform_persons_csv(_csv(HEADER, row), default_source_system="dc_person")

    assert plan.rows == []
    assert [(issue.line, issue.field) for issue in plan.issues] == [(2, "staff_no")]


def test_unmapped_enum_is_reported_without_guessing() -> None:
    row = "S001,S001,,,张三,D01,,交换生,休学,dc_person,2026-09-01 08:00:00,2026-09-01 08:00:00"

    plan = transform_persons_csv(_csv(HEADER, row), default_source_system="dc_person")

    assert plan.rows == []
    assert {(issue.field, issue.reason) for issue in plan.issues} == {
        ("person_type", "取值无法映射为 1/2/3"),
        ("status", "取值无法映射为 1/2/3"),
    }


def test_bad_and_reversed_times_are_reported() -> None:
    rows = (
        "S001,S001,,,张三,D01,,学生,在籍,dc_person,2026/09/01 08:00:00,2026-09-02 09:00:00",
        "S002,S002,,,李四,D02,,学生,在籍,dc_person,2026-09-02 09:00:00,2026-09-01 08:00:00",
    )

    plan = transform_persons_csv(_csv(HEADER, *rows), default_source_system="dc_person")

    assert plan.rows == []
    assert [(issue.line, issue.field) for issue in plan.issues] == [
        (2, "created_at"),
        (3, "updated_at"),
    ]
    assert plan.issues[1].reason == "早于 created_at"


def test_duplicate_person_id_in_batch_is_reported_on_later_line() -> None:
    rows = (
        "S001,S001,,,张三,D01,,学生,在籍,dc_person,2026-09-01 08:00:00,2026-09-01 08:00:00",
        "S001,S001,,,张三,D01,,学生,在籍,dc_person,2026-09-01 08:00:00,2026-09-01 08:00:00",
    )

    plan = transform_persons_csv(_csv(HEADER, *rows), default_source_system="dc_person")

    assert len(plan.rows) == 1
    assert plan.total_rows == 2
    assert [(issue.line, issue.reason) for issue in plan.issues] == [(3, "批次内重复")]


def test_source_system_defaults_when_column_absent() -> None:
    header = HEADER.replace(",source_system", "")
    row = "S001,S001,,,张三,D01,,学生,在籍,2026-09-01 08:00:00,2026-09-01 08:00:00"

    plan = transform_persons_csv(_csv(header, row), default_source_system="dc_person")

    assert plan.rows[0].source_system == "dc_person"


def test_row_with_wrong_column_count_is_reported() -> None:
    plan = transform_persons_csv(
        _csv(HEADER, "S001,S001,,,张三"), default_source_system="dc_person"
    )

    assert plan.rows == []
    assert plan.issues[0].field == "row"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\xff\xfe\x00",
        _csv("学号,姓名", "S001,张三"),
        _csv("姓名,部门编码,创建时间,更新时间", "张三,D01,2026-09-01 08:00:00,2026-09-01 08:00:00"),
        _csv(HEADER),
    ],
)
def test_file_level_errors_are_invalid_param(content: bytes) -> None:
    with pytest.raises(InvalidParamError):
        transform_persons_csv(content, default_source_system="dc_person")


def test_parse_local_time_rejects_unknown_format() -> None:
    assert parse_local_time("  ") is None
    assert parse_local_time("2026年9月1日") is None
