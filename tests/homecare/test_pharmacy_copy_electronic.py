"""電子処方の写しと前回比較。すでに読み出した処方を使い、出力処理や辞書を呼ばない。"""
import pharmacy_copy as copying
from pharmacy_usage_master import DUMMY_CODE


def _line(name="合成薬甲", form="1", **fields):
    direction = {"form": form, "form_name": "", "code": DUMMY_CODE, "edition": "20251101",
                 "supplements": [{"kind": "5", "text": "合成指示"}]}
    dosage = {"amount": "3", "unit": "錠", "potency": "1", "standard_unit": "", "conversion": "",
              "portions": [], "single": ""}
    return {"drug_name": name, "dose": "", "usage": "合成用法", "rp_no": 1, "direction": direction,
            "dosage": dosage, "line_kind": {"1": "regular", "2": "prn", "3": "topical", "5": "injection"}.get(form, "other"),
            **fields}


def _rx(*lines):
    return {"issued_on": "2026-12-01", "voided_at": None, "institution": "", "department": "", "prescriber": "",
            "note": "", "lines": list(lines), "prescription_kind": "regular"}


def test_shared_direction_and_per_drug_quantities():
    a = _line(days=14, per_day=3, daily_quantity=3, quantity_unit="錠", dose="1錠")
    a["dosage"]["single"] = "1"
    b = _line("合成薬乙", days=14, per_day=3, daily_quantity=3, quantity_unit="錠")
    b["dosage"]["portions"] = ["0.5", "1", "1.5"]
    both = copying.full_text(_rx(a, b))
    assert "合成薬甲 1日量 3錠 1回量 1錠、合成薬乙 1日量 3錠 不均等 0.5錠・1錠・1.5錠" in both
    for part in ("内服", "合成用法", "合成指示", "1日3回", "14日分"):
        assert both.count(part) == 1
    one = copying.line_text(_rx(a, b), 2)
    assert "合成薬甲" not in one and "1回量" not in one and "不均等" in one
    assert "合成指示" in one and DUMMY_CODE not in one
    a["dose"] = "手入力の指示"
    assert "1回量 1錠 手入力の指示" in copying.line_text(_rx(a), 1)


def test_prn_and_totals_are_not_copied_twice():
    prn = _line(form="2", times=3, total_quantity=9, total_unit="錠", dose="3錠")
    assert copying.line_text(_rx(prn), 1) == "合成薬甲 1回量 3錠 頓服 合成用法 用法の続き 合成指示 3回分（9錠）"
    once = dict(prn, times=1, total_quantity=3)
    assert copying.line_text(_rx(once), 1).count("3錠") == 1
    assert "総量 3錠 → 9錠" in copying.compare_lines([once], [prn])[0]
    daily = _line(dose="3錠", per_day=1)
    daily["dosage"]["single"] = "3"
    assert "1日量・1回量 3錠" in copying.line_text(_rx(daily), 1)
    topical = _line(form="3", total_quantity=3, total_unit="10g入")
    topical["dosage"].update(unit="10g入", conversion="10", standard_unit="g", potency="2")
    topical["direction"]["supplements"] = [{"kind": "6", "text": "左腕"}, {"kind": "7", "text": "少量"}]
    text = copying.full_text(_rx(topical, dict(topical, drug_name="合成薬乙")))
    assert text.count("総量 3 10g入 力価 換算 1 10g入＝10g") == 2
    assert text.count("3 10g入") == 2 and text.count("部位 左腕、1回使用量 少量") == 1
    assert "310g入" not in text
    injection = _line(form="5", route="subcutaneous", administration="合成投与法")
    assert "注射" in copying.line_text(_rx(injection), 1) and "皮下 合成投与法" in copying.full_text(_rx(injection))


def test_differences_include_changes_even_when_legacy_fields_agree(monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    a, b = _line(), _line()
    a["dosage"].update(portions=["1", "2"])
    b["dosage"].update(portions=["2", "1"], potency="2", standard_unit="mg", conversion="20")
    b["direction"]["supplements"] = [{"kind": "6", "text": "合成部位"}]
    text = copying._diff_text(_rx(b), {"previous": _rx(a), "state": "ok"})
    for part in ("不均等 1錠・2錠 → 2錠・1錠", "力価以外 → 力価", "換算 （空） → 1錠＝20mg",
                 "用法補足 用法の続き 合成指示 → 部位 合成部位"):
        assert part in text
    assert not copying.compare_lines([a, b], [b, a])
    assert "部位 合成部位" in copying.compare_lines([], [b])[0]
    assert "不均等 1錠・2錠" in copying.compare_lines([a], [])[0]
    c = _line(usage="疼痛時　服用")
    d = dict(c, direction={**c["direction"], "code": "1050110000000000"})
    assert "用法コード" in copying.compare_lines([c], [d])[0]
    assert "用法コード" not in copying.compare_lines([dict(c, usage="別の用法")], [d])[0]


def test_single_fraction_unit_and_historical_text():
    a, b = _line(dose="1/3錠"), _line(dose="1/3包")
    for item, unit in ((a, "錠"), (b, "包")):
        item["dosage"].update(amount="1", single="1/3", unit=unit)
    assert copying.line_text(_rx(a), 1).count("1/3錠") == 1
    assert copying.compare_lines([a], [b]) == ["変更 合成薬甲（1回量 1/3錠 → 1/3包、1日量 1錠 → 1包）"]
    prior = {"drug_name": "合成薬甲", "dose": "1回1錠", "usage": "朝食後", "days": 7, "direction": None, "dosage": None}
    assert copying.full_text(_rx(prior)) == "処方日 2026-12-01\n合成薬甲 1回1錠 朝食後 7日分"
    assert copying.compare_lines([prior], [dict(prior, dose="1回2錠")]) == ["変更 合成薬甲（用量 1回1錠 → 1回2錠）"]


def test_copy_preserves_recorded_details_without_interpreting_old_or_electronic_text(monkeypatch):
    def unexpected_read(*args):
        raise AssertionError("a copy must not reinterpret a prescription")

    monkeypatch.setattr(copying.pharmacy_usage, "read", unexpected_read, raising=False)
    old = {"drug_name": "合成錠", "dose": "1錠", "usage": "毎朝 週1回", "days": 7,
           "timings": ["morning"], "interval_days": 7, "direction": None, "dosage": None}
    dummy = _line(usage="毎食後 隔日", timings=["morning", "noon", "evening"], per_day=3, interval_days=2, days=7)
    dummy["direction"]["supplements"] = [{"kind": "3", "text": "奇数日"}]
    official = _line(usage="１日３回朝昼夕食後　服用", timings=["morning", "noon", "evening"], per_day=3,
                     interval_days=2, days=7)
    official["direction"].update(code="1013044400000000", supplements=[{"kind": "3", "text": "偶数日"}])
    for line, expected in (
        (old, "毎朝 週1回［内訳 服用時点 朝、間隔 7日］"),
        (dummy, "毎食後 隔日［内訳 服用時点 朝・昼・夕、1日3回、間隔 2日］ 隔日 奇数日"),
        (official, "１日３回朝昼夕食後　服用［内訳 間隔 2日］ 隔日 偶数日"),
    ):
        rx = _rx(line)
        for text in (copying.full_text(rx), copying.line_text(rx, 1),
                     copying.compare_lines([], [line])[0], copying.compare_lines([line], [])[0]):
            assert expected in text


def test_copy_suppresses_only_a_literal_matching_count_or_timing():
    line = _line(usage="1日1回 朝食直前", timings=["morning"], per_day=1, days=7)
    assert "内訳" not in copying.line_text(_rx(line), 1)
    for text in ("1日1回まで 毎朝", "1日1回 朝食後 または 1日2回 夕食後", "1日2回 夕食後"):
        copied = copying.line_text(_rx(dict(line, usage=text)), 1)
        assert text + "［内訳 服用時点 朝、1日1回］" in copied
    old = {"drug_name": "合成錠", "dose": "1錠", "usage": "１日１回朝食後", "timings": ["morning"], "per_day": 1}
    assert "１日１回朝食後［内訳 服用時点 朝、1日1回］" in copying.line_text(_rx(old), 1)


def test_receipt_numbers_are_private_even_for_same_name_products(monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    for system, form, product, code, new_code in (
        ("mhlw_medicine", "1", "薬品", "690000001", "690000002"),
        ("mhlw_material", "6", "材料", "790000001", "790000002"),
    ):
        a = _line(form=form, code_system=system, drug_code=code, days=3)
        b = dict(a, drug_code=new_code)
        diff = copying._diff_text(_rx(b), {"previous": _rx(a), "state": "ok"})
        assert diff.endswith(f"変更 合成薬甲（{product}の変更）")
        both = _rx(a, b)
        for pos, item in enumerate((a, b), 1):
            plain = copying.line_text(_rx(item), 1)
            assert copying.line_text(both, pos) == plain.replace("合成薬甲", f"合成薬甲［{pos}行目］", 1)
        added = copying.compare_lines([a], [a, b])[0]
        removed = copying.compare_lines([a, b], [b])[0]
        assert f"今回2行目・同名の別{product}" in added
        assert f"前回1行目・同名の別{product}" in removed
        assert not copying.compare_lines([a, b], [b, a])
        third = dict(a, drug_code=code[:-1] + "3")
        assert copying.compare_lines([a, b], [b, third]) == [f"変更 合成薬甲［今回2行目］（{product}の変更）"]
        for text in (diff, added, removed, copying.full_text(both), copying.line_text(both, 2)):
            assert code not in text and new_code not in text and "薬剤コード" not in text


def test_non_receipt_code_changes_keep_their_identifiers():
    for system, code, new_code in (("yj", "1234567A0001", "1234567A0002"),
                                   ("general_name", "1234567A1ZZZ", "1234567A2ZZZ")):
        a = _line(code_system=system, drug_code=code)
        b = dict(a, drug_code=new_code)
        assert copying.compare_lines([a], [b]) == [f"変更 合成薬甲（薬剤コード {code} → {new_code}）"]
        assert f"［薬剤コード {new_code}］" in copying.compare_lines([a], [a, b])[0]


def test_duration_of_total_quantity_forms_in_full_line_and_differences():
    for form in ("3", "4", "5", "6", "9"):
        line = _line(form=form, days=3)
        for text in (copying.full_text(_rx(line)), copying.line_text(_rx(line), 1),
                     copying.compare_lines([], [line])[0], copying.compare_lines([line], [])[0]):
            assert "総量 3錠" in text and text.endswith("3日間")
        legacy = dict(line, direction=None, dosage=None)
        assert copying.line_text(_rx(legacy), 1).endswith("3日分")


def test_equivalent_single_amount_keeps_recorded_spelling_and_extra_instructions():
    a, b = _line(dose="1/2錠"), _line(dose="0.5錠")
    a["dosage"]["single"], b["dosage"]["single"] = "1/2", "0.5"
    assert copying.compare_lines([a], [b]) == []
    for item in (a, b):
        assert item["dose"] in copying.line_text(_rx(item), 1)
    assert copying.compare_lines([a], [dict(b, dose="合成指示")])


def test_same_code_decimal_strength_spelling_requires_same_unit():
    old = _line("合成錠5mg", code_system="yj", drug_code="A")
    assert copying.compare_lines([old], [dict(old, drug_name="合成錠5.00mg")]) == [
        "変更 合成錠5mg → 合成錠5.00mg（薬品名の表記変更）"]
    for name in ("合成錠5g", "合成錠5.01mg"):
        assert "規格の変更" in copying.compare_lines([old], [dict(old, drug_name=name)])[0]
