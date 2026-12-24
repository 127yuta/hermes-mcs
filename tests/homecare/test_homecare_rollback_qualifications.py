"""A rollback may remove qualifications, but cannot grant one or revive a disqualified assignment."""
import sqlite3
import unittest

import homecare_catalog
import homecare_records as records
import homecare_sessions as sessions
import homecare_store
import homecare_team as team
from homecare_modules import CORE
import pharmacy_staff


REGISTRY = homecare_catalog.registry(["pharmacy"])
PHARMACIST = pharmacy_staff.PHARMACIST
ROLE = "pharmacy.primary_pharmacist"


class RollbackQualifications(unittest.TestCase):
    def setUp(self):
        self.older = self.ledger()
        self.newer = self.ledger()
        # These tables are shared by the earliest ledger, v1.5.1 and the current version.
        self.older.executescript((CORE.migrations / homecare_store.FOUNDATION).read_text())
        self.older.executemany("INSERT INTO staff(staff_id,name,admin,created_at,updated_at) VALUES(?,'合成',?,1,1)",
                               [(1, 1), (2, 0)])
        self.older.executemany("INSERT INTO staff_qualifications VALUES(?,?)",
                               [(1, PHARMACIST), (2, PHARMACIST), (2, "core.other")])
        self.older.execute("INSERT INTO patients(patient_id,name,created_at,updated_at) VALUES(1,'合成',1,1)")

    def ledger(self):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def carry(self):
        self.newer.row_factory = None  # the updater reads the newer backup as plain, immutable SQLite
        self.newer.execute("PRAGMA query_only=ON")
        sessions.carry_access_ends(self.older, self.newer)

    def test_only_qualifications_held_in_both_ledgers_survive(self):
        self.older.backup(self.newer)
        stale = records.update(self.newer, "staff", 2, {"name": "合成 変更"},
                               expected_version=1, actor=1, registry=REGISTRY)
        records.update(self.newer, "staff", 2, {"qualifications": ["core.other", "core.clerk"]},
                       expected_version=stale["version"], actor=1, registry=REGISTRY)
        self.carry()
        self.carry()
        with self.assertRaisesRegex(ValueError, "pharmacist_required"):
            pharmacy_staff.require_pharmacist(self.older, 2, REGISTRY)
        pharmacy_staff.require_pharmacist(self.older, 1, REGISTRY)
        self.assertEqual(records.qualifications(self.older, 2), ["core.other"])
        with self.assertRaises(homecare_store.Conflict):
            records.update(self.older, "staff", 2, {"qualifications": stale["qualifications"]},
                           expected_version=stale["version"], actor=1, registry=REGISTRY)
        self.assertEqual(records.get(self.older, "staff", 2)["version"], 4)
        self.assertEqual(records.get(self.older, "staff", 1)["version"], 1)
        self.assertEqual(self.older.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0], 0)

    def test_disqualified_holders_assignment_stays_ended_without_adding_the_successor(self):
        assignment = team.assign(self.older, REGISTRY, 1, 2, ROLE, expected_assignments=[], actor=1)
        self.older.backup(self.newer)
        records.create(self.newer, "staff", {"name": "合成 追加", "qualifications": [PHARMACIST]},
                       actor=1, registry=REGISTRY)
        team.assign(self.newer, REGISTRY, 1, 1, ROLE, expected_assignments=[assignment], actor=3)
        records.update(self.newer, "staff", 2, {"qualifications": []}, expected_version=1, actor=1, registry=REGISTRY)
        self.carry()
        self.assertEqual(team.current(self.older, 1), [])
        self.assertEqual(self.older.execute("SELECT ended_by FROM care_team").fetchone()[0], 3)
        self.assertFalse(records.get(self.older, "staff", 3)["active"])
        self.assertEqual(records.qualifications(self.older, 3), [])
        self.assertEqual(self.older.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_losing_an_unrelated_code_does_not_change_the_old_assignment(self):
        assignment = team.assign(self.older, REGISTRY, 1, 2, ROLE, expected_assignments=[], actor=1)
        self.older.backup(self.newer)
        team.end(self.newer, REGISTRY, assignment, actor=1)
        records.update(self.newer, "staff", 2, {"qualifications": [PHARMACIST]},
                       expected_version=1, actor=1, registry=REGISTRY)
        self.carry()
        self.assertEqual(records.qualifications(self.older, 2), [PHARMACIST])
        self.assertEqual(team.current(self.older, 1)[0]["assignment_id"], assignment)

    def test_a_different_patients_handover_aborts_the_whole_transfer(self):
        assignment = team.assign(self.older, REGISTRY, 1, 2, ROLE, expected_assignments=[], actor=1)
        self.older.backup(self.newer)
        team.end(self.newer, REGISTRY, assignment, actor=1)
        records.update(self.newer, "staff", 2, {"qualifications": []}, expected_version=1, actor=1, registry=REGISTRY)
        records.create(self.newer, "staff", {"name": "合成 追加"}, actor=1, registry=REGISTRY)
        self.newer.execute("INSERT INTO patients(patient_id,name,created_at,updated_at) VALUES(2,'合成 別人',1,1)")
        self.newer.execute("UPDATE care_team SET patient_id=2")
        with self.assertRaisesRegex(RuntimeError, "homecare_assignment_end_unverified"):
            self.carry()
        self.assertEqual(self.older.execute("SELECT COUNT(*) FROM staff").fetchone()[0], 2)
        self.assertEqual(records.get(self.older, "staff", 2)["version"], 1)
        self.assertEqual(records.qualifications(self.older, 2), ["core.other", PHARMACIST])
        self.assertEqual(team.current(self.older, 1)[0]["assignment_id"], assignment)

    def test_an_older_schema_without_qualifications_still_carries_staff_changes(self):
        self.older.backup(self.newer)
        self.older.execute("DROP TABLE staff_qualifications")
        self.newer.execute("UPDATE staff SET active=0 WHERE staff_id=2")
        self.carry()
        self.assertEqual(self.older.execute("SELECT active FROM staff WHERE staff_id=2").fetchone()[0], 0)
