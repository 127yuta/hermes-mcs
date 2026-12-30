"""中断後の一括照合。合成の一時DB以外には接続しない。"""
from pathlib import Path
import sqlite3
import time
import uuid
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import homecare_visits
import pharmacy_api as api
import pharmacy_evidence_snapshot as snapshot
import pharmacy_home_observations as home
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _drug, _item, _ref, _world


class EvidenceSnapshot(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.rx = self.w.create("2026-01-05", [_drug("A", started_on="2026-01-05"), _drug("B", 2)])
        self.pid = self.rx["prescription_id"]
        self.ctx = SimpleNamespace(allowed=None, registry=kit.REGISTRY, care_events=None,
                                   actor_context=dict(auth_method="session", staff_id=self.w.actor))

    def read(self, **params):
        before = self.db.total_changes
        result = snapshot.read(self.db, params.get("patient", self.w.pid), params.get("pid", self.pid), ctx=self.ctx)
        self.assertEqual(before, self.db.total_changes)
        return result

    def test_boundaries_and_failure(self):
        old = self.read()
        self.assertIsNotNone(old)
        self.assertEqual(snapshot.compare(old, self.read())["status"], "unchanged")
        closed = snapshot.compare(old, None)
        self.assertEqual((closed["status"], closed["targets"]), ("uncomparable", {}))
        self.assertIsNone(self.read(patient=kit.patient(self.db, self.w.actor)["patient_id"]))
        self.assertIsNone(self.read(pid=True))
        self.assertIsNone(self.read(pid=99999))
        self.ctx.allowed = set()
        self.assertIsNone(self.read())
        self.ctx.allowed = None
        with patch.object(snapshot.dispensing, "read_basis", side_effect=sqlite3.OperationalError("合成の中断")):
            self.assertEqual(snapshot.compare(old, self.read()), closed)
        self.ctx.actor_context["staff_id"] = kit.staff(self.db, self.w.actor)["staff_id"]
        self.assertIsNone(self.read())
        self.ctx.actor_context["staff_id"] = kit.staff(self.db, self.w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
        self.assertEqual(snapshot.compare(old, self.read()), closed)
        self.ctx.actor_context["auth_method"] = "none"
        self.assertIsNone(self.read())

    def test_void_and_permission_revocation(self):
        old = self.read()
        self.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (self.w.actor,))
        self.assertIsNone(self.read())
        self.db.execute("UPDATE staff SET active=1 WHERE staff_id=?", (self.w.actor,))
        prescriptions.void(self.db, self.pid, "entry_error", "合成の訂正",
                           expected_version=self.rx["version"], actor=self.w.actor)
        self.assertIsNone(self.read())
        self.assertEqual(snapshot.compare(old, self.read())["targets"], {})

    def test_one_batch_for_one_or_sixty_lines(self):
        for size in (1, 60):
            drugs = [_drug(chr(65 + n), n + 1) for n in range(size)]
            rx = self.w.create("2026-01-08", drugs, institution=f"合成医院{size}")
            with (patch.object(snapshot.residual, "read", wraps=snapshot.residual.read) as counts,
                  patch.object(snapshot.dispensing, "read_basis", wraps=snapshot.dispensing.read_basis) as basis):
                result = self.read(pid=rx["prescription_id"])
                self.assertEqual(len(result["targets"]), size)
                self.assertEqual((counts.call_count, basis.call_count), (1, 1))

    def _use_first_line(self):
        drug = self.rx["lines"][0]
        values = {k: drug[k] for k in ("drug_name", "code_system", "drug_code")}
        values.update(patient_id=self.w.pid, quantity=7, unit="錠", reuse=True)
        count = self.w.write("residual.save", {"values": values})["record"]
        old = self.read()
        body = dict(item_key=count["item_key"], expected_version=count["version"], prescription=self.pid)
        used = self.w.write("residual.use", dict(body, prescription_version=self.rx["version"], line_no=1,
                                                 used_quantity=3))["record"]
        return old, body, used

    def test_old_use_does_not_follow_reassigned_line_number(self):
        self._use_first_line()
        old = self.read()
        self.assertIsNotNone(old)
        self.w.update(self.rx, lines=[_drug("B")], prep_groups=[], mixes=[])
        current = self.read()
        self.assertIsNone(current)
        self.assertEqual(snapshot.compare(old, current), snapshot.compare(old, None))

    def test_cancelled_use_still_belongs_to_its_original_edition(self):
        _, body, used = self._use_first_line()
        self.w.write("residual.cancel-use", dict(body, expected_version=used["version"], reason="合成取消"))
        self.w.update(self.rx, lines=[_drug("B"), _drug("A", 2)], prep_groups=[], mixes=[])
        self.assertIsNone(self.read())

    def test_count_and_cancelled_use(self):
        old, body, used = self._use_first_line()
        current = self.read()
        result = snapshot.compare(old, current)["targets"]
        self.assertEqual(result[1]["invalidated_axes"], ["current_quantity"])
        self.assertEqual(result[2]["status"], "unchanged")
        self.w.write("residual.cancel-use", dict(body, expected_version=used["version"], reason="合成取消"))
        result = snapshot.compare(current, self.read())["targets"]
        self.assertIn("use_cancelled", result[1]["axes"]["current_quantity"]["reasons"])

    def test_unrelated_visit_then_count_correction(self):
        old = self.read()
        visit = homecare_visits.create(self.db, kit.REGISTRY, dict(patient_id=self.w.pid, staff_id=self.w.actor,
                                       kind="pharmacy.home_visit", visit_date="2025-01-10"), actor=self.w.actor)
        self.w.write("residual.check", dict(expected_version=0, values=dict(patient_id=self.w.pid,
                                            visit_id=visit["visit_id"], state="unchecked")))
        result = snapshot.compare(old, self.read())
        self.assertTrue(result["revision_changed"])
        self.assertEqual(result["status"], "unchanged")
        values = dict(patient_id=self.w.pid, drug_name="合成薬A", quantity=7, unit="錠", reuse=True)
        count = self.w.write("residual.save", {"values": values})["record"]
        before = self.read()
        self.w.write("residual.save", dict(values={"quantity": 4}, item_key=count["item_key"],
                                           expected_version=count["version"]))
        result = snapshot.compare(before, self.read())["targets"]
        self.assertIn("quantity_changed", result[1]["axes"]["current_quantity"]["reasons"])
        self.assertEqual(result[2]["status"], "unchanged")

    def test_receipt_and_answer(self):
        receipt = self.w.write("receipt.record", {"values": dict(patient_id=self.w.pid, channel="fax",
                                                                received_at="2026-01-05T09:00")})["record"]
        linked = self.w.write("receipt.link", dict(id=receipt["receipt_id"], expected_version=receipt["version"],
                                                   prescription=self.pid))["record"]
        old = self.read()
        self.w.write("receipt.instruction", dict(id=receipt["receipt_id"], expected_version=linked["version"],
                                                residual_instruction="inquiry", reason="合成訂正"))
        updated = self.read()
        self.assertIn("receipt_instruction_changed", snapshot.compare(old, updated)["targets"][1]["axes"]["dates"]["reasons"])
        values = dict(patient_id=self.w.pid, prescription_id=self.pid, kind="proposal", category="residual",
                      target_drug="合成薬A", content="合成提案", rationale="合成理由", to_whom="合成医", channel="phone")
        row = self.w.write("inquiry.save", {"values": values})["record"]
        sent = self.w.write("inquiry.send", dict(id=row["inquiry_id"], expected_version=row["version"],
                                                 sent_at="2026-01-05T10:00"))["record"]
        old = self.read()
        self.w.write("inquiry.answer", dict(id=row["inquiry_id"], expected_version=sent["version"],
                                            answered_at="2026-01-05T11:00", answer="合成回答", answer_source="合成医"))
        result = snapshot.compare(old, self.read())["targets"][1]["axes"]["dates"]
        self.assertEqual(result["reasons"], ["inquiry_answered_pending"])
        self.assertEqual(result["evidence_refs"], [{"kind": "inquiry", "id": row["inquiry_id"]}])

    def test_late_stop(self):
        old = self.read()
        self.w.create("2026-01-08", [_drug("C")], kind="temporary",
                      changes=[_item("stop", previous=_ref(self.rx), start="2026-01-08")])
        result = snapshot.compare(old, self.read())["targets"]
        self.assertIn("new_discontinuation", result[1]["axes"]["packaging"]["reasons"])
        self.assertEqual(result[2]["axes"]["packaging"]["status"], "unchanged")

    def test_line_revision_and_different_source(self):
        old = self.read()
        self.w.update(self.rx, lines=[_drug("A", days=21), _drug("B", 2)], prep_groups=[], mixes=[])
        new = self.read()
        self.assertGreater(new["version"], old["version"])
        result = snapshot.compare(old, new)["targets"]
        self.assertIn("prescription_changed", result[1]["axes"]["packaging"]["reasons"])
        self.assertEqual(result[2]["axes"]["packaging"]["status"], "unchanged")
        self.assertEqual(snapshot.compare(new, old)["targets"], {})
        other = self.w.create("2026-01-06", [_drug("C")], institution="別の合成医院")
        self.assertEqual(snapshot.compare(new, self.read(pid=other["prescription_id"]))["targets"], {})

    def test_packet_correction(self):
        self._check_packet_correction_and_stop(self.rx["institution"])

    def test_packet_stop_from_another_institution(self):
        self._check_packet_correction_and_stop("別の合成医院")

    def _check_packet_correction_and_stop(self, institution):
        visit = homecare_visits.create(self.db, kit.REGISTRY, dict(patient_id=self.w.pid, staff_id=self.w.actor,
                                       kind="pharmacy.home_visit", visit_date="2026-01-10"), actor=self.w.actor)
        options = api.read(self.db, "home-observations", {"patient": self.w.pid}, registry=kit.REGISTRY)["targets"]
        target = next(t for t in options if t["prescription_id"] == self.pid and t["position"] == 1)
        member = {k: target.get(k) for k in home._MEMBER}
        packet = dict(members=[member], packets_per_dose=1, starts_on="2026-01-10", ends_on="2026-01-12")
        values = dict(patient_id=self.w.pid, visit_id=visit["visit_id"], visit_version=visit["version"],
                      place_kind="bag", place="合成の袋", timing="morning", starts_on="2026-01-10", ends_on="2026-01-12",
                      result="set", source="direct", precision="minute", observed_at="2026-01-10T10:00",
                      targets=[{k: target[k] for k in (*home._IDS, "digest")}], packet=packet)

        def save(**extra):
            return self.w.write("home-observation.save", dict(request_key=f"{int(time.time()*1000)}-{uuid.uuid4().hex}",
                                                              values=values, **extra))["record"]

        row = save(expected_version=0)
        old = self.read()
        packet["packets_per_dose"] = 2
        save(expected_version=row["version"], supersedes=row["observation_id"], reason="合成訂正")
        corrected = self.read()
        result = snapshot.compare(old, corrected)["targets"]
        self.assertEqual(result[1]["invalidated_axes"], ["old_packet_impact"])
        self.assertEqual(result[2]["status"], "unchanged")

        self.w.create("2026-01-10", [_drug("C")], kind="temporary", institution=institution,
                      changes=[_item("stop", previous=_ref(self.rx), start="2026-01-10")])
        with patch.object(snapshot.packets, "evaluate", wraps=snapshot.packets.evaluate) as evaluate:
            revised = self.read()
            self.assertIsNotNone(revised)
            self.assertTrue(evaluate.called)
        result = snapshot.compare(corrected, revised)["targets"]
        for axis in ("packaging", "old_packet_impact"):
            self.assertIn("new_discontinuation", result[1]["axes"][axis]["reasons"])
            self.assertEqual(result[2]["axes"][axis]["status"], "unchanged")
