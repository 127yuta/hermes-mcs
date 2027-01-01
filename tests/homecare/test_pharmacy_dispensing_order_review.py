"""#1819 調剤指図詳細の実 DB 根拠変換の合成単体試験。"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_dispensing_order_review as review
import pharmacy_home_observations as home
import pharmacy_order_packet_evidence as order_packets
import pharmacy_prescriptions
from test_pharmacy_medication_changes import _drug, _item, _ref, _world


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
  status TEXT, target_drug TEXT, answered_at TEXT, version INTEGER, updated_at REAL, sent_at TEXT,
  sent_prescription_version INTEGER, reflected_version INTEGER, prescription_digest TEXT, reflected_scope TEXT);
CREATE TABLE pharmacy_prescriptions(prescription_id INTEGER, patient_id INTEGER, version INTEGER, voided_at REAL);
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
    def test_invalid_history_never_supplies_packaging_for_another_line(self):
        evidence = {"prescription_id": 10, "version": 2, "line_matches": [{"position": 1, "previous_position": 2}],
                    "adopted": {"prep_groups": [{"positions": [[]]}]}}
        self.assertIsNone(review._packaging_origins(_rx(), evidence))
        exclusion = {"position": 1, "previous_position": 1, "pack_exclusion": "preference",
                     "origin": "previous_carryover_proposal"}
        rx = _rx()
        rx["lines"][0]["pack_exclusion"] = exclusion["pack_exclusion"]
        evidence["adopted"] = {"pack_exclusions": [exclusion]}
        self.assertIsNone(review._packaging_origins(rx, evidence))
        exclusion["previous_position"] = 2
        self.assertEqual(review._packaging_origins(rx, evidence)[1]["previous"]["position"], 2)
        evidence["line_matches"].append({"position": 2, "previous_position": 2})
        self.assertIsNone(review._packaging_origins(rx, evidence))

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
        db.execute("INSERT INTO pharmacy_inquiries(inquiry_id,patient_id,prescription_id,status,target_drug,"
                   "version,updated_at) VALUES(501,10,100,'sent','合成薬A',1,3.0)")
        period = {"rp_no": 1, "started_on": "2026-12-29", "ended_on": "2027-01-11", "origin": "manual", "previous_end": None, "basis": "b"}
        saved = {"patient_id": 10, "prescription_id": 100, "version": 1, "period_origins": [period]}
        db.execute("INSERT INTO audit_events(entity_id,kind,after_json) VALUES(100,'pharmacy.prescription.create',?)",
                   (json.dumps(saved),))
        evidence, registered = review.assemble_evidence(db, _order(), _rx(), ctx=_ctx())
        assert registered["version"] == 1 and len(evidence["residual_uses"]) == 1 and evidence["residual_uses"][0]["removed"] == 0
        inquiry, = evidence["inquiries"]
        assert inquiry["target_key"] is None and "target_drug" not in inquiry
        target, = evidence["targets"]
        # 保存明細を欠く旧監査では、同じ位置に書かれた日付だけで由来を復元しない。
        assert (target["target_key"], target["line_no"], target["date_origin"], target["basis_recorded"]) == (
            "line:1", 1, "unknown_draft", False)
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


def _packet_member(row):
    return {key: row.get(key) for key in ("prescription_id", "prescription_version", "position", "instruction_version")}


class PacketProjection(TestCase):
    def fixture(self, *, relation="replace", position=1, lines=None, positions=None, version=1,
                current_position=3, current_drug="合成薬C", day="2026-12-08"):
        target = {"prescription_id": 100, "prescription_version": 1, "position": 3, "instruction_version": 4}
        item = {"relation": relation, "confirmation": "confirmed"}
        if position is not None:
            item["position"] = position
        lines = [{"drug_name": "合成薬C"}] if lines is None else lines
        rx = {"patient_id": 7, "prescription_id": 200, "version": version, "lines": lines,
              "medication_changes": [item]}
        change = {"prescription_id": 200, "version": version, "number": 1, "relation": relation,
                  "current_position": current_position, "current_drug_name": current_drug}
        projection = {"patient_id": 7, "slots": [{"day": day, "timing": "morning", "target_lines": [target],
                      "changes": [{"change": change, "target": target, "drug_name": "合成薬A",
                                   "planned_companions": []}]}],
                      "places": [], "unconfirmed": [], "pending": [], "incomplete_history": False,
                      "companion_names": []}
        return target, rx, projection, [3] if positions is None else positions

    def test_line_scopes_keep_exact_old_positions_and_do_not_infer_handling(self):
        target, rx, projection, positions = self.fixture()
        projection["unconfirmed"] = [
            {"day": "2026-12-08", "timing": "morning", "reason": "no_observation",
             "target_lines": [target], "observations": []},
            {"day": None, "timing": "morning", "reason": "period_unknown",
             "target_lines": [target], "observations": []}]
        projection["pending"] = [{"reason": "change_unknown", "change": {"prescription_id": 200, "version": 1, "number": 1},
                                  "target": target, "day": "2026-12-11", "timing": "morning", "observations": []}]
        scopes, incomplete = order_packets.line_scopes(projection, rx, positions)
        assert incomplete is False and set(scopes) == {"line:1"}
        scope = scopes["line:1"]
        row, = scope["slots"]
        assert (row["target"]["position"], row["target"]["prescription_version"], row["evidence"]["state"]) == (3, 1, "unconfirmed")
        assert row["evidence"]["unconfirmed"][0]["reason"] == "no_observation"
        assert scope["indefinite_unconfirmed"][0]["reason"] == "period_unknown"
        assert len(scope["pending"]) == 1 and "handling" not in scope

    def test_pending_evening_stop_never_moves_to_a_morning_change_of_the_same_old_line(self):
        import pharmacy_packet_impact as packets
        import test_pharmacy_pack_review_scope as sample

        old = sample._old(dict(sample.DAILY, value={"pattern": "daily", "start_basis": "unknown"}))
        morning = sample._stop(relation="replace", position=1, timings=[sample.AM], first_timing=sample.AM)
        current = dict(sample._change(morning, sample._stop(), key=20), lines=[{"position": 3, "drug_name": "合成薬C"}])
        plain = packets.project(7, [(old, [current])], [])
        self.assertNotIn("number", plain["pending"][0]["change"])
        projection = packets.project(7, [(old, [current])], [], for_order=True)
        self.assertEqual(projection["pending"][0]["change"]["number"], 2)
        self.assertTrue(any(p["timing"] == sample.PM for p in projection["pending"]))
        scopes, incomplete = order_packets.line_scopes(projection, current, [3])
        self.assertTrue(scopes["line:1"]["slots"])
        self.assertEqual(scopes["line:1"]["pending"], [])
        self.assertTrue(incomplete)
        self.assertFalse(scopes["line:1"]["complete"])

    def test_only_the_matching_change_keeps_the_companions_unverified_schedule(self):
        import pharmacy_packet_impact as packets
        import test_pharmacy_pack_review_scope as sample

        morning = sample._stop(relation="replace", position=1, timings=[sample.AM], first_timing=sample.AM)
        current = dict(sample._change(morning, sample._stop(), key=20), lines=[{"position": 3, "drug_name": "合成薬C"}])
        for rule in (dict(pattern="cycle", on_days=1, off_days=1, phase="unknown"),
                     dict(pattern="weekdays", weekdays=["mon"], dose_days=2)):
            with self.subTest(pattern=rule["pattern"]):
                # B の夕だけが不明。旧処方の A の保存位置は2、今回の朝の置換先は3。
                old = sample._old(dict(sample.DAILY, targets=[dict(scope="line", number=2)], value=rule,
                                       starts_on=sample.START, ends_on=sample.END))
                result = packets.project(7, [(old, [current])], [], for_order=True)
                targets = dict(prescription_id=11, prescription_version=3, position=2, instruction_version=2)
                self.assertEqual(len(result["slots"]), 2 * len(sample.DAYS))
                self.assertIsNone(result["scheduled_dose_count"])
                self.assertEqual(result["pending"], [
                    dict(day=day, timing=sample.PM, target=targets, reason="schedule_unknown",
                         change=dict(prescription_id=20, version=4, number=2), observations=[])
                    for day in sample.DAYS])
                scopes, incomplete = order_packets.line_scopes(result, current, [3])
                self.assertFalse(incomplete)
                self.assertEqual(set(scopes), {"line:1", "change:2"})
                self.assertEqual(scopes["line:1"]["pending"], [])
                self.assertEqual(scopes["change:2"]["pending"], result["pending"])
                self.assertFalse(scopes["change:2"]["complete"])

    def test_unreadable_targets_do_not_get_an_old_pack_scope(self):
        _, rx, _, _ = self.fixture()
        with patch("pharmacy_packet_impact.collect") as collect:
            self.assertEqual(review._packet_scopes(None, dict(rx, unreadable_targets=True)), ({}, True))
            collect.assert_not_called()

    def test_line_scopes_use_change_key_only_for_stop_or_hold_without_a_current_line(self):
        target, rx, projection, positions = self.fixture(
            relation="stop", position=None, lines=[], positions=[], current_position=None, current_drug=None)
        scopes, incomplete = order_packets.line_scopes(projection, rx, positions)
        assert incomplete is False and set(scopes) == {"change:1"}
        assert scopes["change:1"]["slots"][0]["change"] == {"number": 1, "relation": "stop"}

    def test_line_scopes_refuse_a_current_line_that_no_longer_matches(self):
        for description, update in (
                ("version", {"version": 2}),
                ("same_name_wrong_position", {"same_name": True})):
            with self.subTest(description):
                target, rx, projection, positions = self.fixture()
                if "version" in update:
                    rx["version"] = 2
                    rx["medication_changes"][0]["position"] = 1
                else:
                    rx["lines"] = [{"drug_name": "合成薬C"}, {"drug_name": "合成薬C"}]
                    positions = [1, 2]
                    slot_change = projection["slots"][0]["changes"][0]["change"]
                    slot_change["current_position"] = 2
                assert order_packets.line_scopes(projection, rx, positions) == ({}, True)


class RealEvidence(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.serial = 0

    def key(self, label):
        self.serial += 1
        return f"{int(time.time() * 1000)}-synthetic-order-review-{label}-{self.serial}"

    def order_id(self, rx):
        row = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                              (rx["prescription_id"],)).fetchone()
        return row[0]

    def read_order(self, order_id, **params):
        session = {"auth_method": "session", "resident": True, "staff_id": self.w.actor}
        return homecare_api.read(self.db, "pharmacy/dispensing.order", {"id": order_id, **params},
                                 registry=kit.REGISTRY, allowed=None, actor_context=session)["record"]

    def diff(self, rx):
        return self.read_order(self.order_id(rx), part="pharmacist-diff")["pharmacist_diff"]

    def start_order(self, rx):
        order_id = self.order_id(rx)
        order = self.read_order(order_id)
        self.w.write("dispensing.step", {"id": order_id, "expected_version": order["version"],
                                         "step": order["step"], "action": "start"})

    def create_carryover(self, *, confirm=False, origins=("manual", "manual")):
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        before_lines = [_drug("A", started_on="2026-12-01", ended_on="2026-12-28"),
                        _drug("B", started_on="2026-12-01", ended_on="2026-12-28")]
        lines = [_drug("A", started_on="2026-12-29", ended_on="2027-01-25"),
                 _drug("B", started_on="2026-12-29", ended_on="2027-01-25")]
        source = self.w.create("2026-12-01", before_lines, prep_groups=[group])
        values = self.w.values("2026-12-29", lines)
        request = {"entry_route": "manual",
                   "previous": {key: source[key] for key in ("prescription_id", "version")}}
        offer = self.w.write("prescription.preview", {"values": values, "read_carryover": request})["read_carryover"]
        self.assertTrue(offer["proposals"]["prep_groups"])
        request.update(adopted=offer["proposals"], candidate_digest=offer["candidate_digest"])
        values["prep_groups"] = [group]
        patient_version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        params = {"read_carryover": request, "period_origins": [{"origin": value} for value in origins],
                  "period_context": {"generation": 1, "auto_used": True}, "expected_patient_version": patient_version}
        if confirm:
            params["confirm_periods"] = True
        body = self.w.request(values, **params)
        return source, self.w.write("prescription.create", body)["record"]

    def observe_packet(self, rx, day):
        visit = homecare_visits.create(self.db, kit.REGISTRY, {"patient_id": self.w.pid, "staff_id": self.w.actor,
                                                               "kind": "pharmacy.home_visit", "visit_date": day},
                                       actor=self.w.actor)
        catalog = pharmacy_api.read(self.db, "home-observations", {"patient": str(self.w.pid)}, registry=kit.REGISTRY)
        rows = sorted((row for row in catalog["targets"] if row["prescription_id"] == rx["prescription_id"]),
                      key=lambda row: row["position"])
        targets = [{key: row[key] for key in (*home._IDS, "digest")} for row in rows]
        packet = {"members": [_packet_member(row) for row in rows], "packets_per_dose": 1,
                  "starts_on": day, "ends_on": day}
        values = {"patient_id": self.w.pid, "visit_id": visit["visit_id"], "visit_version": visit["version"],
                  "place_kind": "calendar", "place": "自宅 居間", "timing": "morning", "starts_on": day,
                  "ends_on": day, "result": "set", "source": "direct", "precision": "minute",
                  "observed_at": day + "T10:00", "targets": targets, "packet": packet}
        request = {"actor": self.w.actor, "request_key": self.key("observation"), "expected_version": 0,
                   "values": values}
        return pharmacy_api.write(self.db, "home-observation.save", request, actor=self.w.actor,
                                  staff_id=self.w.actor, registry=kit.REGISTRY)["record"]

    def test_read_carryover_packaging_origin_survives_only_content_preserving_versions(self):
        source, record = self.create_carryover(confirm=True)
        self.assertEqual(record["version"], 2)
        before = self.db.total_changes
        diff = self.diff(record)
        self.assertEqual(self.db.total_changes, before)
        self.assertNotIn("packaging_origin", diff["unavailable_sources"])
        self.assertNotIn("period_origins", diff["unavailable_sources"])
        self.assertNotIn("evidence_recheck", diff["unavailable_sources"])
        self.assertEqual([t["evidence_recheck"] for t in diff["targets"]],
                         [dict(packaging="unchanged", dates="manual")] * 2)
        self.assertEqual([t["date_origin"]["origin"] for t in diff["targets"]], ["manual", "manual"])
        for position, target in enumerate(diff["targets"], 1):
            origin = target["packaging_origin"]
            self.assertIsNotNone(origin)
            self.assertEqual((origin["origin"], origin["evidence"], origin["prescription_version"]),
                             ("previous_carryover_proposal", "read_carryover", 2))
            self.assertEqual((origin["previous"]["prescription_id"], origin["previous"]["version"], origin["previous"]["position"]),
                             (source["prescription_id"], source["version"], position))
            self.assertEqual(origin["forms"][0]["kind"], "one_pack")

        lines = [_drug("A", days=7, started_on="2026-12-29", ended_on="2027-01-04", one_pack=False),
                 _drug("B", days=7, started_on="2026-12-29", ended_on="2027-01-04", one_pack=False)]
        self.w.update(record, lines=lines, prep_groups=[], mixes=[])
        changed = self.diff(record)
        self.assertIn("packaging_origin", changed["unavailable_sources"])
        self.assertTrue(all(target["packaging_origin"] == "basis_unrecorded" for target in changed["targets"]))

    def test_period_confirmation_retains_each_registered_origin_but_an_edit_back_does_not(self):
        _, record = self.create_carryover(origins=("manual", "manual_retype_auto"))
        original = self.diff(record)
        confirmed = pharmacy_prescriptions.confirm_periods(
            self.db, record["prescription_id"], expected_version=record["version"], actor=self.w.actor, registry=kit.REGISTRY)
        before = self.db.total_changes
        diff = self.diff(confirmed)
        self.assertEqual(diff, self.diff(confirmed))
        self.assertEqual(before, self.db.total_changes)
        self.assertEqual([t["date_origin"] for t in diff["targets"]], [t["date_origin"] for t in original["targets"]])
        self.assertEqual([t["date_origin"]["origin"] for t in diff["targets"]], ["manual", "manual_retype_auto"])
        self.assertNotIn("candidate_digest", json.dumps(diff))
        changed = self.w.update(confirmed, note="合成の追記")
        restored = self.w.update(changed, note="")
        self.assertEqual(review.dispensing.content_digest(confirmed), review.dispensing.content_digest(restored))
        seen = self.diff(restored)
        self.assertIn("period_origins", seen["unavailable_sources"])
        self.assertEqual([t["date_origin"] for t in seen["targets"]], ["unknown_draft"] * 2)

    def test_other_drug_correction_revokes_automatic_dates_but_preserves_packaging(self):
        from test_pharmacy_read_carryover_registration import ReadCarryoverApi

        case = ReadCarryoverApi()
        self.addCleanup(case.doCleanups)
        case.setUp()
        request, _ = case.combined(None, True)
        rx = case.w.write("prescription.create", request)["record"]
        order = case.db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                                (rx["prescription_id"],)).fetchone()[0]

        def read():
            before = case.db.total_changes
            session = dict(staff_id=case.w.actor, auth_method="session", resident=True)
            result = homecare_api.read(case.db, "pharmacy/dispensing.order", dict(id=order, part="pharmacist-diff"),
                                       registry=kit.REGISTRY, allowed=None, actor_context=session)
            self.assertEqual(before, case.db.total_changes)
            return result["record"]["pharmacist_diff"]["targets"][0]

        first = read()
        self.assertEqual(first["evidence_recheck"], dict(packaging="unchanged", dates="unchanged"))
        rows = [_drug("A", one_pack=True, started_on="2026-12-01", ended_on="2026-12-28"),
                _drug("B", 2, one_pack=True, days=21, started_on="2026-12-01", ended_on="2026-12-21")]
        changed = case.w.update(case.source, lines=rows, prep_groups=[case.group], mixes=[])
        self.assertIsNone(changed["period_confirmed_at"])
        after = read()
        self.assertEqual(after["date_origin"], first["date_origin"])
        self.assertEqual(after["evidence_recheck"], dict(packaging="unchanged", dates="changed"))
        self.assertEqual(after["recheck_points"], ["dates_source_changed"])

    def test_legacy_and_unreadable_period_evidence_have_distinct_states(self):
        _, rx = self.create_carryover(confirm=True)
        saved, _ = review._registered(self.db, self.w.pid, rx["prescription_id"])
        del saved["period_origins"]
        with patch.object(review, "_registered", return_value=(saved, None)):
            legacy = self.diff(rx)
        with patch.object(review, "_registered", side_effect=sqlite3.OperationalError("synthetic")):
            failure = self.diff(rx)
        for result, expected in ((legacy, "not_recorded"), (failure, "unavailable")):
            self.assertEqual([t["evidence_recheck"]["dates"] for t in result["targets"]], [expected] * 2)
            self.assertTrue(all(t["date_origin"] == "unknown_draft" for t in result["targets"]))

    def test_duplicate_or_missing_confirmation_never_authorizes_an_origin(self):
        _, rx = self.create_carryover(confirm=True)
        event = self.db.execute("SELECT event_id FROM audit_events WHERE entity_id=? "
                                "AND kind='pharmacy.prescription.confirm-periods'", (rx["prescription_id"],)).fetchone()[0]
        for clause in (f"WHERE event_id != {event}", f"UNION ALL SELECT * FROM main.audit_events WHERE event_id={event}"):
            with self.subTest(clause=clause):
                self.db.execute("CREATE TEMP VIEW audit_events AS SELECT * FROM main.audit_events " + clause)
                try:
                    diff = self.diff(rx)
                    self.assertIn("period_origins", diff["unavailable_sources"])
                    self.assertTrue(all(t["date_origin"] == "unknown_draft" for t in diff["targets"]))
                    self.assertTrue(all(t["evidence_recheck"]["dates"] == "conflict" for t in diff["targets"]))
                finally:
                    self.db.execute("DROP VIEW temp.audit_events")

    def test_partial_reflection_rechecks_a_changed_or_voided_destination(self):
        from test_pharmacy_zero_dispense_adjustments import _inquiry

        source = self.w.create("2026-11-09", [_drug("A"), _drug("B", 2)])
        target = self.w.create("2026-12-07", [_drug("A", days=21), _drug("B", 2)])
        _inquiry(self.w, source, target)

        def status():
            row, = self.diff(source)["inquiries"]
            return row["status_kind"]

        self.assertEqual(status(), "partially_reflected")
        changed = self.w.update(target, lines=[_drug("A", days=14), _drug("B", 2)], prep_groups=[], mixes=[])
        self.assertEqual(status(), "answered_pending_decision")
        reverted = self.w.update(changed, lines=[_drug("A", days=21), _drug("B", 2)], prep_groups=[], mixes=[])
        self.assertEqual(status(), "partially_reflected")
        pharmacy_prescriptions.void(self.db, reverted["prescription_id"], "wrong_patient", "",
                                    expected_version=reverted["version"], actor=self.w.actor)
        self.assertEqual(status(), "answered_pending_decision")

    def test_missing_previous_for_pending_change_does_not_prove_there_was_no_old_pack(self):
        unknown = {"role": "unknown", "relation": "unknown", "position": 1,
                   "confirmation": "pending", "evidence": "unknown", "pending_reason": "relation"}
        drugs = [_drug("A"), _drug("B")]
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        old = self.w.create("2026-12-01", drugs, prep_groups=[group])
        self.start_order(old)
        amended = self.w.update(old, medication_changes=[unknown])
        current = self.w.create("2026-12-08", [_drug("C")], changes=[unknown])
        for rx in (amended, current):
            before = self.db.total_changes
            diff = self.diff(rx)
            self.assertEqual(self.db.total_changes, before)
            self.assertIn("old_pack_review", diff["unavailable_sources"])
            self.assertTrue(all(row["old_pack_scope"] is None for row in diff["targets"]))

    def test_resume_alone_cannot_prove_there_is_no_old_packet(self):
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        prior = self.w.create("2026-12-01", [_drug("A"), _drug("B")], prep_groups=[group])
        self.start_order(prior)
        for pending in (False, True):
            with self.subTest(pending=pending):
                day = "2026-12-16" if pending else "2026-12-15"
                change = _item("resume", role="continue", start=day, previous=_ref(prior), timings=["morning"])
                if pending:
                    change.update(confirmation="pending", pending_reason="relation")
                rx = self.w.create(day, [_drug("A")], changes=[change])
                before = self.db.total_changes
                diff = self.diff(rx)
                self.assertEqual(self.db.total_changes, before)
                self.assertIn("old_pack_review", diff["unavailable_sources"])
                target, = diff["targets"]
                self.assertIsNone(target["old_pack_scope"])

    def test_an_unresolved_prior_does_not_hide_an_independent_verified_change(self):
        old = self.w.create("2026-12-01", [_drug("A", days=14, started_on="2026-12-01", ended_on="2026-12-14"),
                                           _drug("B", days=14, started_on="2026-12-01", ended_on="2026-12-14")],
                            prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}])
        self.start_order(old)
        change = _item("replace", position=1, role="temporary", previous=_ref(old), timings=["morning"],
                       start="2026-12-08", ends_on="2026-12-10", first_timing="morning", last_timing="morning")
        unknown = dict(role="unknown", relation="unknown", position=2, confirmation="pending",
                       evidence="unknown", pending_reason="relation")
        rx = self.w.create("2026-12-08", [_drug("C", days=3), _drug("D", rp=2)], changes=[change, unknown])
        before = self.db.total_changes
        diff = self.diff(rx)
        self.assertEqual(self.db.total_changes, before)
        self.assertIn("old_pack_review", diff["unavailable_sources"])
        first, second = diff["targets"]
        self.assertTrue(first["old_pack_scope"]["slots"])
        self.assertFalse(first["old_pack_scope"]["complete"])
        self.assertIsNone(second["old_pack_scope"])

    def test_stop_without_a_matching_old_order_keeps_the_change_unavailable(self):
        # 調剤指図が作られるようになる前の台帳を再現する。
        with patch("pharmacy_dispensing.from_registration_tx"):
            old = self.w.create("2026-12-01", [_drug("A", started_on="2026-12-01")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0], 0)
        stop = _item("stop", previous=_ref(old), start="2026-12-08")
        current = self.w.create("2026-12-08", [_drug("B")], changes=[stop])
        before = self.db.total_changes
        diff = self.diff(current)
        self.assertEqual(self.db.total_changes, before)
        self.assertIn("old_pack_review", diff["unavailable_sources"])
        self.assertEqual([row["target_key"] for row in diff["targets"]], ["line:1", "change:1"])
        self.assertTrue(all(row["old_pack_scope"] is None for row in diff["targets"]))

    def test_old_packet_scope_uses_same_version_real_packets_and_voiding_holds_it(self):
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}
        old_lines = [_drug("A", days=14, started_on="2026-12-01", ended_on="2026-12-14"),
                     _drug("B", days=14, started_on="2026-12-01", ended_on="2026-12-14")]
        old = self.w.create("2026-12-01", old_lines, prep_groups=[group])
        self.start_order(old)
        change = _item("replace", position=1, role="temporary", previous=_ref(old), timings=["morning"],
                       start="2026-12-08", ends_on="2026-12-10", first_timing="morning", last_timing="morning")
        current_lines = [_drug("C", days=3, started_on="2026-12-08", ended_on="2026-12-10")]
        current = self.w.create("2026-12-08", current_lines, changes=[change])
        self.observe_packet(old, "2026-12-08")

        before = self.db.total_changes
        diff = self.diff(current)
        self.assertEqual(self.db.total_changes, before)
        target, = diff["targets"]
        scope = target["old_pack_scope"]
        self.assertIsNotNone(scope)
        self.assertNotIn("old_pack_review", diff["unavailable_sources"])
        confirmed = [row for row in scope["slots"] if row["evidence"]["state"] == "confirmed"]
        self.assertTrue(confirmed)
        first = confirmed[0]
        self.assertEqual((first["day"], first["target"]["prescription_id"], first["target"]["prescription_version"],
                          first["target"]["position"]), ("2026-12-08", old["prescription_id"], old["version"], 1))
        self.assertEqual(first["evidence"]["candidates"][0]["packets"], 1)
        self.assertEqual(first["evidence"]["candidates"][0]["copacked_lines"][0]["drug_name"], "合成薬B")
        self.assertTrue(any(row["evidence"]["state"] == "unconfirmed" for row in scope["slots"]))
        self.assertNotIn("handling", scope)
        self.assertFalse(any(key in scope for key in ("collected", "re_setting", "delivered")))

        pharmacy_prescriptions.void(self.db, current["prescription_id"], "other", "合成の取消",
                                    expected_version=current["version"], actor=self.w.actor)
        voided = self.diff(current)
        self.assertIn("old_pack_review", voided["unavailable_sources"])
        self.assertTrue(all(row["old_pack_scope"] is None for row in voided["targets"]))
