"""#1882 調剤引継ぎ解決・詳細の実 DB 読取りアダプタの合成単体試験。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_dispensing_handoff_read as handoff_read
import pharmacy_dispensing_order_review as order_review
from test_pharmacy_medication_changes import _drug, _packing, _world


def _ctx(staff_id, *, allowed=None, resident=True, method="session"):
    return SimpleNamespace(allowed=allowed, actor_context={
        "auth_method": method, "staff_id": staff_id, "resident": resident})


class Fixture(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.receipt = self.w.write("receipt.record", {"values": {
            "patient_id": self.w.pid, "channel": "fax", "received_at": "2026-12-01T08:00",
            "institution": "合成診療所", "prescriber": "合成医師", "issued_on": "2026-12-01"}}, actor=self.clerk)["record"]
        values = self.w.values("2026-12-01", [_drug("A"), _drug("B")], instructions=[_packing(1)])
        body = self.w.request(values)
        self.rx = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        self.order_id = self.db.execute(
            "SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=? AND kind='regular'",
            (self.rx["prescription_id"],)).fetchone()[0]
        self.partial = self.w.write("dispensing.create", {
            "prescription": self.rx["prescription_id"], "expected_version": self.rx["version"], "kind": "partial"},
            actor=self.clerk)["record"]

    def order_versions(self):
        return dict(self.db.execute("SELECT order_id,version FROM pharmacy_dispensing_orders"))

    def instruction_version(self):
        return self.db.execute("SELECT instruction_version FROM pharmacy_prescriptions WHERE prescription_id=?",
                               (self.rx["prescription_id"],)).fetchone()[0]

    def resolve_params(self, actor=None, **extra):
        return {"part": "dispensing-handoff", "patient": self.w.pid, "id": self.rx["prescription_id"],
                "version": self.rx["version"], "actor": actor or self.clerk, **extra}

    def detail_params(self, actor=None, **extra):
        return {"part": "handoff", "id": self.order_id, "patient": self.w.pid,
                "prescription": self.rx["prescription_id"], "prescription_version": self.rx["version"],
                "version": self.order_versions()[self.order_id], "actor": actor or self.w.actor, **extra}


def _target(patient, prescription, version, number, **extra):
    return {"target_key": f"line:{number}", "patient_id": patient, "prescription_id": prescription,
            "prescription_version": version, "line_no": number,
            "effective_instruction": {"drug_name": f"合成薬{number}"}, "packaging_origin": "manual",
            "date_origin": {"origin": "manual"}, "basis_recorded": True, **extra}


def _use(patient, prescription, version, number, **extra):
    return {"use_id": 11, "patient_id": patient, "prescription_id": prescription,
            "prescription_version": version, "line_no": number, "item_key": "合成薬A",
            "inquiry_id": None, "cancelled_at": None, "removed": 0, **extra}


class ReferenceTest(Fixture):
    def refs(self, evidence, *, version=2, instruction=1, changes=None, proofs=None):
        order = {"order_id": self.order_id, "patient_id": self.w.pid, "prescription_id": self.rx["prescription_id"]}
        return handoff_read._references(order, evidence, current_version=version,
                                        current_instruction_version=instruction, changes=changes, packet_proofs=proofs)

    def test_current_edition_uses_the_checked_instruction_version_and_old_editions_are_not_guessed(self):
        patient, prescription = self.w.pid, self.rx["prescription_id"]
        evidence = {"residual_uses": [
            _use(patient, prescription, 2, 1, use_id=11),
            _use(patient, prescription, 1, 1, use_id=12)],
            "targets": [_target(patient, prescription, 2, 1,
                                date_origin={"origin": "unknown_draft", "basis_recorded": True}),
                        _target(patient, prescription, 1, 2,
                                date_origin={"origin": "unknown_draft", "basis_recorded": True})],
            "inquiries": []}
        refs = self.refs(evidence)
        current, old = refs
        self.assertEqual((current["kind"], current["target_key"], current["instruction_version"]),
                         ("on_hand", "line:1", 1))
        self.assertEqual((old["kind"], old["target_key"], old["prescription_version"]), ("on_hand", None, 1))
        self.assertNotIn("instruction_version", old)

    def test_inquiry_linked_use_reference_keeps_the_source_version(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        linked = _use(patient, rx + 1, 3, 7, linked_verified=True, linked_inquiry_id=51,
                      linked_prescription_ids=[rx, rx + 1], linked_line_no=1)
        ref, = self.refs({"residual_uses": [linked]})
        self.assertEqual((ref["kind"], ref["target_key"], ref["prescription_version"], ref["instruction_version"]),
                         ("on_hand", "line:1", 2, 1))
        self.assertEqual((ref["source_prescription_id"], ref["source_prescription_version"]), (rx + 1, 3))
        unverified = dict(linked, use_id=12, linked_verified=False)
        self.assertEqual(self.refs({"residual_uses": [unverified]}), [])

    def test_only_explicit_current_targets_and_active_uses_link(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        target = _target(patient, rx, 2, 1, change_first="2026-12-03", period_unknown=True, non_dispensed=True)
        targets = [target, dict(target, patient_id=patient + 1), dict(target, prescription_id=rx + 1),
                   dict(target, prescription_version=1), dict(target, target_key="line:2"),
                   dict(target, order_id=self.order_id + 1),
                   dict(target, change_first={"starts_on": "2026-12-03"}, period_unknown=1)]
        use = _use(patient, rx, 2, 1)
        uses = [dict(use, cancelled_at=1), dict(use, removed=1), dict(use, patient_id=patient + 1),
                dict(use, prescription_id=rx + 1)]
        refs = self.refs({"targets": targets, "residual_uses": uses})
        self.assertEqual([(r["kind"], r["target_key"], r["dated_on"]) for r in refs],
                         [("change_first", "line:1", "2026-12-03"), ("period_unknown", "line:1", None)])

    def test_packet_requires_a_matching_observation_and_confirmed_change(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        old = dict(prescription_id=rx + 1, prescription_version=3, position=2, instruction_version=4)
        item = dict(relation="replace", position=1, confirmation="confirmed",
                    previous=dict(prescription_id=rx + 1, version=3, position=2))
        candidate = dict(day="2026-12-08", timing="morning", packets=1, matched_targets=[old],
                         observation_id=11, version=2, place_kind="calendar", place="自宅 居間")
        observed = dict(state="confirmed", candidates=[candidate], unconfirmed=[])
        slot = dict(day=candidate["day"], timing="morning", change=dict(number=1, relation="replace"),
                    target=old, drug_name="合成薬", planned_companions=[], evidence=observed)
        scope = dict(origin="packet_impact", prescription_id=rx, prescription_version=2,
                     complete=False, incomplete_history=False, slots=[slot], indefinite_unconfirmed=[], pending=[])

        proof = ("line:1", 1, "replace", ("versioned", rx + 1, 3, 2), (rx + 1, 3, 2, 4),
                 candidate["day"], candidate["timing"])

        def links(pack=scope, change=item, proofs=None):
            target = _target(patient, rx, 2, 1, old_pack_scope=pack)
            return self.refs({"targets": [target]}, changes=[change],
                             proofs={proof} if proofs is None else proofs)

        ref, = links()
        self.assertEqual((ref["kind"], ref["target_key"], ref["instruction_version"]), ("same_pack", "line:1", 1))
        self.assertEqual((ref["packet_state"], ref["dated_on"], ref["timing"], ref["observation_id"],
                          ref["observation_version"], ref["place_kind"], ref["place"]),
                         ("confirmed", "2026-12-08", "morning", 11, 2, "calendar", "自宅 居間"))
        self.assertEqual((ref["change_number"], ref["change_relation"], ref["origin_prescription_id"],
                          ref["origin_prescription_version"], ref["origin_position"], ref["origin_instruction_version"]),
                         (1, "replace", rx + 1, 3, 2, 4))
        later = dict(target=old, day="2026-12-11", timing="morning",
                     change=dict(prescription_id=rx, version=2, number=1))
        self.assertEqual(links(dict(scope, pending=[later])), [ref])
        self.assertEqual(links(proofs=set()), [])
        proof_fields = ("key", "number", "relation", "previous", "old", "day", "timing")
        base_proof = dict(zip(proof_fields, proof))
        wrong_values = {"key": "line:2", "number": 2, "relation": "switch", "previous": ("local", 2),
                        "old": (rx, 3, 2, 4), "day": "2026-12-09", "timing": "noon"}
        for key, value in wrong_values.items():
            wrong = dict(base_proof, **{key: value})
            with self.subTest(proof_key=key):
                self.assertEqual(links(proofs={tuple(wrong[k] for k in proof_fields)}), [])
        local_item = dict(item, previous={"position": 2})
        local_proof = ("line:1", 1, "replace", ("local", 2), (rx + 1, 3, 2, 4),
                       candidate["day"], candidate["timing"])
        self.assertEqual(links(change=local_item, proofs={local_proof}), [])
        for pending in (dict(later, day=slot["day"]), dict(later, day=None),
                        dict(later, change=dict(later["change"], number=2)),
                        dict(later, target=dict(old, position=3))):
            self.assertEqual(links(dict(scope, pending=[pending])), [])
        for overrides in (dict(prescription_version=1), dict(prescription_id=rx + 1), dict(incomplete_history=True),
                      dict(pending=[dict(target=old)]), dict(indefinite_unconfirmed=[dict(target_lines=[old])]),
                      dict(slots=[dict(slot, change=dict(number=2, relation="replace"))]),
                      dict(slots=[dict(slot, evidence=dict(observed, candidates=[]))]),
                      dict(slots=[dict(slot, evidence=dict(observed, candidates=[
                          dict(candidate, matched_targets=[old, old])]))]),
                      dict(slots=[dict(slot, evidence=dict(observed, candidates=[
                          dict(candidate, matched_targets=[old, None])]))])):
            with self.subTest(overrides=overrides):
                self.assertEqual(links(dict(scope, **overrides)), [])
        self.assertEqual(links(dict(scope, slots=[dict(slot, evidence=dict(observed, candidates=[candidate, candidate]))])), [ref])
        switch_item = dict(item, relation="switch")
        switch_slot = dict(slot, change=dict(number=1, relation="switch"))
        switch_proof = ("line:1", 1, "switch", ("versioned", rx + 1, 3, 2), (rx + 1, 3, 2, 4),
                        candidate["day"], candidate["timing"])
        switched, = links(dict(scope, slots=[switch_slot]), change=switch_item, proofs={switch_proof})
        self.assertEqual((switched["change_relation"], switched["observation_id"]), ("switch", 11))
        other_place = dict(candidate, observation_id=12, place="施設 保管庫")
        unrelated = dict(candidate, observation_id=13, place="自宅 玄関", matched_targets=[dict(old, position=9)])
        refs = links(dict(scope, slots=[dict(slot, evidence=dict(observed, candidates=[candidate, unrelated, other_place]))]))
        self.assertEqual([(row["observation_id"], row["place"]) for row in refs],
                         [(11, "自宅 居間"), (12, "施設 保管庫")])
        for field in old:
            wrong = dict(old, **{field: old[field] + 1})
            with self.subTest(field=field):
                self.assertEqual(links(dict(scope, slots=[dict(slot, target=wrong)])), [])
        for change in (dict(item, position=2), dict(item, confirmation="draft"), dict(item, relation="hold"),
                       dict(item, previous=dict(item["previous"], version=2)),
                       dict(item, previous=dict(item["previous"], position=1)),
                       dict(item, previous=dict(item["previous"], instruction_version=4)),
                       dict(item, previous={k: v for k, v in item["previous"].items() if k != "version"})):
            self.assertEqual(links(change=change), [])

    def test_confirmed_morning_and_unconfirmed_evening_stay_separate(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        old = dict(prescription_id=rx + 1, prescription_version=3, position=2, instruction_version=4)
        item = dict(relation="replace", position=1, confirmation="confirmed",
                    previous=dict(prescription_id=rx + 1, version=3, position=2))
        candidate = dict(day="2026-12-08", timing="morning", packets=1, matched_targets=[old],
                         observation_id=11, version=2, place_kind="calendar", place="自宅 居間")
        slots = [dict(day="2026-12-08", timing="morning", change=dict(number=1, relation="replace"),
                      target=old, drug_name="合成薬", planned_companions=[],
                      evidence=dict(state="confirmed", candidates=[candidate], unconfirmed=[])),
                 dict(day="2026-12-08", timing="evening", change=dict(number=1, relation="replace"),
                      target=old, drug_name="合成薬", planned_companions=[],
                      evidence=dict(state="unconfirmed", candidates=[], unconfirmed=[
                          dict(day="2026-12-08", timing="evening", target_lines=[old], reason="no_observation")]))]
        scope = dict(origin="packet_impact", prescription_id=rx, prescription_version=2,
                     complete=False, incomplete_history=False, slots=slots, indefinite_unconfirmed=[], pending=[])
        proofs = {("line:1", 1, "replace", ("versioned", rx + 1, 3, 2), (rx + 1, 3, 2, 4),
                   "2026-12-08", timing) for timing in ("morning", "evening")}
        refs = self.refs({"targets": [_target(patient, rx, 2, 1, old_pack_scope=scope)]},
                         changes=[item], proofs=proofs)
        self.assertEqual([(row["timing"], row["packet_state"], row.get("observation_id")) for row in refs],
                         [("morning", "confirmed", 11), ("evening", "unconfirmed", None)])

    def test_sixty_changed_lines_keep_distinct_packet_targets(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        changes, proofs, targets = [], set(), []
        for number in range(1, 61):
            old = dict(prescription_id=rx + 1, prescription_version=3, position=number, instruction_version=4)
            changes.append(dict(relation="replace", position=number, confirmation="confirmed",
                                previous=dict(prescription_id=rx + 1, version=3, position=number)))
            candidate = dict(day="2026-12-08", timing="morning", packets=1, matched_targets=[old],
                             observation_id=100 + number, version=2, place_kind="calendar", place="自宅 居間")
            slot = dict(day="2026-12-08", timing="morning", change=dict(number=number, relation="replace"),
                        target=old, drug_name=f"合成薬{number}", planned_companions=[],
                        evidence=dict(state="confirmed", candidates=[candidate], unconfirmed=[]))
            scope = dict(origin="packet_impact", prescription_id=rx, prescription_version=2,
                         complete=False, incomplete_history=False, slots=[slot], indefinite_unconfirmed=[], pending=[])
            targets.append(_target(patient, rx, 2, number, old_pack_scope=scope))
            proofs.add((f"line:{number}", number, "replace", ("versioned", rx + 1, 3, number),
                        (rx + 1, 3, number, 4), "2026-12-08", "morning"))
        refs = self.refs({"targets": targets}, changes=changes, proofs=proofs)
        self.assertEqual(len(refs), 60)
        self.assertEqual(len({(row["target_key"], row["origin_position"], row["observation_id"]) for row in refs}), 60)
        self.assertEqual([row["origin_position"] for row in refs], list(range(1, 61)))

    def test_unconfirmed_packet_reference_keeps_day_timing_without_an_observation(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        old = dict(prescription_id=rx + 1, prescription_version=3, position=2, instruction_version=4)
        item = dict(relation="replace", position=1, confirmation="confirmed",
                    previous=dict(prescription_id=rx + 1, version=3, position=2))
        missing_row = dict(day="2026-12-09", timing="morning", target_lines=[old], reason="no_observation")
        slot = dict(day="2026-12-09", timing="morning", change=dict(number=1, relation="replace"),
                    target=old, drug_name="合成薬", planned_companions=[],
                    evidence=dict(state="unconfirmed", candidates=[], unconfirmed=[missing_row]))
        scope = dict(origin="packet_impact", prescription_id=rx, prescription_version=2,
                     complete=False, incomplete_history=False, slots=[slot], indefinite_unconfirmed=[], pending=[])
        proof = ("line:1", 1, "replace", ("versioned", rx + 1, 3, 2), (rx + 1, 3, 2, 4),
                 "2026-12-09", "morning")
        target = _target(patient, rx, 2, 1, old_pack_scope=scope)
        ref, = self.refs({"targets": [target]}, changes=[item], proofs={proof})
        self.assertEqual((ref["kind"], ref["packet_state"], ref["dated_on"], ref["timing"]),
                         ("same_pack", "unconfirmed", "2026-12-09", "morning"))
        self.assertFalse({"observation_id", "observation_version", "place_kind", "place"} & set(ref))
        wrong_day = dict(slot, day="2026-12-10")
        target = _target(patient, rx, 2, 1, old_pack_scope=dict(scope, slots=[wrong_day]))
        self.assertEqual(self.refs({"targets": [target]}, changes=[item], proofs={proof}), [])

        home_row = dict(missing_row, place_kind="calendar", place="自宅 居間")
        facility_row = dict(missing_row, place_kind="calendar", place="施設 保管庫")
        unrelated = dict(home_row, place="自宅 玄関", target_lines=[dict(old, position=9)])
        multi_slot = dict(slot, evidence=dict(state="unconfirmed", candidates=[],
                                              unconfirmed=[home_row, unrelated, facility_row]))
        target = _target(patient, rx, 2, 1, old_pack_scope=dict(scope, slots=[multi_slot]))
        refs = self.refs({"targets": [target]}, changes=[item], proofs={proof})
        self.assertEqual([(row["place"], row["packet_state"], row.get("observation_id")) for row in refs],
                         [("自宅 居間", "unconfirmed", None), ("施設 保管庫", "unconfirmed", None)])

        confirmed = dict(day="2026-12-09", timing="morning", packets=1, matched_targets=[old],
                         observation_id=11, version=2, place_kind="calendar", place="自宅 居間")
        mixed_slot = dict(slot, evidence=dict(state="unconfirmed", candidates=[confirmed],
                                              unconfirmed=[facility_row]))
        target = _target(patient, rx, 2, 1, old_pack_scope=dict(scope, slots=[mixed_slot]))
        refs = self.refs({"targets": [target]}, changes=[item], proofs={proof})
        self.assertEqual([(row["place"], row["packet_state"], row.get("observation_id")) for row in refs],
                         [("自宅 居間", "confirmed", 11), ("施設 保管庫", "unconfirmed", None)])

        aggregate_row = dict(missing_row)
        overlapping_rows = dict(slot, evidence=dict(state="unconfirmed", candidates=[],
                                                    unconfirmed=[aggregate_row, home_row, facility_row]))
        target = _target(patient, rx, 2, 1, old_pack_scope=dict(scope, slots=[overlapping_rows]))
        refs = self.refs({"targets": [target]}, changes=[item], proofs={proof})
        self.assertEqual([(row.get("place_kind"), row.get("place"), row["packet_state"]) for row in refs],
                         [("calendar", "自宅 居間", "unconfirmed"), ("calendar", "施設 保管庫", "unconfirmed")])

        observed_and_aggregate = dict(slot, evidence=dict(state="unconfirmed", candidates=[confirmed],
                                                          unconfirmed=[aggregate_row]))
        target = _target(patient, rx, 2, 1, old_pack_scope=dict(scope, slots=[observed_and_aggregate]))
        refs = self.refs({"targets": [target]}, changes=[item], proofs={proof})
        self.assertEqual([(row.get("place_kind"), row.get("place"), row["packet_state"]) for row in refs],
                         [("calendar", "自宅 居間", "confirmed")])

        only_aggregate = dict(slot, evidence=dict(state="unconfirmed", candidates=[], unconfirmed=[aggregate_row]))
        target = _target(patient, rx, 2, 1, old_pack_scope=dict(scope, slots=[only_aggregate]))
        ref, = self.refs({"targets": [target]}, changes=[item], proofs={proof})
        self.assertEqual((ref.get("place_kind"), ref.get("place"), ref["packet_state"]), (None, None, "unconfirmed"))

    def test_inquiries_use_only_sent_dates_ids_and_matching_versions(self):
        patient, rx = self.w.pid, self.rx["prescription_id"]
        sent = dict(inquiry_id=31, patient_id=patient, prescription_id=rx, status="sent",
                    sent_prescription_version=2, sent_at="2026-12-04T09:00", content="合成本文",
                    answer="合成回答", target_drug="合成薬", target_key="line:1")
        rows = [sent, dict(sent, inquiry_id=32, answered_at="2026-12-05T10:00"),
                dict(sent, status="draft"), dict(sent, status="withdrawn", sent_at=None),
                dict(sent, sent_at=None), dict(sent, patient_id=patient + 1), dict(sent, prescription_id=rx + 1),
                dict(sent, answered_at="2026-12-03T10:00"), dict(sent, sent_prescription_version=True)]
        refs = self.refs({"inquiries": rows})
        self.assertEqual([(r["inquiry_id"], r["dated_on"], r["target_key"]) for r in refs],
                         [(31, "2026-12-04", None), (32, "2026-12-05", None)])
        for ref in refs:
            self.assertEqual(set(ref), {"kind", "patient_id", "prescription_id", "prescription_version",
                                        "instruction_version", "target_key", "dated_on", "inquiry_id"})

    def test_detail_links_only_a_current_edition_line_and_keeps_other_versions_versioned(self):
        patient, prescription = self.w.pid, self.rx["prescription_id"]
        evidence = {"residual_uses": [_use(patient, prescription, self.rx["version"], 1)],
                    "targets": [_target(patient, prescription, self.rx["version"], 1),
                                _target(patient, prescription, self.rx["version"], 2)],
                    "inquiries": []}
        with patch.object(order_review, "_assemble_evidence_with_proofs", return_value=(evidence, None, frozenset())):
            handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        link, = handoff["links"]
        self.assertEqual((link["kind"], link["destination"], link["line"], link["target"]),
                         ("on_hand", "line", 1, {"patient": patient, "prescription": prescription,
                                                  "prescriptionVersion": self.rx["version"]}))

        old_use = dict(evidence, residual_uses=[
            _use(patient, prescription, self.rx["version"] + 1, 1, use_id=12)])
        with patch.object(order_review, "_assemble_evidence_with_proofs", return_value=(old_use, None, frozenset())):
            handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        link, = handoff["links"]
        self.assertEqual((link["kind"], link["destination"], link["line"],
                          link["target"]["prescriptionVersion"]),
                         ("on_hand", "residual", None, self.rx["version"] + 1))


class ResolveTest(Fixture):
    def test_resolve_reads_scoped_orders_and_carries_order_versions_without_sensitive_fields(self):
        before = self.db.total_changes
        response = handoff_read.resolve(self.db, self.resolve_params(), _ctx(self.clerk))
        self.assertEqual(set(response), {"handoff"})
        handoff = response["handoff"]
        self.assertEqual((handoff["state"], handoff["create_new"]), ("choose", False))
        versions = self.order_versions()
        self.assertEqual({row["order_id"] for row in handoff["candidates"]}, {self.order_id, self.partial["order_id"]})
        for row in handoff["candidates"]:
            self.assertEqual(row["version"], versions[row["order_id"]])
            self.assertFalse({"patient_name", "instruction_summary", "blocked_reasons", "current_digest"} & row.keys())
        self.assertEqual(handoff["receipt_guidance"]["receipt_ids"], [self.receipt["receipt_id"]])

        selected = handoff_read.resolve(
            self.db, self.resolve_params(order=self.order_id), _ctx(self.clerk))["handoff"]
        self.assertEqual((selected["state"], selected["target"]["order_id"]), ("resolved", self.order_id))
        self.assertEqual(selected["target"]["version"], versions[self.order_id])
        self.assertFalse({"patient_name", "instruction_summary", "blocked_reasons", "current_digest"}
                         & selected["target"].keys())
        self.assertEqual(self.db.total_changes, before)

    def test_resolve_binds_prescription_version_actor_and_scope(self):
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            handoff_read.resolve(self.db, self.resolve_params(version=self.rx["version"] + 1), _ctx(self.clerk))
        with self.assertRaisesRegex(ValueError, "bad_request"):
            handoff_read.resolve(self.db, self.resolve_params(actor=self.w.actor), _ctx(self.clerk))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            handoff_read.resolve(self.db, self.resolve_params(), _ctx(self.clerk, allowed=set()))
        self.assertIsNone(handoff_read.resolve(
            self.db, self.resolve_params(), _ctx(self.clerk, resident=False))["handoff"])


class DetailTest(Fixture):
    def test_pharmacist_detail_keeps_existing_response_and_puts_diff_only_in_handoff(self):
        before = self.db.total_changes
        response = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))
        self.assertEqual(set(response), {"record", "prescription", "allow_exception", "handoff"})
        self.assertNotIn("pharmacist_diff", response["record"])
        handoff = response["handoff"]
        self.assertEqual(handoff["role"], "pharmacist")
        self.assertIn("diff", handoff)
        diff = handoff["diff"]
        self.assertEqual((diff["order_id"], diff["order_version"]), (self.order_id, self.order_versions()[self.order_id]))
        self.assertEqual(diff["versions"]["current"]["prescription_version"], self.rx["version"])
        self.assertEqual(diff["versions"]["current"]["digest"], response["record"]["current_digest"])
        self.assertEqual(handoff["reference_state"], "verified")
        evidence, _ = order_review.assemble_evidence(
            self.db, response["record"], response["prescription"], ctx=_ctx(self.w.actor))
        self.assertNotIn("packet_proofs", evidence)
        expected = [("period_unknown", row["line_no"]) for row in evidence["targets"] if row.get("period_unknown")]
        self.assertEqual([(link["kind"], link["line"]) for link in handoff["links"]], expected)
        self.assertEqual(response["prescription"]["prescription_id"], self.rx["prescription_id"])
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor)), response)

    def test_unsent_withdrawal_is_absent_from_both_diff_and_links(self):
        row = dict(patient_id=self.w.pid, prescription_id=self.rx["prescription_id"], inquiry_id=99,
                   status="withdrawn", sent_at=None, content="合成本文")
        with patch.object(order_review, "_assemble_evidence_with_proofs", return_value=({"inquiries": [row]}, None, frozenset())):
            handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        self.assertEqual(handoff["diff"]["inquiries"], [])
        self.assertEqual(handoff["links"], [])

    def test_clerk_gets_only_general_presence_and_state(self):
        response = handoff_read.detail(
            self.db, self.detail_params(actor=self.clerk), _ctx(self.clerk))
        self.assertNotIn("pharmacist_diff", response["record"])
        handoff = response["handoff"]
        self.assertEqual((handoff["role"], handoff["has_order"]), ("general", True))
        self.assertEqual(set(handoff), {"role", "has_order", "order"})
        self.assertEqual(set(handoff["order"]),
                         {"order_id", "patient_id", "prescription_id", "status", "step", "voided"})
        self.assertNotIn("diff", handoff)

    def test_detail_binds_keys_versions_actor_and_current_qualification(self):
        for changes, code in (({"patient": self.w.pid + 1}, "not_found"),
                              ({"prescription": self.rx["prescription_id"] + 1}, "not_found"),
                              ({"prescription_version": self.rx["version"] + 1}, "version_conflict"),
                              ({"version": self.order_versions()[self.order_id] + 1}, "version_conflict"),
                              ({"actor": self.clerk}, "bad_request")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, code):
                handoff_read.detail(self.db, self.detail_params(**changes), _ctx(self.w.actor))

        self.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (self.w.actor,))
        handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        self.assertEqual(handoff["role"], "general")
        self.assertNotIn("diff", handoff)
        self.assertIsNone(handoff_read.detail(
            self.db, self.detail_params(), _ctx(self.w.actor, resident=False))["handoff"])


if __name__ == "__main__":
    import unittest

    unittest.main()
