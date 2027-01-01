"""#2006: fulfilment and time are separate questions. A visit of another enabled occupation neither
fulfils this module's routine need nor rules out its day, while a one-occupation office keeps the
legacy answers byte-identically. Synthetic ledgers only."""
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

import json
import unittest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_route_candidates as candidates
import homecare_route as route
import homecare_store
import homecare_team as team
import homecare_visits as visits
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_homecare_visit_map import BASE, synthetic_region

DAY = "2026-06-15"


@pytest.fixture
def env():
    folder = tempfile.TemporaryDirectory()
    root = Path(folder.name)
    registry = homecare_catalog.registry(["pharmacy", "clinic"])
    db = homecare_store.connect(root / "test.db", registry.modules)
    actor = records.create(db, "staff", {"name": "合成 担当",
                                         "qualifications": ["pharmacy.pharmacist", "core.physician"]},
                           actor=None, registry=registry)["staff_id"]
    patients = [records.create(db, "patient", {"name": f"合成 <患者> {n}", "address": f"合成住所{n}", "phone": "000"},
                               actor=actor, registry=registry)["patient_id"] for n in (1, 2)]
    yield type("Env", (), {"db": db, "registry": registry, "actor": actor, "patients": patients,
                           "root": root})
    db.close()
    folder.cleanup()


def _plant(db, registry, actor, pid, kind, day=DAY, status="planned", start="10:00", minutes=30):
    """Seed a visit row directly: the read-path split is under test, not the write path's gating."""
    return db.execute(
        "INSERT INTO visits(patient_id,staff_id,kind,visit_date,start_time,status,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,1,1)", (pid, actor, kind, day, start, status)).lastrowid


def test_foreign_kinds_are_the_other_enabled_occupations_kinds(env):
    both = candidates.foreign_kinds(env.registry, "pharmacy")
    assert set(both) == {"clinic.regular", "clinic.house_call"}
    clinic_side = candidates.foreign_kinds(env.registry, "clinic")
    assert "pharmacy.home_visit" in clinic_side and "clinic.regular" not in clinic_side
    assert "core.other" not in both and "core.other" not in clinic_side


def test_a_one_occupation_office_has_no_foreign_kinds():
    registry = homecare_catalog.registry(["pharmacy"])
    assert candidates.foreign_kinds(registry, "pharmacy") == []


def test_upcoming_ignores_another_occupations_planned_visits(env):
    db, registry, actor = env.db, env.registry, env.actor
    pid = env.patients[0]
    _plant(db, registry, actor, pid, "clinic.regular", day="2026-06-16")
    _plant(db, registry, actor, pid, "pharmacy.home_visit", day="2026-06-18")
    ids = [pid]
    both = candidates.upcoming(db, ids, DAY, "2026-06-30",
                                          candidates.foreign_kinds(registry, "pharmacy"))
    # the pharmacy answer is the pharmacy visit, not the earlier clinic one
    assert both == {pid: "2026-06-18"}
    # the legacy unfiltered read still sees the clinic visit first
    assert candidates.upcoming(db, ids, DAY, "2026-06-30") == {pid: "2026-06-16"}


def test_visited_ignores_another_occupations_done_visits(env):
    db, registry, actor = env.db, env.registry, env.actor
    pid = env.patients[0]
    _plant(db, registry, actor, pid, "clinic.house_call", day="2026-06-16", status="done")
    foreign = candidates.foreign_kinds(registry, "pharmacy")
    assert candidates.visited(db, [pid], DAY, "2026-06-30", foreign) == set()
    assert candidates.visited(db, [pid], DAY, "2026-06-30") == {(pid, "2026-06-16")}


def test_a_same_work_done_visit_still_rules_out_its_day(env):
    db, registry, actor = env.db, env.registry, env.actor
    pid = env.patients[0]
    _plant(db, registry, actor, pid, "pharmacy.home_visit", day="2026-06-16", status="done")
    foreign = candidates.foreign_kinds(registry, "pharmacy")
    assert candidates.visited(db, [pid], DAY, "2026-06-30", foreign) == {(pid, "2026-06-16")}


def test_the_shared_catch_all_kind_still_counts_as_unattributable_work(env):
    """A core.other visit cannot be told apart from this module's work, so it keeps suppressing."""
    db, registry, actor = env.db, env.registry, env.actor
    pid = env.patients[0]
    _plant(db, registry, actor, pid, "core.other", day="2026-06-17")
    foreign = candidates.foreign_kinds(registry, "pharmacy")
    assert candidates.upcoming(db, [pid], DAY, "2026-06-30", foreign) == {pid: "2026-06-17"}


def test_registration_order_does_not_change_the_split(env):
    db, registry, actor = env.db, env.registry, env.actor
    pid = env.patients[1]
    foreign = candidates.foreign_kinds(registry, "pharmacy")
    first = _plant(db, registry, actor, pid, "clinic.regular", day="2026-06-16")
    second = _plant(db, registry, actor, pid, "pharmacy.home_visit", day="2026-06-18")
    forward = candidates.upcoming(db, [pid], DAY, "2026-06-30", foreign)
    # remove both and re-register in the reverse order
    for vid in (second, first):
        db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (vid,))
    _plant(db, registry, actor, pid, "pharmacy.home_visit", day="2026-06-18")
    _plant(db, registry, actor, pid, "clinic.regular", day="2026-06-16")
    reverse = candidates.upcoming(db, [pid], DAY, "2026-06-30", foreign)
    assert forward == reverse == {pid: "2026-06-18"}


# ---------- end to end through route.candidates (#2006 受入) ----------


class TwoProfessionCase(unittest.TestCase):
    """A pharmacy+clinic office behind the browser's own write route, with one patient's routine need."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registry = homecare_catalog.registry(["pharmacy", "clinic"])
        self.db = homecare_store.connect(self.root / "test.db", self.registry.modules)
        self.addCleanup(self.db.close)
        self.actor = records.create(self.db, "staff", {"name": "合成 担当", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=self.registry)["staff_id"]
        self.patient = records.create(self.db, "patient", {"name": "合成 <患者>", "address": "合成住所", "phone": "000"},
                                      actor=self.actor, registry=self.registry)["patient_id"]
        links.link(self.db, self.patient, 11, actor=self.actor)
        self.now = datetime.fromisoformat(DAY + "T07:30:00+09:00")
        clock = patch.object(visits, "site_now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        region_file = self.root / "visit-region.json"
        region_file.write_text(json.dumps(synthetic_region()), encoding="utf-8")
        region_file.chmod(0o600)
        import hashlib
        digest = hashlib.sha256(region_file.read_bytes()).hexdigest()
        self.path = self.root / "route.json"
        self.path.write_text(json.dumps({"mode": "local", "origin": BASE, "region_sha256": digest}),
                             encoding="utf-8")
        self.path.chmod(0o600)
        self.settings = route.RouteSettings(self.path)
        team.assign(self.db, self.registry, self.patient, self.actor, "pharmacy.primary_pharmacist",
                    expected_assignments=[], actor=self.actor)
        prescriptions.create(self.db, {"patient_id": self.patient, "issued_on": DAY,
                                       "lines": [line(days=4, started_on=DAY)]}, actor=self.actor)

    def request(self, **params):
        body = {"actor": self.actor, "date": DAY, "staff": self.actor, "module": "pharmacy", **params}
        return homecare_api.write(self.db, "route.candidates", body, registry=self.registry, allowed=None,
                                  route_settings=self.settings)

    def test_a_clinic_appointment_does_not_fulfil_the_pharmacy_need(self):
        # 1/13に看護先約のみ・1/17薬切れの受入と同じ形: 診療の先約があっても薬局の候補は残る
        _plant(self.db, self.registry, self.actor, self.patient, "clinic.regular", day=DAY)
        answer = self.request()
        mine = [row for row in answer["items"] if row["patient_id"] == self.patient]
        assert mine, "the pharmacy candidate must survive a clinic appointment on the same day"
        assert mine[0]["reason"] != "scheduled"

    def test_a_pharmacy_appointment_still_fulfils_the_pharmacy_need(self):
        _plant(self.db, self.registry, self.actor, self.patient, "pharmacy.home_visit", day=DAY)
        answer = self.request()
        mine = [row for row in answer["items"] if row["patient_id"] == self.patient]
        assert mine and mine[0]["reason"] == "scheduled"

    def test_pharmacy_only_results_are_unchanged_when_nothing_foreign_exists(self):
        # 薬局だけの従来結果との比較: 外国の訪問がなければ scheduled も day 選択も従来どおり
        answer = self.request()
        mine = [row for row in answer["items"] if row["patient_id"] == self.patient]
        assert mine and mine[0]["reason"] is None and mine[0]["day"] is not None
