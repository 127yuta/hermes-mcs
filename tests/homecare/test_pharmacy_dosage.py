"""電子処方箋の薬品別分量を、合成した文字列と回数だけで検証する。"""
from decimal import localcontext

from pharmacy_dosage import clean, with_unit

_BASE = {"amount": "2", "unit": "錠", "potency": "1"}


def _check(*, form="1", count=None, bad=(), **fields):
    errors = []
    row = clean({**_BASE, **fields}, form=form, daily_count=count, errors=errors)
    assert sorted(errors) == sorted("dosage." + key if key else "dosage" for key in bad)
    assert set(row) == {"amount", "unit", "potency", "standard_unit", "conversion", "portions", "single"}
    return row


def test_amount_and_unit():
    assert with_unit("2", "10mL") == "2 10mL"
    assert with_unit("2/3", "錠") == "2/3錠"
    for form in "1234569":
        assert _check(form=form, amount="００２．００００００", unit="錠", potency="１") == {
            **_BASE, "standard_unit": "", "conversion": "", "portions": [], "single": ""}
    assert _check(amount="999999.99999", unit="合成単位甲乙", potency="２")["potency"] == "2"
    assert _check(amount="００．００００１０")["amount"] == "0.00001"
    for value in ("", "0", "0.00000", "1000000", "0.000001", "1.234567", "-1", "+1", ".5", "1.", "1 2",
                  "1/2", "1,2", "1e2", "NaN", "Inf", "1²", "1\n", "1\x00", "2錠", "1" * 5000):
        _check(amount=value, bad=["amount"])
    for value in ("", "０．５", "合成単位甲乙a", "錠，包", "m\ng", "m\tg", "g\x00", "g\ud801", "g\u200b", '"g"'):
        _check(unit=value, bad=["unit"])
    _check(potency="3", bad=["potency"])


def test_conversion_only_for_different_units():
    _check(unit="ｍＬ", standard_unit="mL")
    _check(unit="ｍＬ", standard_unit="mL", conversion="1", bad=["conversion"])
    _check(conversion="2", bad=["conversion"])
    _check(unit="管", standard_unit="mL", bad=["conversion"])
    _check(standard_unit="単位\n", bad=["standard_unit"])
    with localcontext() as ctx:
        ctx.prec = 3
        for raw, rounded in (("０．０００００５", "0.00001"), ("9.999995", "10"), ("0.12345499", "0.12345"),
                             ("999999.999994", "999999.99999"), ("002.5000000", "2.5")):
            result = _check(unit="管", standard_unit="ｍＬ", conversion=raw)
            assert result["conversion"] == rounded and result["standard_unit"] == "mL"
            assert result["amount"] == "2" and result["unit"] == "管"
    for value in ("0", "0.000004999", "999999.999995", "1/2", "2e1", 1, True, None):
        _check(standard_unit="mg", conversion=value, bad=["conversion"])


def test_unequal_portions_are_exact_and_match_frequency():
    assert _check(count=2, portions=["１．５０", "00.5"])["portions"] == ["1.5", "0.5"]
    _check(amount="0.3", portions=["0.1", "0.2"])
    _check(count=5, portions=["0.2", "0.2", "0.2", "0.2", "1.2"])
    for portions in (["2"], ["1"] * 6, ["0", "2"], ["1/2", "1.5"], ["1", "1.00001"],
                     ["0.999999", "1.000001"], ["1", True], {"1": "1"}, "11"):
        _check(portions=portions, bad=["portions"])
    _check(count=3, portions=["1.5", "0.5"], bad=["portions"])
    _check(portions=["1.5", "0.5"], single="1", bad=["single"])
    for form in "234569":
        _check(form=form, portions=["1.5", "0.5"], bad=["portions"])
        _check(form=form, single="1", bad=["single"])


def test_fractional_single_keeps_its_exact_spelling_and_value():
    assert _check(count=3, single="０２／０３")["single"] == "2/3"
    assert _check(count=3, single="4/6")["single"] == "4/6"
    _check(count=99, single="2/99")
    _check(amount="0.3", count=3, single="0.1")
    _check(single="123450/61725")
    for value in ("0/1", "1/0", "1.5/2", "1//2", "1/2/3", "-2/3", "123456/123456", "0.66667", "0.666666"):
        _check(single=value, count=3, bad=["single"])
    _check(single="123456/123456", bad=["single"])


def test_invalid_types_and_unknown_fields():
    for raw in (None, True, [], 1, "2"):
        errors = []
        assert clean(raw, form="1", daily_count=1, errors=errors)["amount"] == ""
        assert errors == ["dosage"]
    errors = []
    clean({}, form="1", daily_count=None, errors=errors)
    assert errors == ["dosage.amount", "dosage.unit", "dosage.potency"]
    _check(extra="unknown", bad=[""])
    for field in ("amount", "unit", "potency", "standard_unit", "conversion", "portions", "single"):
        for value in (None, True, 2, 0.1, {}):
            _check(**{field: value}, bad=[field])
    for count in (0, 100, "2", True, [1]):
        _check(count=count, bad=[""])
    for form in (None, 1, "7", "10", [], {}):
        _check(form=form, bad=[""])
