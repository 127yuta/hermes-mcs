"""合成の処方で追加指示の参照先、順序、数量の精度と意味を確認する。"""
from copy import deepcopy

import pytest

from pharmacy_instruction_fields import (
    FieldValueError,
    calendar_span,
    clean_choice,
    clean_dates,
    clean_positive_int,
    clean_quantity,
    clean_targets,
    clean_text,
    clean_weekdays,
    count_weekdays,
)
import pharmacy_rp as rp


def _preparations(count):
    lines = [{"rp_no": n, "mix_no": n, "pack_exclusion": ""} for n in range(1, count + 1) for _ in range(2)]
    groups = [{"group_no": n, "kind": "crush", "positions": [2 * n - 1]} for n in range(1, count + 1)]
    mixes = [{"mix_no": n, "rp_no": n} for n in range(1, count + 1)]
    errors = []
    groups, mixes = rp.clean_prep(groups, mixes, lines, errors)
    assert not errors
    return lines, groups, mixes


def _targets(scope, *numbers):
    return [{"scope": scope, "number": n} for n in numbers]


def test_targets_keep_the_requested_order_and_do_not_change_the_prescription():
    records = _preparations(3)
    before = deepcopy(records)
    for selection in ([{"scope": "prescription"}], _targets("line", 5, 1, 2), _targets("rp", 3, 1),
                      _targets("group", 2, 1), _targets("mix", 3, 2)):
        expected = deepcopy(selection)
        result = clean_targets(selection, *records)
        selection[0].clear()
        assert result == expected
    assert records == before


def test_targets_cannot_supply_ledger_references_or_cross_scopes():
    records = _preparations(2)
    for raw in (None, False, {}, [], [None], [["line"]], [{"scope": []}], [{"scope": "line"}],
                _targets("prescription", 1), [{"scope": "prescription"}] * 2, _targets("patient", 1),
                _targets("line", 1) + _targets("rp", 2), _targets("mix", 1) + _targets("group", 2),
                _targets("rp", 1, 1), _targets("line", 1, 1), _targets("rp", 3), _targets("line", 5),
                _targets("group", 3), _targets("mix", 3), _targets("line", 1) + [None]):
        with pytest.raises(ValueError):
            clean_targets(raw, *records)
    for field in ("version", "prescription_id", "patient_id", "line_id", "position", "read_source_id"):
        with pytest.raises(ValueError):
            clean_targets([{"scope": "line", "number": 1, field: 1}], *records)
    for number in (True, False, 0, -1, 1.0, "1", None, [1], {"number": 1}):
        with pytest.raises(ValueError):
            clean_targets(_targets("line", number), *records)


def test_numbering_must_be_present_and_contiguous_in_the_supplied_revision():
    # 旧処方の表示用に補われる RP は、指示の参照先としては使わない。
    legacy = [{"rp_no": None}, {"rp_no": None}]
    assert rp.rp_numbers(legacy) == [1, 1]
    with pytest.raises(ValueError):
        clean_targets(_targets("rp", 1), legacy, [], [])
    for lines in ([{"rp_no": 1}, {"rp_no": 3}], [{"rp_no": True}], [{"rp_no": 1}, {"rp_no": 2}, {"rp_no": 1}]):
        with pytest.raises(ValueError):
            clean_targets(_targets("rp", 1), lines, [], [])
    for scope, index, key in (("line", 0, "position"), ("group", 1, "group_no"), ("mix", 2, "mix_no")):
        for value in (True, 2, None):
            records = _preparations(2)
            records[index][0][key] = value
            with pytest.raises(ValueError):
                clean_targets(_targets(scope, 1), *records)


@pytest.mark.parametrize("scope,index,key,limit", [
    ("line", 0, "position", 60), ("rp", 0, "rp_no", 60),
    ("group", 1, "group_no", 20), ("mix", 2, "mix_no", 20),
])
def test_all_existing_targets_fit_and_overflow_is_never_truncated(scope, index, key, limit):
    if scope in ("line", "rp"):
        records = ([{"position": i, "rp_no": i} for i in range(1, 61)], [], [])
    else:
        records = _preparations(20)
    all_targets = _targets(scope, *range(limit, 0, -1))
    assert clean_targets(all_targets, *records) == all_targets
    with pytest.raises(ValueError):
        clean_targets(all_targets + _targets(scope, limit + 1), *records)
    records[index].append({key: limit + 1})
    with pytest.raises(ValueError):
        clean_targets(_targets(scope, 1), *records)


_ALLOWED = {"units": {"mg", "錠"}, "bases": {"single", "daily"}, "meanings": {"product", "potency"}}
_QUANTITY = {"amount": "1", "unit": "mg", "basis": "single", "meaning": "product"}


def test_quantity_keeps_exact_strings_and_never_changes_basis_or_meaning():
    for amount, expected in (("００２．５００", "2.5"), ("0.00001", "0.00001"), ("999999.99999", "999999.99999")):
        raw = dict(_QUANTITY, amount=amount, meaning="potency", basis="daily")
        assert clean_quantity(raw, **_ALLOWED) == dict(raw, amount=expected)
        assert raw["amount"] == amount
    for amount, expected in (("０２／０３", "2/3"), ("4/6", "4/6"), ("123450/61725", "123450/61725")):
        raw = dict(_QUANTITY, amount=amount)
        with pytest.raises(ValueError):
            clean_quantity(raw, **_ALLOWED)
        assert clean_quantity(raw, **_ALLOWED, allow_fraction=True) == dict(raw, amount=expected)


def test_no_rounding_floating_point_coercion_or_implicit_conversion():
    for amount in (None, True, 1, 1.5, [], {}, "", "0", "1000000", "0.000001", "1.234567", ".5", "-1", "1e3",
                   "NaN", "１²", "1mg", "1/0", "0/1", "-2/3", "1.5/2", "123456/123456", "1/2/3"):
        with pytest.raises(ValueError):
            clean_quantity(dict(_QUANTITY, amount=amount), **_ALLOWED, allow_fraction=True)
    with pytest.raises(ValueError):
        clean_quantity(dict(_QUANTITY, amount="1/3"), **_ALLOWED, allow_fraction=1)


def test_all_quantity_fields_are_required_and_choices_belong_to_their_own_domain():
    for raw in (None, [], 1, {}, dict(_QUANTITY, conversion="1"), dict(_QUANTITY, unit="g"),
                dict(_QUANTITY, unit="ｍｇ"), dict(_QUANTITY, meaning="single"), dict(_QUANTITY, basis="product")):
        with pytest.raises(ValueError):
            clean_quantity(raw, **_ALLOWED)
    for field in _QUANTITY:
        with pytest.raises(ValueError):
            clean_quantity({k: v for k, v in _QUANTITY.items() if k != field}, **_ALLOWED)
        for invalid in ("", None, True, [], {}):
            with pytest.raises(ValueError):
                clean_quantity({**_QUANTITY, field: invalid}, **_ALLOWED)


def test_positive_int_choice_and_text_helpers_enforce_strict_types_and_bounds():
    assert clean_positive_int(1, "days") == 1
    assert clean_positive_int(3650, "days") == 3650
    for bad in (True, False, 0, -1, 1.0, "1", None, 3651):
        with pytest.raises(FieldValueError):
            clean_positive_int(bad, "days")

    assert clean_choice("daily", "pattern", ("daily", "weekdays")) == "daily"
    for bad in ("", "unknown", None, 1, ["daily"]):
        with pytest.raises(FieldValueError):
            clean_choice(bad, "pattern", ("daily", "weekdays"))

    assert clean_text("  吸湿防止  ", "note", max_length=10) == "吸湿防止"
    for bad in ("", "   ", None, 123, "a\x00b", "あ" * 11):
        with pytest.raises(FieldValueError):
            clean_text(bad, "note", max_length=10)


def test_dates_weekdays_and_calendar_helpers_handle_leap_year_and_reject_invalid():
    assert clean_dates(["2028-03-01", "2028-02-29", "2028-02-28"], "dates") == [
        "2028-02-28", "2028-02-29", "2028-03-01",
    ]
    for bad in ([], None, ["2026-02-29"], ["2026-04-31"], ["2026-12-20", "2026-12-20"], ["not-a-date"]):
        with pytest.raises(FieldValueError):
            clean_dates(bad, "dates")

    assert clean_weekdays(["fri", "mon", "wed"], "weekdays") == ["mon", "wed", "fri"]
    for bad in ([], None, ["mon", "mon"], ["monday"], [0]):
        with pytest.raises(FieldValueError):
            clean_weekdays(bad, "weekdays")

    assert calendar_span("2028-02-28", "2028-03-01") == 3
    assert calendar_span("2026-12-20", "2026-12-20") == 1
    # 2026-12-21(Mon) .. 2026-12-27(Sun): Mon/Wed/Fri occurs 3 times.
    assert count_weekdays("2026-12-21", "2026-12-27", ["mon", "wed", "fri"]) == 3
    assert count_weekdays("2026-12-22", "2026-12-22", ["mon", "wed", "fri"]) == 0
