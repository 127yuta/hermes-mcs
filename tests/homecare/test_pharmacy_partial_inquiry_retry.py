"""#1735 一部反映の照会を持つ前回Doを、登録の再送と次の回まで追う。すべて架空の患者と一時DB。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _drug, _World, _world

A_NEXT = ("2026-12-22", "2027-01-11")  # 21日に訂正した前回の終了翌日から21日
B_NEXT = ("2026-12-08", "2026-12-14")
TABLES = ("pharmacy_prescriptions", "pharmacy_dispensing_orders", "pharmacy_inquiries", "audit_events",
          "write_requests")


def _lines(*periods):
    drugs = [_drug("A", 1, days=21), _drug("B", 2, days=7)]
    for drug, period in zip(drugs, periods):
        if period:
            drug.update(started_on=period[0], ended_on=period[1])
    return drugs


class PartialInquiryRetry(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.db = self.enterContext(closing(kit.connect(self.path)))
        self.w = self.enterContext(_world(self.db))

    def state(self):
        return self.db.total_changes, [self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES]

    def confirm(self, w, rx):
        return w.write("prescription.confirm-periods",
                       {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def source_key(self, rx):
        source, = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                                  (rx["prescription_id"],)).fetchone()
        return f"source:{source}"

    def previous_do(self, w, source, day, **extra):
        return {"values": w.values(day, _lines(), copied_from=source["prescription_id"]),
                "expected_source_version": source["version"], "expected_previous_key": self.source_key(source),
                **extra}

    def inquiry_outcome(self, w, status):
        """確定済みの前回A・Bに、Aの照会と回答の訂正、処方の訂正と確定、結果の確定を順に行う。"""
        old = w.create("2026-12-01", [_drug(key, rp, days=7, started_on="2026-12-01", ended_on="2026-12-07")
                                      for rp, key in ((1, "A"), (2, "B"))])
        old = self.confirm(w, old)

        def step(op, row, **body):
            return w.write("inquiry." + op, {"id": row["inquiry_id"], "expected_version": row["version"],
                                             **body})["record"]

        row = w.write("inquiry.save", {"values": {
            "patient_id": w.pid, "prescription_id": old["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": "合成薬A", "content": "合成の照会", "rationale": "合成の残薬",
            "to_whom": "合成医", "channel": "phone"}})["record"]
        row = step("send", row, sent_at="2026-12-05T09:00")
        first = step("answer", row, answered_at="2026-12-05T10:00", answer="合成の回答 14日",
                     answer_source="合成医に電話で確認")
        correction = {"answered_at": "2026-12-05T11:00", "answer": "合成の訂正 21日",
                      "answer_source": "合成医に電話で確認"}
        before = self.state()
        with self.assertRaises(InvalidFields) as caught:
            step("answer", first, **correction)
        self.assertEqual((caught.exception.fields, self.state()), (["reason"], before))
        answered = step("answer", first, reason="合成の聞き違い", **correction)
        self.assertEqual((answered["status"], answered["answer"]), ("sent", "合成の訂正 21日"))

        lines = [_drug("A", 1, days=21, started_on="2026-12-01", ended_on="2026-12-21"),
                 _drug("B", 2, days=7, started_on="2026-12-01", ended_on="2026-12-07")]
        changed = w.update(old, lines=lines, prep_groups=[], mixes=[])
        self.assertIsNone(changed["period_confirmed_at"])
        current = self.confirm(w, changed)
        done = step("resolve", answered, status=status, reflected_prescription_id=current["prescription_id"],
                    prescription_version=current["version"], reflected_scope="合成薬Aのみ")
        self.assertEqual((done["status"], done["reflected_version"]), (status, current["version"]))
        return current

    def declared(self, w, carryover, origins):
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (w.pid,)).fetchone()
        return {"carryover": carryover, "period_origins": [{"origin": origin} for origin in origins],
                "period_context": {"generation": 1, "auto_used": True}, "expected_patient_version": version}

    def proposal(self, w, source, day):
        before = self.state()
        found = w.write("prescription.preview",
                        self.previous_do(w, source, day, regular_starts=True))["regular_starts"]
        self.assertEqual(self.state(), before)
        return found

    def register_request(self, w, source, periods, carryover, origins):
        extra = {"expected_source_version": source["version"], "expected_previous_key": self.source_key(source),
                 **self.declared(w, carryover, origins)}
        values = w.values("2026-12-08", _lines(*periods), copied_from=source["prescription_id"])
        review = w.write("prescription.preview", {"values": values, **extra})["period_review"]
        self.assertTrue(review["can_register"])
        return w.request(values, expected_period_digest=review["digest"], **extra)

    def starts(self, plan):
        return [(row["decision"], row["reasons"]) for row in plan["lines"]]

    def targets(self, plan):
        return [(t["target"]["number"], t["on"], t["through"]) for t in plan["carryover"]["targets"]]

    def test_partial_holds_only_that_drug_through_a_lost_response_and_the_next_rounds(self):
        current = self.inquiry_outcome(self.w, "partial")
        plan = self.proposal(self.w, current, "2026-12-08")
        self.assertEqual(self.starts(plan), [("reference_only", ["inquiry_pending"]), ("auto_initial", [])])
        self.assertEqual(self.targets(plan), [(2, *B_NEXT)])

        body = self.register_request(self.w, current, (None, B_NEXT), plan["carryover"], ("unknown_draft", "auto"))
        # Aの採用済みを足した要求は、確認も登録も引継ぎで拒否して何も書かない。
        forced = {**body, "values": {**body["values"], "lines": _lines(A_NEXT, B_NEXT)},
                  "carryover": {**plan["carryover"], "targets": [
                      {"target": {"scope": "line", "number": 1}, "source": {"scope": "line", "number": 1},
                       "on": A_NEXT[0], "through": A_NEXT[1], "fields": ["started_on", "ended_on"], "manual": []},
                      *plan["carryover"]["targets"]]},
                  "period_origins": [{"origin": "auto"}, {"origin": "auto"}]}
        preview = {k: v for k, v in forced.items()
                   if k not in ("request_key", "expected_digest", "expected_period_digest")}
        before = self.state()
        for op, request in (("preview", preview), ("create", forced)):
            with self.subTest(op), self.assertRaises(InvalidFields) as caught:
                self.w.write("prescription." + op, request)
            self.assertEqual((caught.exception.fields, self.state()), (["carryover"], before))

        # 別の接続で保存まで終え、応答は受け取らなかったことにする。
        with closing(kit.connect(self.path)) as other:
            _World(other, staff_and_patient=(self.w.actor, self.w.pid)).write("prescription.create", body)
        saved = self.state()
        record = self.w.write("prescription.create", body)["record"]
        self.assertEqual(self.w.write("prescription.create", body)["record"], record)
        self.assertEqual(self.state(), saved)
        self.assertEqual(saved[1][0], 2)
        self.assertIsNone(record["period_confirmed_at"])

        shown, = [r for r in self.w.read()["items"] if r["prescription_id"] == record["prescription_id"]]
        self.assertEqual((shown["version"], shown["period_confirmed_at"]), (record["version"], None))
        self.assertEqual([(row.get("days"), row.get("started_on"), row.get("ended_on")) for row in shown["lines"]],
                         [(21, None, None), (7, *B_NEXT)])

        # 未確定の登録を前回にすると自動では入れず、Bだけが開始日を選ぶ候補になる。
        plan = self.proposal(self.w, record, "2026-12-15")
        self.assertIsNone(plan["carryover"])
        self.assertEqual([row["decision"] for row in plan["lines"]], ["reference_only"] * 2)
        unconfirmed = plan["unconfirmed"]
        self.assertEqual([rp["positions"] for rp in unconfirmed["eligible_rps"]], [[2]])
        self.assertEqual([rp["positions"] for rp in unconfirmed["excluded_rps"]], [[1]])
        self.assertEqual(unconfirmed["preselected_rp_nos"], [])
        before = self.state()
        with self.assertRaises(InvalidFields) as caught:
            self.confirm(self.w, record)
        self.assertEqual((caught.exception.fields, self.state()), (["lines.1.started_on"], before))

        # Aの期間を手で入れて確定した次の回では、前の回の照会による保留は続かない。
        full = self.w.update(prescriptions.prescription(self.db, record["prescription_id"]),
                             lines=_lines(A_NEXT, B_NEXT), prep_groups=[], mixes=[])
        plan = self.proposal(self.w, self.confirm(self.w, full), "2026-12-15")
        self.assertEqual(self.starts(plan), [("auto_initial", [])] * 2)
        self.assertEqual(self.targets(plan), [(1, "2027-01-12", "2027-02-01"), (2, "2026-12-15", "2026-12-21")])

        # 同じDBの別患者。反映済みなら、拒否した形と同じA・Bの採用を登録できる。
        pid = kit.patient(self.db, self.w.actor, name="合成 対照")["patient_id"]
        control = _World(self.db, staff_and_patient=(self.w.actor, pid))
        control.serial = 100
        current = self.inquiry_outcome(control, "reflected")
        plan = self.proposal(control, current, "2026-12-08")
        self.assertEqual(self.starts(plan), [("auto_initial", [])] * 2)
        self.assertEqual(self.targets(plan), [(1, *A_NEXT), (2, *B_NEXT)])
        body = self.register_request(control, current, (A_NEXT, B_NEXT), plan["carryover"], ("auto", "auto"))
        record = control.write("prescription.create", body)["record"]
        self.assertEqual([(row["started_on"], row["ended_on"]) for row in record["lines"]], [A_NEXT, B_NEXT])
        self.assertIsNone(record["period_confirmed_at"])
