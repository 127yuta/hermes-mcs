"""#1749・#1858・#1863 前回の手帳が遅れて届く場合の期間の由来。合成台帳と合成手帳だけを使う。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
from mcs_util import loads_dict
import pharmacy_dispensing_api as dispensing
import pharmacy_dispensing_order_review as order_review
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_continuation as continuation
import pharmacy_sources as sources
from rx_separate_testkit import separate_decision
from techo_testkit import encode, example, oral_rp
import test_pharmacy_evidence_retry as retry
from test_pharmacy_medication_changes import _drug


class PeriodDeliveryReview(TestCase):
    def setUp(self):
        self.w = retry.EvidenceRetry()
        self.addCleanup(self.w.doCleanups)
        self.w.setUp()

    def previous(self):
        w = self.w
        return w.create(w.values("2026-12-04", w.drugs(started_on="2026-12-04", ended_on="2026-12-31")),
                        confirm_periods=True)

    def read_periods(self, drugs, *, issued="2027-01-01", **fields):
        w = self.w
        draft = prescriptions.draft(w.db, w.values(issued, drugs, **fields))
        before = w.db.total_changes
        result = continuation.read(w.db, draft, SimpleNamespace(staff_id=w.actor, allowed={11, 12}, care_events=None))
        self.assertEqual(w.db.total_changes, before)
        return result["lines"]

    def scan(self, days, date="R081204"):
        rows, pairs = example(date=date)[:7], []
        for n, line in enumerate(self.w.drugs(), 1):
            if n == 1 and days is None:
                pairs.append(dict(prescription_position=1, unmatched_reason="missing"))
                continue
            source = 1 if days is None else n
            rows += oral_rp(source, name=line["drug_name"], code=line["drug_code"], usage=retry.USAGE,
                            days=days if n == 1 else 28, amount="1")
            pairs.append(dict(source_position=source, prescription_position=n))
        draft, = self.w.write("prescription.scan", patient_id=self.w.pid, unreadable=0,
                              symbols=[(encode(rows), None)])["drafts"]
        return draft["read_id"], pairs

    def reconcile(self, **params):
        body = dict(patient_id=self.w.pid, expected_patient_version=1, **params)
        digest = self.w.write("prescription.reconcile-preview", **body)["digest"]
        return self.w.write("prescription.reconcile", **body, expected_digest=digest, request_key=self.w.key())["record"]

    def link(self, old, days):
        read, pairs = self.scan(days)
        return self.reconcile(action="link", read_id=read, pairs=pairs, prescription_id=old["prescription_id"],
                              prescription_version=old["version"])

    def unlink(self, document):
        return self.reconcile(action="unlink", reason="wrong_link", read_source_id=document["read_source_id"],
                              expected_version=document["version"])

    def review(self, saved):
        return self.w.write("prescription.preview", id=saved["prescription_id"], expected_version=saved["version"],
                            review_carryover=True)["carryover_review"]

    def edit(self, saved, **values):
        change = dict(id=saved["prescription_id"], expected_version=saved["version"], values=values)
        checked = self.w.write("prescription.preview", **change)
        return self.w.write("prescription.update", **change, expected_digest=checked["digest"])["record"]

    def test_missing_before_reduced_without_use(self):
        self.check_conflict((None, 21))

    def test_reduced_before_missing_without_use(self):
        self.check_conflict((21, None))

    def check_conflict(self, order):
        w, old = self.w, self.previous()
        self.assertEqual(w.adopted(w.plan(old)), [1, 2])
        first = self.link(old, order[0])
        self.assertEqual(w.adopted(w.plan(old)), [2])
        second = self.link(old, order[1])
        before = w.db.total_changes
        plan = w.plan(old)
        self.assertEqual(w.adopted(plan), [2])
        self.assertIn("delivery_conflict", plan["lines"][0]["reasons"])
        target, = plan["carryover"]["targets"]
        self.assertEqual((target["on"], target["through"]), ("2027-01-01", "2027-01-28"))
        self.assertEqual(w.db.total_changes, before)
        self.unlink(second)
        self.assertEqual(w.adopted(w.plan(old)), [2])
        self.unlink(first)
        self.assertEqual(w.adopted(w.plan(old)), [1, 2])
        self.assertEqual(w.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)

    def test_reduced_deliveries_without_use_only_change_the_affected_period(self):
        w, old = self.w, self.previous()
        first = self.link(old, 21)
        before, independent = self.read_periods(w.drugs())
        self.assertIsNone(before["auto_started_on"])
        other = self.link(old, 20)
        changed, unchanged = self.read_periods(w.drugs())
        self.assertNotEqual(changed["period_revision"], before["period_revision"])
        self.assertIn("delivery_conflict", changed["reasons"])
        self.assertIsNone(changed["auto_started_on"])
        self.assertEqual(unchanged["period_revision"], independent["period_revision"])
        self.assertEqual((unchanged["auto_started_on"], unchanged["auto_ended_on"]), ("2027-01-01", "2027-01-28"))
        self.unlink(other)
        again, sibling = self.read_periods(w.drugs())
        self.assertNotEqual(again["period_revision"], changed["period_revision"])
        self.assertIsNone(again["auto_started_on"])
        self.assertEqual(sibling["auto_ended_on"], "2027-01-28")
        self.unlink(first)
        self.assertEqual(w.adopted(w.plan(old)), [1, 2])
        self.assertEqual(w.db.execute("SELECT COUNT(*) FROM pharmacy_residual_uses").fetchone()[0], 0)

    def test_missing_drug_added_to_the_same_rp_cannot_take_its_siblings_date(self):
        w, old = self.w, self.previous()
        self.link(old, None)
        a, b = w.drugs()
        self.assertEqual(self.read_periods([dict(b, rp_no=1)])[0]["auto_started_on"], "2027-01-01")
        together = self.read_periods([a, dict(b, rp_no=1)])
        self.assertEqual([row["auto_started_on"] for row in together], [None, None])
        self.assertEqual(w.adopted(w.plan(old)), [2])

    def test_book_for_b_and_a_separate_sheet_for_a_do_not_restore_removed_packing(self):
        w = self.w
        source = w.create(w.values("2026-11-06", w.drugs()))
        a, b = w.drugs()
        previous_b = w.values("2026-12-04", [dict(b, rp_no=1)])
        previous_b["prep_groups"] = [dict(group_no=1, kind="separate", positions=[1], timings=["morning"])]
        old = w.create(previous_b)
        w.write("zero-dispense.save", request_key=w.key(), values=dict(
            patient_id=w.pid, prescription_id=old["prescription_id"], prescription_version=old["version"],
            source_prescription_id=source["prescription_id"], source_prescription_version=source["version"],
            source_position=1, category="residual", outcome="removed", scope="linked", role="continue",
            reason="合成の残薬調整"))
        day = "2027-01-01"
        values = w.values(day, [dict(b, rp_no=1, started_on="2027-01-03", ended_on="2027-01-30")])
        previous = {k: old[k] for k in ("prescription_id", "version")}
        request = dict(entry_route="manual", previous=previous, protected={"1": {"packing": {"morning": "cleared"}}})
        offer = w.write("prescription.preview", values=values, read_carryover=request)["read_carryover"]
        self.assertFalse(offer["proposals"]["prep_groups"])
        current = w.create(values)

        def followups():
            before = w.db.total_changes
            result = w.read("zero-dispense-followups", prescription=current["prescription_id"], version=current["version"])
            saved = prescriptions.prescription(w.db, current["prescription_id"])
            self.assertEqual(saved["lines"], current["lines"])
            self.assertEqual(saved["lines"][0]["started_on"], "2027-01-03")
            self.assertFalse(saved["prep_groups"])
            self.assertEqual(before, w.db.total_changes)
            return [row["source_position"] for row in result["candidates"]]

        self.assertEqual(followups(), [1])
        read, _ = self.scan(None)
        self.reconcile(action="link", read_id=read, prescription_id=old["prescription_id"],
                       prescription_version=old["version"], pairs=[dict(source_position=1, prescription_position=1)])
        self.assertEqual(followups(), [1])
        separate = w.values(day, [a])
        choice = separate_decision(w.write("prescription.preview", values=separate))
        sheet = w.write("prescription.create", values=separate, request_key=w.key(), **choice)["record"]
        self.assertEqual(followups(), [])
        prescriptions.void(w.db, sheet["prescription_id"], "entry_error", "", actor=w.actor, expected_version=sheet["version"])
        self.assertEqual(followups(), [1])
        next_values = w.values("2027-02-01", [dict(b, rp_no=1)], copied_from=current["prescription_id"])
        next_do = w.write("prescription.preview", values=next_values, expected_source_version=current["version"],
                          expected_previous_key=w.source_key(current))
        self.assertFalse(next_do["prep_groups"])

    def test_order_retains_creation_dates_and_marks_only_the_late_delivery(self):
        w, old = self.w, self.previous()
        pharmacist = w.actor
        w.actor = kit.staff(w.db, pharmacist, name="合成事務")["staff_id"]
        saved = w.send(w.request(old))
        w.actor = pharmacist
        order, = w.db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                              (saved["prescription_id"],)).fetchone()

        def targets():
            before = w.db.total_changes
            result = w.read("dispensing.order", id=order, part="pharmacist-diff")
            self.assertEqual(before, w.db.total_changes)
            return result["record"]["pharmacist_diff"]["targets"]

        original = targets()
        self.assertEqual([t["date_origin"]["origin"] for t in original], ["auto", "auto"])
        registered, origins = order_review._registered(w.db, w.pid, saved["prescription_id"])
        registered["carryover"]["targets"][0]["source"] = 2
        with patch.object(order_review, "_registered", return_value=(registered, origins)):
            mismatch, independent = targets()
        self.assertEqual(mismatch["date_origin"], "unknown_draft")
        self.assertEqual(mismatch["evidence_recheck"]["dates"], "conflict")
        self.assertEqual(independent["evidence_recheck"], original[1]["evidence_recheck"])
        w.confirm(saved)
        confirmed = targets()
        self.assertEqual([t["date_origin"] for t in confirmed], [t["date_origin"] for t in original])
        self.assertEqual([t["evidence_recheck"]["dates"] for t in confirmed], ["unchanged", "unchanged"])
        self.link(old, None)
        self.link(old, 21)
        a, b = targets()
        self.assertEqual([a, b], targets())
        self.assertEqual(a["date_origin"], original[0]["date_origin"])
        self.assertEqual(a["evidence_recheck"]["dates"], "changed")
        self.assertIn("previous_delivery_changed", a["recheck_points"])
        self.assertEqual(b["evidence_recheck"], confirmed[1]["evidence_recheck"])
        self.assertNotIn("previous_delivery_changed", b["recheck_points"])

    def test_relinking_the_same_breakdown_requires_review_only_for_the_adopted_use(self):
        w = self.w
        old, body, saved = w.registered()
        self.assertIsNone(self.review(saved))
        doc, = w.db.execute("SELECT read_source_id,version FROM pharmacy_dispensing_sources "
                            "WHERE patient_id=? AND state='linked'", (w.pid,))
        pending = self.unlink(doc)
        self.reconcile(action="link", read_source_id=pending["read_source_id"], expected_version=pending["version"],
                       prescription_id=old["prescription_id"], prescription_version=old["version"],
                       pairs=[dict(source_position=n, prescription_position=n) for n in (1, 2)])
        w.replayed(body, saved)
        review = self.review(saved)
        self.assertEqual((review["positions"], review["dispensing_positions"]), ([1], [1]))
        w.refused(Conflict, "version_conflict", lambda: w.confirm(saved))
        w.assert_one_use()

    def test_missing_proof_for_an_automatic_start_cannot_be_confirmed_as_manual(self):
        w, old = self.w, self.previous()
        saved = w.send(w.request(old))

        def incomplete(raw):
            audit = loads_dict(raw)
            self.assertEqual(audit["carryover"]["version"], old["version"])
            del audit["carryover"]["targets"][0]["proofs"]
            return audit

        with patch("pharmacy_carryover_registration.loads_dict", incomplete):
            w.refused(Conflict, "version_conflict", lambda: w.confirm(saved))
        self.assertEqual(w.confirm(saved)["version"], 2)

    def test_cancelled_use_no_longer_explains_the_reduced_delivery(self):
        w = self.w
        old, body, saved = w.registered()
        item, = w.db.execute("SELECT item_key,version FROM pharmacy_residual_items WHERE patient_id=?", (w.pid,))
        w.write("residual.cancel-use", item_key=item["item_key"], expected_version=item["version"],
                prescription=old["prescription_id"], reason="合成の取消")
        w.replayed(body, saved)
        w.refused(Conflict, "version_conflict", lambda: w.confirm(saved))
        review = self.review(saved)
        self.assertEqual((review["positions"], review["dispensing_positions"]), ([1], [1]))

    def test_actual_prescription_shortening_uses_two_independent_end_dates(self):
        w = self.w
        lines = w.drugs(started_on="2026-12-04", ended_on="2026-12-31")
        lines[0].update(days=21, ended_on="2026-12-24")
        old = w.create(w.values("2026-12-04", lines), confirm_periods=True)
        self.link(old, 21)
        rows = self.read_periods(w.drugs(), issued="2026-12-23")
        self.assertEqual([row["auto_started_on"] for row in rows], ["2026-12-25", "2027-01-01"])

    def test_conflict_does_not_undo_packing_or_a_hand_entered_start(self):
        w = self.w
        values = w.values("2026-12-04", w.drugs(started_on="2026-12-04", ended_on="2026-12-31"))
        values["prep_groups"] = [dict(group_no=1, kind="one_pack", positions=[1, 2], timings=[])]
        old = w.create(values, confirm_periods=True)
        self.link(old, None)
        self.link(old, 21)
        draft = w.drugs()
        draft[0].update(started_on="2027-01-01", ended_on="2027-01-28")
        a, b = self.read_periods(draft)
        self.assertEqual((a["existing_started_on"], a["auto_started_on"]), ("2027-01-01", None))
        self.assertIn("delivery_conflict", a["reasons"])
        self.assertEqual(b["auto_started_on"], "2027-01-01")
        for row in (a, b):
            self.assertEqual([(p["previous"], p["eligible"]) for p in row["packing"]], [(["one_pack"], True)])

    def test_manual_continuation_and_regular_copy_agree_with_copying_all_rows(self):
        w, old = self.w, self.previous()
        self.link(old, None)
        self.link(old, 21)
        day = "2027-01-01"
        source, = w.read(part="previous-regular", issued_on=day)["items"]
        regular = w.start_body(old)
        regular["values"]["regular_copy"] = dict(on=day, through=day, issued_on=day, revision=source["revision"],
                                                 positions=[1, 2])
        previous = {key: old[key] for key in ("prescription_id", "version")}
        manual = dict(values=w.values(day, w.drugs()), expected_patient_version=1,
                      read_carryover=dict(entry_route="manual", previous=previous, preview=True, protected={}),
                      period_origins=[dict(origin="unknown_draft") for _ in range(2)],
                      period_context=dict(generation=1, auto_used=False))
        for body in (manual, regular, w.start_body(old)):
            plan = w.write("prescription.preview", regular_starts=True, **body)["regular_starts"]
            self.assertEqual(w.adopted(plan), [2])
            self.assertIn("delivery_conflict", plan["lines"][0]["reasons"])

    def test_merged_source_does_not_move_the_date_of_a_stopped_or_retimed_row(self):
        w = self.w
        alias = w.create(w.values("2026-11-01", [_drug("C")], institution="合成旧院"))
        # 前回は朝と昼を別々に服用。昼だけを夕へ移し、朝の中止とは区別する。
        old = w.create(w.values("2026-12-04", [
            _drug("A", 1, started_on="2026-12-04"), _drug("A", 2, amount="2", slots=("noon",), started_on="2026-12-11"),
            _drug("B", 3, started_on="2026-12-04")]), confirm_periods=True)
        sources.merge(w.db, alias["source_id"], old["source_id"], "合成統合", expected_version=1, actor=w.actor)
        draft = [_drug("B", 1), _drug("A", 2, amount="2", slots=("evening",)), _drug("A", 3)]
        before = self.read_periods(draft, institution=alias["institution"])
        self.assertEqual([row["auto_started_on"] for row in before], ["2027-01-01", None, "2027-01-01"])
        self.assertTrue(before[1]["reasons"])
        self.assertEqual(before[2]["basis"]["previous_position"], 1)
        w.stop(old)
        after = self.read_periods(draft, institution=alias["institution"])
        self.assertEqual([row["auto_started_on"] for row in after], ["2027-01-01", None, None])
        self.assertIn("stop", after[2]["reasons"])

    def test_late_conflict_stops_creation_and_combined_registration_without_partial_writes(self):
        w, old = self.w, self.previous()
        body = w.request(old)
        read, pairs = self.scan(28, "R090101")
        pending = self.reconcile(action="hold", read_id=read)
        combined = {k: v for k, v in body.items() if k not in ("expected_digest", "request_key")}
        combined["dispensing_link"] = dict(read_source_id=pending["read_source_id"],
                                          expected_version=pending["version"], pairs=pairs)
        shown = w.write("prescription.preview", **combined)
        combined.update(expected_digest=shown["digest"], request_key=w.key())
        missing, short = self.link(old, None), self.link(old, 21)
        for request in (body, combined):
            w.refused(InvalidFields, "invalid_fields", lambda: w.send(request), fields=["carryover"])
        self.unlink(missing)
        self.unlink(short)
        # 根拠を取り直した後、期間確定と手帳への関連付けの直後に失敗しても全表が元に戻る。
        current = {k: v for k, v in combined.items() if k not in ("expected_digest", "request_key")}
        current["confirm_periods"] = True
        checked = w.write("prescription.preview", **current)
        current.update(expected_digest=checked["digest"], request_key=w.key())
        original = dispensing.link_combined_tx

        def interrupt(*args):
            original(*args)
            raise Conflict("version_conflict")

        with patch.object(dispensing, "link_combined_tx", interrupt):
            w.refused(Conflict, "version_conflict", lambda: w.send(current))
        done = w.send(current)
        w.replayed(current, done)
        self.assertEqual((done["version"], done["period_confirmed_by"]), (2, w.actor))
        row, = w.db.execute("SELECT prescription_id,prescription_version FROM pharmacy_dispensing_source_versions "
                            "WHERE read_source_id=? AND state='linked'", (pending["read_source_id"],))
        self.assertEqual(tuple(row), (done["prescription_id"], 2))
        created, confirmed = [loads_dict(row[0]) for row in w.db.execute(
            "SELECT after_json FROM audit_events WHERE entity_id=? "
            "AND kind IN ('pharmacy.prescription.create','pharmacy.prescription.confirm-periods') ORDER BY event_id",
            (done["prescription_id"],))]
        self.assertEqual((created["version"], confirmed["version"]), (1, done["version"]))
        self.assertEqual(created["carryover"]["version"], old["version"])
        self.assertEqual([item["origin"] for item in created["period_origins"]], ["auto", "auto"])
        self.assertEqual(confirmed["lines"], done["lines"])
        self.assertEqual(w.db.execute("SELECT COUNT(*) FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                                      (done["prescription_id"],)).fetchone()[0], 1)

    def test_cancelled_copy_source_is_not_replaced_silently_with_a_corrected_prescription(self):
        w, old = self.w, self.previous()
        stale = w.request(old)
        prescriptions.void(w.db, old["prescription_id"], "entry_error", "合成の訂正",
                           actor=w.actor, expected_version=old["version"])
        corrected = self.previous()
        w.refused(Conflict, "version_conflict", lambda: w.send(stale))
        latest = w.request(corrected)
        self.assertEqual(latest["carryover"]["prescription_id"], corrected["prescription_id"])
        self.assertNotEqual(latest["carryover"]["prescription_id"], old["prescription_id"])

    def test_clerk_registration_keeps_b_and_rechecks_only_a_with_the_latest_evidence(self):
        w, old = self.w, self.previous()
        pharmacist = w.actor
        w.actor = kit.staff(w.db, pharmacist, name="合成事務")["staff_id"]
        body = w.request(old)
        record = w.send(body)
        self.assertIsNone(record["period_confirmed_at"])
        w.replayed(body, record)
        w.actor = pharmacist
        self.link(old, None)
        before = self.review(record)
        self.link(old, 21)
        w.refused(Conflict, "version_conflict", lambda: w.confirm(record))
        request = dict(id=record["prescription_id"], expected_version=record["version"],
                       carryover_review_digest=before["digest"])
        w.refused(Conflict, "version_conflict", lambda: w.write("prescription.confirm-periods", **request))
        review = self.review(record)
        self.assertEqual((review["positions"], review["dispensing_positions"]), ([1], [1]))
        request["carryover_review_digest"] = review["digest"]
        done = w.write("prescription.confirm-periods", **request)["record"]
        self.assertEqual((done["version"], done["period_confirmed_by"]), (2, pharmacist))
        self.assertEqual(done["lines"], record["lines"])
        self.assertEqual(w.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)

    def test_department_correction_does_not_detach_the_review_from_the_adopted_source(self):
        w, old = self.w, self.previous()
        saved = w.send(w.request(old))
        edited = self.edit(saved, department="合成別科")
        previous = self.review(edited)
        self.assertEqual(previous["positions"], [1, 2])
        self.link(old, None)
        latest = self.review(edited)
        self.assertEqual(latest["dispensing_positions"], [1])
        self.assertNotEqual(previous["digest"], latest["digest"])
        request = dict(id=edited["prescription_id"], expected_version=edited["version"])
        w.refused(Conflict, "version_conflict", lambda: w.write(
            "prescription.confirm-periods", **request, carryover_review_digest=previous["digest"]))
        done = w.write("prescription.confirm-periods", **request, carryover_review_digest=latest["digest"])["record"]
        self.assertEqual(done["version"], edited["version"] + 1)
        self.assertEqual(done["lines"], edited["lines"])

    def adopt_a(self, old, *, copy=True):
        w = self.w
        body = w.request(old)
        for key in ("request_key", "expected_digest"):
            del body[key]
        if not copy:
            del body["values"]["copied_from"], body["expected_source_version"], body["expected_previous_key"]
        body["period_origins"][1] = {"origin": "manual"}
        body["carryover"]["targets"].pop(1)
        shown = w.write("prescription.preview", **body)
        body.update(expected_period_digest=shown["period_review"]["digest"], expected_digest=shown["digest"],
                    request_key=w.key())
        return w.send(body)

    def test_missing_delivery_follows_a_to_its_new_source_row_after_department_correction(self):
        w, old = self.w, self.previous()
        edited = self.edit(self.adopt_a(old), department="合成別科")
        a, b = w.drugs(started_on="2026-12-04", ended_on="2026-12-31")
        reordered = self.edit(old, lines=[dict(b, rp_no=1), dict(a, rp_no=2)], prep_groups=[], mixes=[])
        previous = self.review(edited)
        self.assertEqual(previous["positions"], [1])
        self.assertNotIn("dispensing_positions", previous)
        read, pairs = self.scan(None)
        for pair in pairs:
            pair["prescription_position"] = 3 - pair["prescription_position"]
        self.reconcile(action="link", read_id=read, pairs=pairs, prescription_id=old["prescription_id"],
                       prescription_version=reordered["version"])
        latest = self.review(edited)
        self.assertEqual(latest["dispensing_positions"], [1])
        self.assertNotEqual(previous["digest"], latest["digest"])
        request = dict(id=edited["prescription_id"], expected_version=edited["version"])
        w.refused(Conflict, "version_conflict", lambda: w.write(
            "prescription.confirm-periods", **request, carryover_review_digest=previous["digest"]))
        done = w.write("prescription.confirm-periods", **request, carryover_review_digest=latest["digest"])["record"]
        self.assertEqual(done["lines"], edited["lines"])

    def test_ambiguous_source_rows_prevent_even_an_explicit_review(self):
        w, old = self.w, self.previous()
        saved = self.adopt_a(old)
        a, _ = w.drugs(started_on="2026-12-04", ended_on="2026-12-31")
        self.edit(old, lines=[a, dict(a, rp_no=2)], prep_groups=[], mixes=[])
        w.refused(Conflict, "version_conflict", lambda: self.review(saved))
        w.refused(Conflict, "version_conflict", lambda: w.confirm(saved))

    def test_legacy_adoption_uses_the_version_at_registration_and_requires_unique_history(self):
        # 複製元の版を指定せず、手入力の処方に前回の開始日案だけを採用する。
        self.check_legacy_adoption(copy=False)

    def test_legacy_copy_requires_review_when_a_source_memo_advances_the_edition(self):
        self.check_legacy_adoption(copy=True)

    def check_legacy_adoption(self, *, copy):
        w, old = self.w, self.previous()
        saved = self.adopt_a(old, copy=copy)
        self.assertIsNone(self.review(saved))
        self.edit(old, note="合成メモ")

        def legacy(raw):
            audit = loads_dict(raw)
            del audit["carryover"]["version"]
            return audit

        with patch("pharmacy_carryover_registration.loads_dict", legacy):
            if copy:
                self.assertEqual(self.review(saved)["positions"], [1])
                w.refused(Conflict, "version_conflict", lambda: w.confirm(saved))
            else:
                self.assertIsNone(self.review(saved))
            with patch("pharmacy_carryover_registration.archived_prescriptions", return_value={}):
                w.refused(Conflict, "version_conflict", lambda: self.review(saved))
                w.refused(Conflict, "version_conflict", lambda: w.confirm(saved))

    def test_same_day_manual_reentry_drops_a_even_if_the_book_changes_after_preview(self):
        w, old = self.w, self.previous()
        body = w.request(old)
        for key in ("request_key", "expected_digest"):
            del body[key]
        body["period_origins"][0] = {"origin": "manual_retype_auto"}
        for origin in ("manual_retype_auto", "batch_reference", "unknown_draft"):
            body["period_origins"][0]["origin"] = origin
            with self.subTest(origin=origin), self.assertRaises(InvalidFields) as caught:
                w.write("prescription.preview", **body)
            self.assertEqual(caught.exception.fields, ["period_origins"])
        body["period_origins"][0]["origin"] = "manual_retype_auto"
        body["carryover"]["targets"].pop(0)
        shown = w.write("prescription.preview", **body)
        self.assertFalse(shown["period_review"]["initial_checked"])
        body.update(expected_period_digest=shown["period_review"]["digest"], expected_digest=shown["digest"],
                    request_key=w.key())
        self.link(old, None)
        self.link(old, 21)
        saved = w.send(body)
        w.replayed(body, saved)
        self.assertIsNone(self.review(saved))
        self.assertEqual(w.confirm(saved)["version"], 2)
