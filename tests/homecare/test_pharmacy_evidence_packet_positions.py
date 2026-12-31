"""#1810 欠番のある旧版で記録したセットを取り消すと、同じ薬の行だけが再確認になる。

公開の処方・観察・根拠照合APIだけを使う完全合成の一時DB。旧版の保存位置[1,3,4]は、
転院を追記した版で[1,2,3]になる。旧版の位置3は2行目の薬B、位置4は3行目の薬C。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_api
import homecare_testkit as kit
import homecare_visits
from homecare_store import transaction
import pharmacy_evidence_resume as resume
import pharmacy_prescriptions as prescriptions
import test_pharmacy_evidence_transfer as base
from test_pharmacy_dispensing_order_review import _packet_member
from test_pharmacy_medication_changes import _drug, _world

SEEN = "2026-01-10"


class SparsePacketRecord(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        store = resume.Store()
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))

    def edition(self, *, gap=True, packet=True, recorded=True, names="ABC"):
        """版1で2行目・3行目を別々のセット記録にし、薬Aの転院だけを追記して版2にする。"""
        db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "positions.db")
        self.addCleanup(db.close)
        w = self.enterContext(_world(db))
        rows = [_drug(name, "ABC".index(name) + 1) for name in names]
        saved = w.create(base.ISSUED, rows, institution=base.OLD)
        key = saved["prescription_id"]
        if gap:
            with transaction(db):
                for position in (3, 2):
                    db.execute("UPDATE pharmacy_prescription_lines SET position=position+1 "
                               "WHERE prescription_id=? AND position=?", (key, position))
        second, third = (3, 4) if gap else (2, 3)
        records = {line: self.observe(w, key, position, packet) for line, position in ((2, second), (3, third))}
        audit = prescriptions.audit

        def keep(connection, who, kind, ref, before, after):
            if not recorded:
                before = {k: v for k, v in before.items() if k != "instruction_positions"}
            audit(connection, who, kind, ref, before, after)

        with patch.object(prescriptions, "audit", keep):
            w.update(saved, lines=saved["lines"], prep_groups=[], mixes=[], medication_changes=[base._transfer(1)])
        current = prescriptions.prescription(db, key, for_review=True, positions=True,
                                             include_instruction_state=True, include_empty_instructions=True)
        self.assertEqual((current["version"], [line["position"] for line in current["lines"]]), (2, [1, 2, 3]))
        return db, w, key, records

    def observe(self, w, key, position, packet):
        visit = homecare_visits.create(w.db, kit.REGISTRY, dict(
            patient_id=w.pid, staff_id=w.actor, kind="pharmacy.home_visit", visit_date=SEEN), actor=w.actor)
        read = homecare_api.read(w.db, "pharmacy/home-observations", {"patient": w.pid}, registry=kit.REGISTRY,
                                 allowed=None, actor_context=dict(resident=True, auth_method="session", staff_id=w.actor))
        row, = [r for r in read["targets"]
                if (r["prescription_id"], r["prescription_version"], r["position"]) == (key, 1, position)]
        values = dict(patient_id=w.pid, visit_id=visit["visit_id"], visit_version=visit["version"],
                      place_kind="calendar", place="自宅", timing="evening", starts_on=SEEN, ends_on=SEEN,
                      result="set", source="direct", precision="minute", observed_at=SEEN + "T10:00",
                      targets=[{k: row[k] for k in (*resume.snapshot.home._IDS, "digest")}])
        if packet:
            values["packet"] = dict(members=[_packet_member(row)], packets_per_dose=1, starts_on=SEEN, ends_on=SEEN)
        saved = w.write("home-observation.save", dict(
            request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", values=values, expected_version=0))["record"]
        return saved, visit

    def cancel(self, w, record):
        saved, visit = record
        w.write("home-observation.save", dict(
            request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", supersedes=saved["observation_id"],
            expected_version=saved["version"], cancelled=True, reason="合成取消",
            values=dict(patient_id=w.pid, visit_id=visit["visit_id"], visit_version=visit["version"])))

    def send(self, db, w, key, action, **params):
        body = dict(patient_id=w.pid, id=key, expected_version=2, action=action, **params)
        session = dict(staff_id=w.actor, resident=True, auth_method="session", session_tag="synthetic-session")
        return homecare_api.write(db, "pharmacy/prescription.recheck", body, registry=kit.REGISTRY,
                                  allowed=None, actor_context=session)

    def capture(self, db, w, key):
        prepared = self.send(db, w, key, "prepare")
        self.assertEqual((prepared["status"], prepared.get("positions")), ("prepared", [1, 2, 3]))
        reply = self.send(db, w, key, "capture", expected_revision=prepared["revision"],
                          targets=[dict(position=n, sources=["observations"]) for n in (1, 2, 3)])
        self.assertEqual(reply["status"], "captured")
        return reply["recheck_id"]

    def statuses(self, db, w, key, recheck):
        result = self.send(db, w, key, "compare", recheck_id=recheck)
        self.assertTrue(result["comparable"], result["boundary_reasons"])
        return {position: cell["status"] for position, cell in result["targets"].items()}

    def changed_after_cancel(self, line, expected, **edition):
        db, w, key, records = self.edition(**edition)
        recheck = self.capture(db, w, key)
        self.assertEqual(self.statuses(db, w, key, recheck), dict.fromkeys((1, 2, 3), "unchanged"))
        self.cancel(w, records[line])
        self.assertEqual(self.statuses(db, w, key, recheck),
                         {n: "changed" if n == expected else "unchanged" for n in (1, 2, 3)})

    def test_record_of_old_position_three_rechecks_drug_b_and_not_drug_c(self):
        for packet in (True, False):
            with self.subTest(packet=packet):
                self.changed_after_cancel(2, 2, packet=packet)

    def test_record_of_old_position_four_is_not_lost_for_drug_c(self):
        for packet in (True, False):
            with self.subTest(packet=packet):
                self.changed_after_cancel(3, 3, packet=packet)

    def test_edition_without_a_gap_rechecks_the_recorded_drug(self):
        for packet in (True, False):
            with self.subTest(packet=packet):
                self.changed_after_cancel(2, 2, gap=False, packet=packet)

    def test_position_that_history_cannot_prove_is_not_reported_unchanged(self):
        """2行目と3行目が同じ内容で監査に保存位置もなければ、旧位置3がどちらかは証明できない。"""
        db, w, key, records = self.edition(recorded=False, names="ABB")
        prepared = self.send(db, w, key, "prepare")
        if prepared["status"] != "prepared":
            self.assertFalse(prepared["comparable"])
            return
        recheck = self.capture(db, w, key)
        self.cancel(w, records[2])
        result = self.send(db, w, key, "compare", recheck_id=recheck)
        if result["comparable"]:
            # 片方の行だけを確定せず、実際に記録した2行目を変更なしにしない。
            self.assertNotEqual(result["targets"][2]["status"], "unchanged", result["targets"])
