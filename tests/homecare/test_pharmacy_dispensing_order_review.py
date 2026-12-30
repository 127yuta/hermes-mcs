"""#1819 調剤指図詳細の実 DB 根拠変換の合成単体試験。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import pharmacy_dispensing_order_review as review
from test_pharmacy_medication_changes import _drug, _world


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
CREATE TABLE staff(staff_id INTEGER PRIMARY KEY, active INTEGER);
CREATE TABLE staff_qualifications(staff_id INTEGER, code TEXT);
CREATE TABLE audit_events(event_id INTEGER PRIMARY KEY, entity_id INTEGER, kind TEXT, after_json TEXT);
CREATE TABLE pharmacy_residual_uses(use_id INTEGER, patient_id INTEGER, prescription_id INTEGER, item_key INTEGER,
  prescription_version INTEGER, prescription_digest TEXT, line_no INTEGER, rp_no INTEGER, drug_system TEXT, drug_key TEXT,
  used_quantity REAL, version INTEGER, updated_at REAL, inquiry_id INTEGER, cancelled_at TEXT);
CREATE TABLE pharmacy_residual_items(item_key INTEGER, patient_id INTEGER, removed INTEGER);
CREATE TABLE pharmacy_inquiries(inquiry_id INTEGER, patient_id INTEGER, prescription_id INTEGER, reflected_prescription_id INTEGER,
  status TEXT, target_drug TEXT, answered_at TEXT, version INTEGER, updated_at REAL);
INSERT INTO staff VALUES(1,1),(2,1);
INSERT INTO staff_qualifications VALUES(1,'pharmacy.pharmacist'),(2,'core.clerk');
""")
    return db


def _ctx(staff_id=1, allowed=None):
    return SimpleNamespace(allowed=allowed, actor_context={"auth_method": "session", "staff_id": staff_id, "resident": True})


def _rx():
    return {"patient_id": 10, "prescription_id": 100, "version": 1,
            "lines": [{"drug_name": "合成薬A", "dose": "1錠", "days": 14, "rp_no": 1, "memo": "行へ残さない"}]}


def _order():
    return {"order_id": 200, "patient_id": 10, "prescription_id": 100, "version": 2, "step": "packaging", "status": "open"}


class Evidence(TestCase):
    def test_viewer_uses_server_session_and_live_staff_rows(self):
        db = _db()
        self.addCleanup(db.close)
        assert review.viewer(db, _ctx(1))["qualifications"] == ["pharmacy.pharmacist"]
        clerk = review.viewer(db, _ctx(2))
        assert clerk["active"] is True and clerk["qualifications"] == ["core.clerk"] and not review._pharmacist_candidate(clerk)
        db.execute("UPDATE staff SET active=0 WHERE staff_id=1")
        inactive = review.viewer(db, _ctx(1))
        assert inactive["active"] is False and inactive["qualifications"] == [] and not review._pharmacist_candidate(inactive)


    def test_evidence_converts_real_rows_without_guessing_unstored_parts(self):
        db = _db()
        self.addCleanup(db.close)
        db.execute("INSERT INTO pharmacy_residual_items VALUES(7,10,0)")
        db.execute("INSERT INTO pharmacy_residual_uses VALUES(11,10,100,7,1,'a',1,1,'sys','drug',1.0,1,2.0,501,NULL)")
        db.execute("INSERT INTO pharmacy_inquiries VALUES(501,10,100,NULL,'sent','合成薬A',NULL,1,3.0)")
        period = {"rp_no": 1, "started_on": "2026-12-29", "ended_on": "2027-01-11", "origin": "manual", "previous_end": None, "basis": "b"}
        saved = {"patient_id": 10, "prescription_id": 100, "version": 1, "period_origins": [period]}
        db.execute("INSERT INTO audit_events(entity_id,kind,after_json) VALUES(100,'pharmacy.prescription.create',?)",
                   (json.dumps(saved),))
        evidence, registered = review.assemble_evidence(db, _order(), _rx(), ctx=_ctx())
        assert registered["version"] == 1 and len(evidence["residual_uses"]) == 1 and evidence["residual_uses"][0]["removed"] == 0
        inquiry, = evidence["inquiries"]
        assert inquiry["target_key"] is None and "target_drug" not in inquiry
        target, = evidence["targets"]
        assert (target["target_key"], target["line_no"], target["date_origin"]["origin"], target["basis_recorded"]) == ("line:1", 1, "manual", True)
        assert "memo" not in target["effective_instruction"] and "old_pack_review" in evidence["unavailable_sources"]
        assert "evidence_recheck" in evidence["unavailable_sources"] and "zero_dispense_confirmations" in evidence["unavailable_sources"]


    def test_missing_or_duplicate_registration_audit_stays_unavailable(self):
        db = _db()
        self.addCleanup(db.close)
        evidence, registered = review.assemble_evidence(db, _order(), _rx(), ctx=_ctx())
        assert registered is None and "registered_prescription" in evidence["unavailable_sources"]

        assert "period_origins" in evidence["unavailable_sources"]
        target, = evidence["targets"]
        assert target["date_origin"] == "unknown_draft" and target["basis_recorded"] is False
        saved = {"patient_id": 10, "prescription_id": 100, "version": 1}
        for _ in range(2):
            db.execute("INSERT INTO audit_events(entity_id,kind,after_json) VALUES(100,'pharmacy.prescription.create',?)",
                       (json.dumps(saved),))
        evidence, registered = review.assemble_evidence(db, _order(), _rx(), ctx=_ctx())
        assert registered is None and "registered_prescription" in evidence["unavailable_sources"]


class OrderDetail(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        body = self.w.request(self.w.values("2026-12-01", [_drug("A"), _drug("B")]))
        self.rx = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        replay = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        self.assertEqual(self.rx, replay)
        order, = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders")
        self.params = dict(id=order[0], part="pharmacist-diff")

    def read(self, *, actor=None, resident=True, allowed=None, method="session", params=None):
        session = {"auth_method": method, "resident": resident, "staff_id": actor or self.w.actor}
        return homecare_api.read(self.db, "pharmacy/dispensing.order", self.params if params is None else params,
                                 registry=kit.REGISTRY, allowed=allowed, actor_context=session)["record"]

    def test_reads_are_explicit_and_leave_work_unchanged(self):
        before = self.db.total_changes
        with patch.object(review, "assemble_evidence", side_effect=AssertionError):
            plain = self.read(params={"id": self.params["id"]})
            self.assertNotIn("pharmacist_diff", plain)
            for options in (dict(actor=self.clerk), dict(resident=False), dict(method="other"),
                            dict(params=dict(self.params, actor=self.clerk)),
                            dict(params=dict(self.params, prescription_version=42))):
                self.assertEqual(plain, self.read(**options))
            with self.assertRaises(ValueError):
                self.read(allowed=set())
        current = self.read()
        self.assertEqual(current, self.read())
        diff = current.pop("pharmacist_diff")
        self.assertEqual(current, plain)
        self.assertEqual(diff["step"], "packaging")
        self.assertEqual(len(diff["targets"]), 2)
        self.assertEqual(diff["review_status"], "partial_unavailable")
        self.assertEqual(self.db.total_changes, before)
        self.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (self.w.actor,))
        self.assertNotIn("pharmacist_diff", self.read())
