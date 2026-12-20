"""同一薬の別用法と、区切りを含む用法補足の比較。辞書・台帳を使わない合成処方。"""
import pharmacy_copy as copying
from rx_testkit import line


def _oral(rp_no, usage, amount, **fields):
    return line("合成錠", rp_no, usage=usage, amount=amount, days=7, **fields)


def test_distinct_directions_survive_reordering_and_removal():
    morning, evening = _oral(1, "朝食後", "1"), _oral(2, "夕食後", "2")
    previous = [morning, evening]
    assert copying.compare_lines(previous, [dict(evening, rp_no=1), dict(morning, rp_no=2)]) == []
    changed = _oral(1, "夕食後", "3")
    assert copying.compare_lines(previous, [changed]) == [
        "変更 合成錠［前回2行目・夕食後］（1日量 2錠 → 3錠）",
        "今回の処方に記載なし 合成錠 1日量 1錠 内服 朝食後 7日分",
    ]
    assert copying.compare_lines(previous, [changed, _oral(2, "朝食後", "2")]) == [
        "変更 合成錠［今回1行目・夕食後］（1日量 2錠 → 3錠）",
        "変更 合成錠［今回2行目・朝食後］（1日量 1錠 → 2錠）",
    ]


def test_matching_uses_form_and_supplements_not_just_the_usage_code():
    def topical(rp_no, site, amount):
        return line("合成薬", rp_no, form="3", usage="塗布", unit="g", amount=amount,
                    supplements=[{"kind": "6", "text": site}])

    old = [topical(1, "右腕", "10"), topical(2, "左腕", "20")]
    changed = [topical(1, "左腕", "25"), topical(2, "右腕", "15")]
    assert copying.compare_lines(old, changed) == [
        "変更 合成薬［今回1行目・塗布・左腕］（総量 20g → 25g）",
        "変更 合成薬［今回2行目・塗布・右腕］（総量 10g → 15g）",
    ]
    drops = line("合成薬", 1, form="4", usage="合成用法", unit="mL", amount="2")
    oral = line("合成薬", 2, form="1", usage="合成用法", unit="mL", amount="1", days=7)
    rows = copying.compare_lines([drops, oral], [dict(oral, rp_no=1, dosage={**oral["dosage"], "amount": "3"})])
    assert "1日量 1mL → 3mL" in rows[0] and "区分" not in rows[0]
    assert "今回の処方に記載なし" in rows[1] and "内服滴剤" in rows[1]


def test_only_unique_electronic_matches_are_reported_as_changes():
    old = [_oral(1, "朝食後", "1"), _oral(2, "朝食後", "2")]
    changed = [_oral(1, "朝食後", "3")]
    for before, after in ((old, changed), (changed, old), (old, changed + [_oral(2, "朝食後", "4")])):
        rows = copying.compare_lines(before, after)
        assert len(rows) == len(before) + len(after)
        assert all(row.startswith("対応未確定") for row in rows)
        for label, items in (("前回", before), ("今回", after)):
            for i, item in enumerate(items, 1):
                assert any(f"{label}{i}行目 合成錠 1日量 {item['dosage']['amount']}錠" in row for row in rows)
    assert copying.compare_lines(old, [old[0], _oral(2, "朝食後", "3")]) == [
        "変更 合成錠［今回2行目・朝食後］（1日量 2錠 → 3錠）"]
    legacy = [{"drug_name": "合成錠", "usage": "朝食後", "dose": amount} for amount in ("1錠", "2錠")]
    assert copying.compare_lines(legacy, [dict(legacy[0], dose="3錠"), legacy[1]]) == ["変更 合成錠（用量 1錠 → 3錠）"]


def test_distinct_supplement_records_are_not_flattened_for_comparison():
    before = _oral(1, "朝食後", "1", supplements=[{"kind": "5", "text": "合成指示、隔日 奇数日"}])
    after = _oral(1, "朝食後", "1", supplements=[{"kind": "5", "text": "合成指示"}, {"kind": "3", "text": "奇数日"}])
    assert copying.compare_lines([before], [after]) == [
        "変更 合成錠（用法補足 用法の続き 「合成指示、隔日 奇数日」 → 用法の続き 合成指示、隔日 奇数日）"]
    assert copying.compare_lines([before, after], [after, before]) == []
    assert "「合成指示、隔日 奇数日」" in copying.line_text({"lines": [before], "voided_at": None}, 1)


def test_same_code_precedes_equal_dose_from_another_system():
    def yj(amount):
        return _oral(1, "朝食後", amount, code_system="yj", drug_code="A")

    other = _oral(2, "朝食後", "1")
    for current in ([yj("2"), other], [other, yj("2")]):
        rows = copying.compare_lines([yj("1")], current)
        assert any("1日量 1錠 → 2錠" in row for row in rows)
        assert any(row.startswith("追加 合成錠 1日量 1錠") for row in rows)
    rows = copying.compare_lines([yj("1")], [yj("2"), yj("3"), other])
    assert sum(row.startswith("対応未確定") for row in rows) == 3
    assert any(row.startswith("追加 合成錠 1日量 1錠") for row in rows)
