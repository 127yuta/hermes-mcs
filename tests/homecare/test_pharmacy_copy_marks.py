"""処方の差分と入力欄の対応を合成の処方で確かめる。"""

import pharmacy_copy as copying
import pharmacy_prescriptions as rx


def _line(name, **fields):
    return {"drug_name": name, "dose": "1錠", "usage": "朝", "days": 14, **fields}


def test_changed_and_unpaired_positions_follow_each_side():
    a = _line("合成薬甲")
    result = copying.compare_details([_line("仮想液乙"), a], [dict(a, days=7), _line("試験散丙")])
    assert result["differences"][0] == "変更 合成薬甲（日数 14 → 7）"
    changed, added = result["marks"]["lines"]
    assert changed == {"position": 1, "previous_position": 2, "state": "changed", "fields": [
        {"key": "days", "label": "日数", "before": "14", "after": "7"}]}
    assert added["position"] == 2 and added["state"] == "added"
    missing, = result["marks"]["missing"]
    assert missing["position"] == 1 and missing["text"].startswith("今回の処方に記載なし")


def test_product_and_unresolved_rows():
    a = _line("合成液", code_system="mhlw_medicine", drug_code="900000001")
    result = copying.compare_details([a], [dict(a, drug_code="900000002")])
    assert result["differences"] == ["変更 合成液（薬品の変更）"]
    assert result["marks"]["lines"][0]["fields"][0]["key"] == "drug_code"
    b = dict(a, direction={"form": "1", "form_name": "", "code": "", "supplements": []})
    marks = copying.compare_details([b, b], [dict(b, days=7)])["marks"]
    assert marks["lines"][0]["state"] == "uncertain"
    assert [item["state"] for item in marks["missing"]] == ["uncertain", "uncertain"]


def test_preparation_positions_survive_renumbering_and_removal():
    a, b = _line("合成甲", mix_no=1), _line("合成乙", mix_no=1)
    pack = {"group_no": 1, "kind": "one_pack", "label": "", "note": "", "positions": [1], "timings": []}
    mix = {"mix_no": 1, "ratio_text": "", "note": "合成指示"}
    marks = copying.compare_details([a, b], [b, a], previous_groups=[pack], previous_mixes=[mix],
                                    current_groups=[dict(pack, group_no=2, positions=[2], label="朝")])["marks"]
    group, = marks["groups"]
    assert group["number"] == 2 and group["previous_number"] == 1
    assert group["positions"] == [2] and group["previous_positions"] == [1]
    assert group["fields"][0]["after"] == "朝"
    removed, = marks["mixes"]
    assert removed["state"] == "missing" and removed["previous_positions"] == [1, 2]
    twins = copying.compare_details([a, a], [a, a], current_groups=[pack])
    assert twins["marks"]["groups"][0]["state"] == "uncertain"


def test_identical_members_mark_both_preparations_without_changing_mix_text():
    a = _line("合成甲", mix_no=1)
    pack = {"group_no": 1, "kind": "one_pack", "label": "", "note": "", "positions": [1], "timings": []}
    mix = {"mix_no": 1, "ratio_text": "", "note": ""}
    result = copying.compare_details([a, a], [a, a], current_groups=[pack], current_mixes=[mix])
    for bucket in ("groups", "mixes"):
        assert result["marks"][bucket][0]["state"] == "uncertain"
    assert result["differences"][-1] == "今回の混合1　1行目 合成甲＋2行目 合成甲"
    for side in ("previous", "current"):
        for bucket, instruction in (("groups", pack), ("mixes", mix)):
            result = copying.compare_details([a, a], [a, a], **{f"{side}_{bucket}": [instruction]})
            assert result["marks"][bucket][0]["state"] == "uncertain"
            assert ("対応未確定" in result["differences"][0]) == (bucket == "groups")


def test_review_digest_excludes_display_marks():
    selection = {"previous": None, "state": "none", "differences": [], "unchosen": []}
    digest = rx._review_digest(None, None, {}, [], {}, selection)
    assert rx._review_digest(None, None, {}, [], {}, dict(selection, marks={"lines": []})) == digest


def test_unpaired_lines_without_preparations_skip_twin_checks(monkeypatch):
    a, b = _line("合成甲"), _line("仮想乙")

    def unexpected_comparison(line, field):
        raise AssertionError(f"対応する明細がないのに {field} を比較しました")

    monkeypatch.setattr(copying, "_compared", unexpected_comparison)
    marks = copying.compare_details([a, dict(a)], [b, dict(b)])["marks"]
    assert [row["state"] for row in marks["lines"]] == ["added", "added"]
    assert [row["state"] for row in marks["missing"]] == ["missing", "missing"]
    assert marks["groups"] == marks["mixes"] == []
