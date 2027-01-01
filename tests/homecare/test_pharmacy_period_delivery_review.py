"""#1749・#1858・#1863 前回の手帳が遅れて届く場合の期間の由来。合成台帳と合成手帳だけを使う。"""
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
from mcs_util import loads_dict
from techo_testkit import encode, example, oral_rp
import test_pharmacy_evidence_retry as retry


class PeriodDeliveryReview(TestCase):
    def setUp(self):
        self.w = retry.EvidenceRetry()
        self.addCleanup(self.w.doCleanups)
        self.w.setUp()

    def previous(self):
        w = self.w
        return w.create(w.values("2026-12-04", w.drugs(started_on="2026-12-04", ended_on="2026-12-31")),
                        confirm_periods=True)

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
        self.link(old, None)
        self.link(old, 21)
        for request in (body, combined):
            w.refused(InvalidFields, "invalid_fields", lambda: w.send(request), fields=["carryover"])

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
