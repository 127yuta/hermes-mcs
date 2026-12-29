"""同じ患者・処方元の前回と今回の追加指示を、合成の処方プレビューで照合する。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import homecare_links
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, patient, staff_and_patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_drug_timeline as drug_timeline
import pharmacy_instruction_diff as instruction_diff
import pharmacy_prescriptions as prescriptions
import pharmacy_previsit as previsit
from rx_testkit import line


def _instruction(kind, scope, number, **value):
    target = {"scope": scope} if scope == "prescription" else {"scope": scope, "number": number}
    return {"kind": kind, "status": "confirmed", "origin": {"kind": "manual"}, "targets": [target], "value": value}


def _schedule(number=1, amount="1.5", *, unit="錠", scope="line"):
    return _instruction("schedule", scope, number, pattern="daily",
                        quantity={"amount": amount, "unit": unit, "basis": "product", "meaning": "single"})


def test_prior_infusion_only_returns_axes_and_positions_after_a_move():
    def course(position, concentration, **details):
        instruction = _instruction("continuous_infusion", "line", position,
                                   total_volume={"amount": "12", "unit": "mL"},
                                   concentration={"numerator_amount": concentration, "numerator_unit": "mg",
                                                  "denominator_amount": "1", "denominator_unit": "mL"},
                                   **details)
        return {"lines": [{}, {}], "instructions": [instruction]}

    previous = course(2, "10", duration={"amount": "24", "unit": "hour"}, note="合成の補足")
    for duration, missing in (({"amount": "24", "unit": "hour"}, []), (None, ["duration"])):
        current = course(1, "5", note="合成の補足", **({"duration": duration} if duration else {}))
        result = instruction_diff.compare_prior_instructions(previous, current, {2: 1, 1: 2})
        assert result == {"status": "different", "items": [{
            "kind": "continuous_infusion", "status": "different", "changed_axes": ["concentration"],
            "uncomparable_axes": missing, "previous_positions": [2], "current_positions": [1],
        }]}


class TestPriorInstructions(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.pid = staff_and_patient(self.db)

    def values(self, *instructions, **changes):
        return {"patient_id": self.pid, "issued_on": "2026-12-22", "institution": "合成病院", "department": "内科",
                "prescription_kind": "regular", "lines": [line("合成薬甲", days=14)], "prep_groups": [], "mixes": [],
                "instructions": list(instructions), **changes}

    def preview(self, values, *, allowed=None, **request):
        before = self.db.total_changes
        shown = pharmacy_api.write(self.db, "prescription.preview", {"values": values, **request},
                                   actor=None, registry=REGISTRY, allowed=allowed)
        assert self.db.total_changes == before
        return shown

    def save(self, *instructions, issued_on="2026-12-01", **changes):
        values = self.values(*instructions, issued_on=issued_on, **changes)
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=self.preview(values)["digest"])

    def test_only_quantity_changes_in_preview_and_saved_course_without_changing_legacy_diff(self):
        previous = self.save(_schedule())
        same = self.preview(self.values(_schedule(amount="１．５０")))
        assert same["instruction_comparison"]["status"] == "same"
        values = self.values(_schedule(amount="2"))
        shown = self.preview(values)
        assert shown["comparison_state"] == "ok" and shown["previous"]["version"] == previous["version"]
        assert set(shown["previous"]) == {"prescription_id", "issued_on", "institution", "department", "version"}
        assert shown["differences"] == [] and shown["marks"] == {"lines": [], "missing": [], "mixes": [], "groups": []}
        assert shown["instruction_comparison"] == {"status": "different", "items": [
            {"kind": "schedule", "status": "different", "changed_axes": ["quantity"], "uncomparable_axes": [],
             "previous_positions": [1], "current_positions": [1]}]}
        assert shown["digest"] != same["digest"]
        # The existing review already binds the current instructions and the exact previous version.
        row, lines, prep = prescriptions._clean_new(self.db, values, None)
        prescriptions._bind_instructions(self.db, values, row["patient_id"], lines, prep, actor=None)
        assert prep["instructions"] == [_schedule(amount="2")]
        old_selection = {"previous": previous, "state": "ok", "differences": [], "unchosen": None}
        assert prescriptions._review_digest(None, None, row, lines, prep, old_selection) == shown["digest"]
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        assert saved["instructions"] == values["instructions"] and "instruction_comparison" not in saved
        assert prescriptions.prescription(self.db, previous["prescription_id"]) == previous
        comparison = copying.course_details(previous, saved)
        assert comparison["instruction_comparison"] == shown["instruction_comparison"]
        assert copying.compare_course(previous, saved) == []
        assert copying.compare_details(previous["lines"], saved["lines"]) == {
            "differences": shown["differences"], "marks": shown["marks"]}

    def test_quantity_difference_stays_visible_after_save_without_changing_report_rows(self):
        self.save(_schedule())
        saved = self.save(_schedule(amount="2"), issued_on="2026-12-22")
        start = self.db.total_changes
        hint = "追加指示（服用スケジュール）に変更があります。"
        before = previsit._prescription_diff(self.db, self.pid)
        assert before["state"] == "ok" and before["items"] == [hint]
        event = copying.timeline_events(self.db, self.pid)["items"][0]
        assert event["differences"] == [hint] and event["difference_count"] == 1
        text = copying.comparison(self.db, saved)["prescription_diff"]
        assert hint in text and "変わりはありません" not in text
        # Reports assemble their own instruction section, not the short staff-facing notice.
        assert hint not in copying.diff_lines(saved, copying.select_comparison(self.db, saved))
        assert self.db.total_changes == start

    def test_unmatched_instructions_are_flagged_without_disclosing_the_prior_value(self):
        self.save(_schedule(amount="8.17"))
        saved = self.save(issued_on="2026-12-22")
        hint = "追加指示（服用スケジュール）に前回と比べられない項目があります。"
        assert previsit._prescription_diff(self.db, self.pid)["items"] == [hint]
        assert copying.timeline_events(self.db, self.pid)["items"][0]["differences"] == [hint]
        text = copying.comparison(self.db, saved)["prescription_diff"]
        assert hint in text and not any(token in text for token in ("中止", "8.17", "変わりはありません"))

    def timeline(self, current):
        start = self.db.total_changes
        view = drug_timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-27")
        key = current["prescription_id"]
        changes = {r["name"]: item["changes"] for r in view["rows"] for item in r["items"]
                   if item["prescription_id"] == key}
        course, = (r for r in view["prescriptions"] if r["prescription_id"] == key)
        assert self.db.total_changes == start
        return changes, course

    def test_timeline_follows_the_product_after_reordering_instead_of_local_line_numbers(self):
        rows = [line(name, days=14, drug_code=code) for name, code in
                (("合成薬甲", "690000001"), ("合成薬乙", "690000002"))]
        self.save(_schedule(1, "1"), _schedule(2, "2"), lines=rows)
        saved = self.save(_schedule(1, "1"), _schedule(2, "2"), issued_on="2026-12-22", lines=rows[::-1])
        changes, course = self.timeline(saved)
        for name in ("合成薬甲", "合成薬乙"):
            assert any("スケジュール" in item and "変更あり" in item for item in changes[name])
        assert sorted(i["targets"][0]["number"] for i in course["instruction_changes"]) == [1, 2]
        assert all(i["changed_axes"] == ["quantity"] for i in course["instruction_changes"])

    def test_prior_only_schedule_never_jumps_to_another_drug(self):
        rows = [line(name, days=14, drug_code=code) for name, code in
                (("合成薬甲", "690000001"), ("合成薬乙", "690000002"))]
        self.save(_schedule(1, "1"), lines=rows)
        saved = self.save(issued_on="2026-12-22", lines=rows[::-1])
        changes, course = self.timeline(saved)
        assert not any("スケジュール" in item for item in changes["合成薬乙"])
        assert any("要確認" in item for item in course["course_changes"])
        notice, = course["instruction_changes"]
        assert notice["before_present"] is True and notice["after_present"] is False
        assert notice["targets"] == [] and "中止" not in notice["summary"]

    def test_drug_link_does_not_make_a_replacement_the_same_prescribed_product(self):
        before = self.save(_schedule(1, "1"), lines=[line("合成薬甲", days=14, drug_code="690000001")])
        current = self.save(_schedule(1, "1"), issued_on="2026-12-22",
                            lines=[line("合成薬乙", days=14, drug_code="690000002")])
        keys = [before["prescription_id"], current["prescription_id"]]
        courses = prescriptions.courses_by_id(self.db, keys, positions=True)
        before, current = (courses[key] for key in keys)
        current["course_changes"] = []
        joined = {drug_timeline.drug_key(before["lines"][0]): current["lines"][0]}
        notices, _ = drug_timeline._course_changes(before, current, joined)
        assert any("要確認" in text for text in notices[1])
        assert any("要確認" in text for text in current["course_changes"])
        assert all(item["status"] == "uncomparable" for item in current["instruction_changes"])
        assert len(current["instruction_changes"]) == 2

    def test_swapping_products_and_their_instructions_keeps_the_timeline_quiet(self):
        rows = [line(name, days=14, drug_code=code) for name, code in
                (("合成薬甲", "690000001"), ("合成薬乙", "690000002"))]
        self.save(_schedule(1, "1"), _schedule(2, "2"), lines=rows)
        saved = self.save(_schedule(1, "2"), _schedule(2, "1"), issued_on="2026-12-22", lines=rows[::-1])
        changes, course = self.timeline(saved)
        assert changes == {"合成薬甲": [], "合成薬乙": []}
        assert not course["course_changes"] and not course.get("instruction_changes")

    def test_partial_comparison_keeps_both_change_and_unknown(self):
        before = _schedule(1, "1")
        before["value"]["per_day"] = 2
        self.save(before)
        shown = self.preview(self.values(_schedule(1, "2")))["instruction_comparison"]
        entry, = shown["items"]
        assert entry["changed_axes"] == ["quantity"] and entry["uncomparable_axes"] == ["per_day"]
        assert shown["status"] == "different" and entry["status"] == "different"
        saved = self.save(_schedule(1, "2"), issued_on="2026-12-22")
        expected = ["追加指示（服用スケジュール）に変更があります。",
                    "追加指示（服用スケジュール）に前回と比べられない項目があります。"]
        assert previsit._prescription_diff(self.db, self.pid)["items"] == expected
        assert copying.timeline_events(self.db, self.pid)["items"][0]["differences"] == expected
        assert "\n".join(expected) in copying.comparison(self.db, saved)["prescription_diff"]
        changes, _ = self.timeline(saved)
        assert any("変更あり" in item and "要確認" in item for item in changes["合成薬甲"])

    def test_days_identify_repeated_drugs_without_becoming_timeline_changes(self):
        rows = [line("合成薬甲", number, days=days) for number, days in enumerate((14, 7), 1)]
        self.save(_schedule(1, "1"), _schedule(2, "2"), lines=rows)
        values = self.values(_schedule(1, "3"), _schedule(2, "2"), lines=rows)
        shown = self.preview(values)["instruction_comparison"]
        assert shown["status"] == "different"
        saved = self.save(*values["instructions"], issued_on="2026-12-22", lines=rows)
        _, course = self.timeline(saved)
        notice, = course["instruction_changes"]
        assert notice["previous_positions"] == notice["current_positions"] == [1]
        assert notice["changed_axes"] == ["quantity"] and not notice["uncomparable_axes"]

    def test_topical_total_distinguishes_rows_when_days_and_positions_change(self):
        def ointment(rp, amount, days, usage):
            return line("合成外用甲", rp, form="3", amount=str(amount), unit="g", days=days, usage=usage,
                        total_quantity=amount, total_unit="g")

        doses = _schedule(1, "0.5", unit="g"), _schedule(2, "1", unit="g")
        self.save(*doses, lines=[ointment(1, 10, 14, "合成朝1回塗布"), ointment(2, 20, 14, "合成朝１回塗布")])
        rows = [ointment(1, 20, 7, "合成朝１回塗布"), ointment(2, 10, 7, "合成朝1回塗布")]
        comparison = self.preview(self.values(*doses, lines=rows))["instruction_comparison"]
        saved = self.save(*doses, lines=rows, issued_on="2026-12-22")
        _, course = self.timeline(saved)
        for changes in (comparison["items"], course["instruction_changes"]):
            assert sorted((c["previous_positions"], c["current_positions"], c["changed_axes"])
                          for c in changes) == [([1], [2], ["quantity"]), ([2], [1], ["quantity"])]

    def test_supplement_digits_do_not_tie_the_same_product_to_the_wrong_dose(self):
        def treatments(days, amounts):
            return [line("合成外用甲", rp, form="3", amount=str(amount), unit="g", days=days, usage="塗布",
                         total_quantity=amount, total_unit="g", supplements=[{"kind": "5", "text": wording}])
                    for rp, (amount, wording) in enumerate(zip(amounts, ("1日1回", "１日１回")), 1)]

        doses = _schedule(1, "0.5", unit="g"), _schedule(2, "1", unit="g")
        self.save(*doses, lines=treatments(14, (10, 20)))
        rows = treatments(7, (20, 10))
        comparison = self.preview(self.values(*doses, lines=rows))["instruction_comparison"]
        saved = self.save(*doses, lines=rows, issued_on="2026-12-22")
        _, course = self.timeline(saved)
        for changes in (comparison["items"], course["instruction_changes"]):
            assert sorted((c["previous_positions"], c["current_positions"], c["changed_axes"])
                          for c in changes) == [([1], [2], ["quantity"]), ([2], [1], ["quantity"])]

    def test_typography_must_not_override_the_dose_when_days_change(self):
        def dated(days, doses):
            return [line("合成薬甲", i, amount=amount, usage=usage, days=days)
                    for i, (amount, usage) in enumerate(zip(doses, ("合成朝1回", "合成朝１回")), 1)]

        packed = [_instruction("packing", "line", 1, method="one_pack"),
                  _instruction("packing", "line", 2, method="separate")]
        self.save(*packed, lines=dated(14, ("1", "2")))
        rows = dated(7, ("2", "1"))
        comparison = self.preview(self.values(*packed, lines=rows))["instruction_comparison"]
        saved = self.save(*packed, lines=rows, issued_on="2026-12-22")
        _, course = self.timeline(saved)
        for changes in (comparison["items"], course["instruction_changes"]):
            assert sorted((c["previous_positions"], c["current_positions"], c["changed_axes"])
                          for c in changes) == [([1], [2], ["method"]), ([2], [1], ["method"])]
            assert all(not c["uncomparable_axes"] for c in changes)

    def test_one_unchanged_course_identifies_the_other_after_a_reorder(self):
        previous = [line("合成薬甲", i, days=d) for i, d in enumerate((14, 7), 1)]
        current = [line("合成薬甲", i, days=d) for i, d in enumerate((10, 14), 1)]
        self.save(_instruction("packing", "line", 2, method="one_pack"), lines=previous)
        packed = _instruction("packing", "line", 1, method="separate")
        comparison = self.preview(self.values(packed, lines=current))["instruction_comparison"]
        saved = self.save(packed, lines=current, issued_on="2026-12-22")
        _, course = self.timeline(saved)
        for items in (comparison["items"], course["instruction_changes"]):
            change, = items
            assert change["previous_positions"] == [2] and change["current_positions"] == [1]
            assert change["changed_axes"] == ["method"] and not change["uncomparable_axes"]

    def test_same_doses_stay_distinct_when_both_durations_change(self):
        def packing(pos, method):
            return _instruction("packing", "line", pos, method=method)

        before = [line("合成薬甲", i, amount=str(i), days=14) for i in (1, 2)]
        self.save(packing(1, "one_pack"), lines=before)
        for target in (1, 2):
            rows = [dict(previous, rp_no=i, days=7) for i, previous in
                    enumerate(before if target == 1 else before[::-1], 1)]
            for method, outcome in (("one_pack", "same"), ("separate", "different")):
                instruction = packing(target, method)
                with self.subTest(target=target, method=method):
                    result = self.preview(self.values(instruction, lines=rows))["instruction_comparison"]
                    assert result["status"] == outcome
                    entry, = result["items"]
                    assert entry["previous_positions"] == [1] and entry["current_positions"] == [target]
        saved = self.save(packing(2, "separate"), lines=rows, issued_on="2026-12-22")
        _, course = self.timeline(saved)
        notice, = course["instruction_changes"]
        assert notice["current_positions"] == [2] and notice["changed_axes"] == ["method"]
        assert not notice["uncomparable_axes"]

    def test_changed_step_and_missing_frequency_are_both_visible(self):
        def alternating(amount, **extra):
            return _instruction("schedule", "line", 1, pattern="alternating", steps=[
                {"quantity": _schedule(amount=amount)["value"]["quantity"], **extra},
                {"quantity": _schedule(amount="0.5")["value"]["quantity"], "per_day": 1}])

        before, current = alternating("1", per_day=1), alternating("2")
        self.save(before)
        entry, = self.preview(self.values(current))["instruction_comparison"]["items"]
        assert entry["changed_axes"] == ["steps"] and entry["uncomparable_axes"] == ["steps"]
        saved = self.save(current, issued_on="2026-12-22")
        _, course = self.timeline(saved)
        notice, = course["instruction_changes"]
        assert "変更あり" in notice["summary"] and "要確認" in notice["summary"]
        # The dispensing API keeps its original single decision and its published axis shape.
        row, = instruction_diff.compare_instructions([before], [current])["items"]
        assert row["changed_axes"] == ["steps"] and not row["uncomparable_axes"]
        assert set(row["axes"]["steps"]) == {"status", "reason", "prescribed", "dispensed"}

    def test_changed_ratio_and_missing_order_on_another_component_are_both_visible(self):
        def compound(ratio, **extra):
            return _instruction("mixing", "mix", 1, method="compound", components=[
                {"line_no": 1, "ratio": ratio}, {"line_no": 2, "ratio": "1", **extra}])

        prep = {"lines": [line("合成薬" + name, days=14, mix_no=1, drug_code=f"69000000{i}")
                          for i, name in enumerate("甲乙", 1)], "mixes": [{"mix_no": 1, "rp_no": 1}]}
        self.save(compound("1", order=2), **prep)
        entry, = self.preview(self.values(compound("3"), **prep))["instruction_comparison"]["items"]
        assert entry["changed_axes"] == ["components"] and entry["uncomparable_axes"] == ["components"]

    def test_equivalent_instructions_do_not_create_a_timeline_notice(self):
        self.save(_schedule())
        saved = self.save(_schedule(amount="１．５００"), issued_on="2026-12-22")
        assert previsit._prescription_diff(self.db, self.pid)["state"] == "no_change"
        assert copying.timeline_events(self.db, self.pid)["items"][0]["difference_count"] == 0
        assert "変わりはありません" in copying.comparison(self.db, saved)["prescription_diff"]

    def test_new_previous_version_invalidates_review_and_correction_uses_the_selected_partner(self):
        first = self.save(_schedule())
        values = self.values(_schedule(amount="2"))
        stale = self.preview(values)
        edit = {"id": first["prescription_id"], "expected_version": 1}
        updated = {"instructions": values["instructions"]}
        check = self.preview(updated, **edit)
        assert "instruction_comparison" not in check
        prescriptions.update(self.db, edit["id"], updated, actor=self.actor, expected_version=1,
                             expected_digest=check["digest"])
        with self.assertRaises(Conflict):
            self.preview(updated, **edit)
        with self.assertRaises(InvalidFields) as error:
            prescriptions.create(self.db, values, actor=self.actor, expected_digest=stale["digest"])
        assert error.exception.fields == ["expected_digest"]
        fresh = self.preview(values)
        assert fresh["previous"]["version"] == 2 and fresh["instruction_comparison"]["status"] == "same"
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=fresh["digest"])
        corrected = self.preview({"instructions": [_schedule()]}, id=saved["prescription_id"], expected_version=1)
        assert corrected["previous"] == fresh["previous"]
        assert corrected["instruction_comparison"]["status"] == "different"

    def test_previous_do_and_history_copy_compare_with_the_selected_partner_only(self):
        old = self.save(_schedule())
        copy = self.values(dict(_schedule(), origin={"kind": "prescription", "id": old["prescription_id"], "version": 1}),
                           copied_from=old["prescription_id"])
        key = f"source:{old['source_id']}"
        first = self.preview(copy, expected_source_version=1, expected_previous_key=key)
        assert first["instruction_comparison"]["status"] == "same"
        latest = self.save(_schedule(amount="2"), issued_on="2026-12-10")
        with self.assertRaises(Conflict):
            self.preview(copy, expected_source_version=1, expected_previous_key=key)
        history = self.preview(copy, expected_source_version=1)
        assert history["previous"]["prescription_id"] == latest["prescription_id"]
        assert history["instruction_comparison"]["status"] == "different"

    def test_same_name_reordering_and_intervening_line_follow_product_and_usage(self):
        morning = line("合成同名錠", 1, usage="合成朝", days=14)
        evening = line("合成同名錠", 2, usage="合成夕", days=14)
        other = line("合成同名錠", 3, drug_code="690000002", usage="合成朝", days=14)
        self.save(_schedule(1), _schedule(2, "1"), _schedule(3, "3"), lines=[morning, evening, other])
        rows = [dict(other, rp_no=1), line("合成追加薬", 2, drug_code="690000003", days=14),
                dict(evening, rp_no=3), dict(morning, rp_no=4)]
        shown = self.preview(self.values(_schedule(1, "3"), _schedule(3, "1"), _schedule(4, "2"), lines=rows))
        assert [(item["previous_positions"], item["current_positions"], item["status"])
                for item in shown["instruction_comparison"]["items"]] == [
            ([1], [4], "different"), ([2], [3], "same"), ([3], [1], "same")]

    def test_identical_twins_and_unrelated_drugs_at_the_same_number_never_match(self):
        self.save(_schedule())
        a = line("合成薬甲", days=14)
        for rows in ([a, dict(a, rp_no=2)], [dict(a, drug_code="690000002")],
                     [dict(a, drug_name="合成薬乙")], [dict(a, drug_name="合成薬丙", drug_code="690000003")]):
            result = self.preview(self.values(_schedule(), lines=rows))["instruction_comparison"]
            assert result["status"] == "uncomparable"
            assert [(i["previous_positions"], i["current_positions"]) for i in result["items"]] == [([1], []), ([], [1])]
            assert all(i["uncomparable_axes"] == ["targets"] for i in result["items"])
        # The existing document comparison deliberately permits equal local numbers without an explicit map.
        assert instruction_diff.compare_instructions([_schedule()], [_schedule()])["status"] == "same"

    def test_legacy_arbitrary_pairing_does_not_authorize_an_instruction_match(self):
        def course(*usages):
            return self.values(_schedule(), lines=[{"drug_name": "合成薬甲", "usage": use, "dose": "1錠"} for use in usages])
        result = copying.course_details(course("朝", "夕"), course("昼", "夜"), generics=None)
        assert result["instruction_comparison"]["status"] == "uncomparable"

    def test_omitted_stopped_and_incompatible_instructions_require_review(self):
        self.save(_schedule())
        for status in ("none", "unknown", "omitted", "conflict"):
            item = _schedule()
            item.pop("value")
            item["status"] = status
            comparison = self.preview(self.values(item))["instruction_comparison"]
            assert comparison["status"] == "uncomparable" and comparison["items"][0]["uncomparable_axes"] == ["status"]
        different_unit = self.preview(self.values(_schedule(unit="mg")))["instruction_comparison"]
        assert different_unit["status"] == "uncomparable"
        assert different_unit["items"][0]["uncomparable_axes"] == ["quantity"]
        stopped = self.preview(self.values(lines=[line("合成薬乙", drug_code="690000002", days=14)]))
        assert stopped["marks"]["missing"][0]["position"] == 1
        missing, = stopped["instruction_comparison"]["items"]
        assert missing["status"] == "uncomparable" and missing["current_positions"] == []
        assert missing["previous_positions"] == [1] and missing["uncomparable_axes"] == ["presence"]

    def test_no_instructions_or_only_a_new_instruction(self):
        self.save()
        assert "instruction_comparison" not in self.preview(self.values())
        result = self.preview(self.values(_schedule()))["instruction_comparison"]
        added, = result["items"]
        assert added["status"] == "uncomparable" and added["previous_positions"] == [] and added["current_positions"] == [1]

    def test_unconfirmed_processing_and_notes_do_not_expose_saved_values(self):
        crush = _instruction("processing", "line", 1, method="crush", confirmation={"status": "unconfirmed"})
        packing = _instruction("packing", "line", 1, method="separate", reason="other", note="合成の前回指示")
        self.save(crush, packing)
        current = dict(packing, value={**packing["value"], "note": "合成の今回指示"})
        result = self.preview(self.values(crush, current))["instruction_comparison"]
        unconfirmed, changed = result["items"]
        assert unconfirmed["status"] == "uncomparable" and unconfirmed["uncomparable_axes"] == ["confirmation"]
        assert changed["status"] == "different" and changed["changed_axes"] == ["note"]
        assert "合成" not in str(result) and "unconfirmed" not in str(result)

    def test_confirmation_evidence_changes_are_reported_without_the_evidence(self):
        def crush(version):
            return _instruction("processing", "line", 1, method="crush", confirmation={
                "status": "confirmed", "confirmed_by": self.actor, "evidence_version": version,
                "evidence_source": "合成資料", "evidence_date": "2026-12-01"})

        self.save(crush("合成初版"))
        result = self.preview(self.values(crush("合成再版")))["instruction_comparison"]
        assert result["status"] == "different" and result["items"][0]["changed_axes"] == ["confirmation"]
        assert "合成" not in str(result) and "confirmed_by" not in str(result)

    def test_rp_group_and_mix_are_matched_by_members_and_components_not_local_numbers(self):
        def pair(drugs, number):
            return [line("合成薬" + name, number, days=14, mix_no=number, drug_code=f"69000000{code}")
                    for name, code in drugs]

        def items(number):
            return [_schedule(number, scope="rp"),
                    _instruction("packing", "group", number, method="one_pack"),
                    _instruction("mixing", "mix", number, method="compound", components=[
                        {"line_no": 2 * number - 1, "ratio": "1"}, {"line_no": 2 * number, "ratio": "2"}])]

        first, second = [("甲", 1), ("乙", 2)], [("丙", 3), ("丁", 4)]
        prep = {"prep_groups": [{"group_no": n, "kind": "one_pack", "positions": [2 * n - 1, 2 * n]} for n in (1, 2)],
                "mixes": [{"mix_no": n, "rp_no": n} for n in (1, 2)]}
        self.save(*items(1), lines=pair(first, 1) + pair(second, 2), **prep)
        rows = pair(second, 1) + pair(first, 2)
        moved = self.preview(self.values(*items(2), lines=rows, **prep))["instruction_comparison"]
        assert moved["status"] == "same" and len(moved["items"]) == 3
        assert all(i["previous_positions"] == [1, 2] and i["current_positions"] == [3, 4] for i in moved["items"])
        wrong = self.preview(self.values(*items(1), lines=rows, **prep))["instruction_comparison"]
        assert len(wrong["items"]) == 6 and all(i["status"] == "uncomparable" for i in wrong["items"])
        changed = items(2)
        changed[-1]["value"]["components"][1]["ratio"] = "3"
        result = self.preview(self.values(*changed, lines=rows, **prep))["instruction_comparison"]
        assert result["status"] == "different" and result["items"][-1]["changed_axes"] == ["components"]

    def test_moved_injection_components_and_diluent_follow_their_own_drug_rows(self):
        def mixture(active, diluent):
            volume = {"amount": "1", "unit": "mL", "basis": "product", "meaning": "preparation"}
            return _instruction("injection_mix", "rp", 1, prep_mode="single_fill", bags=1,
                                components=[{"line_no": active, "role": "active", "withdraw_volume": volume}],
                                diluent={"line_no": diluent, "name": "合成溶解液", "volume": volume, "mode": "added"})

        a, b, c = [line("合成注射薬" + name, form="5", unit="本", total_quantity=1, total_unit="本",
                        drug_code=f"69000000{n}", route="intravenous") for n, name in enumerate("甲乙丙", 1)]
        self.save(mixture(1, 2), lines=[a, b, c])
        moved = self.preview(self.values(mixture(3, 1), lines=[b, c, a]))
        assert moved["instruction_comparison"]["status"] == "same"
        reused = self.preview(self.values(mixture(3, 2), lines=[b, c, a]))
        assert reused["instruction_comparison"]["status"] == "uncomparable"

    def test_group_timing_and_whole_prescription_require_the_same_targets(self):
        def groups(*slots):
            return [{"kind": "one_pack", "group_no": n, "positions": [1], "timings": [slot]}
                    for n, slot in enumerate(slots, 1)]
        item = _instruction("packing", "group", 1, method="one_pack")
        whole = _schedule(scope="prescription")
        self.save(item, whole, prep_groups=groups("morning", "evening"))
        swapped = self.preview(self.values(item, whole, prep_groups=groups("evening", "morning")))
        assert swapped["instruction_comparison"]["status"] == "uncomparable"
        duplicate = self.preview(self.values(item, whole, prep_groups=groups("morning", "morning")))
        assert duplicate["instruction_comparison"]["status"] == "uncomparable"
        rows = [line("合成薬甲", days=14), line("合成薬乙", 2, days=14)]
        added = self.preview(self.values(item, whole, lines=rows, prep_groups=groups("morning", "evening")))
        schedules = [i for i in added["instruction_comparison"]["items"] if i["kind"] == "schedule"]
        assert len(schedules) == 2 and all(i["status"] == "uncomparable" for i in schedules)

    def test_no_selected_partner_omits_comparison_and_does_not_skip_an_unreadable_predecessor(self):
        assert "instruction_comparison" not in self.preview(self.values(_schedule()))
        self.save(_schedule())
        for changes in ({"institution": "合成別病院"}, {"institution": "", "department": ""},
                        {"prescription_kind": "temporary"}):
            shown = self.preview(self.values(_schedule(), **changes))
            assert shown["previous"] is None and "instruction_comparison" not in shown
        latest = self.save(_schedule(), issued_on="2026-12-10")
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?",
                            (latest["prescription_id"],))
        unreadable = self.preview(self.values(_schedule()))
        assert unreadable["comparison_state"] == "unreadable_direction" and "instruction_comparison" not in unreadable

    def test_patient_and_project_scope_apply_to_preview_copy_and_correction(self):
        other = patient(self.db, self.actor)["patient_id"]
        homecare_links.link(self.db, self.pid, 11, actor=self.actor)
        homecare_links.link(self.db, other, 12, actor=self.actor)
        previous = self.save(_schedule())
        hidden = self.save(_schedule(amount="2"), patient_id=other, issued_on="2026-12-12")
        shown = self.preview(self.values(_schedule()), allowed={11})
        assert shown["previous"]["prescription_id"] == previous["prescription_id"]
        assert shown["instruction_comparison"]["status"] == "same"
        assert "instruction_comparison" not in copying.course_details(previous, hidden)
        key = hidden["prescription_id"]
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.preview(self.values(_schedule(), patient_id=other), allowed={11})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.preview(self.values(_schedule(), copied_from=key), allowed={11})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.preview({"instructions": []}, id=key, expected_version=1, allowed={11})
