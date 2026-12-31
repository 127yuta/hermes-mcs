"""比較の要約で変更と比較不能を併記する（#1934）: 項目名の辞書・併記・推測換算なし — 完全合成。"""
import pharmacy_instruction_diff as instruction_diff
from rx_testkit import line


def _instruction(kind, scope="line", number=1, status="confirmed", **value):
    target = {"scope": scope} if scope == "prescription" else {"scope": scope, "number": number}
    return {"kind": kind, "status": status, "origin": {"kind": "manual"}, "targets": [target], "value": value}


def _course(*instructions):
    return {"patient_id": 1, "lines": [line("合成薬甲", days=14)], "instructions": list(instructions)}


def _quantity(amount, unit="錠"):
    return {"amount": amount, "unit": unit, "basis": "product", "meaning": "single"}


def _summary_item(previous, current):
    result = instruction_diff.summarize_prior_instructions(previous, current)
    items = result["report"]["items"]
    assert len(items) == 1
    return items[0], result


def test_a_changed_axis_and_an_uncomparable_axis_are_written_side_by_side():
    """数量の変更＋1日の回数の比較不能: 両方が要約に残り、比較不能は変更なしに丸めない。"""
    before = _course(_instruction("schedule", pattern="daily", quantity=_quantity("1.5")))
    after = _course(_instruction("schedule", pattern="daily", quantity=_quantity("2"), per_day=2))
    item, result = _summary_item(before, after)
    assert item["changed_axes"] == ["quantity"]
    assert item["uncomparable_axes"] == ["per_day"]
    assert "数量" in item["summary"], item["summary"]
    assert "1日の回数" in item["summary"], item["summary"]
    assert "変更あり" in item["summary"] and "照合不能" in item["summary"]
    # 内部キー・生の状態値を出さない。
    for raw in ("quantity", "per_day", "not_recorded", "value_mismatch"):
        assert raw not in item["summary"]
    # 確かな変更が先、要確認が後。
    assert item["summary"].index("変更あり") < item["summary"].index("照合不能")
    # 出典の位置を同時に返す。
    assert item["previous_positions"] == [1] and item["current_positions"] == [1]


def test_an_uncomparable_only_entry_never_reads_as_unchanged():
    """単位が違う数量は同一と判定せず、変更なしにも変更にもしない。"""
    before = _course(_instruction("schedule", pattern="daily", quantity=_quantity("1", unit="錠")))
    after = _course(_instruction("schedule", pattern="daily", quantity=_quantity("1", unit="包")))
    item, _ = _summary_item(before, after)
    assert item["status"] == "uncomparable"
    assert item["changed_axes"] == [] and item["uncomparable_axes"] == ["quantity"]
    assert "変更なし" not in item["summary"]
    assert "照合不能" in item["summary"] and "数量" in item["summary"]


def test_an_unchanged_entry_is_not_listed_and_a_changed_only_entry_has_no_uncomparable_part():
    before = _course(_instruction("schedule", pattern="daily", quantity=_quantity("2")))
    same = _course(_instruction("schedule", pattern="daily", quantity=_quantity("2")))
    result = instruction_diff.summarize_prior_instructions(before, same)
    assert result["report"]["items"] == []
    after = _course(_instruction("schedule", pattern="daily", quantity=_quantity("3")))
    item, _ = _summary_item(before, after)
    assert item["summary"].count("変更あり") == 1 and "照合不能" not in item["summary"]


def test_unknown_axes_are_not_dropped_or_exposed_raw():
    assert instruction_diff.axis_labels(["per_day", "mystery_axis"]) == ["1日の回数", "比較できない項目あり"]
    assert instruction_diff.axis_labels(["quantity", "quantity"]) == ["数量"]
    assert instruction_diff.axis_labels([]) == []


def test_pca_basal_rate_change_and_bolus_unit_mismatch_are_kept_separate():
    """PCA: 基礎流量の変更とボーラスの単位不一致を併記し、単位不一致を同一にしない。"""
    def pca(rate_amount, bolus):
        return _instruction("narcotic_pca", narcotic_status="narcotic", route="continuous_sc",
                            applied_at="2026-12-20T09:00", device_kind="合成ポンプ",
                            basal_rate={"amount": rate_amount, "numerator_unit": "mL", "time_unit": "hour"},
                            concentration={"numerator_amount": "10", "numerator_unit": "mg",
                                           "denominator_amount": "1", "denominator_unit": "mL"},
                            pca_status="enabled", bolus=bolus, lockout_minutes=15,
                            delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                                           "tamper_evident_checked": True, "flow_lock_checked": True},
                            confirmation={"status": "confirmed", "evidence_version": "合成原本1",
                                          "evidence_date": "2026-12-19", "confirmed_by": 1})
    before = _course(pca("0.5", {"amount": "0.5", "unit": "mL", "basis": "product"}))
    after = _course(pca("1", {"amount": "0.5", "unit": "mg", "basis": "ingredient"}))
    item, _ = _summary_item(before, after)
    assert "basal_rate" in item["changed_axes"]
    assert "bolus" in item["uncomparable_axes"]
    assert "基礎流量" in item["summary"] and "追加投与" in item["summary"]




def test_injection_delivery_count_and_dose_are_not_merged():
    """注射: 交付数と用量は別の軸で、一方の比較不能が他方の確かな変更を消さない。"""
    def units(count):
        return {"count": count, "unit": "本", "per_unit": {"amount": "1", "unit": "mL"}}
    before = _course(_instruction("injection", route="皮下", dispensed_units=units(10),
                                  dose={"amount": "1", "unit": "mL"}))
    after = _course(_instruction("injection", route="皮下", dispensed_units=units(14)))
    item, _ = _summary_item(before, after)
    assert item["changed_axes"] == ["dispensed_units"]
    assert "dose" in item["uncomparable_axes"]
    assert "交付数" in item["summary"] and "用量" in item["summary"]


def test_the_ordering_is_stable_and_confirmed_instructions_have_no_unconfirmed_note():
    """複数行の列挙順が安定し、確かめた指示に未確認の文は付かない。"""
    first = _instruction("schedule", number=1, pattern="daily", quantity=_quantity("1"))
    second = _instruction("packing", number=1, method="one_pack")
    before = _course(first, second)
    after = _course(_instruction("schedule", number=1, pattern="daily", quantity=_quantity("2")),
                    _instruction("packing", number=1, method="one_pack"))
    result = instruction_diff.summarize_prior_instructions(before, after)
    again = instruction_diff.summarize_prior_instructions(before, after)
    kinds = [item["kind"] for item in result["report"]["items"]]
    assert kinds == [item["kind"] for item in again["report"]["items"]]
    assert all("未確認" not in item["summary"] for item in result["report"]["items"])
