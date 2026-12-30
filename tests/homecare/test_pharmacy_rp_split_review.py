"""合成台帳で回答の確認から処方訂正の監査までを通す。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import homecare_api
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


class SplitReview(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = kit.connect(Path(folder.name) / "ledger.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        self.clerk = kit.staff(self.db, self.actor)["staff_id"]
        self.lines = [line("合成薬" + name, days=28, started_on="2026-12-01", ended_on="2026-12-28")
                      for name in "ABCD"]
        self.rx = self.create(self.patient)
        self.base = dict(id=self.rx["prescription_id"], expected_version=1)
        self.answer = self.inquiry(self.rx)
        self.spec = dict(inquiry_id=self.answer["inquiry_id"], expected_version=self.answer["version"],
                         days_by_line=[dict(position=2, days=21)])

    def create(self, patient, **extra):
        return prescriptions.create(self.db, dict(patient_id=patient, issued_on="2026-12-01",
                                                  lines=self.lines, **extra), actor=self.actor)

    def write(self, op, *, staff=None, session=True, **body):
        staff = staff or self.actor
        ctx = dict(staff_id=staff if session else None, auth_method="session" if session else "none", resident=session)
        if op != "prescription.preview":
            body.setdefault("actor", staff)
        return homecare_api.write(self.db, "pharmacy/" + op, body, registry=kit.REGISTRY,
                                  allowed=None, actor_context=ctx)

    def inquiry(self, rx, *, answer=True):
        values = dict(patient_id=rx["patient_id"], prescription_id=rx["prescription_id"], kind="proposal",
                      category="residual", target_drug="合成薬B", content="合成の照会", rationale="合成の理由",
                      to_whom="合成医", channel="phone")
        draft = self.write("inquiry.save", values=values)["record"]
        sent = self.write("inquiry.send", id=draft["inquiry_id"], expected_version=draft["version"],
                          sent_at="2026-12-01T08:00")["record"]
        return self.reply(sent) if answer else sent

    def reply(self, row, **fields):
        return self.write("inquiry.answer", staff=self.clerk, id=row["inquiry_id"], expected_version=row["version"],
                          answered_at="2026-12-01T09:00", answer="合成の回答。別の数字は14。", answer_source="合成医",
                          **fields)["record"]

    def preview(self, **spec):
        return self.write("prescription.preview", **self.base, rp_split_preview=self.spec | spec)["rp_split"]

    def prepared(self):
        result = self.preview()
        self.assertIsNone(result["error"])
        values = {k: result["plan"][k] for k in ("lines", "prep_groups", "mixes")}
        body = dict(self.base, values=values, rp_split=self.spec)
        return dict(body, expected_digest=self.write("prescription.preview", **body)["digest"])

    def test_only_selected_drug_moves_and_audit_maps_all_rows(self):
        before = self.db.total_changes
        body = self.prepared()
        self.assertEqual(self.db.total_changes, before)
        saved = self.write("prescription.update", **body)["record"]
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["lines"][:3], [self.rx["lines"][i] for i in (0, 2, 3)])
        self.assertEqual(saved["lines"][3], dict(self.rx["lines"][1], rp_no=2, days=21, ended_on=None))
        event, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update'")
        proof = json.loads(event[0])["rp_split"]
        self.assertEqual(proof["expected_version"], self.answer["version"])
        self.assertEqual([(t["old_rp"], t["old_line"], t["rp_no"], t["line_no"]) for t in proof["trace"]],
                         [(1, 1, 1, 1), (1, 2, 2, 4), (1, 3, 1, 2), (1, 4, 1, 3)])
        self.assertEqual(tuple(self.db.execute("SELECT status,version FROM pharmacy_inquiries").fetchone()),
                         ("sent", self.answer["version"]))
        self.assertEqual(self.preview()["error"], "version_conflict")
        self.base["expected_version"] = 2
        self.assertEqual(self.preview()["error"], "version_conflict")

    def test_changed_answer_including_digest_replay_writes_nothing(self):
        body = self.prepared()
        newer = self.reply(self.answer, reason="合成の訂正")
        before = self.db.total_changes
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.write("prescription.update", **body)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.update", **dict(body, rp_split=dict(self.spec, expected_version=newer["version"])))
        self.assertEqual(self.db.total_changes, before)

    def test_only_session_pharmacist_and_exact_correction(self):
        body = self.prepared()
        before = self.db.total_changes
        for auth in [dict(staff=self.clerk), dict(session=False), dict(actor=self.clerk)]:
            with self.assertRaises(ValueError):
                self.write("prescription.preview", **self.base, rp_split_preview=self.spec, **auth)
            with self.assertRaises(ValueError):
                self.write("prescription.update", **body, **auth)
        for change in ("drop", "swap", "days", "header", "digest", "omit"):
            altered = deepcopy(body)
            rows = altered["values"]["lines"]
            if change == "drop":
                rows.pop(1)
            elif change == "swap":
                rows[0], rows[1] = rows[1], rows[0]
            elif change == "days":
                rows[-1]["days"] = 20
            elif change == "header":
                altered["values"]["note"] = "合成の別編集"
            elif change == "digest":
                del altered["expected_digest"]
            else:
                del altered["rp_split"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.write("prescription.update", **altered)
        self.assertEqual(self.db.total_changes, before)

    def test_wrong_answer_and_invalid_targets(self):
        other = kit.patient(self.db, self.actor)["patient_id"]
        for row in [self.inquiry(self.create(other)), self.inquiry(self.create(self.patient)),
                    self.inquiry(self.rx, answer=False)]:
            self.assertEqual(self.preview(inquiry_id=row["inquiry_id"], expected_version=row["version"])["error"],
                             "version_conflict")
        for entries in [[], [(1, 21), (1, 20)], [(0, 1)], [(5, 1)], [(True, 1)], [(1, True)], [(1, 0)],
                        [(1, 28)], [(1, 29)], [(i, 21) for i in range(1, 5)]]:
            with self.subTest(entries=entries):
                self.assertIsNone(self.preview(days_by_line=[dict(position=p, days=d) for p, d in entries])["plan"])
        self.assertIsNone(self.preview(expected_version=True)["plan"])
        self.assertIsNone(self.preview(status="sent")["plan"])

    def test_mix_remains_intact(self):
        self.lines[0]["mix_no"] = self.lines[2]["mix_no"] = 1
        rx = self.create(self.patient, mixes=[dict(mix_no=1, rp_no=1, ratio_text="2:1")])
        self.base["id"] = rx["prescription_id"]
        self.spec["inquiry_id"] = self.inquiry(rx)["inquiry_id"]
        self.assertEqual(self.preview(days_by_line=[dict(position=1, days=21)])["error"], "mixes.1.rp_no")
        saved = self.write("prescription.update", **self.prepared())["record"]
        self.assertEqual(saved["mixes"], rx["mixes"])

    def test_existing_use_is_only_a_reference_even_after_reordering(self):
        body = self.prepared()
        drug = self.lines[1]
        values = {k: drug[k] for k in ("drug_name", "code_system", "drug_code")}
        item = self.write("residual.save", values=dict(values, patient_id=self.patient, quantity=14,
                                                       unit="錠", reuse=True))["record"]
        self.write("residual.use", item_key=item["item_key"], expected_version=item["version"],
                   prescription=self.base["id"], prescription_version=1, line_no=2, used_quantity=7)
        before = [tuple(row) for row in self.db.execute("SELECT * FROM pharmacy_residual_uses")]
        self.assertEqual(len(before), 1)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.update", **body)
        adjustment, = self.preview()["plan"]["adjustments"]
        self.assertEqual(adjustment["use_action"], "review_existing")
        self.assertEqual(adjustment["state"], "使用記録あり")
        self.assertEqual(adjustment["existing_uses"][0]["line_no"], 2)
        self.write("prescription.update", **self.prepared())
        self.assertEqual([tuple(row) for row in self.db.execute("SELECT * FROM pharmacy_residual_uses")], before)

    def test_void_withdrawal_and_create_cannot_apply_split(self):
        body = self.prepared()
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.create", values=dict(body["values"], patient_id=self.patient,
                                                           issued_on="2026-12-01"), rp_split=self.spec)
        self.write("inquiry.withdraw", id=self.answer["inquiry_id"], expected_version=self.answer["version"],
                   reason="合成の撤回")
        self.assertEqual(self.preview(expected_version=self.answer["version"] + 1)["error"], "version_conflict")
        self.spec["inquiry_id"] = self.inquiry(self.rx)["inquiry_id"]
        prescriptions.void(self.db, self.base["id"], "duplicate", "", expected_version=1, actor=self.actor)
        before = self.db.total_changes
        self.assertEqual(self.preview()["error"], "version_conflict")
        with self.assertRaisesRegex(ValueError, "prescription_voided"):
            self.write("prescription.update", **body)
        self.assertEqual(self.db.total_changes, before)

    def test_instruction_and_group_follow_the_moved_row(self):
        instruction = dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                           targets=[dict(scope="line", number=2)], value={"pattern": "daily"})
        group = dict(group_no=1, kind="separate", positions=[2], timings=[])
        values = dict(patient_id=self.patient, issued_on="2026-12-01", lines=self.lines,
                      prep_groups=[group], instructions=[instruction])
        rx = prescriptions.create(self.db, values, actor=self.actor,
                                  expected_digest=prescriptions.draft(self.db, values)["digest"])
        self.base["id"] = rx["prescription_id"]
        self.spec["inquiry_id"] = self.inquiry(rx)["inquiry_id"]
        plan = self.preview()["plan"]
        self.assertEqual(plan["prep_groups"][0]["positions"], [4])
        corrected = {k: plan[k] for k in ("lines", "prep_groups", "mixes")}
        corrected["instructions"] = [instruction]
        body = dict(self.base, values=corrected, rp_split=self.spec)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.preview", **body)
        instruction["targets"] = plan["review_instructions"][0]["targets"]
        self.assertEqual(instruction["targets"], [dict(scope="line", number=4)])
        digest = self.write("prescription.preview", **body)["digest"]
        saved = self.write("prescription.update", expected_digest=digest, **body)["record"]
        self.assertEqual(saved["instructions"], [instruction])
