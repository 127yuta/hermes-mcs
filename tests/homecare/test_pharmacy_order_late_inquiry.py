"""#1819 全て反映した照会の反映先が後で変わったとき、指図の引継ぎが解決済みにしないことを読む。すべて合成。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import test_pharmacy_handoff_inquiry_changes as handoff_case
from test_pharmacy_medication_changes import _drug, _world

UNRESOLVED = ("unanswered", "answered_pending_decision", "partially_reflected")


class LateInquiryChanges(TestCase):
    # クラスを直接 import すると既存の試験まで再実行されるため、ヘルパーだけを借りる。
    draft, step, send, read, query, view = (getattr(handoff_case.HandoffInquiryChanges, name) for name in
                                            ("draft", "step", "send", "read", "query", "view"))

    def test_corrected_same_prescription_is_not_resolved(self):
        self.check(other=False, change=self.correct)

    def test_corrected_other_prescription_is_not_resolved(self):
        self.check(other=True, change=self.correct)

    def test_voided_same_prescription_is_not_resolved(self):
        self.check(other=False, change=self.void)

    def test_voided_other_prescription_is_not_resolved(self):
        self.check(other=True, change=self.void)

    def test_confirmation_only_keeps_same_prescription_resolved(self):
        self.check(other=False, change=self.confirm)

    def test_confirmation_only_keeps_other_prescription_resolved(self):
        self.check(other=True, change=self.confirm)

    def correct(self, rx, key, days):
        lines = [_drug(key, days=days, started_on="2026-12-01", ended_on=f"2026-12-{days:02}")]
        return self.w.update(rx, lines=lines, prep_groups=[], mixes=[])

    def void(self, rx, *_):
        return self.w.write("prescription.void", {"id": rx["prescription_id"], "kind": "entry_error", "note": "",
                                                  "expected_version": rx["version"]})["record"]

    def confirm(self, rx, *_):
        return self.w.write("prescription.confirm-periods", {"id": rx["prescription_id"],
                                                             "expected_version": rx["version"]})["record"]

    def create(self, day, key):
        lines = [_drug(key, days=7, started_on="2026-12-01", ended_on="2026-12-07")]
        body = self.w.request(self.w.values(day, lines))
        return self.w.write("prescription.create", body, actor=self.clerk)["record"]

    def check(self, *, other, change):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.rx = self.create("2026-12-01", "A")
        self.order_id, = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders").fetchone()

        item = self.send(self.draft())
        item = self.step("answer", item, answered_at="2026-12-03T11:00", answer="合成回答の本文",
                         answer_source="合成医")
        key = "C" if other else "A"
        if other:
            reflected = self.create("2026-12-02", key)
        else:
            reflected = self.rx = self.correct(self.rx, key, 14)
        item = self.step("resolve", item, status="reflected", reflected_prescription_id=reflected["prescription_id"],
                         prescription_version=reflected["version"], reflected_scope="合成反映範囲")
        self.assert_inquiry(item, resolved=True)

        changed = change(reflected, key, 21)
        self.assertGreater(changed["version"], reflected["version"])
        if not other:
            self.rx = changed

        # 既存の照会一覧で、用意した状態が狙いどおりか確かめる。
        listed, = self.read_list()
        self.assertEqual(listed["content_changed"], change == self.correct)
        self.assertEqual(listed["reflected_voided_at"] is not None, change == self.void)

        self.assert_general()
        self.assert_inquiry(item, resolved=change == self.confirm)

    def read_list(self):
        before = self.db.total_changes
        items = homecare_api.read(self.db, "pharmacy/inquiries", {"patient": self.w.pid},
                                  registry=kit.REGISTRY, allowed=None)["items"]
        self.assertEqual(self.db.total_changes, before)
        return items

    def assert_inquiry(self, item, *, resolved):
        diff = self.view()["diff"]
        row, = (row for row in diff["inquiries"] if row["inquiry_id"] == item["inquiry_id"])
        if resolved:
            self.assertEqual((row["status_kind"], row["unresolved"]), ("resolved", False))
        else:
            self.assertIn(row["status_kind"], UNRESOLVED)
            self.assertIs(row["unresolved"], True)
            self.assertNotEqual(diff["review_status"], "no_review_needed")

    def assert_general(self):
        response = self.read("dispensing.order", self.query(), staff=self.clerk)
        self.assertEqual(set(response["handoff"]), {"role", "has_order", "order"})
        self.assertEqual(response["handoff"]["role"], "general")
        shown = json.dumps(response, ensure_ascii=False)
        for text in (*handoff_case.FREE_TEXT, "inquiry_id", "status_kind", "unresolved", "pharmacist_diff"):
            self.assertNotIn(text, shown)
