"""#1735 L01派生。残薬・途中変更・臨時の有無を合成処方の登録前後で照合する。"""
from datetime import datetime
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
import homecare_visits
import pharmacy_dose_schedule as schedule
import pharmacy_packet_evidence as evidence
import test_pharmacy_packet_evidence as packet
import pharmacy_pack_review_scope as packs
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_reconciliation as reconciliation
from test_pharmacy_medication_changes import _drug, _item, _ref, _world

AM, PM = "morning", "evening"
FIRST, TENTH, END = "2027-01-01", "2027-01-10", "2027-01-28"
OLD_END, NEXT = "2027-01-14", "2027-01-15"
BID = dict(code="1012040400000000", usage="１日２回朝夕食後　服用", slots=(AM, PM), amount="2")


def _groups(shared, slot):
    members = [[1, 2]] if shared else [[1], [2]]
    return [dict(group_no=n, kind="one_pack", positions=positions, timings=[slot])
            for n, positions in enumerate(members, 1)]


class MixedResidualRegistration(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "mixed.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def previous(self, shared, *, evening_set=False):
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        lines = [_drug("A", **BID, one_pack=True),
                 _drug("B", 2, one_pack=True), _drug("D", 3)]
        if evening_set:
            lines[1] = _drug("B", 2, slots=(AM, PM), amount="2", one_pack=True)
        old = self.w.create("2026-12-18", [dict(line, started_on="2026-12-18", ended_on=OLD_END)
                                           for line in lines], prep_groups=_groups(shared, PM if evening_set else AM))
        return self.w.write("prescription.confirm-periods", dict(
            id=old["prescription_id"], expected_version=old["version"]))["record"]

    def register(self, old, shared, change, temporary):
        slot = PM if change else AM
        lines = [_drug("A", **BID, started_on=FIRST, ended_on=END, one_pack=True),
                 _drug("B", 2, slots=(slot,), one_pack=True, started_on=TENTH if change else NEXT,
                       ended_on="2027-02-06" if change else "2027-02-11"), _drug("D", 3, days=14)]
        changes = []
        if change:
            changes.append(_item("replace", role="new", position=2, previous=_ref(old, 2),
                                 start=TENTH, first_timing=PM, ends_on="2027-02-06"))
        if temporary:
            lines.append(_drug("C", 4, days=3, started_on=TENTH, ended_on="2027-01-12"))
            changes.append(_item(position=4, start=TENTH, ends_on="2027-01-12"))
        values = self.w.values(FIRST, lines, changes=changes, prep_groups=_groups(shared, slot),
                               copied_from=old["prescription_id"])
        body = dict(values=values, expected_source_version=old["version"],
                    expected_previous_key=f"source:{old['source_id']}")
        plan = self.w.write("prescription.preview", dict(body, regular_starts=True))["regular_starts"]
        carry = plan["carryover"]
        self.assertEqual([(t["target"]["number"], t["on"], t["through"]) for t in carry["targets"]],
                         [(3, NEXT, END)])
        target, = carry["targets"]
        lines[2].update(started_on=target["on"], ended_on=target["through"])
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        body.update(carryover=carry, expected_patient_version=version,
                    period_context=dict(generation=1, auto_used=True),
                    period_origins=[dict(origin="auto" if n == 3 else "manual") for n in range(1, len(lines) + 1)])
        review = self.w.write("prescription.preview", body)["period_review"]
        request = self.w.request(**body, expected_period_digest=review["digest"], confirm_periods=True)
        return self.w.write("prescription.create", request)["record"]

    def check_supply(self, rx, residual):
        def read(**options):
            return reconciliation.read(self.db, self.w.pid, rx["prescription_id"], actor=self.w.actor,
                                       allowed=None, registry=kit.REGISTRY, expected_version=rx["version"], **options)

        first = schedule.expand_prescription_schedules(rx["lines"])[0]
        self.assertEqual((first["status"], first["planned_doses"]), ("resolved", 56))
        plain = read()
        self.assertEqual(plain["basis"]["dispensing_records"], [])
        self.assertTrue(all(row["disp_days"] is None for row in plain["lines"]))
        self.assertEqual([row["active_days"] for row in plain["lines"]],
                         [7 if residual else None] + [None] * (len(rx["lines"]) - 1))
        if residual:
            use, = plain["uses"]
            self.assertEqual((use["suggested_days"], use["used_quantity"]), (7, 14))
            proposal = read(explicit_deliveries=[dict(position=1, days=21)])
            a = proposal["lines"][0]
            self.assertEqual((a["active_days"], a["disp_days"], a["planned_days"], a["started_on"], a["ended_on"]),
                             (7, 21, 28, FIRST, END))
            self.assertIsNone(a["allocation"])
            self.assertEqual(read(), plain)
        else:
            self.assertEqual(plain["uses"], [])

    def check_change(self, old, rx, shared, change, *, slot=AM):
        old = prescriptions.prescription(self.db, old["prescription_id"], positions=True)
        observation = dict(patient_id=self.w.pid, observation_id=1, version=1, place="合成宅", place_kind="calendar",
                           source="direct", result="set", witnessed=True, current=True, stale=False, timing=slot,
                           starts_on=FIRST, ends_on=END, targets=[
                               dict(prescription_id=old["prescription_id"], prescription_version=old["version"],
                                    position=n, stale=False) for n in ([1, 2] if shared else [2])])
        scope = packs.review_scope(old, [rx], [observation])
        # 1/10朝は置換前。観察期間が1/28まででも旧処方の1/14を越えない。
        days = range(11, 15) if slot == AM else range(10, 15)
        self.assertEqual([r["reference"].moment for r in scope],
                         [(f"2027-01-{day}", slot) for day in days] if change else [])
        for row in scope:
            self.assertTrue(row["observed_set"])
            self.assertEqual((row["group"], row["handling"]), ("unknown", {}))
            self.assertIn("collection_unknown", row["reasons"])
            self.assertEqual([d["drug_name"] for d in row["changed"]], ["合成薬B"])
            self.assertEqual([d["drug_name"] for d in row["planned_companions"]], ["合成薬A"] if shared else [])
        if change:
            event, = [e for e in self.w.detail(rx, TENTH)["events"] if e["item"]["relation"] == "replace"]
            self.assertEqual([event["timings"][s]["applies"] for s in (AM, PM)], ["before", "after"])

    def test_evening_set_has_five_doses_without_assuming_packet_counts(self):
        old = self.previous(shared=True, evening_set=True)
        saved = self.register(old, shared=True, change=True, temporary=False)
        rx = prescriptions.prescription(self.db, saved["prescription_id"])
        self.check_change(old, rx, shared=True, change=True, slot=PM)
        patient, actor = self.w.pid, self.w.actor
        visit = homecare_visits.create(self.db, kit.REGISTRY, dict(
            patient_id=patient, staff_id=actor, kind="pharmacy.home_visit", visit_date=TENTH), actor=actor)
        targets = sorted((t for t in packet._read(self.db, patient)["targets"]
                          if t["prescription_id"] == old["prescription_id"]), key=lambda t: t["position"])
        a, b = targets[:2]
        slots = [(f"2027-01-{day}", PM) for day in range(10, 15)]

        def count(actual):
            request = packet._obs(actor, patient, visit, [a, b], starts_on=TENTH, ends_on=OLD_END, packet=actual)
            request["values"]["observed_at"] = TENTH + "T10:00"
            with patch("pharmacy_home_observations.datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime.fromisoformat(TENTH + "T12:00+09:00")
                packet._save(self.db, request)
            before = self.db.total_changes
            result = evidence.collect(self.db, patient, [packet._member(b)], slots)
            self.assertEqual(self.db.total_changes, before)
            self.assertEqual(result["scheduled_dose_count"], 5)
            return result

        legacy = count(None)
        self.assertIsNone(legacy["candidate_packet_count"])
        self.assertEqual(legacy["confirmed_slot_count"], 0)
        actual = count(packet._packet(a, b, starts_on=TENTH, ends_on=OLD_END))
        self.assertEqual((actual["candidate_packet_count"], actual["confirmed_slot_count"]), (5, 5))
        self.assertEqual(actual["confirmed_copacked_lines"], [packet._member(a)])

    def test_l01_combinations(self):
        for residual, change, temporary, shared in product((False, True), repeat=4):
            with self.subTest(residual=residual, change=change, temporary=temporary, shared=shared):
                old = self.previous(shared)
                if residual:
                    stock = self.w.write("residual.save", dict(values=dict(
                        patient_id=self.w.pid, drug_name="合成薬A", code_system="mhlw_medicine",
                        drug_code="690000001", quantity=14, unit="錠", reuse=True)))["record"]
                saved = self.register(old, shared, change, temporary)
                if residual:
                    self.w.write("residual.use", dict(item_key=stock["item_key"], expected_version=stock["version"],
                                                      prescription=saved["prescription_id"],
                                                      prescription_version=saved["version"], days=7))
                before = self.db.total_changes
                rx = prescriptions.prescription(self.db, saved["prescription_id"])
                self.assertEqual(rx, saved)
                self.assertEqual(prescriptions.prescription(self.db, old["prescription_id"]), old)
                a, b, d, *extra = rx["lines"]
                self.assertEqual((a["days"], a["started_on"], a["ended_on"]), (28, FIRST, END))
                self.assertCountEqual(a["timings"], [AM, PM])
                self.assertEqual((b["started_on"], b["timings"]), (TENTH, [PM]) if change else (NEXT, [AM]))
                self.assertEqual((d["days"], d["started_on"], d["ended_on"]), (14, NEXT, END))
                self.assertEqual([(c["drug_name"], c["days"], c["started_on"], c["ended_on"]) for c in extra],
                                 [("合成薬C", 3, TENTH, "2027-01-12")] if temporary else [])
                self.assertEqual(rx["rp_numbers"], [1, 2, 3, 4] if temporary else [1, 2, 3])
                self.assertEqual(self.db.execute("SELECT count(*) FROM visits WHERE patient_id=?",
                                                 (self.w.pid,)).fetchone()[0], 0)
                self.check_supply(rx, residual)
                self.check_change(old, rx, shared, change)
                source = next(r for r in self.w.regular("2027-01-29") if r["prescription_id"] == rx["prescription_id"])
                self.assertIn(3, source["positions"])
                self.assertNotIn(4, source["positions"])
                self.assertEqual(self.db.total_changes, before)

    def test_shared_rp_cannot_apply_different_starts_or_save_three_day_c(self):
        old = self.w.create("2026-12-18", [
            _drug("A", days=14, started_on="2026-12-18", ended_on="2026-12-31"),
            _drug("B", 2, started_on="2026-12-18", ended_on=OLD_END),
            _drug("D", 3, started_on="2026-12-18", ended_on=OLD_END)])
        old = self.w.write("prescription.confirm-periods", dict(
            id=old["prescription_id"], expected_version=old["version"]))["record"]
        lines = [_drug(k, days=14) for k in "ABD"]
        values = self.w.values(FIRST, lines, copied_from=old["prescription_id"])
        body = dict(values=values, expected_source_version=old["version"],
                    expected_previous_key=f"source:{old['source_id']}")
        before = self.db.total_changes
        plan = self.w.write("prescription.preview", dict(body, regular_starts=True))["regular_starts"]
        self.assertIsNone(plan["carryover"])
        self.assertEqual([r["reference_started_on"] for r in plan["lines"]], [FIRST, NEXT, NEXT])
        self.assertEqual([r["decision"] for r in plan["lines"]], ["reference_only"] * 3)
        self.assertFalse(any("start_choices" in r for r in plan["lines"]))
        lines.append(_drug("C", days=3))
        values["medication_changes"] = [_item(position=4, start=TENTH, ends_on="2027-01-12")]
        with self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription.preview", body)
        self.assertIn("lines.4.days", caught.exception.fields)
        self.assertEqual(self.db.total_changes, before)
