"""今回の処方日より前の定期と、登録・照会の元行を合成処方だけで照合する。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_medication_review as review
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world
import test_pharmacy_paper_trace as trace


FIRST, MIDDLE, NOW = "2026-12-01", "2026-12-15", "2026-12-25"


class TestRegularPaper(TestCase):
    def test_paper_qr_references_registered_lines_and_holds_unverified_fill(self):
        for paper in ("paper", "divided", "refill"):
            with self.subTest(paper=paper):
                case = trace.TestPaperTrace()
                try:
                    case.setUp()
                    request = case.request(paper, prescription_kind="regular")
                    original = prescriptions.create(case.db, dict(request["values"], issued_on=FIRST), actor=case.actor)
                    current = case.save(request)
                    assert current["entry_method"] == "read"
                    result = review.read(case.db, case.pid, {
                        "part": "previous-regular", "current": current["prescription_id"], "current_version": current["version"]})
                    match, = result["matches"]
                    if paper == "paper":
                        assert match["source"] == {**_ref(original), "stored_position": 1}
                    else:
                        assert not match["source"] and match["reasons"] == ["fill_review"]
                finally:
                    case.doCleanups()


class TestRegularHistory(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = kit.connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def choices(self, day=NOW, **params):
        return self.w.read(part="previous-regular", issued_on=day, **params)

    def source(self, day=NOW, **params):
        item, = self.choices(day, **params)["items"]
        return item

    def copy(self, item, lines, positions, **params):
        request = _copy(self.w, item, NOW, lines, positions=positions)
        request["values"]["regular_copy"].update({"issued_on": NOW, **params})
        return request

    def matches(self, current, **params):
        return self.w.read(part="previous-regular", current=current["prescription_id"],
                           current_version=current["version"], **params)["matches"]

    def test_last_temporary_remains_the_ordinary_do_and_regular_uses_one_edition(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2, days=3)],
                       changes=[_item(position=2, start=FIRST, ends_on="2026-12-03")])
        temp = w.create(MIDDLE, [_drug("C", days=3)], kind="temporary")
        before = self.db.total_changes
        used = str(temp["prescription_id"])
        source = self.source(used=used)
        assert w.read(previous="1")["previous"][0]["prescription_id"] == temp["prescription_id"]
        assert not w.regular(NOW, used=used)
        assert (source["prescription_id"], source["rp_count"], source["drug_count"]) == (old["prescription_id"], 2, 2)
        assert source["positions"] == [1] and source["excluded_count"] == 1
        assert source["rows"][1]["position"] == 2 and source["rows"][1]["status"] == "excluded"
        assert source["skipped"][0]["prescription_id"] == temp["prescription_id"]
        assert self.db.total_changes == before
        request = self.copy(source, [_drug("A", days=14)], [1], used=used)
        preview = w.write("prescription.preview", request)
        assert preview["previous"]["prescription_id"] == old["prescription_id"]
        assert preview["regular_copy"]["positions"] == [1]
        record = w.write("prescription.create", w.request(**request))["record"]
        assert record["copied_from"] == old["prescription_id"] and record["period_confirmed_by"] is None
        assert record["copy_origin"] == {"kind": "previous_do", "source_version": old["version"]}
        assert record["lines"][0]["days"] == 14 and len(record["lines"]) == 1
        assert not record.get("medication_changes") and self.matches(record)[0]["source"]["position"] == 1

    def test_issue_date_is_independent_of_the_inclusive_start_window(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        same = w.create(NOW, [_drug("B")])
        w.create("2027-01-05", [_drug("C")])
        assert w.regular(NOW)[0]["prescription_id"] == same["prescription_id"]
        selected = self.source(on="2026-12-26", through="2026-12-29")
        assert selected["prescription_id"] == old["prescription_id"] and not selected["positions"]
        assert "same_day" in {ref["reason"] for ref in selected["issues"]}
        assert self.source(MIDDLE)["positions"] == [1]
        blank = self.source("")
        assert blank["positions"] == [] and "revision" not in blank
        assert "issued_on_required" in {ref["reason"] for ref in blank["issues"]}
        with self.assertRaises(ValueError):
            self.choices("2026-02-29")

    def test_used_rows_are_versioned_and_cannot_be_reused_or_substituted(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        ident = old["prescription_id"]
        used = f"{ident}:1:1"
        source = self.source(used=used)
        assert source["positions"] == [2] and source["used_positions"] == [1]
        assert not self.source(used=str(ident))["positions"]
        with self.assertRaises(Conflict):
            self.source(used=f"{ident}:2:1")
        with self.assertRaises(ValueError):
            self.source(used=f"{ident}:1:3")
        with self.assertRaises(Conflict):
            w.request(**self.copy(source, [_drug("B")], [2]))
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, [_drug("A")], [1], used=used))
        result = w.write("prescription.create", w.request(**self.copy(source, [_drug("B")], [2], used=used)))
        assert result["record"]["lines"][0]["drug_name"] == "合成薬B"

    def test_manual_addition_never_claims_a_used_row_even_after_correction(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        used = f"{old['prescription_id']}:1:1"
        request = self.copy(self.source(used=used), [_drug("B"), _drug("A", 2)], [2, None], used=used)
        current = w.write("prescription.create", w.request(**request))["record"]
        copied, manual = self.matches(current)
        assert copied["source"]["position"] == 2 and manual["reasons"] == ["unlinked_copy_row"]
        corrected = w.update(current, lines=[_drug("A"), _drug("B", 2)], prep_groups=[], mixes=[])
        manual, copied = self.matches(corrected)
        assert copied["source"]["position"] == 2 and manual["reasons"] == ["unlinked_copy_row"]
        with self.assertRaises(Conflict):
            self.matches(current)

    def test_same_day_ambiguity_unknown_kind_and_other_departments(self):
        w = self.w
        w.create(FIRST, [_drug("A")])
        w.create(FIRST, [_drug("B")])
        other = w.create(FIRST, [_drug("C")], department="合成別科")
        w.create(MIDDLE, [_drug("D")], kind="")
        items = self.choices()["items"]
        assert len(items) == 2
        distinct = next(row for row in items if row["prescription_id"] == other["prescription_id"])
        assert distinct["positions"] == [1]
        held = next(row for row in items if row is not distinct)
        assert not held["positions"] and {"multiple_papers", "kind_unknown"} <= {r["reason"] for r in held["issues"]}

    def test_merged_spellings_do_not_authorize_a_different_department_or_an_unknown_source(self):
        w = self.w
        target = w.create(FIRST, [_drug("A")])
        alias = w.create(MIDDLE, [_drug("B")], institution="合成旧院")
        sources.merge(self.db, alias["source_id"], target["source_id"], "合成統合", expected_version=1, actor=w.actor)
        source = self.source()
        assert source["prescription_id"] == alias["prescription_id"] and source["positions"] == [1]
        request = self.copy(source, [_drug("B")], [1])
        w.request(**request)
        request["values"]["department"] = "合成別科"
        with self.assertRaises(Conflict):
            w.request(**request)
        different = w.create("2026-12-20", [_drug("C")], department="合成別科")
        sources.merge(self.db, different["source_id"], target["source_id"], "合成統合", expected_version=1, actor=w.actor)
        source = self.source()
        assert not source["positions"] and "department_changed" in {ref["reason"] for ref in source["issues"]}
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        w.create(FIRST, [_drug("A")], institution="", department="")
        assert not self.source()["positions"] and self.source()["issues"][0]["reason"] == "source_unknown"

    def test_expired_replacement_and_stop_do_not_block_an_unrelated_product(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("B", 2), _drug("C", 3)])
        changed = w.create(MIDDLE, [_drug("A", amount="2", days=3)], kind="temporary",
                           changes=[_item("replace", previous=_ref(old), start=MIDDLE, ends_on="2026-12-17"),
                                    _item("stop", previous=_ref(old, 2), start=MIDDLE)])
        item = self.source()
        assert item["positions"] == [3]
        for row in item["rows"][:2]:
            assert row["status"] == "review" and "intervening_change" in row["checks"][0]["reasons"]
            assert row["references"][0]["prescription_id"] == changed["prescription_id"]
        assert self.matches(w.create(NOW, [_drug("C"), _drug("B", 2)]))[0]["source"]["position"] == 3

    def test_explicit_intervening_total_with_a_known_end_still_requires_review(self):
        w = self.w
        old = w.create(FIRST, [_drug("A", started_on=FIRST, ended_on="2026-12-28"), _drug("B", 2)])
        w.create(MIDDLE, [_drug("A", amount="2", days=3)], kind="temporary",
                 changes=[_item("total", previous=_ref(old), start=MIDDLE, ends_on="2026-12-17")])
        assert w.regular(NOW)[0]["positions"] == [1, 2]
        source = self.source()
        assert source["positions"] == [2] and source["rows"][0]["checks"][0]["reasons"] == ["intervening_change"]

    def test_unlinked_more_recent_spelling_and_same_day_only_are_unresolved(self):
        w = self.w
        same = w.create(NOW, [_drug("A")])
        result = self.choices()
        assert not result["items"] and result["unresolved"][0]["prescription_id"] == same["prescription_id"]
        w.create(FIRST, [_drug("B")])
        latest = w.create(MIDDLE, [_drug("C")])
        self.db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE prescription_id=?",
                        (latest["prescription_id"],))
        items = self.choices("2026-12-23")["items"]
        assert len(items) == 2 and all(not row["positions"] for row in items)
        assert all("source_unknown" in {issue["reason"] for issue in row["issues"]} for row in items)

    def test_swap_morning_and_evening_and_change_only_days_or_period(self):
        w = self.w
        old = w.create(FIRST, [_drug("A"), _drug("A", 2, slots=("evening",))])
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=8 WHERE position=2")
        source = self.source()
        orders = [_drug("A", slots=("evening",), days=14, started_on=NOW), _drug("A", 2, days=7)]
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, orders, [1, 2]))
        request = self.copy(source, orders, [2, 1])
        current = w.write("prescription.create", w.request(**request))["record"]
        matches = self.matches(current)
        assert matches[0]["source"] == {**_ref(old, 2), "stored_position": 8}
        assert matches[1]["source"] == {**_ref(old), "stored_position": 1}

    def test_no_weak_match_after_edit_or_duplicate_and_no_automatic_registration(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        source = self.source()
        for row in (_drug("A", unit="包"), _drug("A", amount="2"), _drug("A", usage="合成別用法"),
                    dict(_drug("A"), drug_name="合成薬A別規格"), dict(_drug("A"), drug_code="690000002"),
                    _drug("A", slots=("evening",))):
            with self.subTest(order=row):
                with self.assertRaises(InvalidFields) as caught:
                    w.request(**self.copy(source, [row], [1]))
                assert "regular_copy.positions" in caught.exception.fields
                draft = prescriptions.draft(self.db, w.values(NOW, [row]))
                match, = review.regular_references(self.db, w.pid, draft)["matches"]
                assert not match["source"] and match["reasons"] == ["no_unique_match"]
        duplicate = [_drug("A"), _drug("A", 2, days=7)]
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, duplicate, [1, None]))
        assert len(w.read()["items"]) == 1
        current = w.create(NOW, duplicate)
        assert all(row["reasons"] == ["ambiguous_line"] for row in self.matches(current))
        assert old["prescription_id"] != current["prescription_id"]

    def test_equal_daily_amount_does_not_hide_changed_portions_or_injection_route(self):
        w = self.w
        split = _drug("A", slots=("morning", "evening"), portions=["1", "2"], amount="3")
        injection = _drug("B", 2, days=None, form="5", route="subcutaneous", administration="合成投与")
        w.create(FIRST, [split, injection])
        source = self.source()
        assert source["positions"] == [1, 2]
        changed = [dict(split, dosage=dict(split["dosage"], portions=["2", "1"])), dict(injection, route="intravenous")]
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, changed, [1, 2]))
        draft = prescriptions.draft(self.db, w.values(NOW, changed))
        assert all(match["reasons"] == ["no_unique_match"]
                   for match in review.regular_references(self.db, w.pid, draft)["matches"])
        saved = w.create(NOW, [split, injection])
        assert [match["source"]["position"] for match in self.matches(saved)] == [1, 2]

    def test_latest_missing_product_and_chosen_history_never_fall_back_or_retarget(self):
        w = self.w
        first = w.create(FIRST, [_drug("A"), _drug("B", 2)])
        latest = w.create(MIDDLE, [_drug("B")])
        for n in range(21):
            w.create(f"2027-01-{n + 1:02}", [_drug("C")], kind="temporary")
        assert w.read()["more"] and self.source()["prescription_id"] == latest["prescription_id"]
        historic = w.write("prescription.create", w.request(**_copy(w, first, NOW, [_drug("A"), _drug("B", 2)])))["record"]
        assert historic["copied_from"] == first["prescription_id"] and historic["copy_origin"]["kind"] == "history"
        assert all(m["reasons"] == ["other_copy_origin"] for m in self.matches(historic))
        manual = w.create("2026-12-20", [_drug("A"), _drug("B", 2)])
        a, b = self.matches(manual)
        assert not a["source"] and b["source"]["prescription_id"] == latest["prescription_id"]

    def test_void_restore_and_unreadable_latest_never_fall_back_while_effective(self):
        w = self.w
        first = w.create(FIRST, [_drug("A")])
        last = w.create(MIDDLE, [_drug("B")])
        key = last["prescription_id"]
        old = self.source()
        voided = prescriptions.void(self.db, key, "entry_error", "", expected_version=last["version"], actor=w.actor)
        assert self.source()["prescription_id"] == first["prescription_id"]
        revived = prescriptions.restore(self.db, key, "合成再有効化", expected_version=voided["version"], actor=w.actor)
        assert self.source()["version"] == revived["version"] and self.source()["revision"] != old["revision"]
        with self.assertRaises(Conflict):
            w.request(**self.copy(old, [_drug("B")], [1]))
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?", (key,))
        result = self.choices()
        assert not any(item["positions"] for item in result["items"])
        assert any(r["reason"] == "unreadable" and r["prescription_id"] == key
                   for r in result["unresolved"] + [r for item in result["items"] for r in item["issues"]])
        self.db.execute("UPDATE pharmacy_prescription_lines SET timings='[' WHERE prescription_id=?", (key,))
        result = self.choices()
        assert not result["items"] and result["unresolved"][0]["reason"] == "unreadable"

    def test_recheck_source_date_access_and_intervening_changes_at_save(self):
        w = self.w
        old = w.create(FIRST, [_drug("A")])
        source = self.source()
        request = self.copy(source, [_drug("A")], [1])
        body = w.request(**request)
        with self.assertRaises(InvalidFields):
            w.request(**self.copy(source, [_drug("A")], [1], issued_on=MIDDLE))
        with self.assertRaises(Conflict):
            w.request(**{**request, "expected_previous_key": "source:1000"})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.choices(allowed=set())
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            w.write("prescription.create", body, allowed=set())
        other = kit.patient(self.db, w.actor)["patient_id"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.matches(old, patient=other)
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.choices(patient=other, used=str(old["prescription_id"]))
        with self.assertRaisesRegex(ValueError, "copy_not_allowed"):
            w.request(**dict(request, values=dict(request["values"], patient_id=other)))
        w.create(MIDDLE, [_drug("Z")], kind="temporary", changes=[_item("hold", start=MIDDLE, previous=_ref(old))])
        with self.assertRaises(Conflict):
            w.write("prescription.create", body)
        assert not self.source()["positions"] and len(w.read()["items"]) == 2

    def test_one_or_sixty_products_in_the_same_number_of_queries(self):
        w = self.w
        counts = []
        for n in (1, 60):
            w.pid = kit.patient(self.db, w.actor)["patient_id"]
            lines = [dict(_drug("A"), drug_code=str(690000001 + i), drug_name=f"合成薬{i}") for i in range(n)]
            w.create(FIRST, lines)
            current = w.create(NOW, list(reversed(lines)))
            reads = []
            self.db.set_trace_callback(lambda q: reads.append(1) if q.lstrip().upper().startswith(("SELECT", "WITH")) else None)
            try:
                matches = self.matches(current)
            finally:
                self.db.set_trace_callback(None)
            assert [m["source"]["position"] for m in matches] == list(range(n, 0, -1))
            counts.append(len(reads))
        assert counts[0] == counts[1] > 0
