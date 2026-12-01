"""清洗、校验、对账测试。"""

from datetime import timedelta

from tests.ingest.fakes import FakeReferenceData

from app.shared.time import now_local
from ingest.adapters.base import CONTRACT_FIELDS
from ingest.adapters.dorm import DormAdapter
from ingest.clean import dedupe_identical, format_access_time, parse_timestamp, strip_values
from ingest.reconcile import reconcile
from ingest.validate import ValidationCategory
from ingest.validate.business import validate_business
from ingest.validate.consistency import validate_consistency
from ingest.validate.pipeline import run_validations
from ingest.validate.referential import validate_referential
from ingest.validate.structure import validate_structure


def _row(**overrides: str | None) -> dict[str, str | None]:
    base: dict[str, str | None] = dict.fromkeys(CONTRACT_FIELDS, None)
    base.update(
        {
            "person_id": "P1",
            "gate_id": "G1",
            "access_time": format_access_time(now_local() - timedelta(hours=1)),
            "direction": "1",
            "auth_type": "1",
            "result": "0",
            "batch_id": "b-1",
            "source_system": "dc_dorm",
            "raw_row_id": "R1",
        }
    )
    base.update(overrides)
    return base


def test_clean_helpers() -> None:
    assert strip_values({"a": " x ", "b": ""}) == {"a": "x", "b": ""}
    assert parse_timestamp("20260521080603", "%Y%m%d%H%M%S") is not None
    assert parse_timestamp("bad", "%Y%m%d%H%M%S") is None
    parsed = parse_timestamp("20260521080603", "%Y%m%d%H%M%S")
    assert parsed is not None
    assert format_access_time(parsed) == "2026-05-21 08:06:03.000"


def test_dedupe_identical_rows() -> None:
    source = {
        "ALARMINFOID": "A1",
        "ALARMTIME": "2026-11-16T21:40:44.000+08:00",
        "CHANNELCODE": "CH-01",
        "STUDENTCODE": "2026001",
        "ENTRYTYPE": "in",
        "ENTRYMODENAME": "刷脸",
        "STATUS": "",
    }
    adapter = DormAdapter()
    mapped = [adapter.to_contract_row(source, batch_id="b")[0] for _ in range(2)]
    unique, duplicated = dedupe_identical(mapped)
    assert len(unique) == 1
    assert duplicated == 1


def test_structure_long_raw_row_id() -> None:
    rows = [_row(raw_row_id="x" * 65)]
    violations = validate_structure(rows, DormAdapter(), declared_count=1)
    assert len(violations) == 1
    assert violations[0].category == ValidationCategory.STRUCTURE
    assert violations[0].field == "raw_row_id"


def test_structure_missing_required_field() -> None:
    violations = validate_structure([_row(person_id=None)], DormAdapter(), declared_count=1)
    assert any(v.field == "person_id" for v in violations)


def test_business_out_of_range_time() -> None:
    old = format_access_time(now_local() - timedelta(days=120))
    violations = validate_business([_row(access_time=old)])
    assert len(violations) == 1
    assert violations[0].field == "access_time"


def test_business_enum() -> None:
    violations = validate_business([_row(direction="3", auth_type="9", result="2")])
    assert {v.field for v in violations} == {"direction", "auth_type", "result"}


def test_consistency_duplicate_raw_row_id_different_content() -> None:
    rows = [_row(raw_row_id="R1"), _row(raw_row_id="R1", direction="2")]
    violations = validate_consistency(rows, declared_count=2)
    assert len(violations) == 1
    assert violations[0].category == ValidationCategory.CONSISTENCY


def test_consistency_declared_mismatch() -> None:
    violations = validate_consistency([_row()], declared_count=5)
    assert len(violations) == 1


async def test_referential_missing_person() -> None:
    reference = FakeReferenceData(persons={"P2"}, gates={"G1"})
    violations = await validate_referential([_row(person_id="P1")], reference)
    assert len(violations) == 1
    assert violations[0].category == ValidationCategory.REFERENTIAL
    assert violations[0].field == "person_id"


async def test_pipeline_stops_at_first_failing_category() -> None:
    reference = FakeReferenceData(persons=set(), gates=set())
    result = await run_validations(
        [_row(raw_row_id="x" * 65)],
        adapter=DormAdapter(),
        declared_count=1,
        reference=reference,
    )
    assert not result.ok
    assert result.category == ValidationCategory.STRUCTURE


async def test_pipeline_ok() -> None:
    reference = FakeReferenceData(persons={"P1"}, gates={"G1"})
    result = await run_validations(
        [_row()], adapter=DormAdapter(), declared_count=1, reference=reference
    )
    assert result.ok
    assert result.violations == ()


def test_reconcile_threshold() -> None:
    exact = reconcile(1000, 1000, 1000, 0, 0)
    assert exact.diff_ratio == 0.0
    assert not exact.alert

    within = reconcile(1000, 997, 997, 3, 0)
    assert within.diff_ratio == 0.003
    assert not within.alert

    over = reconcile(1000, 990, 990, 10, 0)
    assert over.diff_ratio == 0.01
    assert over.alert

    empty = reconcile(0, 0, 0, 0, 0)
    assert empty.diff_ratio == 0.0
    assert not empty.alert
