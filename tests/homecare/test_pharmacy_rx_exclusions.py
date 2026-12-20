"""患者希望用だけを除外し、同梱一覧がないときに照合を素通りさせない。"""
import pytest

import pharmacy_rx_exclusions as exclusions
from scripts.development import build_rx_exclusions as builder


def _row(code, kind, original="0"):
    row = [""] * 42
    row[2], row[40], row[41] = code, original, kind
    return row


def test_only_patient_choice_codes_are_excluded():
    rows = [_row("990000021", "2", "990000022"), _row("990000022", "1"), _row("990000023", "0"),
            _row("990000011", "2", "990000012"), _row("990000012", "1")]
    assert builder.patient_choice_codes(rows) == ["990000011", "990000021"]


@pytest.mark.parametrize("kind", ["0", "2", "3"])
def test_patient_choice_must_reference_the_original_product(kind):
    with pytest.raises(ValueError):
        builder.patient_choice_codes([_row("990000001", "2", "990000002"), _row("990000002", kind)])


def test_exclusions_match_pinned_list():
    # The build script checks against the official ZIP. Tests use just the shipped rules.
    result = exclusions.unavailable_codes()
    assert isinstance(result, frozenset)
    assert len(result) == 776
    assert exclusions.unavailable_codes() is result


def test_missing_or_modified_list_never_disables_the_check(tmp_path, monkeypatch):
    path = tmp_path / "exclusions.json"
    monkeypatch.setattr(exclusions, "_PATH", path)
    exclusions.unavailable_codes.cache_clear()
    try:
        with pytest.raises(ValueError):
            exclusions.unavailable_codes()
        path.write_text('{"codes":[]}', encoding="utf-8")
        with pytest.raises(ValueError):
            exclusions.unavailable_codes()
    finally:
        exclusions.unavailable_codes.cache_clear()
