"""内服の1日量と1回量の大小、端数、換算の境界を合成値で検証する。"""
from decimal import Inexact, localcontext

import pharmacy_directions
import pharmacy_dosage
from rx_testkit import line


def _oral(amount, *, count=None, bad=None, **values):
    raw = {"amount": amount, "unit": "錠", "potency": "1", **values}
    errors = []
    result = pharmacy_dosage.clean(raw, form="1", daily_count=count, errors=errors)
    assert errors == ([f"dosage.{bad}"] if bad else [])
    return result


def test_single_cannot_exceed_a_whole_day_even_with_unknown_count():
    for amount, single in (("1", "9"), ("2", "123456/12345"), ("１", "１００００１／９９９９９"),
                           ("0.00001", "1/99999"), ("999999.99998", "999999.99999")):
        assert _oral(amount, single=single, bad="single")["single"] == ""
    assert _oral("0.00001", single="1/100000")["single"] == "1/100000"
    assert _oral("2", single="123450/61725")["single"] == "123450/61725"
    assert _oral("999999.99999", single="999999.99999")["single"] == "999999.99999"


def test_dummy_usage_does_not_supply_a_missing_count():
    for single in ("9", "1/3"):
        raw = line(days=3, amount="1", single=single)
        row = {"rp_no": 1, "days": 3, "times": None}
        errors = []
        pharmacy_directions.clean(raw, row, errors)
        assert row["per_day"] is None
        if single == "9":
            assert errors == ["dosage.single"]
        else:
            assert not errors and row["dose"] == "1/3錠"


def test_exact_sum_and_fraction_are_checked_before_any_conversion():
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.traps[Inexact] = True
        _oral("0.00099", single="0.00001", count=99)
        _oral("0.00098", single="0.00001", count=99, bad="single")
        _oral("999999.99999", portions=["999999.99998", "0.00001"])
        _oral("999999.99999", portions=["999999.99999", "0.00001"], bad="portions")
        _oral("1", single="1.00001", standard_unit="mg", conversion="0.00001", bad="single")
        result = _oral("1", single="1/3", count=3, standard_unit="mg", conversion="1.000005")
        assert result["conversion"] == "1.00001" and result["single"] == "1/3"
        _oral("1", single="0.333333", count=3, bad="single")
        _oral("0.333333", bad="amount")
