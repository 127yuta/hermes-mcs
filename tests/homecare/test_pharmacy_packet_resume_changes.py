"""手持ち量と処方版を変えず、実包の記録だけを後から訂正したときの再開照合。合成の一時DBのみ。

実包は A・C の同包と B の単独。#1810 の公開経路 prescription.recheck を通す。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_api
import homecare_testkit as kit
import homecare_visits
import pharmacy_evidence_resume as resume
import pharmacy_home_observations as home
from test_pharmacy_medication_changes import _drug, _world

A, B, C = 1, 2, 3
ALL_SOURCES = ["prescriptions", "counts", "observations"]
PACKET_AXIS = "old_packet_impact"


class PacketResumeChanges(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        store = resume.Store()
        self.enterContext(patch.object(resume, "STORE", store))
        self.enterContext(patch.object(store, "_arm"))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.rx = self.w.create("2026-01-05", [_drug(key, rp, started_on="2026-01-05")
                                               for rp, key in enumerate("ABC", 1)])
        for key in "ABC":
            self.w.write("residual.save", {"values": dict(patient_id=self.w.pid, drug_name="合成薬" + key,
                                                          quantity=7, unit="錠", reuse=True)})
        self.visit = self._visit("2026-01-10")
        self.ac = self._observe([A, C])
        self.b = self._observe([B])

    def _visit(self, day):
        return homecare_visits.create(self.db, kit.REGISTRY, dict(
            patient_id=self.w.pid, staff_id=self.w.actor, kind="pharmacy.home_visit", visit_date=day),
            actor=self.w.actor)

    def _observe(self, positions, *, visit=None, day="2026-01-10", last="2026-01-12", packet=True,
                 before=None, per_dose=1, packet_last=None, members=None, **changes):
        visit = visit or self.visit
        catalog = homecare_api.read(self.db, "pharmacy/home-observations", {"patient": self.w.pid},
                                    registry=kit.REGISTRY)["targets"]
        by_position = {t["position"]: t for t in catalog
                       if t["prescription_id"] == self.rx["prescription_id"]}
        targets = [by_position[n] for n in positions]
        values = dict(patient_id=self.w.pid, visit_id=visit["visit_id"], visit_version=visit["version"],
                      place_kind="bag", place="合成の袋", timing="morning", starts_on=day, ends_on=last,
                      result="set", source="direct", precision="minute", observed_at=day + "T10:00",
                      targets=[{k: t[k] for k in (*home._IDS, "digest")} for t in targets])
        values.update(changes)
        if packet:
            values["packet"] = dict(members=[{k: by_position[n][k] for k in home._MEMBER}
                                             for n in members or positions],
                                    packets_per_dose=per_dose, starts_on=day, ends_on=packet_last or last)
        body = dict(request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", values=values,
                    expected_version=before["version"] if before else 0)
        if before:
            body.update(supersedes=before["observation_id"], reason="合成訂正")
        return self.w.write("home-observation.save", body)["record"]

    def _recheck(self, action, **params):
        session = dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="signed-in-A")
        before = self.db.total_changes
        reply = homecare_api.write(
            self.db, "pharmacy/prescription.recheck",
            dict(patient_id=self.w.pid, id=self.rx["prescription_id"], expected_version=self.rx["version"],
                 action=action, **params),
            registry=kit.REGISTRY, allowed=None, actor_context=session)
        self.assertEqual(self.db.total_changes, before, "照合は台帳へ書かない")
        return reply

    def _capture(self, sources=ALL_SOURCES):
        revision = self._recheck("prepare")["revision"]
        reply = self._recheck("capture", expected_revision=revision,
                              targets=[dict(position=n, sources=sources) for n in (A, B, C)])
        self.assertEqual(reply["status"], "captured")
        return reply["recheck_id"]

    def _current_version(self):
        return self.db.execute("SELECT version FROM pharmacy_prescriptions WHERE prescription_id=?",
                               (self.rx["prescription_id"],)).fetchone()[0]

    def _changed_only(self, key, affected, reasons=()):
        result = self._recheck("compare", recheck_id=key)
        self.assertEqual(self._current_version(), self.rx["version"])
        self.assertTrue(result["comparable"])
        self.assertTrue(result["revision_changed"])
        self.assertEqual(set(result["targets"]), {A, B, C})
        for position, row in result["targets"].items():
            expected = [PACKET_AXIS] if position in affected else []
            self.assertEqual(row["invalidated_axes"], expected, position)
            self.assertEqual(row["recheck_pending_proposals"], bool(expected), position)
            self.assertEqual([axis for axis, keep in row["preserve_confirmed_manual"].items() if not keep],
                             expected, position)
            if expected:
                self.assertLessEqual(set(reasons), set(row["axes"][PACKET_AXIS]["reasons"]), position)

    def test_copacked_member_removed_or_added(self):
        for before_members, after_members, affected in (([A, C], [A], {A, C}), ([A], [A, C], {A, C})):
            with self.subTest(after=after_members):
                self.ac = self._observe([A, C], before=self.ac, members=before_members)
                key = self._capture()
                unrelated = self._capture(["prescriptions", "counts"])
                self.ac = self._observe([A, C], before=self.ac, members=after_members)
                self._changed_only(key, affected)
                self.assertEqual(self._recheck("compare", recheck_id=unrelated)["status"], "unchanged")

    def test_packet_count_and_period_correction(self):
        for changes in (dict(per_dose=2), dict(packet_last="2026-01-11")):
            with self.subTest(**changes):
                self.ac = self._observe([A, C], before=self.ac)
                key = self._capture()
                self.ac = self._observe([A, C], before=self.ac, **changes)
                self._changed_only(key, {A, C})

    def test_old_packet_record_without_composition_corrected(self):
        # 実包の構成を持たない旧来の現物記録（構成つきの記録は構成を省いて訂正できない）。
        legacy = self._observe([A, C], packet=False)
        key = self._capture()
        self._observe([A, C], before=legacy, packet=False, result="empty")
        self._changed_only(key, {A, C})

    def test_single_packet_correction_does_not_reach_shared_packet(self):
        key = self._capture()
        self._observe([B], before=self.b, per_dose=2)
        self._changed_only(key, {B})

    def test_visit_and_observation_in_another_period(self):
        key = self._capture()
        later = self._visit("2026-01-20")
        result = self._recheck("compare", recheck_id=key)
        self.assertEqual({row["status"] for row in result["targets"].values()}, {"unchanged"})
        self._observe([B], visit=later, day="2026-01-20", last="2026-01-21")
        self._changed_only(key, {B}, ["observation_added"])
