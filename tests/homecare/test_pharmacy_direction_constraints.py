"""公式用法と剤形・内訳の矛盾を防ぎ、記載のない経路や時点は作らない。"""
import pytest

import pharmacy_directions as directions
import pharmacy_usage_master as master
from rx_testkit import line


def _check(code, form, *, site="", extra=(), **fields):
    supplements = [{"kind": "5", "text": text} for text in extra]
    if site:
        supplements.append({"kind": "6", "text": site})
    row = line(code=code, usage=master.get(code)["name"], form=form, supplements=supplements,
               days=7 if form == "1" else None, times=10 if form == "2" else None, **fields)
    cleaned, errors = row.copy(), []
    directions.clean(row, cleaned, errors)
    return cleaned, errors


@pytest.mark.parametrize("code,form,fields,problem", [
    ("3071000000000011", "1", {}, "direction.form"),
    ("3071000000000011", "5", {"route": "subcutaneous"}, "route"),
    ("3271000000000011", "5", {"route": "continuous_sc"}, "route"),
    ("3371000000000014", "5", {"route": "intravenous"}, "route"),
    ("3471000000000011", "5", {"route": "intramuscular"}, "route"),
    ("3571000000000011", "5", {"route": "intravenous"}, "route"),
    ("3A71000000000011", "5", {"route": "continuous_sc"}, "route"),
    ("3F71000000000011", "5", {"route": "central_venous"}, "route"),
    ("4071000000000011", "5", {"route": "subcutaneous"}, "route"),
    ("1011000400000000", "2", {}, "direction.form"),
    ("1011000400000000", "1", {"timings": ["evening"]}, "timings"),
    ("1012040400000000", "1", {"timings": ["morning"]}, "timings"),
    ("1011000400000000", "1", {"extra": ["１日３回"]}, "direction.extra"),
    ("1050110000000000", "1", {}, "direction.form"),
    ("1050110000000000", "2", {"per_day": 99}, "per_day"),
    ("1050110000000000", "2", {"extra": ["1日2回"]}, "direction.extra"),
    ("2A71200000000000", "3", {"site": "合成部位", "per_day": 1}, "per_day"),
    ("2A73A00000000000", "3", {"site": "合成部位", "per_day": 3}, "per_day"),
    ("2K7Z000000000000", "3", {"per_day": 10, "extra": ["1日10回"]}, "per_day"),
    ("2K7Z000000000000", "3", {"per_day": 11, "extra": ["11回", "1日12回"]}, "direction.extra"),
    ("2G61000090000000", "3", {"site": "左右未確認"}, "direction.side"),
    ("2G61000090000000", "3", {"site": "左または右"}, "direction.side"),
    ("2B71000000000000", "3", {"site": "部位未定"}, "direction.site"),
    ("1050W10000000000", "2", {"extra": ["必要時"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["7時"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["粉砕"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["7時間ごと"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["29:00"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["8時、29:00"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["８時、未入力"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["８時・１９時６０分"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["8時、20時、"]}, "direction.extra"),
    ("1032Z00000000000", "1", {"extra": ["8時、20時", "28時"]}, "direction.extra"),
])
def test_contradictions_and_incomplete_details_are_field_errors(code, form, fields, problem):
    _, errors = _check(code, form, **fields)
    assert problem in errors


@pytest.mark.parametrize("code,form,fields,count", [
    ("3071000000000011", "5", {}, 1),
    ("3471000000000011", "5", {}, 1),
    ("3571000000000011", "5", {"route": "other"}, 1),
    ("4171000000000011", "5", {}, 1),
    ("3171000000000023", "5", {"route": "central_venous"}, 1),
    ("3271000000000034", "5", {"route": "continuous_sc"}, 1),
    ("1012040400000000", "1", {"timings": ["evening", "morning"]}, 2),
    ("1011000400000000", "4", {}, 1),
    ("1050110000000000", "2", {"extra": ["１日３回まで"]}, None),
    ("2A71200000000000", "3", {"site": "合成部位"}, None),
    ("2G61000090000000", "3", {"site": "両耳"}, 1),
    ("137Z000000000000", "3", {"extra": ["１日１１回"], "per_day": 11}, 11),
    ("1032Z00000000000", "1", {"extra": ["７：３０、１９時"]}, 2),
    ("1032Z00000000000", "1", {"extra": ["7時から12時間ごと"]}, 2),
    ("1032Z00000000000", "1", {"extra": ["8時半", "20:30"]}, 2),
    ("1032Z00000000000", "1", {"extra": ["午前8時と午後8時"]}, 2),
    ("1050W10000000000", "2", {"extra": ["合成の条件"]}, None),
    ("1050W10000000000", "2", {"extra": ["原因不明の症状がある時"]}, None),
])
def test_only_an_explicit_official_count_is_filled(code, form, fields, count):
    cleaned, errors = _check(code, form, **fields)
    assert not errors
    assert cleaned["per_day"] == count
    for field in ("timings", "route"):
        assert cleaned.get(field) == fields.get(field)
