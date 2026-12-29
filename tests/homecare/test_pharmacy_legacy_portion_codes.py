"""紙の原行との対応を保存していなかった処方を合成台帳で再現する。"""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, patient, staff, staff_and_patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_comparison as comparison
import pharmacy_drug_timeline as timeline
import pharmacy_life_timeline as life
import pharmacy_paper_lifecycle as paper
import pharmacy_prep as prep
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products
import pharmacy_sources as sources
from rx_testkit import historical, line


def _row(days, rp_no=1):
    return line(rp_no=rp_no, amount="2", portions=["1.5", "0.5"], per_day=2, days=days)


def _converted_row():
    row = _row(14)
    row["dosage"].update(standard_unit="mg", conversion="2")
    return row


def _origin(first_days=7):
    return paper.clean_paper_origin({"lines": [
        {"origin_key": f"{rp}:1", "origin_position": rp, "rp_no": rp, "seq": 1,
         "drug_name": "合成薬A", "drug_code": "690000001", "code_system": "mhlw_medicine",
         "usage": "合成用法", "form": "1", "per_day": 2, "days": days, "amount": "2", "unit": "錠",
         "portions": ["1.5", "0.5"], "portion_codes": codes}
        for rp, days, codes in ((1, first_days, ["C1", "C2"]), (2, 14, ["C2", "C1"]))
    ]})


def _single_split():
    origin = _origin()
    origin["lines"].pop()
    origin["split"] = {"current": 1, "total": 2}
    origin["lines"][0].update(amount="1", per_day=1, portions=[], portion_codes=[],
                              split_current=7, split_total=14, change_restrictions=["generic_prohibited"])
    return origin


class TestLegacyPortionCodes(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(products, "_lookup", lambda codes: {}))
        self.enterContext(patch.object(copying, "generic_resolver", lambda: None))
        self.db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        self.actor, self.pid = staff_and_patient(self.db)

    def _history(self, origin, *, stored=False, confirmed=False, registered=None, additional=(), price_links=()):
        # 旧版では原本の両行が残るが、登録明細には繰り上げたRP2の量だけが残る。
        values = {"patient_id": self.pid, "issued_on": "2026-12-17", "institution": "合成診療所",
                  "lines": [registered or _row(14), *additional]}
        if confirmed:
            proof = {"status": "confirmed", "confirmed_by": self.actor,
                     "evidence_date": values["issued_on"], "evidence_version": "合成原本1"}
            values["instructions"] = [{"kind": "processing", "status": "confirmed", "origin": {"kind": "manual"},
                                       "targets": [{"scope": "line", "number": 1}],
                                       "value": {"method": "crush", "confirmation": proof}}]
        digest = prescriptions.draft(self.db, values)["digest"]
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)
        key = saved["prescription_id"]
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, origin, price_links=price_links)
            if stored:
                # 対応表がなく、振り直したRP番号で取得した時点が明細に保存済みの旧版。
                dosage = {**saved["lines"][0]["dosage"], "portion_codes": ["C1", "C2"]}
                self.db.execute("UPDATE pharmacy_prescription_lines SET dosage=? WHERE prescription_id=?",
                                (json.dumps(dosage), key))
        record, = pharmacy_api.read(self.db, "prescriptions", {"patient": str(self.pid), "id": str(key)},
                                     registry=REGISTRY)["items"]
        if stored:
            self.assertEqual(record["lines"][0]["portion_codes"], ["C1", "C2"])
        else:
            self.assertNotIn("portion_codes", record["lines"][0])
        return record

    def _previous_do(self, record, *, timed):
        key = record["prescription_id"]
        values = {"patient_id": self.pid, "issued_on": "2026-12-31", "institution": record["institution"],
                  "copied_from": key, "lines": record["lines"], "prep_groups": [], "mixes": []}
        if timed:
            values["copy_row_ids"] = [1]
        source_key = sources.group_key(record["source_id"], record["institution"], record["department"])
        checks = {"expected_source_version": record["version"], "expected_previous_key": source_key}
        shown = prescriptions.draft(self.db, values, **checks)
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"], **checks)
        actual = prescriptions.prescription(self.db, saved["prescription_id"])
        self.assertEqual(actual["lines"], shown["lines"])
        self.assertNotIn("paper_origin", actual)
        return actual["lines"][0]

    def _clerk_memo(self, origin, *, confirmed=False):
        before = self._history(origin, stored=True, confirmed=confirmed)
        clerk = staff(self.db, self.actor)["staff_id"]
        key = before["prescription_id"]
        body = {"id": key, "expected_version": 1, "values": {"note": "合成メモ"}}
        shown = pharmacy_api.write(self.db, "prescription.preview", body, actor=clerk, registry=REGISTRY)
        self.assertEqual(shown["lines"], before["lines"])
        self.assertEqual(shown["three_layer"]["layers"]["registered"]["lines"][0]["portion_codes"], ["C1", "C2"])
        # メモだけなら確認用の値を送らなくても保存でき、用量の保存形式も変わらない。
        sql = "SELECT dosage FROM pharmacy_prescription_lines WHERE prescription_id=?"
        raw = self.db.execute(sql, (key,)).fetchone()[0]
        saved = pharmacy_api.write(self.db, "prescription.update", body, actor=clerk, registry=REGISTRY)["record"]
        self.assertEqual(self.db.execute(sql, (key,)).fetchone()[0], raw)
        self.assertEqual((saved["note"], saved["version"]), ("合成メモ", 2))
        for field in ("lines", "paper_origin", "instructions"):
            self.assertEqual(saved.get(field), before.get(field))
        with self.assertRaises(Conflict):
            pharmacy_api.write(self.db, "prescription.update", body, actor=clerk, registry=REGISTRY)
        event, = self.db.execute("SELECT actor_staff_id,before_json,after_json FROM audit_events "
                                 "WHERE kind='pharmacy.prescription.update' AND entity_id=?", (key,))
        self.assertEqual(event["actor_staff_id"], clerk)
        for field in ("before_json", "after_json"):
            self.assertEqual(json.loads(event[field])["lines"], before["lines"])
        return saved

    def test_note_keeps_stored_codes_even_when_another_paper_row_now_matches(self):
        saved = self._clerk_memo(_origin())
        self.assertEqual(self._previous_do(saved, timed=True)["portion_codes"], ["C1", "C2"])

    def test_note_keeps_stored_codes_even_when_the_paper_row_is_ambiguous(self):
        self._clerk_memo(_origin(first_days=14))

    def _gaps(self):
        values = {"patient_id": self.pid, "issued_on": "2026-12-01", "institution": "合成診療所",
                  "prescription_kind": "regular",
                  "lines": [line("合成薬A", days=14), line("合成薬B", drug_code="690000002", days=14)]}
        prescriptions.create(self.db, values, actor=self.actor)
        values.update(issued_on="2026-12-17", prep_groups=[
            {"group_no": 1, "kind": "crush", "positions": [1]},
            {"group_no": 2, "kind": "one_pack", "positions": [2]}])
        saved = prescriptions.create(self.db, values, actor=self.actor)
        key = saved["prescription_id"]
        with transaction(self.db):
            for table in ("pharmacy_prescription_lines", "pharmacy_prescription_prep_members"):
                self.db.execute(f"UPDATE {table} SET position=3 WHERE prescription_id=? AND position=2", (key,))
                self.db.execute(f"UPDATE {table} SET position=2 WHERE prescription_id=? AND position=1", (key,))
        return saved

    def _packing_gap(self, number=3, *, create_order=False):
        drugs = [line(name, drug_code="69000000" + str(i), started_on="2026-12-01", days=14)
                 for i, name in enumerate(("合成旧薬", "合成薬A", "合成薬B"), 1)]
        item = {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
                "targets": [{"scope": "line", "number": number}], "value": {"method": "one_pack"}}
        values = {"patient_id": self.pid, "issued_on": "2026-12-01", "lines": drugs, "instructions": [item]}
        digest = prescriptions.draft(self.db, values)["digest"]
        key = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)["prescription_id"]
        if create_order:
            pharmacy_api.write(self.db, "dispensing.create", {"prescription": key, "expected_version": 1}, actor=self.actor)
        with transaction(self.db):
            self.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1", (key,))
        return key

    def test_sparse_instruction_follows_its_working_edition_across_metadata_updates(self):
        db, actor = self.db, self.actor
        for operation in ("period", "restore", "receipt"):
            with self.subTest(operation=operation):
                key = self._packing_gap()
                if operation == "period":
                    rx = prescriptions.confirm_periods(db, key, expected_version=1, actor=actor, registry=REGISTRY)
                elif operation == "restore":
                    prescriptions.void(db, key, "entry_error", "", expected_version=1, actor=actor)
                    rx = prescriptions.restore(db, key, "合成の取消訂正", expected_version=2, actor=actor)
                else:
                    receipt = pharmacy_api.write(db, "receipt.record", {"values": {
                        "patient_id": self.pid, "channel": "fax", "received_at": "2026-12-01T09:00"}}, actor=actor)["record"]
                    pharmacy_api.write(db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": 1,
                                                           "prescription": key}, actor=actor)
                    rx = prescriptions.prescription(db, key)
                self.assertNotIn("instruction_positions", rx)
                self.assertTrue(all("position" not in row for row in rx["lines"]))
                order = pharmacy_api.write(db, "dispensing.create", {
                    "prescription": key, "expected_version": rx["version"]}, actor=actor)["record"]
                pharmacy_api.write(db, "dispensing.step", {"id": order["order_id"], "expected_version": order["version"],
                                                          "step": order["step"], "action": "start"}, actor=actor)
                edit = {"instructions": [dict(rx["instructions"][0], value={"method": "excluded"})]}
                shown = prescriptions.draft(db, edit, prescription_id=key)
                saved = prescriptions.update(db, key, edit, expected_version=rx["version"], actor=actor,
                                             expected_digest=shown["digest"])
                after, = dispensing.for_prescription(db, saved)
                summary = after["instruction_summary"]
                self.assertTrue(after["changed"] and summary["changed"] and summary["requires_recheck"])
                change, = summary["items"]
                self.assertEqual(change["targets"], [{"scope": "line", "number": 2}])
                self.assertEqual(change["changed_axes"], ["method"])

    def _schedule_gap(self, number):
        drugs = [line("合成薬A", days=14), line("合成薬B", drug_code="690000002", days=14)]
        values = {"patient_id": self.pid, "issued_on": "2026-12-01", "institution": "合成診療所",
                  "lines": drugs}
        prescriptions.create(self.db, values, actor=self.actor)
        values.update(issued_on="2026-12-17", lines=[line("合成旧薬", drug_code="690000003", days=14), *drugs],
                      instructions=[{"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                                     "targets": [{"scope": "line", "number": number}],
                                     "starts_on": "2026-12-20", "value": {"pattern": "daily",
                                                                          "start_basis": "specified_date"}}])
        digest = prescriptions.draft(self.db, values)["digest"]
        key = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)["prescription_id"]
        with transaction(self.db):
            self.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1", (key,))
        return key

    def _assert_schedule(self, key, name, stored):
        report = timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-24")
        items = [item for row in report["rows"] for item in row["items"] if item["prescription_id"] == key]
        self.assertEqual([(i["drug_name"], i["position"]) for i in items if i.get("schedules")], [(name, stored)])
        self.assertEqual([i["drug_name"] for i in items if "服用スケジュール" in " ".join(i["changes"] or [])], [name])
        self.assertEqual([i["drug_name"] for i in items if i["start"] == "2026-12-20"], [name])
        active = {item["drug_name"] for item in life._orders(self.db, self.pid, "2026-12-18")
                  if item["prescription_id"] == key}
        self.assertEqual(active, {"合成薬A", "合成薬B"} - {name})

    def _check_schedule_gap(self, target, name):
        key = self._schedule_gap(target)
        self._assert_schedule(key, name, target)
        values = {"note": "合成メモ"}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["instructions"][0]["targets"], [{"scope": "line", "number": target - 1}])
        result = prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor,
                                      expected_digest=shown["digest"])
        self.assertEqual(result["instructions"], shown["instructions"])
        self._assert_schedule(key, name, target - 1)

    def test_schedule_on_first_remaining_drug_does_not_move_to_the_second(self):
        self._check_schedule_gap(2, "合成薬A")

    def test_schedule_on_last_remaining_drug_keeps_its_timeline(self):
        self._check_schedule_gap(3, "合成薬B")

    def test_missing_schedule_target_cannot_be_reassigned_to_a_new_first_drug(self):
        key = self._schedule_gap(1)
        items = prescriptions.for_patient(self.db, self.pid)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["unreadable_targets"], ["instructions.1.targets"])
        self.assertNotIn("instructions", items[0])
        self.assertNotIn("unreadable_targets", items[1])
        self.assertFalse(sources.previous_for_patient(self.db, self.pid))
        report = timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-24")
        self.assertEqual(report["prep_unreadable"], 1)
        self.assertTrue(any(item["prescription_id"] == items[1]["prescription_id"]
                            for row in report["rows"] for item in row["items"]))
        seen = [row for row in life._orders(self.db, self.pid, "2026-12-18") if row["prescription_id"] == key]
        self.assertEqual([row["timing"] for row in seen], ["unknown", "unknown"])
        with self.assertRaises(InvalidFields):
            prescriptions.draft(self.db, {"note": "合成メモ"}, prescription_id=key)
        with self.assertRaises(InvalidFields):
            prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertEqual(self.db.execute("SELECT version FROM pharmacy_prescriptions WHERE prescription_id=?",
                                         (key,)).fetchone()[0], 1)

    def test_missing_line_keeps_the_board_readable_and_only_the_broken_course_blocked(self):
        key = self._packing_gap(1, create_order=True)
        good = self._packing_gap(3, create_order=True)
        rows = pharmacy_api.read(self.db, "dispensing.board", {"patient": self.pid}, registry=REGISTRY)["items"]
        by_key = {item["prescription_id"]: item for item in rows}
        order = by_key[key]
        self.assertFalse(order["ready"])
        self.assertTrue(order["stale"])
        self.assertEqual(order["blocked_reasons"], [{"kind": "instruction", "reason": "missing_target", "targets": []}])
        self.assertFalse(by_key[good]["blocked_reasons"])
        base = {"id": order["order_id"], "expected_version": order["version"]}
        for op, extra in [("dispensing.step", {"step": order["step"], "action": "start"}),
                          ("dispensing.step", {"step": order["step"], "action": "restart"}),
                          ("dispensing.issue", {"sheet": "work"})]:
            with self.assertRaisesRegex(Conflict, "unconfirmed_instruction"):
                pharmacy_api.write(self.db, op, base | extra, actor=self.actor, registry=REGISTRY)
        with self.assertRaises(InvalidFields):
            prescriptions.confirm_periods(self.db, key, expected_version=1, actor=self.actor, registry=REGISTRY)
        request = {"id": key, "kind": "entry_error", "expected_version": 1, "expected_patient_id": self.pid}
        with self.assertRaises(Conflict):
            pharmacy_api.write(self.db, "prescription.void", request | {"expected_version": 9}, actor=self.actor)
        voided = pharmacy_api.write(self.db, "prescription.void", request, actor=self.actor)["record"]
        self.assertEqual(voided["void_kind"], "entry_error")
        with self.assertRaises(InvalidFields):
            prescriptions.restore(self.db, key, "合成", expected_version=voided["version"], actor=self.actor)
        cancelled = pharmacy_api.write(self.db, "dispensing.cancel", base | {"reason": "合成取消"}, actor=self.actor)
        self.assertEqual(cancelled["record"]["status"], "cancelled")

    def test_gapped_mix_keeps_components_diluent_and_original_seal(self):
        volume = {"amount": "1", "unit": "mL", "basis": "product", "meaning": "preparation"}
        drugs = [line("合成注射薬" + name, form="5", unit="本", total_quantity=1, total_unit="本",
                      drug_code=f"69000000{n}", route="intravenous") for n, name in enumerate("甲乙丙", 1)]
        mixture = {"kind": "injection_mix", "status": "confirmed", "origin": {"kind": "manual"},
                   "targets": [{"scope": "rp", "number": 1}],
                   "value": {"prep_mode": "single_fill", "bags": 1,
                             "components": [{"line_no": 3, "role": "active", "withdraw_volume": volume}],
                             "diluent": {"line_no": 2, "name": "合成溶解液", "volume": volume, "mode": "added"}}}
        values = {"patient_id": self.pid, "issued_on": "2026-12-17", "institution": "合成診療所",
                  "lines": drugs, "instructions": [mixture]}
        digest = prescriptions.draft(self.db, values)["digest"]
        key = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)["prescription_id"]
        with transaction(self.db):
            self.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1", (key,))
        values = {"note": "合成メモ"}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        current = prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor,
                                       expected_digest=shown["digest"])
        for rx in (shown, current):
            order = rx["instructions"][0]
            self.assertEqual(order["targets"], mixture["targets"])
            self.assertEqual(order["value"]["components"][0]["line_no"], 2)
            self.assertEqual(order["value"]["diluent"]["line_no"], 1)
        seals = [json.loads(r[0]) for r in self.db.execute(
            "SELECT details FROM pharmacy_instructions WHERE owner_kind='prescription' AND owner_id=? ORDER BY version",
            (key,))]
        self.assertEqual([(v["components"][0]["line_no"], v["diluent"]["line_no"]) for v in seals], [(3, 2), (2, 1)])

    def _group_drugs(self, key):
        return [tuple(row) for row in self.db.execute(
            "SELECT group_no, position, drug_name FROM pharmacy_prescription_prep_members "
            "JOIN pharmacy_prescription_lines USING (prescription_id, position) "
            "WHERE prescription_id=? ORDER BY group_no", (key,))]

    def _check_timeline(self, key, first):
        report = timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-24")
        changes = {item["position"]: " ".join(item["changes"] or [])
                   for row in report["rows"] for item in row["items"] if item["prescription_id"] == key}
        self.assertIn("粉砕", changes[first])
        self.assertNotIn("粉砕", changes[first + 1])
        self.assertIn("一包化", changes[first + 1])
        self.assertNotIn("一包化", changes[first])
        self.assertEqual(report["prep_changes"], prep.changes(
            self.db, self.pid, start="2026-12-01", end="2026-12-31")["items"])

    def test_note_cannot_move_a_crush_mark_to_the_next_drug(self):
        key = self._gaps()["prescription_id"]
        with transaction(self.db):
            for table in ("pharmacy_prescription_prep_members", "pharmacy_prescription_prep_groups"):
                self.db.execute(f"DELETE FROM {table} WHERE prescription_id=? AND group_no=2", (key,))
        self.assertEqual(self._group_drugs(key), [(1, 2, "合成薬A")])
        prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertEqual(self._group_drugs(key), [(1, 1, "合成薬A")])

    def test_gaps_follow_the_same_drugs_through_preview_and_save(self):
        saved = self._gaps()
        key = saved["prescription_id"]
        values = {"note": "合成メモ"}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["prep_groups"], saved["prep_groups"])
        self.assertEqual(self._group_drugs(key), [(1, 2, "合成薬A"), (2, 3, "合成薬B")])
        result = prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor,
                                      expected_digest=shown["digest"])
        self.assertEqual(self._group_drugs(key), [(1, 1, "合成薬A"), (2, 2, "合成薬B")])
        self.assertEqual(result["lines"], saved["lines"])
        self._check_timeline(key, 1)

    def test_gapped_history_and_editor_agree_with_the_original_timeline(self):
        saved = self._gaps()
        key = saved["prescription_id"]
        self._check_timeline(key, 2)
        current = prescriptions.prescription(self.db, key)
        self.assertEqual(current["prep_groups"], saved["prep_groups"])
        self.assertTrue(all("position" not in row for row in current["lines"]))
        echoed = {k: current[k] for k in ("lines", "prep_groups", "mixes")}
        draft = prescriptions.draft(self.db, echoed, prescription_id=key)
        self.assertEqual(draft["prep_groups"], saved["prep_groups"])
        prescriptions.update(self.db, key, echoed, expected_version=1, actor=self.actor,
                             expected_digest=draft["digest"])
        self.assertEqual(self._group_drugs(key), [(1, 1, "合成薬A"), (2, 2, "合成薬B")])

    def test_missing_group_member_is_not_reassigned_to_a_different_drug(self):
        key = self._gaps()["prescription_id"]
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_prep_members SET position=1 "
                            "WHERE prescription_id=? AND group_no=1", (key,))
        with self.assertRaises(InvalidFields) as missing:
            prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertIn("prep_groups.1.positions", missing.exception.fields)
        reviewed = prescriptions.prescription(self.db, key, for_review=True)
        self.assertEqual(reviewed["unreadable_targets"], ["prep_groups.1.positions"])
        self.assertEqual(reviewed["prep_groups"], [])
        self.assertNotIn(key, [row["prescription_id"] for row in sources.previous_for_patient(self.db, self.pid)])
        self.assertEqual(self._group_drugs(key), [(2, 3, "合成薬B")])

    def test_replacing_noncontiguous_positions_keeps_the_stored_times(self):
        before = self._history(_origin(first_days=14), stored=True)
        key = before["prescription_id"]
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_lines SET position=6 WHERE prescription_id=?", (key,))
        saved = prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertEqual(saved["lines"], before["lines"])
        self.assertNotIn("position", saved["lines"][0])
        line, = prescriptions.prescription(self.db, key, positions=True)["lines"]
        self.assertEqual((line["position"], line["portion_codes"]), (1, ["C1", "C2"]))

    def test_note_keeps_processing_confirmation_but_correcting_the_times_requires_review(self):
        saved = self._clerk_memo(_origin(), confirmed=True)
        key = saved["prescription_id"]
        edited = deepcopy(saved["paper_origin"])
        edited["lines"][1]["portion_codes"] = ["C3", "C4"]
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, {"paper_origin": edited}, prescription_id=key)
        self.assertEqual(error.exception.fields, ["instructions.1.reconfirm"])
        self.assertEqual(prescriptions.prescription(self.db, key)["version"], 2)

    def test_unchanged_editor_rows_keep_saved_codes_and_reject_forged_codes(self):
        before = self._history(_origin(), stored=True)
        key = before["prescription_id"]
        values = {"note": "合成メモ", "paper_origin": before["paper_origin"], "prep_groups": [], "mixes": [],
                  "lines": deepcopy(before["lines"])}
        echoed = prescriptions.draft(self.db, values, prescription_id=key)
        values["lines"][0].pop("portion_codes")
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["lines"], before["lines"])
        self.assertEqual(echoed["digest"], shown["digest"])
        with self.assertRaises(InvalidFields) as missing:
            prescriptions.update(self.db, key, values, actor=self.actor, expected_version=1)
        self.assertEqual(missing.exception.fields, ["expected_digest"])
        checked = {"actor": self.actor, "expected_version": 1, "expected_digest": shown["digest"]}
        forged = {**values, "lines": [{**values["lines"][0], "portion_codes": ["C2", "C1"]}]}
        with self.assertRaises(InvalidFields) as error:
            prescriptions.update(self.db, key, forged, **checked)
        self.assertEqual(error.exception.fields, ["lines.1.portion_codes"])
        saved = prescriptions.update(self.db, key, values, **checked)
        self.assertEqual(saved["lines"], before["lines"])

    def test_line_comment_preserves_saved_codes_without_inferring_a_conversion(self):
        original = _origin(first_days=14)
        original["lines"].pop()
        before = self._history(original, stored=True, registered=_converted_row())
        key = before["prescription_id"]
        edited = {**before["lines"][0], "comment": "合成コメント"}
        codes = edited.pop("portion_codes")
        values = {"lines": [edited], "prep_groups": [], "mixes": [], "paper_origin": before["paper_origin"]}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["lines"][0]["portion_codes"], codes)
        self.assertIsNone(shown["three_layer"]["layers"]["registered"]["lines"][0]["origin_position"])
        self.assertEqual(paper.registered_codes({"paper_origin": original, "lines": [edited]}), [[]])
        for change in ({"days": 7}, {"usage": "合成別用法"}, {"dosage": {**edited["dosage"], "conversion": "3"}},
                       {"portion_codes": ["C2", "C1"]}):
            with self.subTest(change=change), self.assertRaises(InvalidFields):
                prescriptions.draft(self.db, {**values, "lines": [{**edited, **change}]}, prescription_id=key)
        prescriptions.update(self.db, key, values, actor=self.actor, expected_version=1, expected_digest=shown["digest"])
        saved = prescriptions.prescription(self.db, key)
        self.assertEqual(saved["lines"], [{**edited, "portion_codes": codes}])
        self.assertEqual(self._previous_do(saved, timed=True)["portion_codes"], codes)

    def test_linked_yj_comment_keeps_the_saved_times_even_when_the_paper_has_them_in_reverse(self):
        yj = {"code_system": "yj", "drug_code": "9990000F1001"}
        links = [["yj", yj["drug_code"], "690000001", "合成薬A"]]
        for matched in (False, True):
            with self.subTest(matched=matched):
                self.pid = patient(self.db, self.actor)["patient_id"]
                origin = _origin()
                if matched:
                    for row in origin["lines"]:
                        row.update(yj)
                before = self._history(origin, stored=True, registered={**_row(14), **yj}, price_links=links)
                key = before["prescription_id"]
                edited = {**before["lines"][0], "comment": "合成コメント"}
                codes = edited.pop("portion_codes")
                values = {"lines": [edited], "prep_groups": [], "mixes": [], "paper_origin": before["paper_origin"]}
                shown = prescriptions.draft(self.db, values, prescription_id=key)
                self.assertEqual(shown["lines"], [{**edited, "portion_codes": codes}])
                checked = {"actor": self.actor, "expected_version": 1, "expected_digest": shown["digest"]}
                forged = {**values, "lines": [{**edited, "portion_codes": ["C2", "C1"]}]}
                with self.assertRaises(InvalidFields) as error:
                    prescriptions.update(self.db, key, forged, **checked)
                self.assertEqual(error.exception.fields, ["lines.1.portion_codes"])
                prescriptions.update(self.db, key, values, **checked)
                saved, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "id": key},
                                            registry=REGISTRY)["items"]
                self.assertEqual(saved["lines"], shown["lines"])
                registered, = saved["three_layer"]["layers"]["registered"]["lines"]
                self.assertEqual((registered["origin_position"], registered["portion_codes"]),
                                 (2 if matched else None, codes))
                self.assertEqual(self._previous_do(saved, timed=True)["portion_codes"], codes)

    def test_verified_code_switch_keeps_the_converted_rows_times_in_both_directions(self):
        links = [["yj", "9990000F1001", "690000001", "合成薬A"]]
        saved = self._history(_origin(), stored=True, registered=_converted_row(), price_links=links)
        key = saved["prescription_id"]
        for system, code in (("yj", "9990000F1001"), ("mhlw_medicine", "690000001")):
            edited = {**saved["lines"][0], "code_system": system, "drug_code": code}
            edited.pop("portion_codes")
            values = {"lines": [edited], "prep_groups": [], "mixes": [], "paper_origin": saved["paper_origin"]}
            shown = prescriptions.draft(self.db, values, prescription_id=key)
            self.assertIsNone(shown["three_layer"]["layers"]["registered"]["lines"][0]["origin_position"])
            self.assertEqual(shown["lines"], [{**edited, "portion_codes": ["C1", "C2"]}])
            saved = prescriptions.update(self.db, key, values, actor=self.actor, expected_version=saved["version"],
                                         expected_digest=shown["digest"])
            self.assertEqual(saved["lines"], shown["lines"])
        self.assertEqual(self._previous_do(saved, timed=True)["portion_codes"], ["C1", "C2"])

    def test_unresolved_saved_times_block_an_unverified_code_switch_but_not_a_distinct_drug(self):
        before = self._history(_origin(), stored=True, registered=_converted_row())
        key = before["prescription_id"]
        self.assertIsNone(before["three_layer"]["layers"]["registered"]["lines"][0]["origin_position"])
        edited = {**before["lines"][0], "code_system": "yj", "drug_code": "9990000F1001"}
        edited.pop("portion_codes")
        other = {**edited, "drug_name": "合成薬B"}
        values = {"lines": [other], "prep_groups": [], "mixes": [], "paper_origin": before["paper_origin"]}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        checked = {"actor": self.actor, "expected_version": 1, "expected_digest": shown["digest"]}
        for name in ("合成薬A", "合成薬Ａ「甲１」"):
            ambiguous = {**values, "lines": [{**edited, "drug_name": name}]}
            with self.subTest(name=name):
                with self.assertRaises(InvalidFields) as preview:
                    prescriptions.draft(self.db, ambiguous, prescription_id=key)
                with self.assertRaises(InvalidFields) as save:
                    prescriptions.update(self.db, key, ambiguous, **checked)
                self.assertEqual(preview.exception.fields, ["paper_origin"])
                self.assertEqual(save.exception.fields, ["paper_origin"])
        unchanged = prescriptions.prescription(self.db, key)
        self.assertEqual((unchanged["version"], unchanged["lines"]), (1, before["lines"]))
        self.assertEqual(self._previous_do(unchanged, timed=True)["portion_codes"], ["C1", "C2"])
        saved = prescriptions.update(self.db, key, values, **checked)
        self.assertEqual(saved["lines"], [other])
        self.assertEqual(paper.registered_codes(saved), [[]])

    def test_reordered_portions_still_require_the_original_and_matching_doses(self):
        before = self._history(_origin(), stored=True)
        key = before["prescription_id"]
        rows = deepcopy(before["lines"])
        rows[0].pop("portion_codes")
        rows[0]["dosage"]["portions"].reverse()
        values = {"lines": rows, "prep_groups": [], "mixes": []}
        with self.assertRaisesRegex(ValueError, "^stale_client$"):
            prescriptions.draft(self.db, values, prescription_id=key)
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, {**values, "paper_origin": before["paper_origin"]}, prescription_id=key)
        self.assertEqual(error.exception.fields, ["paper_origin"])

    def test_only_a_reviewed_correction_can_replace_the_stored_times(self):
        before = self._history(_origin(), stored=True)
        key = before["prescription_id"]
        old = prescriptions.draft(self.db, {"note": "合成メモ"}, prescription_id=key)
        edited = deepcopy(before["paper_origin"])
        edited["lines"][1]["portion_codes"] = ["C3", "C4"]
        values = {"paper_origin": edited}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["lines"][0]["portion_codes"], ["C3", "C4"])
        for check in ({}, {"expected_digest": old["digest"]}):
            with self.assertRaises(InvalidFields) as error:
                prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor, **check)
            self.assertEqual(error.exception.fields, ["expected_digest"])
        saved = prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor,
                                     expected_digest=shown["digest"])
        self.assertEqual(saved["lines"], shown["lines"])
        self.assertEqual(saved["paper_origin"]["version"], 2)
        self.assertEqual(paper.original_paper_origin(self.db, key), before["paper_origin"])

    def test_renumbered_course_uses_its_own_codes_in_history_copy_comparison_and_do(self):
        record = self._history(_origin())
        key = record["prescription_id"]
        original = prescriptions.prescription(self.db, key)
        copied = self._previous_do(record, timed=True)
        self.assertEqual(copied["portion_codes"], ["C2", "C1"])
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((registered["origin_position"], registered["portion_codes"]), (2, ["C2", "C1"]))
        self.assertEqual(comparison.comparison_lines(record, [1], [])[0][0]["portion_codes"], ["C2", "C1"])
        for fmt in ("line", "full"):
            review = copying.review(self.db, key, fmt)
            text = copying.copy_text(self.db, key, fmt, actor=self.actor, expected_digest=review["digest"])["text"]
            self.assertIn("14日分", text)
            self.assertIn("1.5錠（時点コード C2）・0.5錠（時点コード C1）", text)
            self.assertNotIn("1.5錠（時点コード C1）", text)
        self.assertEqual(prescriptions.prescription(self.db, key), original)

    def test_previous_fill_uses_the_original_doses_after_renumbering(self):
        origin = _origin(first_days=14)
        origin["lines"][0]["portions"].reverse()
        record = self._history(origin)
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        previous, = sources.previous_for_patient(self.db, self.pid)
        dose, = previous["fill_basis"]["doses"]
        self.assertEqual((dose["position"], dose["original"]), (1, 2))
        self.assertEqual(dose["original"], registered["origin_position"])

    def test_equal_doses_follow_the_amount_and_days_instead_of_the_reused_rp(self):
        origin = _origin()
        for i, row in enumerate(origin["lines"], 1):
            row.update(amount=str(i), per_day=1, portions=[], portion_codes=[])
        drug = line(days=14, amount="2", per_day=1)
        for amount, days, expected in (("1", 7, 2), ("2", 7, 2), ("1", 14, 2), ("2", 14, None)):
            with self.subTest(amount=amount, days=days):
                self.pid = patient(self.db, self.actor)["patient_id"]
                origin["lines"][0].update(amount=amount, days=days)
                record = self._history(origin, registered=drug)
                registered, = record["three_layer"]["layers"]["registered"]["lines"]
                previous, = sources.previous_for_patient(self.db, self.pid)
                self.assertEqual(previous["prescription_id"], record["prescription_id"])
                self.assertEqual(previous["fill_basis"]["doses"][0]["original"], expected)
                self.assertEqual(registered["origin_position"], expected)
                if expected is None:
                    self.assertNotIn(registered["origin_key"], {"1:1", "2:1"})

    def test_corrected_usage_cannot_move_a_different_courses_split_or_brand_preference(self):
        origin = _origin()
        origin["split"] = {"current": 1, "total": 2}
        for i, row in enumerate(origin["lines"], 1):
            row.update(amount=str(i), per_day=1, portions=[], portion_codes=[], split_current=row["days"],
                       split_total=28, usage="合成用法" if i == 1 else "合成用法夕", brand_preference=i == 1)
        # 第2剤だけを繰り上げ、用法を第1剤と同じに訂正した旧版。量と日数は第2剤のまま。
        record = self._history(origin, registered=line(days=14, amount="2", per_day=1))
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertIsNone(registered["origin_position"])
        self.assertIsNone(registered["split_current"])
        self.assertIsNone(registered["split_total"])
        self.assertFalse(registered["brand_preference"])
        previous, = sources.previous_for_patient(self.db, self.pid)
        self.assertIsNone(previous["fill_basis"]["doses"][0]["original"])

    def test_day_correction_cannot_switch_to_the_other_courses_instructions(self):
        original = _origin()
        original["split"] = {"current": 1, "total": 2}
        for row, days in zip(original["lines"], (14, 7), strict=True):
            row.update(days=days, amount="1", per_day=1, portions=[], portion_codes=[],
                       split_current=days, split_total=2 * days)
        original["lines"][0]["change_restrictions"] = ["generic_prohibited"]
        original["lines"][1]["brand_preference"] = True
        before = self._history(original, registered=line(days=14, per_day=1))
        key = before["prescription_id"]
        values = {"lines": [{**before["lines"][0], "days": 7}], "paper_origin": before["paper_origin"],
                  "prep_groups": [], "mixes": []}
        with self.assertRaises(InvalidFields) as preview:
            prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(preview.exception.fields, ["paper_origin"])
        with self.assertRaises(InvalidFields) as save:
            prescriptions.update(self.db, key, values, actor=self.actor, expected_version=1)
        self.assertEqual(save.exception.fields, ["paper_origin"])
        after = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "id": key, "previous": "1"},
                                  registry=REGISTRY)
        record, = after["items"]
        self.assertEqual(record["version"], 1)
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((registered["origin_position"], registered["split_current"], registered["split_total"]),
                         (1, 14, 28))
        self.assertEqual(registered["change_restrictions"], ["generic_prohibited"])
        self.assertFalse(registered["brand_preference"])
        self.assertEqual(after["previous"][0]["fill_basis"]["doses"][0]["original"], 1)

    def test_reordering_two_registered_courses_keeps_the_only_paper_row_with_its_dose(self):
        before = self._history(_single_split(), registered=line(days=7, per_day=1),
                               additional=[line(rp_no=2, days=14, per_day=1, usage="合成別用法")])
        key = before["prescription_id"]
        first, other = before["lines"]
        reordered = [{**other, "rp_no": 1}, {**first, "rp_no": 2}]
        edit = {"paper_origin": before["paper_origin"], "prep_groups": [], "mixes": [], "lines": reordered}
        # 別用法だけを残すと、同じ製品・原行の組でも指示の受け手が替わる。
        removed = {**edit, "lines": reordered[:1]}
        changed = deepcopy(edit)
        changed["paper_origin"]["lines"][0].update(days=14, usage=other["usage"])
        for invalid in (removed, changed):
            with self.assertRaises(InvalidFields) as preview:
                prescriptions.draft(self.db, invalid, prescription_id=key)
            self.assertEqual(preview.exception.fields, ["paper_origin"])
            with self.assertRaises(InvalidFields) as save:
                prescriptions.update(self.db, key, invalid, actor=self.actor, expected_version=1)
            self.assertEqual(save.exception.fields, ["paper_origin"])
        shown = prescriptions.draft(self.db, edit, prescription_id=key)
        prescriptions.update(self.db, key, edit, actor=self.actor, expected_version=1, expected_digest=shown["digest"])
        after = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "id": key, "previous": "1"},
                                  registry=REGISTRY)
        for view in (shown, after["items"][0]):
            rows = view["three_layer"]["layers"]["registered"]["lines"]
            self.assertEqual([(r["days"], r["origin_position"], r["split_current"], r["change_restrictions"])
                              for r in rows], [(14, None, None, []), (7, 1, 7, ["generic_prohibited"])])
        self.assertEqual([row["original"] for row in after["previous"][0]["fill_basis"]["doses"]], [None, 1])

    def test_a_single_course_can_change_dose_but_an_added_course_cannot_take_its_paper_row(self):
        before = self._history(_single_split(), registered=line(days=7, per_day=1))
        key = before["prescription_id"]
        row, = before["lines"]
        edited = line(days=7, per_day=1, amount="2")
        values = {"paper_origin": before["paper_origin"], "prep_groups": [], "mixes": [], "lines": [edited]}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        prescriptions.update(self.db, key, values, actor=self.actor, expected_version=1, expected_digest=shown["digest"])
        previous, = sources.previous_for_patient(self.db, self.pid)
        self.assertEqual(previous["fill_basis"]["doses"][0]["original"], 1)
        added = {**values, "lines": [row, {**edited, "rp_no": 2}]}
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, added, prescription_id=key)
        self.assertEqual(error.exception.fields, ["paper_origin"])
        with self.assertRaises(InvalidFields) as error:
            prescriptions.update(self.db, key, added, actor=self.actor, expected_version=2)
        self.assertEqual(error.exception.fields, ["paper_origin"])
        self.assertEqual(prescriptions.prescription(self.db, key)["version"], 2)

    def test_injection_route_identifies_the_same_course_in_history_and_previous_do(self):
        original = _origin()
        for row, route in zip(original["lines"], ("intravenous", "subcutaneous"), strict=True):
            row.update(days=None, form="5", route=route, unit="mL", amount="1", per_day=None, portions=[], portion_codes=[])
        record = self._history(original, registered=line(form="5", route="subcutaneous", unit="mL"))
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual(registered["origin_position"], 2)
        previous, = sources.previous_for_patient(self.db, self.pid)
        self.assertEqual(previous["fill_basis"]["doses"][0]["original"], 2)

    def test_zero_codes_cannot_attach_a_different_drug_to_the_paper(self):
        origin = _origin()
        origin["lines"][0]["drug_code"] = "000000000"
        old = historical(self.db, {"patient_id": self.pid, "issued_on": "2026-12-17", "lines": [
            {"drug_name": "合成別薬", "code_system": "mhlw_medicine", "drug_code": "000000000",
             "rp_no": 1, "usage": "合成用法", "days": 7}]}, actor=self.actor)
        key = old["prescription_id"]
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, origin)
        record, = pharmacy_api.read(self.db, "prescriptions", {"patient": self.pid, "id": key},
                                     registry=REGISTRY)["items"]
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertIsNone(registered["origin_position"])
        self.assertNotIn(registered["origin_key"], {"1:1", "2:1"})
        previous, = sources.previous_for_patient(self.db, self.pid)
        self.assertIsNone(previous["fill_basis"]["doses"][0]["original"])

    def test_reused_rp_number_cannot_resolve_identical_courses(self):
        record = self._history(_origin(first_days=14))
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        previous, = sources.previous_for_patient(self.db, self.pid)
        self.assertIsNone(previous["fill_basis"]["doses"][0]["original"])
        self.assertEqual(registered["portion_codes"], [])
        self.assertNotIn(registered["origin_key"], {row["origin_key"] for row in record["paper_origin"]["lines"]})
        self.assertNotIn("時点コード", copying.line_text(record, 1))
        self.assertNotIn("portion_codes", self._previous_do(record, timed=False))


class TestPortionTargets(TestCase):
    def test_registered_fields_distinguish_both_rows_even_when_one_is_blank(self):
        # 旧原本には用法・用量の確定値がない。直前版の1項目と、今回訂正する日数か用量で区別する。
        original = paper.clean_paper_origin({
            "lines": [{"origin_position": i, "rp_no": i, "drug_code": "690000001", "code_system": "mhlw_medicine",
                       "change_restrictions": ["generic_prohibited"] if i == 2 else []} for i in (1, 2)],
            "trace": {"row_ids": [1, 2], "excluded": []}})

        def course(*, form_name="", standard_unit="", conversion="", **values):
            row = line(**values)
            row["direction"]["form_name"] = form_name
            row["dosage"].update(standard_unit=standard_unit, conversion=conversion)
            return row

        for field, first, second in (
            ("form", course(), course(form="3")),
            ("form_name", course(form="9"), course(form="9", form_name="合成")),
            ("route", course(form="5", route=""), course(form="5", route="subcutaneous")),
            ("usage", course(), course(usage="合成別用法")),
            ("supplements", course(), course(supplements=[{"kind": "3", "text": "隔日"}])),
            ("timings", course(timings=[]), course(timings=["morning"])),
            ("interval_days", course(interval_days=None), course(interval_days=2)),
            ("interval_days", course(interval_days=1), course(interval_days=2)),
            ("per_day", course(per_day=None), course(per_day=2)),
            ("days", course(form="3", days=None), course(form="3", days=7)),
            ("times", course(form="2", times=5), course(form="2", times=10)),
            ("amount", course(), course(amount="2")),
            ("unit", course(), course(unit="包")),
            ("potency", course(), course(potency="2")),
            ("standard_unit", course(standard_unit="包", conversion="2"), course(standard_unit="個", conversion="2")),
            ("conversion", course(standard_unit="包", conversion="2"), course(standard_unit="包", conversion="3")),
            ("conversion", course(), course(standard_unit="包", conversion="2")),
            ("single", course(per_day=2), course(per_day=2, single="0.5")),
            ("portions", course(per_day=2), course(per_day=2, portions=["0.25", "0.75"])),
        ):
            def revised(row, number, rp_no=1):
                result = deepcopy(row)
                result["rp_no"] = rp_no
                if field in ("days", "times"):
                    result["dosage"]["amount"] = str(number)
                else:
                    result["days"] = number
                return result

            old = [revised(first, 14), revised(second, 10, 2)]
            before = {"paper_origin": original, "lines": old}
            for kept, other_days in ((1, 10), (2, 14)):
                with self.subTest(field=field, kept=kept):
                    correct = {**original, "trace": {"row_ids": [kept], "excluded": [3 - kept]}}
                    wrong = {**original, "trace": {"row_ids": [3 - kept], "excluded": [kept]}}
                    kept_row = revised(old[kept - 1], 9)
                    paper.bind_paper_lines(correct, [kept_row], before=before, editing_lines=True)
                    mixed = revised(kept_row, other_days)
                    for snap, row in ((wrong, kept_row), (wrong, mixed), (correct, mixed)):
                        with self.assertRaises(InvalidFields) as error:
                            paper.bind_paper_lines(snap, [row], before=before, editing_lines=True)
                        self.assertEqual(error.exception.fields, ["paper_origin"])

    def test_traced_corrections_compare_each_confirmed_difference_when_another_field_is_edited(self):
        origin = _origin()
        for item in origin["lines"]:
            item.update(portion_codes=[], portions=[], split_current=item["days"], split_total=28)
        origin.update(split={"current": 1, "total": 2}, trace={"row_ids": [1, 2], "excluded": []})
        for first, second in (({"unit": "錠"}, {"unit": "包"}), ({"potency": "1"}, {"potency": "2"}),
                              ({"timings": ["morning"]}, {"timings": ["evening"]}),
                              ({"interval_days": 2}, {"interval_days": 3}),
                              ({"form": "5", "route": "intravenous"}, {"form": "5", "route": "subcutaneous"})):
            with self.subTest(first=first):
                old = [line(rp_no=i, days=None if "route" in fields else 7 * i, **fields)
                       for i, fields in enumerate((first, second), 1)]
                before = {"paper_origin": origin, "lines": old}
                kept = line(days=None if "route" in second else 9, amount="2", **second)
                correct = {**origin, "trace": {"row_ids": [2], "excluded": [1]}}
                wrong = {**origin, "trace": {"row_ids": [1], "excluded": [2]}}
                paper.bind_paper_lines(correct, [kept], before=before, editing_lines=True)
                with self.assertRaises(InvalidFields):
                    paper.bind_paper_lines(wrong, [kept], before=before, editing_lines=True)

    def test_already_bound_identical_courses_keep_their_codes_but_cannot_exchange_or_reassign_them(self):
        origin = {**_origin(first_days=14), "trace": {"row_ids": [1, 2], "excluded": []}}
        before = {"paper_origin": origin, "lines": [_row(14), _row(14, 2)]}
        changed = [{**_row(14), "comment": "合成訂正"}, _row(14, 2)]
        paper.bind_paper_lines(origin, changed, before=before, editing_lines=True)
        self.assertEqual([row["portion_codes"] for row in changed], [["C1", "C2"], ["C2", "C1"]])
        for ids, excluded in (([2, 1], []), ([2], [1]), ([1], [2])):
            revised = {**origin, "trace": {"row_ids": ids, "excluded": excluded}}
            with self.assertRaises(InvalidFields):
                paper.bind_paper_lines(revised, changed[:len(ids)], before=before, editing_lines=True)

    def test_traced_course_can_move_or_change_dose_but_cannot_take_its_siblings_place(self):
        origin = {**_single_split(), "trace": {"row_ids": [1, None], "excluded": []}}
        first, other = line(days=7, per_day=1), line(rp_no=2, days=14, per_day=1)
        before = {"paper_origin": origin, "lines": [first, other]}
        moved = [{**other, "rp_no": 1}, {**first, "rp_no": 2}]
        reordered = {**origin, "trace": {"row_ids": [None, 1], "excluded": []}}
        reduced = {**origin, "trace": {"row_ids": [1], "excluded": []}}
        for paper_edit, lines in ((origin, moved), (reordered, [first, other]), (reduced, moved[:1])):
            with self.assertRaises(InvalidFields):
                paper.bind_paper_lines(paper_edit, lines, before=before, editing_lines=True)
        paper.bind_paper_lines(reordered, moved, before=before, editing_lines=True)
        paper.bind_paper_lines(origin, [line(days=7, per_day=1, amount="2"), other], before=before, editing_lines=True)

    def test_explicit_and_inferred_claims_must_agree_and_be_unique(self):
        origin = _single_split()
        inferred = line(days=7, per_day=1, rp_no=2)
        other = line(days=14, per_day=1)
        self.assertEqual(paper._paper_targets(origin, [other, inferred]), [None, origin["lines"][0]])
        for hint in ({"origin_key": "1:1"}, {"origin_position": 1}, {"source_position": 1}):
            with self.subTest(hint=hint):
                self.assertEqual(paper._paper_targets(origin, [{**other, **hint}, inferred]), [None, None])
        self.assertEqual(paper._paper_targets(origin, [{**other, "origin_key": "1:1", "origin_position": 2}]), [None])
        self.assertEqual(paper._paper_targets(origin, [inferred, {**inferred, "rp_no": 1}]), [None, None])

    def test_only_a_unique_match_in_both_directions_can_supply_codes(self):
        origin = _origin()
        record = {"paper_origin": origin, "lines": [_row(14), _row(7, 2)]}
        untouched = deepcopy(record)
        self.assertEqual(paper.registered_codes(record), [["C2", "C1"], ["C1", "C2"]])
        self.assertEqual(record, untouched)
        for rows in ([_row(10)], [_row(14), _row(14, 2)]):
            self.assertEqual(paper.registered_codes({**record, "lines": rows}), [[] for _ in rows])
        # 時点の空欄も候補に残す。コードのある行だけを照合すると、除外した行を選んでしまう。
        origin["lines"][0]["days"] = 14
        origin["lines"][1]["portion_codes"] = ["", ""]
        self.assertEqual(paper.registered_codes({"paper_origin": origin, "lines": [_row(14)]}), [[]])

    def test_matching_checks_the_dose_and_direction_before_selecting_a_paper_row(self):
        for change in ({"portions": ["0.5", "1.5"]}, {"unit": "g"}, {"potency": "2"},
                       {"usage": "別の合成用法"}, {"usage_code": "1012040400000000"}):
            with self.subTest(change=change):
                origin = _origin(first_days=14)
                origin["lines"][0].update(change)
                self.assertEqual(paper.registered_codes({"paper_origin": origin, "lines": [_row(14)]}), [["C2", "C1"]])

    def test_saved_codes_move_with_the_course_even_if_the_paper_suggests_other_codes(self):
        original = _origin()
        before = {"paper_origin": original, "lines": [
            {**_row(7), "portion_codes": ["A1", "A2"]}, {**_row(14, 2), "portion_codes": ["B1", "B2"]}]}
        moved = [_row(14), _row(7, 2)]
        paper.bind_paper_lines(original, moved, before=before, editing_lines=True)
        self.assertEqual([row["portion_codes"] for row in moved], [["B1", "B2"], ["A1", "A2"]])

    def test_unresolved_saved_codes_need_a_unique_registered_course_in_both_editions(self):
        original = _origin(first_days=14)
        stored = {**_row(14), "portion_codes": ["A1", "A2"]}
        for old, new in (([stored, _row(14, 2)], [_row(14)]), ([stored], [_row(14), _row(14, 2)])):
            with self.assertRaises(InvalidFields):
                paper.bind_paper_lines(original, new, before={"paper_origin": original, "lines": old}, editing_lines=True)

    def test_trace_still_identifies_an_otherwise_indistinguishable_row(self):
        origin = {**_origin(first_days=14), "trace": {"row_ids": [2], "excluded": [1]}}
        rows = [_row(14)]
        paper.bind_paper_lines(origin, rows)
        self.assertEqual(paper.registered_codes({"paper_origin": origin, "lines": rows}), [["C2", "C1"]])
