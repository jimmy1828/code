"""端到端：临时目录 + CSV → ingest_file → clean.csv / report.json。"""

import csv
import json
from datetime import timedelta
from pathlib import Path

import pytest
from tests.ingest.fakes import FakeReferenceData

from app.shared.time import now_local
from ingest.pipeline import ingest_file
from ingest.staging import store as store_module
from ingest.staging.store import write_report

HEADER = "ALARMINFOID,ALARMTIME,CHANNELCODE,STUDENTCODE,ENTRYTYPE,ENTRYMODENAME,STATUS"


def _write_csv(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join([HEADER, *lines]) + "\n", encoding="utf-8")
    return path


def _dorm_time(hours_ago: int) -> str:
    moment = (now_local() - timedelta(hours=hours_ago)).replace(microsecond=0)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + ".000+08:00"


async def test_ingest_file_valid(tmp_path: Path) -> None:
    source = _write_csv(
        tmp_path / "dorm.csv",
        [
            f"A1,{_dorm_time(2)},CH-01,2026001,in,刷脸,",
            f"A2,{_dorm_time(1)},CH-01,2026002,out,刷卡,0",
        ],
    )
    reference = FakeReferenceData(persons={"2026001", "2026002"}, gates={"CH-01"})
    report = await ingest_file(
        source_system="dc_dorm",
        dataset="access_records",
        input_path=source,
        batch_id="dc_dorm-20261129-0001",
        staging_dir=str(tmp_path / "staging"),
        reference=reference,
    )

    assert report.valid
    assert report.received_count == 2
    assert report.accepted_count == 2
    assert report.rejected_count == 0
    assert report.first_reason is None

    staged = Path(report.staging_path)
    assert staged.name == "dorm.csv"
    assert staged.read_bytes() == source.read_bytes()

    clean_path = Path(report.clean_path or "")
    clean_text = clean_path.read_text(encoding="utf-8")
    clean_rows = list(csv.DictReader(clean_text.splitlines()))
    assert len(clean_rows) == 2
    assert clean_rows[0]["gate_id"] == "CH-01"
    assert clean_rows[0]["source_system"] == "dc_dorm"
    assert clean_rows[0]["batch_id"] == "dc_dorm-20261129-0001"
    assert clean_rows[0]["ingest_at"] == ""

    payload = json.loads(Path(report.report_path).read_text(encoding="utf-8"))
    assert payload["valid"] is True
    assert payload["accepted_count"] == 2
    assert payload["violations"] == []


async def test_ingest_file_rejects_missing_person(tmp_path: Path) -> None:
    source = _write_csv(tmp_path / "dorm.csv", [f"A1,{_dorm_time(2)},CH-01,2026001,in,刷脸,"])
    report = await ingest_file(
        source_system="dc_dorm",
        dataset="access_records",
        input_path=source,
        batch_id="dc_dorm-20261129-0002",
        staging_dir=str(tmp_path / "staging"),
        reference=FakeReferenceData(persons=set(), gates={"CH-01"}),
    )
    assert not report.valid
    assert report.first_reason is not None
    assert report.first_reason.startswith("referential")
    assert report.clean_path is None
    assert Path(report.report_path).is_file()


async def test_ingest_file_rejects_duplicate_raw_row_id(tmp_path: Path) -> None:
    source = _write_csv(
        tmp_path / "dorm.csv",
        [
            f"A1,{_dorm_time(2)},CH-01,2026001,in,刷脸,",
            f"A1,{_dorm_time(1)},CH-01,2026001,out,刷脸,",
        ],
    )
    report = await ingest_file(
        source_system="dc_dorm",
        dataset="access_records",
        input_path=source,
        batch_id="dc_dorm-20261129-0003",
        staging_dir=str(tmp_path / "staging"),
        reference=FakeReferenceData(persons={"2026001"}, gates={"CH-01"}),
    )
    assert not report.valid
    assert report.first_reason is not None
    assert report.first_reason.startswith("consistency")


async def test_ingest_file_translates_alias_to_person_id(tmp_path: Path) -> None:
    """源人员标识命中 person_alias 时替换为 person_id，再通过引用完整性校验。"""
    source = _write_csv(tmp_path / "dorm.csv", [f"A1,{_dorm_time(2)},CH-01,D-9001,in,刷脸,"])
    reference = FakeReferenceData(
        persons={"2026001"},
        gates={"CH-01"},
        aliases={("dc_dorm", "D-9001"): "2026001"},
    )
    report = await ingest_file(
        source_system="dc_dorm",
        dataset="access_records",
        input_path=source,
        batch_id="dc_dorm-20261129-0004",
        staging_dir=str(tmp_path / "staging"),
        reference=reference,
    )
    assert report.valid
    clean_rows = list(
        csv.DictReader(Path(report.clean_path or "").read_text(encoding="utf-8").splitlines())
    )
    assert clean_rows[0]["person_id"] == "2026001"


async def test_ingest_file_rejects_alias_conflict(tmp_path: Path) -> None:
    """同一 source_pk 命中多个 person_id：整批拒收转人工。"""
    source = _write_csv(tmp_path / "dorm.csv", [f"A1,{_dorm_time(2)},CH-01,D-9001,in,刷脸,"])
    reference = FakeReferenceData(
        persons={"2026001", "2026002"},
        gates={"CH-01"},
        conflicts={("dc_dorm", "D-9001"): ["2026001", "2026002"]},
    )
    report = await ingest_file(
        source_system="dc_dorm",
        dataset="access_records",
        input_path=source,
        batch_id="dc_dorm-20261129-0005",
        staging_dir=str(tmp_path / "staging"),
        reference=reference,
    )
    assert not report.valid
    assert report.first_reason is not None
    assert report.first_reason.startswith("consistency")
    assert report.clean_path is None


async def test_ingest_file_rejects_non_csv(tmp_path: Path) -> None:
    path = tmp_path / "dorm.xlsx"
    path.write_bytes(b"not really xlsx")
    try:
        await ingest_file(
            source_system="dc_dorm",
            dataset="access_records",
            input_path=path,
            staging_dir=str(tmp_path / "staging"),
            reference=FakeReferenceData(),
        )
    except ValueError as exc:
        assert "CSV" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("非 CSV 文件应报 ValueError")


def test_write_report_is_atomic_and_leaves_no_tmp(tmp_path: Path) -> None:
    """报告原子写：目标文件可解析，目录内不残留临时文件。"""
    target = tmp_path / "batch" / "report.json"
    write_report({"batch_id": "b-1", "valid": True, "备注": "中文不转义"}, target)

    assert json.loads(target.read_text(encoding="utf-8"))["备注"] == "中文不转义"
    assert [p.name for p in target.parent.iterdir()] == ["report.json"]


def test_write_report_failure_keeps_previous_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写入中途失败时不产生半截目标文件，旧内容保持不变。"""
    target = tmp_path / "report.json"
    write_report({"batch_id": "old"}, target)

    def _boom(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store_module.os, "replace", _boom)
    with pytest.raises(OSError):
        write_report({"batch_id": "new"}, target)

    assert json.loads(target.read_text(encoding="utf-8"))["batch_id"] == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["report.json"]
