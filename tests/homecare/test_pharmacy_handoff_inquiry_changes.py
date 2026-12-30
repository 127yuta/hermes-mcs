"""#1791 照会の進行と取下げを、着手前と版固定後の訂正をまたいで指図の引継ぎから読む。すべて合成。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import homecare_api
import homecare_testkit as kit
import local_chat_homecare as http
from test_pharmacy_medication_changes import _drug, _world

FREE_TEXT = ("合成照会の本文", "合成回答の本文", "合成反映範囲", "合成取下げの理由", "合成提案の理由")


class HandoffInquiryChanges(TestCase):
    def test_correction_before_start_follows_current(self):
        self.follow(started=False)

    def test_correction_after_start_keeps_the_fixed_edition(self):
        self.follow(started=True)

    def follow(self, *, started):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        body = self.w.request(self.w.values("2026-12-01", [_drug("A"), _drug("B", 2)]))
        self.rx = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        self.order_id, = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders").fetchone()

        kept, withdrawn, unsent = (self.draft() for _ in range(3))
        kept, withdrawn = (self.send(item) for item in (kept, withdrawn))
        self.step("withdraw", unsent, reason="合成取下げの理由")
        both = (kept["inquiry_id"], withdrawn["inquiry_id"])
        if started:
            order = self.read("dispensing.order", {"id": self.order_id})["record"]
            self.w.write("dispensing.step", {"id": self.order_id, "expected_version": order["version"],
                                             "step": order["step"], "action": "start"})

        # 未回答。送信前に取り下げた照会は、差分にも確認先にも出ない。
        view = self.view()
        self.assert_inquiries(view, both, ("unanswered", "unanswered"), ("2026-12-02", "2026-12-02"), (1, 1))

        work = self.work()
        kept, withdrawn = (self.step("answer", item, answered_at="2026-12-03T11:00", answer="合成回答の本文",
                                     answer_source="合成医") for item in (kept, withdrawn))
        self.assert_inquiries(self.view(), both, ("answered_pending_decision",) * 2, ("2026-12-03",) * 2, (1, 1))
        self.step("withdraw", withdrawn, reason="合成取下げの理由")
        self.assert_inquiries(self.view(), both, ("answered_pending_decision", "withdrawn"),
                              ("2026-12-03",) * 2, (1, 1))
        self.assertEqual(self.work(), work)  # 回答と取下げは指図と工程を動かさない。

        old_query = self.query()
        lines = [_drug("A", days=21), _drug("B", 2)]
        self.rx = self.w.update(self.rx, lines=lines, prep_groups=[], mixes=[])
        self.assertEqual(self.rx["version"], 2)
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.read("dispensing.order", old_query)
        self.step("resolve", kept, status="partial", reflected_prescription_id=self.rx["prescription_id"],
                  prescription_version=2, reflected_scope="合成反映範囲")

        view = self.view()
        self.assert_inquiries(view, both, ("partially_reflected", "withdrawn"), ("2026-12-03",) * 2, (2, 1))
        diff = view["diff"]
        versions = diff["versions"]
        self.assertEqual((versions["registered"]["prescription_version"],
                          versions["current"]["prescription_version"]), (1, 2))
        fixed = versions["work_started"]
        if started:
            self.assertEqual((fixed["locked"], fixed["content_version"]), (True, 1))
            self.assertNotEqual(fixed["content_digest"], versions["current"]["digest"])
            self.assertEqual((diff["transition_mode"], diff["rework_required"], diff["action_required"]),
                             ("post_start_substantive_change", True, "remand_or_restart"))
        else:
            self.assertEqual((fixed["locked"], fixed["content_version"]), (False, None))
            self.assertEqual((diff["transition_mode"], diff["rework_required"], diff["action_required"]),
                             ("pre_start_follow_current", False, None))

        # 訂正後も同じ指図を開く。事務には状態だけを返し、照会の有無や本文を足さない。
        lookup = self.read("prescriptions", dict(part="dispensing-handoff", id=self.rx["prescription_id"],
                                                 version=2, patient=self.w.pid), staff=self.clerk)["handoff"]
        self.assertEqual((lookup["state"], lookup["create_new"], lookup["target"]["order_id"]),
                         ("resolved", False, self.order_id))
        general = self.read("dispensing.order", self.query(), staff=self.clerk)["handoff"]
        self.assertEqual(set(general), {"role", "has_order", "order"})
        self.assertEqual(general["role"], "general")
        shown = json.dumps([lookup, general], ensure_ascii=False)
        for text in FREE_TEXT:
            self.assertNotIn(text, shown)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_inquiries").fetchone()[0], 3)

    def draft(self):
        values = dict(patient_id=self.w.pid, prescription_id=self.rx["prescription_id"], kind="inquiry",
                      category="other", target_drug="合成薬A", content="合成照会の本文",
                      rationale="合成提案の理由", to_whom="合成医", channel="phone")
        return self.w.write("inquiry.save", {"values": values})["record"]

    def step(self, op, item, **fields):
        body = dict(id=item["inquiry_id"], expected_version=item["version"], **fields)
        return self.w.write("inquiry." + op, body)["record"]

    def send(self, item):
        return self.step("send", item, sent_at="2026-12-02T10:00", prescription_version=1)

    def read(self, route, params, *, staff=None):
        """HTTP の引数解析を通して読み、読取りが何も書かないことを毎回確かめる。"""
        route = "pharmacy/" + route
        session = dict(auth_method="session", resident=True, staff_id=staff or self.w.actor)
        before = self.db.total_changes
        try:
            return homecare_api.read(self.db, route, http._read_params(route, urlencode(params)),
                                     registry=kit.REGISTRY, actor_context=session, allowed=None)
        finally:
            self.assertEqual(self.db.total_changes, before)

    def query(self):
        version, = self.db.execute("SELECT version FROM pharmacy_dispensing_orders").fetchone()
        return dict(part="handoff", id=self.order_id, version=version, patient=self.w.pid,
                    prescription=self.rx["prescription_id"], prescription_version=self.rx["version"])

    def view(self):
        view = self.read("dispensing.order", self.query())["handoff"]
        self.assertEqual(view["role"], "pharmacist")
        return view

    def work(self):
        return [[tuple(row) for row in self.db.execute(f"SELECT * FROM pharmacy_dispensing_{name} ORDER BY 1")]
                for name in ("orders", "events")]

    def assert_inquiries(self, view, ids, statuses, days, versions):
        rows = sorted((row["inquiry_id"], row["status_kind"]) for row in view["diff"]["inquiries"])
        self.assertEqual(rows, sorted(zip(ids, statuses)))
        links = sorted((link["inquiry_id"], link["dated_on"], link["target"]["prescriptionVersion"],
                        link["destination"], link["line"])
                       for link in view["links"] if link["kind"] == "inquiry")
        self.assertEqual(links, sorted((ident, day, version, "inquiry", None)
                                       for ident, day, version in zip(ids, days, versions)))
