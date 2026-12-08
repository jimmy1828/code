"""人员全量对账计算与快照行数统计（纯函数）。"""

import pytest

from app.core.errors import InvalidParamError
from app.modules.person.import_csv import MAX_IMPORT_BYTES
from app.modules.person.reconcile import (
    RECONCILE_THRESHOLD,
    count_person_rows,
    reconcile_counts,
)


def _csv(*rows: str) -> bytes:
    return ("\ufeff" + "\n".join(["person_id,name", *rows])).encode("utf-8")


def test_exact_match_has_no_alert() -> None:
    result = reconcile_counts(1000, 1000)

    assert result.diff == 0
    assert result.diff_ratio == 0.0
    assert result.alert is False


def test_within_threshold_has_no_alert() -> None:
    result = reconcile_counts(1000, 997)

    assert result.diff == 3
    assert result.diff_ratio == pytest.approx(0.003)
    assert result.alert is False


def test_over_threshold_alerts() -> None:
    result = reconcile_counts(1000, 990)

    assert result.diff == 10
    assert result.diff_ratio == pytest.approx(0.01)
    assert result.alert is True


def test_ratio_equal_to_threshold_does_not_alert() -> None:
    result = reconcile_counts(400, 402)

    assert result.diff_ratio == RECONCILE_THRESHOLD
    assert result.alert is False


def test_zero_declared_with_rows_alerts() -> None:
    result = reconcile_counts(0, 10)

    assert result.diff_ratio == 1.0
    assert result.alert is True


def test_zero_declared_and_zero_rows_is_clean() -> None:
    assert reconcile_counts(0, 0).alert is False


def test_count_rows_ignores_header_and_blank_lines() -> None:
    content = _csv("P001,张三", "", "P002,李四")

    assert count_person_rows(content) == 2


def test_count_rows_rejects_empty_file() -> None:
    with pytest.raises(InvalidParamError):
        count_person_rows(b"")


def test_count_rows_rejects_header_only() -> None:
    with pytest.raises(InvalidParamError):
        count_person_rows(b"person_id,name\n")


def test_count_rows_rejects_non_utf8() -> None:
    with pytest.raises(InvalidParamError):
        count_person_rows(b"\xff\xfe\x00")


def test_count_rows_rejects_oversized_file() -> None:
    with pytest.raises(InvalidParamError):
        count_person_rows(b"x" * (MAX_IMPORT_BYTES + 1))
