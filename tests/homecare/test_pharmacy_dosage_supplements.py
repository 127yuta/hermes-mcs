"""単剤の明示的な回数・使用量だけを合成値で照合する。"""
from pharmacy_dosage import clean, count_conflicts, single_conflicts


def _row(form="1", unit="錠", **fields):
    errors = []
    values = clean(dict(amount="1", unit=unit, potency="1", **fields),
                   form=form, daily_count=None, errors=errors)
    assert not errors
    return dict(direction=dict(form=form), dosage=values, per_day=None)


def test_declared_frequency_only_for_comparison():
    for row in (_row(single="1"), _row(portions=["0.2", "0.8"])):
        assert count_conflicts(row, 3)
        assert not count_conflicts(row, None)
        assert row["per_day"] is None
    assert not count_conflicts(_row(single="1/3"), 3)
    assert single_conflicts(_row(), "1錠", daily_count=3)
    assert not single_conflicts(_row(), "1/3錠", daily_count=3)


def test_explicit_equivalent_and_separator():
    row = _row(unit="包", single="1", standard_unit="mg", conversion="50")
    assert single_conflicts(row, "500mg")
    assert not single_conflicts(row, "1回量：50mg")
    assert not single_conflicts(row, "必要時500mg")
    assert not single_conflicts(row, "500g")
    assert single_conflicts(_row(), "1回量：10錠")
    assert not single_conflicts(_row(), "１回量：１錠")
    third = _row(unit="包", single="1/3", standard_unit="mg", conversion="50")
    assert not single_conflicts(third, "50/3mg")
    assert single_conflicts(third, "16.66667mg")


def test_topical_single_cannot_exceed_total():
    row = _row("3", "g")
    assert single_conflicts(row, "10g")
    assert not single_conflicts(row, "0.5g")
    assert not single_conflicts(row, "患部に10g")
