"""合成の処方と残薬根拠だけで、剤分離の前後と不成立時の全件保留を確かめる。"""
from copy import deepcopy

from pharmacy_paper_lifecycle import PAPER_SCHEDULE_UNTRANSCRIBED, clean_paper_origin
from pharmacy_residual_regimen import scheduled_lines
from pharmacy_residuals import daily_day_reasons, day_reasons
import pharmacy_rp as rp
from pharmacy_rp_split_plan import plan
from rx_testkit import line as drug


def _case(drugs="AB", amount=2, *, rps=None, **fields):
    lines = [drug(f"合成薬{name}", number, drug_code=str(name), code_system="synthetic", mix_no=None, pack_exclusion="",
                  started_on="2026-01-01", ended_on="2026-01-28", days=28, usage="毎朝夕", per_day=2, timings=["morning", "evening"],
                  amount=str(amount), daily_quantity=amount, quantity_unit="錠", **fields)
             for name, number in zip(drugs, rps or [1] * len(drugs), strict=True)]
    rx = dict(patient_id=7, prescription_id=8, version=2, lines=lines, prep_groups=[], mixes=[], instructions=[],
              residual_day_reasons=[""] * len(lines), period_confirmed_by=3)
    count = dict(item_key=4, remaining=14, unit="錠", candidate_lines=[1], uses=[], reasons=[])
    evidence = dict(patient_id=7, prescription_id=8, version=2, counts=[count], orders=[{"status": "ready"}])
    return dict(rx=rx, evidence=evidence, adjustments={1: dict(item_key=4, proposal=dict(quantity=42, unit="錠"))},
                expected_version=2, allowed=True)


def _shorten(case, *positions):
    answer = dict(inquiry_id=5, patient_id=7, prescription_id=8, sent_prescription_version=2,
                  expected_version=3, version=3, status="sent", answered_at="2026-01-01T08:00",
                  days_by_line={p: 21 for p in positions})
    return dict(case, answer=answer, adjustments={p: {} for p in positions} | case["adjustments"])


def _check(case, error=None):
    before = deepcopy(case)
    result = plan(**case)
    assert case == before
    if error is None:
        assert result["error"] is None and not rp.rp_errors(result["plan"]["lines"])
        return result["plan"]
    assert result == {"plan": None, "error": error}


def _paper(rx, **second):
    """原本はB、Aの順。登録時と同じ正規化を通し、日数の理由も実際の読取りで決める。"""
    rows = [dict(origin_position=n, origin_key=f"synthetic-{n}", rp_no=9, drug_name=f"合成薬{name}", drug_code=name,
                 code_system="synthetic") for n, name in enumerate("BA", 1)]
    rows[1].update(second)
    rx["paper_origin"] = clean_paper_origin(dict(trace={"row_ids": [2, 1], "excluded": []}, lines=rows))
    rx["residual_day_reasons"] = day_reasons(rx)


def test_supply_only_then_prescription_change_with_original_numbers():
    case = _case()
    rx = case["rx"]
    _paper(rx)
    assert rx["residual_day_reasons"] == ["", ""]
    assert [(r["paper_target"]["origin_position"], r["paper_target"]["drug_code"]) for r in scheduled_lines(rx)] == [
        (2, "A"), (1, "B")]
    result = _check(case)
    row, = result["adjustments"]
    assert (row["prescribed_days"], row["proposal"]["days"], row["on_hand"]["days"]) == (28, 21, 7)
    assert row["state"] == "交付案" and row["planned_doses"] == 56 and result["lines"] == rx["lines"]
    case = _shorten(case, 1)
    case["answer"]["days_by_line"][2] = 28
    result = _check(case)
    row, = result["adjustments"]
    assert (row["original_days"], row["prescribed_days"], row["planned_doses"]) == (28, 21, 42)
    assert [(r["rp_no"], r["days"], r["ended_on"]) for r in result["lines"]] == [(1, 21, None), (2, 28, "2026-01-28")]
    assert [(r["original_rp"], r["original_line"], r["rp_no"], r["line_no"]) for r in result["trace"]] == [
        (9, 2, 1, 1), (9, 1, 2, 2)]
    assert "fill" not in result and result["review"] == ["lines.1.period"]
    for ids, excluded in (([1, 2], [1]), ([None, 2], []), ([1, None], [2, 2])):
        rx["paper_origin"]["trace"] = dict(row_ids=ids, excluded=excluded)
        _check(case, "paper_origin")


def test_unconfirmed_original_keeps_quantities_without_converting_days():
    case = _case()
    rx = case["rx"]
    # 原本の行を区別するキーがなく、どの行にも対応を確かめられない。
    rx["paper_origin"] = dict(trace={"row_ids": [2, 1], "excluded": []},
                              lines=[dict(origin_position=p, rp_no=9) for p in (1, 2)])
    rx["residual_day_reasons"] = day_reasons(rx)
    assert rx["residual_day_reasons"] == ["unconfirmed", "unconfirmed"]
    result = _check(case)
    row, = result["adjustments"]
    assert row["proposal"] == {"quantity": 42, "unit": "錠", "days": None}
    assert row["on_hand"] == {"quantity": 14, "unit": "錠", "days": None}
    assert (row["prescribed_days"], row["planned_doses"]) == (28, None) and result["lines"] == rx["lines"]

    # 原本の2行目(登録の1行目A)だけに未転記の日程があれば、その行の換算だけを止める。
    _paper(rx, usage_supplements=[{"kind": "5", "text": "隔日"}])
    assert rx["residual_day_reasons"] == [PAPER_SCHEDULE_UNTRANSCRIBED, ""]
    row, = _check(case)["adjustments"]
    assert (row["proposal"]["days"], row["on_hand"]["days"], row["planned_doses"]) == (None, None, None)


def test_quantity_span_reaches_a_later_weekday_rule():
    case = _case("A", amount=1)
    case["rx"]["lines"][0].update(days=5, ended_on="2026-01-05", usage="毎朝", per_day=1, timings=["morning"])
    case["rx"]["instructions"] = [dict(kind="schedule", status="confirmed", targets=[dict(scope="line", number=1)],
                                       starts_on="2026-01-08", value=dict(pattern="weekdays", weekdays=["thu"]))]
    for hand, proposal in ((8, 7), (7, 8)):
        case["evidence"]["counts"][0]["remaining"] = hand
        case["adjustments"][1]["proposal"]["quantity"] = proposal
        row, = _check(case)["adjustments"]
        for key, amount in (("on_hand", hand), ("proposal", proposal)):
            assert row[key] == dict(quantity=amount, unit="錠", days=7 if amount == 7 else None)


def test_states_need_line_specific_evidence_and_unknown_is_not_zero():
    case = _case()
    count, edit = case["evidence"]["counts"][0], case["adjustments"][1]
    count["remaining"] = edit["proposal"]["quantity"] = None
    row, = _check(case)["adjustments"]
    assert row["state"] == "入力中" and row["proposal"]["quantity"] is row["on_hand"]["quantity"] is None
    count.update(remaining=5, unit="包", reasons=["check_unit"])
    case["rx"]["residual_day_reasons"] = ["schedule", ""]
    edit.update(proposal={"quantity": 7.5, "unit": "錠"})
    row, = _check(case)["adjustments"]
    assert row["on_hand"] == {"quantity": 5, "unit": "包", "days": None}
    assert row["state"] == "交付案" and row["planned_doses"] is row["proposal"]["days"] is None
    count.update(unit="錠", reasons=[])
    edit["use_planned"] = True
    delivery = dict(delivery_id=6, patient_id=7, prescription_id=8, prescription_version=2,
                    line_no=1, delivered_at="2026-01-02T10:00", cancelled_at=None)
    for change in ({"line_no": 2}, {"prescription_version": 1}, {"delivered_at": None},
                   {"delivered_at": True}, {"cancelled_at": 1}):
        assert _check(dict(case, deliveries=[delivery | change]))["adjustments"][0]["state"] == "使用予定"
    assert _check(dict(case, deliveries=[delivery]))["adjustments"][0]["state"] == "交付済"
    case["rx"].pop("residual_day_reasons")
    row, = _check(case)["adjustments"]
    assert row["planned_doses"] is None and row["on_hand"] == {"quantity": 5, "unit": "錠", "days": None}


def test_existing_use_across_counts_or_rows_is_a_reference_not_a_second_use():
    case = _case("AA")
    case["adjustments"][1]["use_planned"] = True
    use = dict(use_id=9, version=2, prescription_id=8, prescription_version=2, line_no=1, cancelled_at=None,
               drug_system="synthetic", drug_key="A", suggested_end="2026-01-08")
    case["evidence"]["counts"].append(dict(item_key=10, uses=[use, dict(use, cancelled_at=1),
                                                             dict(use, prescription_id=3), dict(use, drug_key="B")]))
    result = _check(case)
    row, = result["adjustments"]
    ref, = row["existing_uses"]
    assert ref["item_key"] == 10 and ref["use_id"] == 9 and row["state"] == "使用記録あり"
    assert row["use_action"] == "review_existing"
    use["suggested_end"] = "2030-01-01"
    assert _check(case) == result
    previous = dict(use, prescription_version=1)
    use.update(drug_system="", drug_key="合成薬A", line_no=2)
    row, = _check(case)["adjustments"]
    assert row["existing_uses"][0]["line_no"] == 2 and row["state"] == "交付案"

    # 薬名を訂正すると、名前だけで記録した現物は2行目にしか一致しない。
    case["rx"]["lines"][0]["drug_name"] = "訂正後の合成薬A"
    case["evidence"]["counts"][0].update(candidate_lines=[2], reasons=["name_only", "old_version"], uses=[previous])
    row, = _check(case)["adjustments"]
    assert row["use_action"] == "review_existing" and row["state"] == "交付案" and row["on_hand"] is None
    assert row["existing_uses"] == [dict(ref, item_key=4, prescription_version=1)]
    previous["cancelled_at"] = 1
    _check(case, "counts")


def test_mix_is_indivisible_and_only_the_outside_drug_moves():
    case = _case("ACB")
    rx = case["rx"]
    rx["lines"][0]["mix_no"] = rx["lines"][2]["mix_no"] = 1
    rx["mixes"] = [dict(mix_no=1, rp_no=1, ratio_text="2:1")]
    rx["prep_groups"] = [dict(group_no=1, kind="one_pack", timings=["morning"], positions=[1, 2, 3]),
                         dict(group_no=2, kind="separate", timings=["evening"], positions=[2])]
    rx.update(copy_row_ids=[5, 6, 7], once_only=[2])
    # 81の全体指示、281のCだけの指示、元剤の日程、群と混合の指示。
    rx["instructions"] = [
        dict(kind="packing", targets=[dict(scope="prescription")], status="confirmed", value={"method": "one_pack"}),
        dict(kind="processing", targets=[dict(scope="line", number=2)], status="confirmed",
             value=dict(method="crush", confirmation={"confirmed_by": 3})),
        dict(kind="schedule", targets=[dict(scope="rp", number=1)], status="confirmed", value={"pattern": "daily"}),
        dict(kind="packing", targets=[dict(scope="group", number=2)], status="unknown"),
        dict(kind="mixing", targets=[dict(scope="mix", number=1)], status="unknown")]
    _check(_shorten(case, 1), "mixes.1.rp_no")
    together = _check(_shorten(case, 1, 3))
    assert together["mixes"][0]["ratio_text"] == "" and "mixes.1.ratio_text" in together["review"]
    result = _check(_shorten(dict(case, adjustments={}), 2))
    assert [r["drug_code"] for r in result["lines"]] == ["A", "B", "C"]
    row, = result["adjustments"]
    assert (row["old_line"], row["line_no"], row["rp_no"]) == (2, 3, 2)
    assert result["mixes"][0]["ratio_text"] == "2:1"
    assert [(g["timings"], g["positions"]) for g in result["prep_groups"]] == [(["morning"], [1, 2, 3]), (["evening"], [3])]
    assert [(r["line_no"], r["copy_row_id"], r["once_only"]) for r in result["trace"]] == [
        (1, 5, False), (3, 6, True), (2, 7, False)]
    pending = result["review_instructions"]
    assert [r["positions"] for r in pending] == [[1, 2, 3], [3], [1, 2, 3], [3], [1, 2]]
    assert [t["number"] for t in pending[2]["targets"]] == [1, 2]
    assert "confirmed" not in repr(result) and "lines.3.once_only" in result["review"]


def test_permissions_versions_and_unrepresentable_split_return_nothing():
    case = _shorten(_case(supplements=[dict(kind="2")]), 1)
    _check(dict(case, allowed=False), "permission")
    _check(dict(case, expected_version=1), "prescription_version")
    _check(dict(case, evidence=dict(case["evidence"], patient_id=1)), "prescription_version")
    for change in (dict(version=4), dict(answered_at=None), dict(status="withdrawn"), dict(sent_prescription_version=1)):
        _check(dict(case, answer=case["answer"] | change), "answer")
    _check(dict(case, answer=None, adjustments={1: {"days": 21}}), "adjustments.1")
    _check(dict(case, answer=dict(case["answer"], days_by_line={2: 21})), "answer.targets")
    case["rx"]["lines"][0]["pack_exclusion"] = "light"
    _check(case, "lines.1.pack_exclusion")


def test_line_mixing_and_shared_single_dose_are_rechecked_after_split():
    case = _case()

    def blocked(targets, kind="mixing", **value):
        case["rx"]["instructions"] = [dict(kind=kind, status="confirmed", targets=targets, value=value)]
        _check(case)
        _check(_shorten(case, 1), "instructions.1.targets")

    lines = [dict(scope="line", number=p) for p in (1, 2)]
    blocked(lines, method="at_use", mix_scope="same_rp")
    blocked(lines, method="compound", mix_scope="explicit_split")
    quantity = dict(amount="1", unit="g", basis="product", meaning="day")
    for targets in (lines, [dict(scope="rp", number=1)]):
        blocked(targets, method="at_use")
        parts = [dict(line_no=p, product_quantity=quantity) for p in (1, 2)]
        blocked(targets, "powder_liquid_mix", dosage_form="powder", method="compound",
                components=parts, packets=dict(count=56, packets_per_dose=1))
        parts[0]["separate_pack"] = True
        _check(_shorten(case, 1))
    case = _case(amount=1, single="1/2", supplements=[dict(kind="7", text="1回1錠")])
    _check(case)
    _check(_shorten(case, 1), "lines.1.direction.single.1")


def test_at_use_across_existing_rps_allows_supply_and_shortening_an_unmixed_drug():
    for scope in ("line", "rp"):
        case = _case("ABC", rps=[1, 2, 2])
        targets = [dict(scope=scope, number=p) for p in (1, 2)]
        value = dict(method="at_use", components=[dict(line_no=p, ratio="1") for p in (1, 2)])
        case["rx"]["instructions"] = [dict(kind="mixing", status="confirmed", targets=targets, value=value)]
        _check(case)
        assert [r["rp_no"] for r in _check(_shorten(case, 3))["lines"]] == [1, 2, 3]


def test_rp_group_and_mix_limits_are_atomic():
    case = _case(range(60), rps=range(1, 61))
    rx = case["rx"]
    rx["prep_groups"] = [dict(group_no=i, kind="one_pack", positions=[i]) for i in range(1, 21)]
    assert _check(case)["lines"][-1]["rp_no"] == rp.MAX_RP
    rx["prep_groups"].append(dict(group_no=21, kind="one_pack", positions=[21]))
    _check(case, "prep_groups")
    rx["prep_groups"] = []
    rx["lines"].append(dict(rx["lines"][-1], drug_code="60"))
    _check(_shorten(case, 60), "rp_limit")
    case = _case(range(42))
    for p, line in enumerate(case["rx"]["lines"]):
        line["mix_no"] = p // 2 + 1
    case["rx"]["mixes"] = [dict(mix_no=i, rp_no=1) for i in range(1, 22)]
    _check(case, "mixes")


def test_later_rp_and_mix_move_together_and_bad_links_block_the_whole_plan():
    case = _shorten(_case("ABCD", rps=[1, 1, 2, 2]), 1)
    rx = case["rx"]
    rx["lines"][2]["mix_no"] = rx["lines"][3]["mix_no"] = 1
    rx["mixes"] = [dict(mix_no=1, rp_no=2, ratio_text="1:2")]
    result = _check(case)
    assert [r["rp_no"] for r in result["lines"]] == [1, 2, 3, 3]
    assert result["mixes"][0]["rp_no"] == 3 and result["mixes"][0]["ratio_text"] == "1:2"
    for copies in ([2, 2, 3, 4], [61, None, 3, 4]):
        _check(dict(case, rx=dict(rx, copy_row_ids=copies)), "copy_row_ids")
    _check(dict(case, rx=dict(rx, once_only=[5])), "once_only")
    rx["instructions"] = [dict(kind="mixing", targets=[dict(scope="mix", number=1)],
                               value={"components": [{"line_no": 2}]})]
    _check(case, "instructions.1.targets")


def test_split_review_holds_days_for_usage_that_is_not_confirmed_daily():
    line = {"line_kind": "regular", "daily_quantity": 2, "quantity_unit": "錠", "days": 14,
            "started_on": "2026-10-01", "drug_name": "合成薬"}
    rx = {"version": 1, "instructions": [], "lines": [dict(line, usage="1日1回朝食後"), dict(line, usage="不定期")]}
    assert daily_day_reasons(rx) == ["", "unconfirmed"]
