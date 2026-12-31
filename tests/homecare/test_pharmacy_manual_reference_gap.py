"""#1735 A04 手入力の「定期（前回の続き）」で、処方日が遅れた日数を参考表示する。すべて架空の患者と一時DB。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_carryover_registration as registration
from test_pharmacy_medication_changes import _drug, _world

PREVIOUS_START, PREVIOUS_END, NEXT, ISSUED = "2026-12-07", "2027-01-03", "2027-01-04", "2027-01-07"


class ManualReferenceGap(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.old = self.previous()

    def previous(self, *, confirm=True):
        rx = self.w.create(PREVIOUS_START, [_drug(key, days=28, started_on=PREVIOUS_START, ended_on=PREVIOUS_END)
                                            for key in "AB"])
        if not confirm:
            return rx
        return self.w.write("prescription.confirm-periods",
                            {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def body(self, *, issued=ISSUED, lines=None, **extra):
        lines = lines or [_drug(key, days=28) for key in "AB"]
        request = {"entry_route": "manual", "preview": True,
                   "previous": {"prescription_id": self.old["prescription_id"], "version": self.old["version"]}}
        return {"values": self.w.values(issued, lines), "read_carryover": request, "regular_starts": True, **extra}

    def preview(self, body):
        return self.w.write("prescription.preview", body)

    def assert_no_gap(self, shown):
        self.assertTrue(shown["lines"])
        for row in shown["lines"]:
            self.assertNotIn("before_issued_diff", row)
            self.assertNotIn("start_choices", row)

    def test_late_manual_entry_shows_only_the_day_difference(self):
        body = self.body()
        plain = self.preview({k: v for k, v in body.items() if k != "regular_starts"})
        changes = self.db.total_changes
        result = self.preview(body)
        shown = result.pop("regular_starts")
        self.assertEqual(result, plain)
        self.assertEqual(self.db.total_changes, changes)
        self.assertIsNone(shown["carryover"])
        self.assertNotIn("unconfirmed", shown)
        self.assertEqual(shown["lines"], [
            {"position": n, "rp_no": 1, "decision": "reference_only", "reasons": ["issued_on_after_next_day", "period_conflict", "shared_period"],
             "reference_started_on": NEXT, "previous_ended_on": PREVIOUS_END, "before_issued_diff": 3}
            for n in (1, 2)])

    def test_screen_shaped_request_keeps_the_difference(self):
        # 画面は全行の由来、期間の文脈、患者の版、包装の保護も一緒に送る。
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        body = self.body(period_origins=[{"origin": "unknown_draft"}] * 2,
                         period_context={"generation": 1, "auto_used": False}, expected_patient_version=version)
        body["read_carryover"]["protected"] = {}
        rows = self.preview(body)["regular_starts"]["lines"]
        self.assertEqual([(row["before_issued_diff"], row["reference_started_on"]) for row in rows], [(3, NEXT)] * 2)
        self.assertFalse(any("start_choices" in row or "paper_source_check_required" in row for row in rows))

    def test_no_difference_when_issued_on_the_next_day(self):
        shown = self.preview(self.body(issued=NEXT))["regular_starts"]
        self.assert_no_gap(shown)
        self.assertIsNotNone(shown["carryover"])

    def test_entered_cleared_and_hand_edited_periods_stay_without_a_difference(self):
        entered = [_drug(key, days=28, started_on=ISSUED, ended_on="2027-02-03") for key in "AB"]
        self.assert_no_gap(self.preview(self.body(lines=entered))["regular_starts"])
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        for origin in ("cleared", "manual"):
            with self.subTest(origin=origin):
                body = self.body(period_origins=[{"origin": origin}, {"origin": "unknown_draft"}],
                                 period_context={"generation": 1, "auto_used": False},
                                 expected_patient_version=version)
                self.assert_no_gap(self.preview(body)["regular_starts"])

    def test_end_date_alone_also_holds_the_difference(self):
        lines = [_drug(key, days=28, ended_on="2027-02-03") for key in "AB"]
        self.assert_no_gap(self.preview(self.body(lines=lines))["regular_starts"])

    def test_a_row_without_a_previous_line_holds_the_whole_rp(self):
        lines = [_drug(key, days=28) for key in "ABC"]
        self.assert_no_gap(self.preview(self.body(lines=lines))["regular_starts"])

    def test_unconfirmed_previous_period_has_no_difference(self):
        # 同じ日の確定済み処方があると別の理由でも保留になるため、別の患者に未確定の1件だけを作る。
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        self.old = self.previous(confirm=False)
        self.assertIsNone(self.old["period_confirmed_at"])
        shown = self.preview(self.body())["regular_starts"]
        self.assert_no_gap(shown)
        self.assertNotIn("unconfirmed", shown)
        for row in shown["lines"]:
            self.assertIn("period_unconfirmed", row["reasons"])
            self.assertNotIn("multiple_papers", row["reasons"])

    def test_paper_previous_has_no_difference(self):
        source = registration._source
        with patch.object(registration, "_source", side_effect=lambda db, key: {**source(db, key), "read_source_kind": "rx"}):
            self.assert_no_gap(self.preview(self.body())["regular_starts"])

    def test_another_previous_edition_has_no_difference(self):
        read = registration.continuation.read

        def different(*args, **kwargs):
            plan = read(*args, **kwargs)
            plan["lines"][0]["basis"]["previous_version"] += 1
            return plan

        with patch.object(registration.continuation, "read", side_effect=different):
            self.assert_no_gap(self.preview(self.body())["regular_starts"])

    def test_checked_read_entry_gains_no_difference(self):
        start_preview = registration.start_preview
        read = {"id": 1, "source_kind": "techo", "terms": {"row_ids": [1, 2]}}

        def as_read(db, body, draft, ctx, **kwargs):
            return start_preview(db, body, draft, ctx, **{**kwargs, "read": read})

        with patch.object(registration, "start_preview", side_effect=as_read):
            shown = self.preview(self.body())["regular_starts"]
        self.assertEqual([row["reference_started_on"] for row in shown["lines"]], [NEXT, NEXT])
        self.assert_no_gap(shown)
