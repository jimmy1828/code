"""人员清洗规则单测：只做确定性规范化，不可修复项整行跳过。"""

from datetime import datetime

from app.modules.person.clean import (
    ACTION_LOWER,
    ACTION_NULLIFY,
    ACTION_TRIM,
    plan_cleaning,
)
from app.modules.person.validate import PersonRecord

CREATED = datetime(2026, 12, 1, 8, 0, 0)
UPDATED = datetime(2026, 12, 2, 9, 0, 0)


def _rec(**overrides: object) -> PersonRecord:
    base: dict[str, object] = {
        "person_id": "P001",
        "student_no": "P001",
        "staff_no": None,
        "cert_hash": None,
        "name": "张三",
        "dept_id": "D01",
        "dept_name": "计算机学院",
        "person_type": 1,
        "status": 1,
        "source_system": "dc_person",
        "created_at": CREATED,
        "updated_at": UPDATED,
    }
    base.update(overrides)
    return PersonRecord(**base)  # type: ignore[arg-type]


def test_trim_and_nullify_and_lower() -> None:
    row = _rec(
        student_no="  P001 ",
        dept_name="   ",
        name=" 张三 ",
        source_system=" dc_person ",
        cert_hash="A" * 64,
    )

    plan = plan_cleaning([row])

    assert len(plan.cleaned) == 1
    values = plan.cleaned[0].values
    assert values["student_no"] == "P001"
    assert values["dept_name"] is None
    assert values["name"] == "张三"
    assert values["source_system"] == "dc_person"
    assert values["cert_hash"] == "a" * 64
    actions = {(change.field, change.action) for change in plan.changes}
    assert ("student_no", ACTION_TRIM) in actions
    assert ("dept_name", ACTION_NULLIFY) in actions
    assert ("name", ACTION_TRIM) in actions
    assert ("source_system", ACTION_TRIM) in actions
    assert ("cert_hash", ACTION_LOWER) in actions
    assert plan.issues == []


def test_empty_string_in_nullable_column_becomes_null() -> None:
    row = _rec(staff_no="", cert_hash="")

    plan = plan_cleaning([row])

    values = plan.cleaned[0].values
    assert values["staff_no"] is None
    assert values["cert_hash"] is None
    assert {(c.field, c.action) for c in plan.changes} == {
        ("staff_no", ACTION_NULLIFY),
        ("cert_hash", ACTION_NULLIFY),
    }


def test_person_id_with_whitespace_is_not_auto_fixed() -> None:
    plan = plan_cleaning([_rec(person_id=" P001 ")])

    assert plan.cleaned == []
    assert [(issue.field, issue.reason) for issue in plan.issues] == [
        ("person_id", "主键含首尾空白，不可自动修改")
    ]


def test_blank_required_fields_are_reported() -> None:
    plan = plan_cleaning([_rec(name="  ", dept_id=" ", source_system="")])

    fields = {issue.field for issue in plan.issues}
    assert fields == {"name", "dept_id", "source_system"}
    assert plan.cleaned == []


def test_invalid_cert_hash_is_reported() -> None:
    plan = plan_cleaning([_rec(student_no=None, cert_hash="XYZ")])

    assert [issue.field for issue in plan.issues] == ["cert_hash"]
    assert plan.cleaned == []


def test_enum_and_time_order_are_reported() -> None:
    plan = plan_cleaning(
        [
            _rec(
                person_type=9,
                status=0,
                updated_at=datetime(2026, 11, 30, 8, 0, 0),
            )
        ]
    )

    assert {issue.field for issue in plan.issues} == {"person_type", "status", "updated_at"}


def test_all_identity_paths_blank_after_cleaning_is_reported() -> None:
    plan = plan_cleaning([_rec(student_no="  ", staff_no=None, cert_hash="")])

    assert [issue.reason for issue in plan.issues] == ["学号/工号/证件哈希三路标识全为空"]


def test_student_no_must_equal_person_id() -> None:
    plan = plan_cleaning([_rec(student_no="S999")])

    assert [(issue.field, issue.reason) for issue in plan.issues] == [
        ("student_no", "与 person_id 不一致")
    ]


def test_duplicate_after_lowercasing_is_reported_for_all_rows() -> None:
    first = _rec(person_id="P001", student_no=None, cert_hash="A" * 64)
    second = _rec(person_id="P002", student_no=None, cert_hash="a" * 64)

    plan = plan_cleaning([first, second])

    assert plan.cleaned == []
    assert {(issue.person_id, issue.field) for issue in plan.issues} == {
        ("P001", "cert_hash"),
        ("P002", "cert_hash"),
    }


def test_clean_row_without_changes_is_skipped() -> None:
    plan = plan_cleaning([_rec()])

    assert plan.cleaned == []
    assert plan.changes == []
    assert plan.issues == []
