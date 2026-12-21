"""公式用法と剤形・内訳の矛盾を防ぎ、記載のない経路や時点は作らない。"""
import pytest

import pharmacy_directions as directions
import pharmacy_usage_master as master
from rx_testkit import line


@pytest.mark.parametrize("usage,listed", [
    ("１日１回　点眼", True), ("１ニチ１カイ　テンガン", True), ("1にち1かい てんがん", True),
    ("1日3回毎食後 服用", True), ("1日3回毎 食後 服用", True),
    ("2h71000000000000", True), (master.DUMMY_CODE, True), ("毎食後", False), ("テンガン", False), ("合成の未収載用法", False),
])
def test_dummy_requires_unlisted_text(usage, listed):
    row = line(form="3", usage=usage, code=master.DUMMY_CODE, days=None)
    cleaned, errors = row.copy(), []
    directions.clean(row, cleaned, errors)
    assert ("direction.code" in errors) is listed
    assert cleaned["usage"] == usage
    assert cleaned["direction"]["code"] == master.DUMMY_CODE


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
    ("3A71000000000011", "5", {"route": "intravenous"}, "route"),
    ("3071000000000011", "5", {"route": "peripheral_iv_drip"}, "route"),
    ("3071000000000011", "5", {"route": "continuous_iv"}, "route"),
    ("3171000000000021", "5", {"route": "peripheral_iv_drip"}, "route"),
    ("3271000000000031", "5", {"route": "epidural"}, "route"),
    ("3Z71000000000011", "5", {"route": "peripheral_iv_drip"}, "route"),
    ("3Z71000000000011", "5", {"route": "continuous_iv"}, "route"),
    ("3Z71000000000011", "5", {"route": "continuous_sc"}, "route"),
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
    ("3071000000000021", "5", {"route": "peripheral_iv_drip"}, 1),
    ("3071000000000031", "5", {"route": "continuous_iv"}, 1),
    ("3171000000000031", "5", {"route": "continuous_iv"}, 1),
    ("3A71000000000031", "5", {"route": "epidural"}, 1),
    ("3A71000000000011", "5", {"route": "epidural"}, 1),
    ("3Z71000000000011", "5", {}, 1),
    ("3Z71000000000011", "5", {"route": "other"}, 1),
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


@pytest.mark.parametrize("text", ["午前19時", "服用は午後13時", "朝九十九時", "指定時刻：24時01分", "夜24時半"])
def test_a_prefix_does_not_hide_an_invalid_clock(text):
    _, errors = _check("1031Z00000000000", "1", extra=[text])
    assert errors == ["direction.extra"]


@pytest.mark.parametrize("extra", [
    ["朝8時"],
    ["8時　8時"], ["8時 20時 21時"], ["8:00 午 前 八 時"], ["8時 29時"],
    ["8 時 30 分 08:30"], ["正 午 12時"],
    ["8時・24時01ごろ"], ["8時・20時99頃"], ["8時と二百二時"], ["8時、8時。"],
    ["8時、二十七時"], ["8時・午後19時"], ["8時・夕二時六十分"], ["8時・20時99"],
    ["8時・20時30分半"], ["8時・20:65に服用"], ["8時、8時"], ["８時", "午前八時"],
    ["8時半・08:30"], ["正午と12時"], ["午後8時、20時"], ["朝8時・朝8:00"],
])
def test_invalid_or_repeated_clock_cannot_supply_an_administration(extra):
    _, errors = _check("1032Z00000000000", "1", extra=extra)
    assert errors == ["direction.extra"]


@pytest.mark.parametrize("text", [
    "午 前 8 時 30 分 午 後 8 時 30 分", "8 : 00 20 : 00", "8時 から 12 時間ごと",
    "8時と20時分を別袋にする", "8時・20時、配合比1:2",
    "朝8時・夕8時", "午前八時と午後八時", "八時三十分・二十三時五十九分", "正午、24時",
    "午前0時半・午後0時半", "8時から12時間ごと", "八時から十二時間ごと", "朝8時に服用し以後は指示どおり",
])
def test_clock_annotations_preserve_explicit_times_and_prose(text):
    row, errors = _check("1032Z00000000000", "1", extra=[text])
    assert not errors
    assert row["direction"]["supplements"] == [{"kind": "5", "text": text}]
    assert row["per_day"] == 2 and not row.get("timings")


@pytest.mark.parametrize("prefix,site", [
    ("2H", "右耳"), ("2H", "左 鼻腔"), ("2G", "両眼"), ("2G", "右の目"),
    ("2J", "左耳"), ("2J", "両目"), ("2G", "右側の鼻"), ("2H", "両鼻孔"),
])
def test_explicit_other_site_reports_original_supplement_number(prefix, site):
    _, errors = _check(prefix + "71000000000000", "3", extra=["合成補足"], site=site)
    assert errors == ["direction.site_mismatch.2"]


@pytest.mark.parametrize("prefix,site", [
    ("2H", "左側"), ("2H", "両目"), ("2H", "右眼"), ("2G", "左耳"),
    ("2J", "右鼻腔"), ("2J", "両鼻"), ("2H", "右耳には使用しない"),
])
def test_matching_sites_and_free_text_are_preserved(prefix, site):
    row, errors = _check(prefix + "71000000000000", "3", site=site)
    assert not errors
    assert row["direction"]["supplements"] == [{"kind": "6", "text": site}]
