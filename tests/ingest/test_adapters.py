"""三个适配器的字段映射测试。"""

from ingest.adapters import get_adapter
from ingest.adapters.dorm import DormAdapter
from ingest.adapters.library import LibraryAdapter
from ingest.adapters.security import SecurityAdapter
from ingest.validate import ValidationCategory


def test_get_adapter_known_and_unknown() -> None:
    assert isinstance(get_adapter("dc_dorm"), DormAdapter)
    assert isinstance(get_adapter("dc_security"), SecurityAdapter)
    assert isinstance(get_adapter("dc_library"), LibraryAdapter)
    try:
        get_adapter("nope")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("未知来源应抛 ValueError")


def test_dorm_mapping() -> None:
    source = {
        "ALARMINFOID": "A1B2C3",
        "ALARMTIME": "2026-11-16T21:40:44.123+08:00",
        "CHANNELCODE": "CH-01",
        "STUDENTCODE": "2026001",
        "ENTRYTYPE": "in",
        "ENTRYMODENAME": "刷脸",
        "STATUS": "",
    }
    row, violations = DormAdapter().to_contract_row(source, batch_id="dc_dorm-20261116-0001")
    assert violations == []
    assert row["raw_row_id"] == "A1B2C3"
    assert row["access_time"] == "2026-11-16 21:40:44.123"
    assert row["gate_id"] == "CH-01"
    assert row["person_id"] == "2026001"
    assert row["direction"] == "1"
    assert row["auth_type"] == "1"
    assert row["result"] == "0"
    assert row["device_id"] is None
    assert row["source_system"] == "dc_dorm"
    assert row["batch_id"] == "dc_dorm-20261116-0001"
    assert row["ingest_at"] is None


def test_dorm_time_converted_from_utc() -> None:
    source = {
        "ALARMINFOID": "A1",
        "ALARMTIME": "2026-11-16T13:40:44.000+00:00",
        "CHANNELCODE": "CH-01",
        "STUDENTCODE": "2026001",
        "ENTRYTYPE": "out",
        "ENTRYMODENAME": "刷卡",
        "STATUS": "0",
    }
    row, violations = DormAdapter().to_contract_row(source, batch_id="b")
    assert violations == []
    assert row["access_time"] == "2026-11-16 21:40:44.000"
    assert row["direction"] == "2"
    assert row["auth_type"] == "2"


def test_dorm_empty_gate_is_business_violation() -> None:
    source = {
        "ALARMINFOID": "A1",
        "ALARMTIME": "2026-11-16T21:40:44.000+08:00",
        "CHANNELCODE": "",
        "STUDENTCODE": "2026001",
        "ENTRYTYPE": "in",
        "ENTRYMODENAME": "刷脸",
        "STATUS": "",
    }
    _, violations = DormAdapter().to_contract_row(source, batch_id="b")
    assert len(violations) == 1
    assert violations[0].category == ValidationCategory.BUSINESS
    assert violations[0].field == "gate_id"


def test_dorm_unknown_auth_and_result() -> None:
    source = {
        "ALARMINFOID": "A1",
        "ALARMTIME": "2026-11-16T21:40:44.000+08:00",
        "CHANNELCODE": "CH-01",
        "STUDENTCODE": "2026001",
        "ENTRYTYPE": "sideways",
        "ENTRYMODENAME": "密码",
        "STATUS": "9",
    }
    _, violations = DormAdapter().to_contract_row(source, batch_id="b")
    fields = {violation.field for violation in violations}
    assert fields == {"direction", "auth_type", "result"}
    assert all(v.category == ValidationCategory.BUSINESS for v in violations)


def test_security_mapping() -> None:
    source = {
        "SJID": "SJ-1",
        "SJCSSJ": "20260521080603",
        "MJDBM": "MJ-1",
        "RYBM": "RY-1",
        "JCLX": "出",
        "SJLX": "198914",
        "TSTAMP": "20260521120603",
    }
    row, violations = SecurityAdapter().to_contract_row(source, batch_id="b")
    assert violations == []
    assert row["raw_row_id"] == "SJ-1"
    assert row["access_time"] == "2026-05-21 08:06:03.000"
    assert row["gate_id"] == "MJ-1"
    assert row["person_id"] == "RY-1"
    assert row["direction"] == "2"
    assert row["auth_type"] == "2"
    assert row["result"] == "0"
    assert row["device_id"] is None


def test_security_unknown_codes() -> None:
    source = {
        "SJID": "SJ-1",
        "SJCSSJ": "20260521080603",
        "MJDBM": "MJ-1",
        "RYBM": "R",
        "JCLX": "?",
        "SJLX": "1",
    }
    _, violations = SecurityAdapter().to_contract_row(source, batch_id="b")
    assert {v.field for v in violations} == {"direction", "auth_type"}


def test_library_mapping_fixed_gate_and_rzlx() -> None:
    source = {
        "BIANH": "LTMJ0001",
        "SJ": "20261010161022",
        "LX": "1",
        "KH": "2026001",
        "RZLX": "人脸识别",
        "XM": "张三",
        "SZBM": "食品学院",
        "TSTAMP": "20261011010700",
    }
    row, violations = LibraryAdapter().to_contract_row(source, batch_id="b")
    assert violations == []
    assert row["raw_row_id"] == "LTMJ0001"
    assert row["access_time"] == "2026-10-10 16:10:22.000"
    assert row["gate_id"] == "LIB-MAIN"
    assert row["person_id"] == "2026001"
    assert row["direction"] == "2"
    assert row["auth_type"] == "1"
    assert row["result"] == "0"


def test_library_rzlx_card_and_qr() -> None:
    base = {"BIANH": "B", "SJ": "20261010161022", "LX": "0", "KH": "K"}
    row_card, _ = LibraryAdapter().to_contract_row({**base, "RZLX": "校园卡"}, batch_id="b")
    row_qr, _ = LibraryAdapter().to_contract_row({**base, "RZLX": "二维码"}, batch_id="b")
    assert row_card["auth_type"] == "2"
    assert row_card["direction"] == "1"
    assert row_qr["auth_type"] == "3"


def test_library_lx_person_type_is_business_violation() -> None:
    source = {"BIANH": "B", "SJ": "20261010161022", "LX": "本科生", "KH": "K", "RZLX": "校园卡"}
    _, violations = LibraryAdapter().to_contract_row(source, batch_id="b")
    assert len(violations) == 1
    assert violations[0].category == ValidationCategory.BUSINESS
    assert violations[0].field == "direction"


def test_library_rzlx_unknown_is_business_violation() -> None:
    source = {"BIANH": "B", "SJ": "20261010161022", "LX": "0", "KH": "K", "RZLX": "未知"}
    _, violations = LibraryAdapter().to_contract_row(source, batch_id="b")
    assert len(violations) == 1
    assert violations[0].category == ValidationCategory.BUSINESS
    assert violations[0].field == "auth_type"


def test_library_required_columns_include_rzlx() -> None:
    assert "RZLX" in LibraryAdapter().required_columns
