"""#1871 転院の追記だけの版で作った旧包にも、別の処方の中止を同じ指示として当てる。

公開の処方・調剤・観察APIだけで作る完全合成の一時DB。薬Aと薬Bを一包にし、別の処方が薬Bを中止し、
元の処方には薬Aの転院だけを追記する。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import json

import homecare_api
import homecare_links
import pharmacy_change_impact as impact
import homecare_testkit as kit
import homecare_visits
import pharmacy_dispensing_order_review as order_review
import pharmacy_home_observations as home
import pharmacy_pack_review_input as review_input
import pharmacy_packet_impact as packet_impact
import pharmacy_prescriptions as rx
from pharmacy_regular_history import transfer_only_editions
from rx_testkit import line
from test_pharmacy_dispensing_order_review import _packet_member
from test_pharmacy_medication_changes import _World

DAY, STOP, MOVED, LAST = "2026-01-10", "2026-01-11", "2026-01-12", "2026-01-13"
A, B = "合成薬A", "合成薬B"
TRANSFER = dict(relation="care_transfer", position=1, starts_on=MOVED, timings=[],
                confirmation="confirmed", evidence="pharmacist")


class PackTransferScope(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.enterContext(patch("pharmacy_rx_products._lookup", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.w = _World(self.db, staff_and_patient=(self.actor, self.patient))
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(resident=True, auth_method="session", staff_id=self.actor))
        drugs = [line(name, n, days=4, amount="2", per_day=2, timings=["morning", "evening"],
                      started_on=DAY, drug_code=f"69000000{n}") for n, name in enumerate((A, B), 1)]
        group = dict(group_no=1, kind="one_pack", positions=[1, 2], timings=[], label="合成包", note="")
        self.values = dict(patient_id=self.patient, issued_on=DAY, institution="合成医院",
                           lines=drugs, prep_groups=[group], mixes=[])
        self.key = rx.create(self.db, self.values, actor=self.actor)["prescription_id"]

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)["record"]

    def stop_b(self, version):
        stop = dict(relation="stop", previous=dict(prescription_id=self.key, version=version, position=2),
                    timings=["evening"], starts_on=STOP, first_timing="evening", evidence="prescription",
                    confirmation="confirmed")
        values = dict(patient_id=self.patient, issued_on=STOP, institution="合成別院", prep_groups=[], mixes=[],
                      lines=[line("合成薬C", days=4, started_on=STOP, drug_code="690000003")],
                      medication_changes=[stop])
        return rx.create(self.db, values, actor=self.actor, expected_digest=rx.draft(self.db, values)["digest"])

    def revise(self, version, **values):
        current = rx.prescription(self.db, self.key)
        self.assertEqual(current["version"], version)
        return self.w.update(current, **values)

    def pack(self, version, *, packet=False, packet_until=STOP, **kind):
        """その版で調剤し、包の中身を観察する。"""
        order = self.write("dispensing.create", prescription=self.key, expected_version=version, **kind)
        self.write("dispensing.step", id=order["order_id"], step="input", action="done",
                   expected_version=order["version"])
        self.observe(version, packet=packet, packet_until=packet_until)

    def observe(self, version, *, packet=False, packet_until=STOP):
        """その版の包の中身を観察する。指図は作らない。"""
        visit = homecare_visits.create(self.db, kit.REGISTRY, dict(
            patient_id=self.patient, staff_id=self.actor, kind="pharmacy.home_visit", visit_date=DAY), actor=self.actor)
        read = homecare_api.read(self.db, "pharmacy/home-observations", {"patient": self.patient}, **self.options)
        targets = [{k: row[k] for k in (*home._IDS, "digest")} for row in read["targets"]
                   if (row["prescription_id"], row["prescription_version"]) == (self.key, version)]
        self.assertEqual(len(targets), 2)
        values = dict(patient_id=self.patient, visit_id=visit["visit_id"], visit_version=visit["version"],
                      place_kind="calendar", place="自宅", timing="evening", starts_on=DAY, ends_on=LAST,
                      result="set", source="direct", precision="minute", observed_at=DAY + "T10:00", targets=targets)
        if packet:
            rows = [row for row in read["targets"]
                    if (row["prescription_id"], row["prescription_version"]) == (self.key, version)]
            values.update(starts_on=STOP, ends_on=packet_until, observed_at=STOP + "T18:00", packet=dict(
                members=[_packet_member(row) for row in rows], packets_per_dose=1, starts_on=STOP, ends_on=packet_until))
        self.write("home-observation.save", request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
                   values=values, expected_version=0)

    def reviews(self, change, origin):
        """影響一覧の旧包の見直しと、指図差分の対象を、どちらも公開の入力組立てから作る。"""
        current = rx.prescription(self.db, change["prescription_id"])
        entries = home.history(self.db, self.patient, include_old=True, include_instruction=True, include_packet=True)
        found, _ = review_input.collect(self.db, current, entries)
        rows = [row for group in found.values() for row in group
                if row["reference"]["origin"] == {"prescription_id": self.key, "version": origin}]
        self.assertTrue(rows)
        return rows

    def assert_stops_b(self, change, origin):
        for row in self.reviews(change, origin):
            self.assertEqual(([d["drug_name"] for d in row["changed"]], row["pending"]), ([B], []), row)
            self.assertNotIn("target_unknown", row["reasons"])
            self.assertEqual([c["drug_name"] for c in row["medication_changes"]], [B])
        result = packet_impact.collect(self.db, rx.prescription(self.db, change["prescription_id"]))
        self.assertEqual({c["drug_name"] for slot in result["slots"] for c in slot["changes"]}, {B})
        self.assertNotIn("target_unknown", [item["reason"] for item in result["pending"]])

    def order_diff(self, change):
        """指図差分の旧包投影と、公開の指図詳細の中止の確認先。"""
        current = rx.prescription(self.db, change["prescription_id"])
        result = packet_impact.collect(self.db, current, for_order=True)
        order = self.write("dispensing.create", prescription=change["prescription_id"],
                           expected_version=current["version"])
        session = dict(resident=True, auth_method="session", staff_id=self.actor)
        detail = homecare_api.read(self.db, "pharmacy/dispensing.order",
                                   {"id": order["order_id"], "part": "pharmacist-diff"}, registry=kit.REGISTRY,
                                   allowed={11}, actor_context=session)["record"]["pharmacist_diff"]
        target, = [t for t in detail["targets"] if t["target_key"] == "change:1"]
        return result, target["old_pack_scope"], detail

    def assert_order_stops_b(self, change, *origins):
        result, pack_scope, detail = self.order_diff(change)
        entries = [c for slot in result["slots"] for c in slot["changes"]]
        self.assertEqual({c["drug_name"] for c in entries}, {B}, result)
        self.assertEqual({c["target"]["prescription_version"] for c in entries}, set(origins))
        self.assertEqual({(c["target"]["position"], c["change"]["relation"]) for c in entries}, {(2, "stop")})
        self.assertFalse(result["incomplete_history"])
        self.assertNotIn("old_pack_review", detail["unavailable_sources"])
        self.assertTrue(pack_scope["slots"], pack_scope)

    def assert_order_held(self, change):
        result, pack_scope, detail = self.order_diff(change)
        self.assertEqual([c for slot in result["slots"] for c in slot["changes"]], [], result)
        self.assertTrue(result["incomplete_history"])
        self.assertIn("old_pack_review", detail["unavailable_sources"])
        self.assertNotEqual(detail["review_status"], "no_review_needed")

    def test_order_diff_reaches_the_pack_of_the_transfer_only_version(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2)
        self.assert_order_stops_b(change, 2)

    def test_order_diff_reaches_the_earlier_pack(self):
        self.pack(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.assert_order_stops_b(self.stop_b(2), 1)

    def test_order_diff_keeps_both_dispensed_editions(self):
        change = self.stop_b(1)
        self.pack(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2, kind="partial")
        self.assert_order_stops_b(change, 1, 2)

    def test_order_diff_holds_a_corrected_prescription(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER], note="合成の訂正")
        self.pack(2)
        self.assert_order_held(change)

    def test_order_diff_holds_a_cancelled_prescription(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2)
        current = rx.prescription(self.db, self.key)
        self.write("prescription.void", id=self.key, expected_version=current["version"], note="合成の取消",
                   kind="other")
        self.assert_order_held(change)

    def test_order_diff_holds_when_the_record_of_a_version_is_missing(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2)
        # 合成の一時DBだけで監査を欠落させる。
        for name, in self.db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'"
                                     ).fetchall():
            self.db.execute(f'DROP TRIGGER "{name}"')
        deleted = self.db.execute("DELETE FROM audit_events WHERE entity_id=? AND kind='pharmacy.prescription.create' "
                                  "AND json_extract(after_json,'$.prescription_id')=?", (self.key, self.key))
        self.assertEqual(deleted.rowcount, 1)
        self.db.commit()
        self.assert_order_held(change)

    def handoff(self, change):
        """別処方の調剤指図を公開の引継ぎ詳細で読み、旧包への確認先と中止の旧包範囲を返す。"""
        order = self.write("dispensing.create", prescription=change["prescription_id"],
                           expected_version=change["version"])
        session = dict(resident=True, auth_method="session", staff_id=self.actor)
        detail = homecare_api.read(self.db, "pharmacy/dispensing.order", dict(
            id=order["order_id"], part="handoff", patient=self.patient, prescription=change["prescription_id"],
            prescription_version=change["version"], version=order["version"], actor=self.actor),
            registry=kit.REGISTRY, allowed={11}, actor_context=session)["handoff"]
        target, = [t for t in detail["diff"]["targets"] if t["target_key"] == "change:1"]
        # 旧包の確認先は服用日・時点ごとに分かれ、現物を確認したかどうかを持つ。
        links = [(r["destination"], r["target_key"], r["packet"]["day"], r["packet"]["state"])
                 for r in detail["links"] if r["kind"] == "same_pack"]
        return links, target["old_pack_scope"]

    def confirmed(self, pack_scope):
        return [(s["target"]["prescription_version"], s["target"]["position"]) for s in pack_scope["slots"]
                if s["evidence"]["state"] == "confirmed"]

    def test_handoff_links_the_confirmed_pack_of_the_transfer_only_version(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2, packet=True)
        links, pack_scope = self.handoff(change)
        self.assertEqual(self.confirmed(pack_scope), [(2, 2)])
        self.assertEqual(links, [("pack_review", "change:1", STOP, "confirmed"),
                                 ("pack_review", "change:1", MOVED, "unconfirmed"),
                                 ("pack_review", "change:1", LAST, "unconfirmed")])

    def test_handoff_needs_the_server_proof_for_another_version(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2, packet=True)
        real = order_review._packet_proofs
        with patch.object(order_review, "_packet_proofs", side_effect=lambda *a: frozenset(
                proof for proof in real(*a) if proof[0] != "same_instruction")):
            links, pack_scope = self.handoff(change)
        self.assertEqual((self.confirmed(pack_scope), links), ([(2, 2)], []))

    def test_handoff_does_not_link_a_corrected_prescription(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER], note="合成の訂正")
        self.pack(2, packet=True)
        links, pack_scope = self.handoff(change)
        self.assertEqual((pack_scope, links), (None, []))

    def test_handoff_does_not_confirm_a_pack_observed_before_the_transfer(self):
        self.pack(1, packet=True)
        self.revise(1, medication_changes=[TRANSFER])
        links, pack_scope = self.handoff(self.stop_b(2))
        self.assertEqual(self.confirmed(pack_scope), [])
        self.assertEqual(links, [("pack_review", "change:1", day, "unconfirmed") for day in (STOP, MOVED, LAST)])

    def test_editions_read_the_audit_once_and_keep_the_same_instruction_judgement(self):
        def normal():
            self.revise(1, note="合成の訂正1")
            self.revise(2, note="合成の訂正2")

        def transferred():
            self.revise(1, medication_changes=[TRANSFER])

        def corrected():
            transferred()
            self.revise(2, note="合成の訂正")

        def voided():
            transferred()
            self.write("prescription.void", id=self.key, expected_version=2, note="合成の取消", kind="other")

        # from_current は現行版から直接さかのぼる判定。後の訂正より前の組はそれだけでは見つからない。
        for revise, same, from_current in ((normal, set(), set()), (transferred, {1, 2}, {1}),
                                           (corrected, {1, 2}, set()), (voided, set(), set())):
            with self.subTest(revise.__name__):
                self.doCleanups()
                self.setUp()
                self.pack(1)
                revise()
                courses = review_input.load_courses(self.db, self.patient, {self.key})
                current = courses[self.key]["version"]
                rows = home._rows(self.db, "o.patient_id=?", (self.patient,), include_packet=True)
                previous = {(self.key, version) for version in range(1, current)}
                separate = transfer_only_editions(self.db, self.patient, courses, previous)
                queries = []
                self.db.set_trace_callback(lambda sql: queries.append(sql) if "JOIN audit_events" in sql else None)
                with patch.object(impact, "_audit_record", wraps=impact._audit_record) as decoded:
                    editions = review_input.load_editions(self.db, self.patient, courses, rows)[self.key]
                self.db.set_trace_callback(None)
                # 各版の記録と訂正直前の記録を、1回ずつだけ読む。
                self.assertEqual((len(queries), decoded.call_count), (1, 2 * current - 1))
                marked = {version: set(edition.get("_same_instruction_versions", ()))
                          for version, edition in editions.items()}
                self.assertEqual(marked, {version: same if version in same else set() for version in editions})
                self.assertEqual({version for _, version in separate}, from_current)

    def drop_audit(self, version, prescription=None):
        """合成の一時DBだけで、指定した版の監査を欠落させる。"""
        for name, in self.db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'"
                                     ).fetchall():
            self.db.execute(f'DROP TRIGGER "{name}"')
        deleted = self.db.execute("DELETE FROM audit_events WHERE entity_id=? AND kind LIKE 'pharmacy.prescription.%' "
                                  "AND json_extract(after_json,'$.version')=?", (prescription or self.key, version))
        self.assertEqual(deleted.rowcount, 1)
        self.db.commit()

    def rewrite_audit(self, version, edit):
        """合成の一時DBだけで、指定した版の監査の内容を書き換える。"""
        for name, in self.db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'"
                                     ).fetchall():
            self.db.execute(f'DROP TRIGGER "{name}"')
        (rowid, raw), = self.db.execute(
            "SELECT rowid,after_json FROM audit_events WHERE entity_id=? AND kind LIKE 'pharmacy.prescription.%' "
            "AND json_extract(after_json,'$.version')=?", (self.key, version)).fetchall()
        record = json.loads(raw)
        edit(record)
        # 同じ項目が2回ある時点欄は、監査の読取りで「読めない」扱いになる。
        text = json.dumps(record, ensure_ascii=False).replace('"__damaged__"', '{"a": 1, "a": 2}')
        self.db.execute("UPDATE audit_events SET after_json=? WHERE rowid=?", (text, rowid))
        self.db.commit()

    def test_order_diff_stays_unconfirmed_when_a_version_record_cannot_be_compared(self):
        def damaged_timings(record):
            record["lines"][0]["timings"] = "__damaged__"

        def differs_from_saved(record):
            record["note"] = "保存済みの行と食い違う合成の値"

        for label, referenced, version, edit in (
                ("新しい版の時点欄が読めない", 1, 2, damaged_timings),
                ("古い版の時点欄が読めない", 2, 1, damaged_timings),
                ("古い版の時点欄がない", 2, 1, lambda r: r["lines"][0].pop("timings")),
                ("調剤日の保存前の旧版を参照", 1, 1, lambda r: r.pop("dispensed_on")),
                ("調剤日の保存前の包", 2, 1, lambda r: r.pop("dispensed_on")),
                ("メモの欄がない旧版を参照", 1, 1, lambda r: r.pop("note")),
                ("旧版の受付時刻が不明", 2, 1, lambda r: r.pop("received_at")),
                ("古い版の発行日がない", 2, 1, lambda r: r.pop("issued_on")),
                ("古い版の調剤方法がない", 2, 1, lambda r: r.pop("prep_groups")),
                ("古い版の量が調剤時と違う", 2, 1, lambda r: r["lines"][0].update(daily_quantity="5")),
                ("現行の行と最新の監査が食い違う", 1, 2, differs_from_saved)):
            with self.subTest(label):
                self.doCleanups()
                self.setUp()
                change = self.both_editions(referenced, observed=True)
                self.rewrite_audit(version, edit)
                result, pack_scope, detail = self.order_diff(change)
                self.assertTrue(result["incomplete_history"])
                self.assertIn("old_pack_review", detail["unavailable_sources"])
                self.assertFalse(pack_scope and pack_scope["complete"])

    def test_an_unverified_different_edition_cannot_be_silently_excluded(self):
        change = self.both_editions(1, note="合成の修正")
        with self.db:
            changed = self.db.execute(
                "UPDATE pharmacy_dispensing_orders SET content_digest=? WHERE prescription_id=? AND content_version=2",
                ("0" * 64, self.key))
        self.assertEqual(changed.rowcount, 1)
        result, pack_scope, detail = self.order_diff(change)
        self.assertTrue(result["incomplete_history"])
        self.assertIn("old_pack_review", detail["unavailable_sources"])
        self.assertFalse(pack_scope and pack_scope["complete"])

    def test_order_diff_compares_the_pack_editions_even_after_a_later_correction(self):
        change = self.both_editions(1)
        self.revise(2, note="合成の訂正")
        self.assert_order_stops_b(change, 1, 2)

    def test_order_diff_stays_unconfirmed_for_equal_contents_without_a_proof(self):
        # 内容が同じでも、同じ指示と証明できない保存を挟んだ版は確認済みにしない。
        self.pack(1)
        change = self.stop_b(1)
        current = rx.prescription(self.db, self.key)
        self.w.update(current)
        self.pack(2, kind="partial")
        result, _, detail = self.order_diff(change)
        self.assertTrue(result["incomplete_history"])
        self.assertIn("old_pack_review", detail["unavailable_sources"])

    def both_editions(self, referenced, *, note=None, observed=False):
        """転院の追記前と後の両方で調剤し、別の処方が referenced の版の薬Bを中止する。"""
        self.pack(1)
        change = self.stop_b(1) if referenced == 1 else None
        self.revise(1, medication_changes=[TRANSFER], **({"note": note} if note else {}))
        self.pack(2, kind="partial", packet=observed, packet_until=LAST)
        return change or self.stop_b(referenced)

    def test_order_diff_stays_unconfirmed_when_a_pack_edition_cannot_be_judged(self):
        for referenced, missing in ((1, 2), (2, 2), (2, 1)):
            with self.subTest(referenced=referenced, missing=missing):
                self.doCleanups()
                self.setUp()
                # v2 の包は中止の全日を観察済みにし、残った包だけなら確認がそろう状態にする。
                change = self.both_editions(referenced, observed=True)
                self.drop_audit(missing)
                result, pack_scope, detail = self.order_diff(change)
                self.assertTrue(result["incomplete_history"])
                self.assertIn("old_pack_review", detail["unavailable_sources"])
                self.assertFalse(pack_scope and pack_scope["complete"])

    def test_order_diff_keeps_judged_editions_as_before(self):
        # 記録がそろい、後の版が実際に訂正されていれば、参照した版の旧包だけを扱う。
        change = self.both_editions(1, note="合成の訂正")
        result, _, detail = self.order_diff(change)
        self.assertEqual({c["target"]["prescription_version"] for s in result["slots"] for c in s["changes"]}, {1})
        self.assertFalse(result["incomplete_history"])
        self.assertNotIn("old_pack_review", detail["unavailable_sources"])

    def test_order_diff_ignores_a_gap_in_an_unrelated_prescription(self):
        # 中止にも旧包にも関係しない別の処方の記録を欠落させる。
        other = rx.create(self.db, dict(patient_id=self.patient, issued_on=DAY, institution="合成別院", prep_groups=[],
                                        mixes=[], lines=[line("合成薬D", days=4, started_on=DAY,
                                                              drug_code="690000004")]), actor=self.actor)
        change = self.both_editions(1)
        self.drop_audit(1, other["prescription_id"])
        result, _, _ = self.order_diff(change)
        self.assertEqual({c["target"]["prescription_version"] for s in result["slots"] for c in s["changes"]}, {1, 2})
        self.assertFalse(result["incomplete_history"])

    def assert_unknown_target(self, change, origin):
        for row in self.reviews(change, origin):
            self.assertEqual(row["changed"], [], row)
            self.assertIn("target_unknown", row["reasons"])

    def test_pack_of_the_transfer_only_version_keeps_the_stop(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2)
        self.assert_stops_b(change, 2)

    def test_stop_written_against_the_transfer_only_version_reaches_the_earlier_pack(self):
        self.pack(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.assert_stops_b(self.stop_b(2), 1)

    def test_correcting_the_prescription_keeps_the_target_unknown(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER], note="合成の訂正")
        self.pack(2)
        self.assert_unknown_target(change, 2)

    def test_a_correction_after_the_transfer_does_not_separate_the_earlier_editions(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2)
        self.revise(2, note="合成の訂正")
        self.assert_stops_b(change, 2)

    def test_cancelled_prescription_is_not_treated_as_the_same(self):
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER])
        self.pack(2)
        current = rx.prescription(self.db, self.key)
        self.write("prescription.void", id=self.key, expected_version=current["version"], note="合成の取消",
                   kind="other")
        self.assert_unknown_target(change, 2)

    def test_an_unstarted_regular_order_does_not_hide_the_confirmed_partial_pack(self):
        # 通常指図は未着手(版も内容の指紋もない)。包は一部調剤の指図で作る。
        self.write("dispensing.create", prescription=self.key, expected_version=1)
        self.pack(1, kind="partial", packet=True)
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT kind,content_version,content_digest IS NULL FROM pharmacy_dispensing_orders "
            "WHERE prescription_id=? ORDER BY order_id", (self.key,))], [("regular", None, 1), ("partial", 1, 0)])
        change = self.stop_b(1)
        current = rx.prescription(self.db, change["prescription_id"])
        entries = home.history(self.db, self.patient, include_old=True, include_instruction=True, include_packet=True)
        _, incomplete = review_input.collect(self.db, current, entries)
        impacted = packet_impact.collect(self.db, current)
        result, pack_scope, detail = self.order_diff(change)
        # 影響一覧の見直し・旧包の影響・指図差分のどれも、確認済みの包の根拠を保つ。
        self.assertEqual(
            (incomplete, impacted["incomplete_history"], result["incomplete_history"],
             "old_pack_review" in detail["unavailable_sources"], self.confirmed(pack_scope)),
            (False, False, False, False, [(1, 2)]))

    def test_an_unstarted_regular_order_alone_stays_unconfirmed(self):
        self.write("dispensing.create", prescription=self.key, expected_version=1)
        self.observe(1, packet=True)
        self.assert_order_held(self.stop_b(1))

    def copied_editions(self, *, note=None):
        """処方を複製し、v1を調剤→別処方が中止→v2で転院を追記して調剤→v3で別の訂正。"""
        # 複製は保存済みの行を欄ごと引き継ぐ。APIの登録は指図も自動で作るので、シナリオを混ぜないよう直接登録する。
        lines = [{k: v for k, v in row.items() if k != "position"}
                 for row in rx.prescription(self.db, self.key)["lines"]]
        # 同日・同内容の重複確認を避けるため、発行日だけを1日前にする。
        values = dict(self.values, issued_on="2026-01-09", lines=lines, copied_from=self.key)
        digest = rx.draft(self.db, values, expected_source_version=1)["digest"]
        copied = rx.create(self.db, values, actor=self.actor, expected_source_version=1, expected_digest=digest)
        self.assertEqual(copied["copy_origin"], {"kind": "history", "source_version": 1})
        self.key = copied["prescription_id"]
        self.pack(1)
        change = self.stop_b(1)
        self.revise(1, medication_changes=[TRANSFER], **({"note": note} if note else {}))
        self.pack(2, kind="partial", packet=True, packet_until=LAST)
        self.revise(2, note="合成の再訂正")
        return change

    def drop_copy_origin(self, version):
        """内容の指紋に入らない copy_origin だけを、指定した版の監査から欠落させる。"""
        self.rewrite_audit(version, lambda record: record.pop("copy_origin"))

    def test_order_diff_keeps_both_editions_of_a_copied_prescription(self):
        change = self.copied_editions()
        self.assert_order_stops_b(change, 1, 2)

    def test_order_diff_stays_unconfirmed_when_only_the_copy_origin_is_missing(self):
        for missing in (1, 2):
            with self.subTest(missing=missing):
                self.doCleanups()
                self.setUp()
                change = self.copied_editions()
                self.drop_copy_origin(missing)
                result, pack_scope, detail = self.order_diff(change)
                self.assertTrue(result["incomplete_history"])
                self.assertIn("old_pack_review", detail["unavailable_sources"])
                self.assertFalse(pack_scope and pack_scope["complete"])

    def test_order_diff_excludes_a_provably_different_edition_despite_a_missing_copy_origin(self):
        # v2のメモの訂正は両方の記録で確かめられるので、copy_originの欠落があっても別内容と言える。
        for missing in (1, 2):
            with self.subTest(missing=missing):
                self.doCleanups()
                self.setUp()
                change = self.copied_editions(note="合成の訂正")
                self.drop_copy_origin(missing)
                result, _, detail = self.order_diff(change)
                self.assertEqual({c["target"]["prescription_version"] for slot in result["slots"]
                                  for c in slot["changes"]}, {1})
                self.assertFalse(result["incomplete_history"])
                self.assertNotIn("old_pack_review", detail["unavailable_sources"])
