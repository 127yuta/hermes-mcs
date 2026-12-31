"""#1881 登録後の指図解決・職種別の確認先リンク・表示世代ガードの合成単体試験。"""
from __future__ import annotations

import copy
import unittest

from homecare_records import InvalidFields, page as record_page
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_handoff as handoff
from pharmacy_staff import PHARMACIST


def _rx(version=1, **extra):
    return {"prescription_id": 100, "patient_id": 10, "version": version, "issued_on": "2026-12-29",
            "prescription_kind": "regular", "institution": "合成クリニック", "department": "内科",
            "prescriber": "合成医師", "lines": [{"drug_name": "合成薬A"}, {"drug_name": "合成薬B"}],
            "prep_groups": [], "mixes": [], "voided_at": None, "received_at": None, **extra}


def _order(order_id=200, **extra):
    return {"order_id": order_id, "patient_id": 10, "prescription_id": 100, "kind": "regular", "status": "open",
            "step": "packaging", "version": 2, "voided": False, "due_on": "2027-01-05", **extra}


def _viewer(role=PHARMACIST, **extra):
    return {"auth_method": "session", "staff_id": 1, "active": True, "qualifications": [role],
            "allowed_patient_ids": [10], **extra}


def _page(*orders, **extra):
    return {"items": list(orders), "more": False, **extra}


class ResolveTest(unittest.TestCase):
    def resolve(self, page, **kwargs):
        return handoff.resolve_instruction(page, patient_id=10, prescription_id=100,
                                           **{"viewer": _viewer("core.clerk"), **kwargs})

    def test_states_never_auto_select_or_offer_creation(self):
        partial = _order(201, kind="partial")
        cases = (
            (_page(_order(), focus_order_id=999), {}, "resolved", 200, []),
            (_page(_order(), partial, focus_order_id=201), {}, "choose", None, [200, 201]),
            (_page(_order(visit_id=1), _order(201, visit_id=2)), {}, "choose", None, [200, 201]),
            (_page(_order(), partial), {"order_id": 201}, "resolved", 201, []),
            (_page(_order()), {"order_id": 999}, "not_found", None, []),
            (_page(), {}, "not_found", None, []),
            (_page(_order(patient_id=11), _order(prescription_id=101)), {}, "not_found", None, []),
            (_page(_order(status="cancelled")), {}, "cancelled", None, []),
            (_page(_order(status=" cancelled ")), {}, "cancelled", None, []),
            (_page(_order(status="cancelled")), {"order_id": 200}, "cancelled", None, []),
            (_page(_order(voided=True)), {}, "voided", 200, []),
            (_page(_order(), more=True), {}, "incomplete", None, [200]),
            (None, {}, "read_failed", None, []),
            (record_page(lambda limit, offset: [_order()], {}, size=50), {}, "resolved", 200, []),
        )
        for page, kwargs, state, target, candidates in cases:
            with self.subTest(state=state, page=page):
                got = self.resolve(page, **kwargs)
                self.assertEqual((got["state"], got["target"] and got["target"]["order_id"],
                                  [row["order_id"] for row in got["candidates"]], got["create_new"]),
                                 (state, target, candidates, False))

    def test_scope_general_fields_and_invalid_input(self):
        row = _order(patient_name="合成患者", instruction_summary={"items": [1]}, blocked_reasons=[{"reason": "x"}])
        self.assertEqual(set(self.resolve(_page(row))["target"]) - set(_order()), set())
        self.assertIsNone(self.resolve(_page(row), viewer=_viewer(allowed_patient_ids=[11])))
        for page, kwargs in (({"items": None, "more": False}, {}), ({"items": [1], "more": False}, {}),
                             (_page(_order(order_id=True)), {}), (_page(), {"order_id": True})):
            with self.subTest(page=page, kwargs=kwargs), self.assertRaises(InvalidFields):
                self.resolve(page, **kwargs)

    def test_receipt_guidance_is_optional_and_only_while_unlinked(self):
        pending = {"receipt_id": 5, "patient_id": 10, "prescription_id": None, "cancelled_at": None}
        receipts = _page(pending, {**pending, "receipt_id": 6, "prescription_id": 100},
                         {**pending, "receipt_id": 7, "patient_id": 11})
        entered = _rx(received_at="2026-12-29T09:00")  # received_at は手入力でき、結付を表さない。
        before = copy.deepcopy((receipts, entered))
        for rows, rx, expected in (
                (_page(pending), entered, [5]),
                (_page(pending, {**pending, "receipt_id": 7, "patient_id": 11}), _rx(), [5]),
                (receipts, _rx(), None),
                (_page(pending, {**pending, "receipt_id": 6, "prescription_id": 100, "cancelled_at": 1.0}), _rx(), [5]),
                (_page(pending, more=True), _rx(), None)):
            with self.subTest(rows=rows, rx=rx):
                got = self.resolve(_page(_order()), prescription=rx, receipts=rows)["receipt_guidance"]
                self.assertEqual(got and got["receipt_ids"], expected)
                if got:
                    self.assertEqual((got["action"], got["optional"]), ("link_receipt", True))
        self.resolve(_page(_order()), prescription=entered, receipts=receipts)
        self.assertEqual((receipts, entered), before)


class DetailTest(unittest.TestCase):
    def evidence(self, **ref):
        base = {"patient_id": 10, "prescription_id": 100, "prescription_version": 2, "instruction_version": 3,
                "target_key": "drugB", "dated_on": "2026-12-28"}
        return {"targets": [{"target_key": "drugB", "patient_id": 10, "prescription_version": 2, "line_no": 2,
                             "original_diff": "増量"}],
                "inquiries": [{"inquiry_id": 501, "patient_id": 10, "status": "sent", "target_key": "drugB"}],
                "references": [{**base, "kind": "on_hand", **ref}]}

    def detail(self, evidence, *, rx=None, viewer=None, **kwargs):
        return handoff.instruction_detail(_order(), rx or _rx(2), viewer=viewer or _viewer(), evidence=evidence,
                                          **{"instruction_version": 3, **kwargs})

    def test_line_link_needs_edition_key_and_instruction_version(self):
        link, = self.detail(self.evidence())["links"]
        self.assertEqual((link["destination"], link["line"], link["dated_on"], link["target"]),
                         ("line", 2, "2026-12-28", {"patient": 10, "prescription": 100, "prescriptionVersion": 2}))
        for ref, extra, destination in (
                ({"prescription_version": 1}, {}, "residual"),
                ({"instruction_version": 2}, {}, "residual"),
                ({"instruction_version": None}, {}, "residual"),
                ({}, {"instruction_version": handoff.UNKNOWN}, "residual"),
                ({"target_key": "removed", "line_no": 2}, {}, "residual"),
                ({"kind": "not_dispensed", "target_key": None}, {}, "followup"),
                ({"kind": "change_first", "prescription_version": 1}, {}, "change_history"),
                ({"kind": "period_unknown", "target_key": None}, {}, "period_confirmation"),
                ({"kind": "inquiry", "inquiry_id": 501, "prescription_version": 1}, {}, "inquiry"),
                ({"source_prescription_id": 90}, {}, "residual"),
                ({}, {"rx": _rx(2, voided_at="2026-12-29T10:00")}, "residual")):
            with self.subTest(ref=ref, extra=extra):
                link, = self.detail(self.evidence(**ref), **extra)["links"]
                self.assertEqual((link["destination"], link["line"]), (destination, None))

        evidence = self.evidence()  # 差分ビューが落とした行から行番号を借りない。
        evidence["targets"] = [{"target_key": "drugB", "patient_id": 10, "line_no": 2},
                               {**evidence["targets"][0], "confirmed": False}]
        self.assertIsNone(self.detail(evidence)["links"][0]["line"])

    def test_same_pack_links_keep_separate_places_and_reject_a_mismatched_observation(self):
        old = {"prescription_id": 90, "prescription_version": 4, "position": 7, "instruction_version": 2}
        def candidate(observation_id, place):
            return {"day": "2026-12-08", "timing": "morning", "packets": 1, "observation_id": observation_id,
                    "version": 3, "place_kind": "calendar", "place": place, "matched_targets": [old]}
        unrelated = candidate(33, "自宅 玄関")
        unrelated["matched_targets"] = [dict(old, position=8)]
        candidates = [candidate(31, "自宅"), unrelated, candidate(32, "施設")]
        scope = {"origin": "packet_impact", "complete": False, "prescription_id": 100, "prescription_version": 2,
                 "incomplete_history": False, "indefinite_unconfirmed": [], "pending": [],
                 "slots": [{"day": "2026-12-08", "timing": "morning", "drug_name": "合成薬A",
            "change": {"number": 1, "relation": "replace"}, "target": old,
            "evidence": {"state": "confirmed", "candidates": candidates, "unconfirmed": []}}]}
        evidence = self.evidence()
        evidence["targets"] = [{"target_key": "line:1", "patient_id": 10, "prescription_id": 100,
                                "prescription_version": 2, "line_no": 1, "old_pack_scope": scope}]
        base = evidence["references"][0]
        refs = []
        for row in (candidates[0], candidates[2]):
            refs.append({**base, "kind": "same_pack", "target_key": "line:1", "dated_on": "2026-12-08",
                         "change_number": 1, "change_relation": "replace", "origin_prescription_id": 90,
                         "origin_prescription_version": 4, "origin_position": 7, "origin_instruction_version": 2,
                         "timing": "morning", "packet_state": "confirmed", "place_kind": "calendar",
                         "place": row["place"], "observation_id": row["observation_id"],
                         "observation_version": 3, "old_pack_complete": False})
        evidence["references"] = refs
        got = self.detail(evidence)
        self.assertEqual([(link["observation_id"], link["place"], link["destination"], link["line"])
                          for link in got["links"]], [(31, "自宅", "pack_review", None), (32, "施設", "pack_review", None)])
        self.assertEqual(got["reference_state"], "verified")
        evidence["references"] = [dict(refs[0], observation_id=99), refs[1]]
        got = self.detail(evidence)
        self.assertEqual([(link["observation_id"], got["reference_state"]) for link in got["links"]],
                         [(32, "partial_unavailable")])

    def test_unconfirmed_same_pack_links_keep_separate_places_without_observations(self):
        old = {"prescription_id": 90, "prescription_version": 4, "position": 7, "instruction_version": 2}
        def missing(place):
            return {"day": "2026-12-08", "timing": "morning", "reason": "no_observation",
                    "place_kind": "calendar", "place": place, "target_lines": [old]}
        rows = [missing("自宅"), missing("施設")]
        scope = {"origin": "packet_impact", "complete": False, "prescription_id": 100, "prescription_version": 2,
                 "incomplete_history": False, "indefinite_unconfirmed": [], "pending": [],
                 "slots": [{"day": "2026-12-08", "timing": "morning", "drug_name": "合成薬A",
                            "change": {"number": 1, "relation": "replace"}, "target": old,
                            "evidence": {"state": "unconfirmed", "candidates": [], "unconfirmed": rows}}]}
        evidence = self.evidence()
        evidence["targets"] = [{"target_key": "line:1", "patient_id": 10, "prescription_id": 100,
                                "prescription_version": 2, "line_no": 1, "old_pack_scope": scope}]
        base = evidence["references"][0]
        refs = [{**base, "kind": "same_pack", "target_key": "line:1", "dated_on": "2026-12-08",
                 "change_number": 1, "change_relation": "replace", "origin_prescription_id": 90,
                 "origin_prescription_version": 4, "origin_position": 7, "origin_instruction_version": 2,
                 "timing": "morning", "packet_state": "unconfirmed", "place_kind": "calendar", "place": row["place"],
                 "observation_id": None, "observation_version": None, "old_pack_complete": False} for row in rows]
        evidence["references"] = refs
        got = self.detail(evidence)
        self.assertEqual([(link["place"], link["destination"], link.get("observation_id"), got["reference_state"])
                          for link in got["links"]],
                         [("自宅", "pack_review", None, "verified"),
                          ("施設", "pack_review", None, "verified")])
        self.assertEqual(got["reference_state"], "verified")

        confirmed_row = {"day": "2026-12-08", "timing": "morning", "packets": 1, "observation_id": 31,
                         "version": 3, "place_kind": "calendar", "place": "自宅", "matched_targets": [old]}
        mixed = copy.deepcopy(scope)
        mixed["slots"][0]["evidence"] = {"state": "unconfirmed", "candidates": [confirmed_row],
                                         "unconfirmed": [rows[1]]}
        evidence["targets"][0]["old_pack_scope"] = mixed
        confirmed_ref = {**refs[0], "packet_state": "confirmed", "place": "自宅",
                         "observation_id": 31, "observation_version": 3}
        evidence["references"] = [confirmed_ref, refs[1]]
        got = self.detail(evidence)
        self.assertEqual([(link["place"], link["packet_state"], link.get("observation_id"), got["reference_state"])
                          for link in got["links"]],
                         [("自宅", "confirmed", 31, "verified"), ("施設", "unconfirmed", None, "verified")])

        evidence["targets"][0]["old_pack_scope"] = scope
        evidence["references"] = [dict(refs[0], place="玄関"), refs[1]]
        got = self.detail(evidence)
        self.assertEqual([(link["place"], got["reference_state"]) for link in got["links"]],
                         [("施設", "partial_unavailable")])

    def test_line_link_needs_the_row_of_this_prescription(self):
        foreign = {"prescription_id": 999, "reflected_prescription_id": 100}
        unbound = self.evidence()
        del unbound["references"][0]["prescription_id"]
        elsewhere = self.evidence(**foreign, source_prescription_id=90, source_prescription_version=4)
        for evidence in (self.evidence(**foreign), unbound, elsewhere):
            got = self.detail(evidence)
            link, = got["links"]
            self.assertEqual((link["destination"], link["line"], link["target"], got["reference_state"]),
                             ("residual", None, None, "partial_unavailable"))
        borrowed = self.evidence()
        borrowed["targets"][0].update(foreign)
        self.assertIsNone(self.detail(borrowed)["links"][0]["line"])

    def test_record_of_another_prescription_edition_gets_no_line_link(self):
        digest = dispensing.content_digest(_rx(2))
        for version, content, line in ((2, digest, 2), (3, digest, None), (2, "0" * 64, None)):
            with self.subTest(version=version, content=content):
                got = handoff.instruction_detail(_order(current_version=version, current_digest=content), _rx(2),
                                                 viewer=_viewer(), evidence=self.evidence(), instruction_version=3)
                self.assertEqual(got["links"][0]["line"], line)

    def test_other_prescription_uses_its_own_version(self):
        for extra, target, state in (({"source_prescription_version": 4}, (90, 4), "verified"),
                                     ({}, None, "partial_unavailable")):
            got = self.detail(self.evidence(source_prescription_id=90, **extra))
            link, = got["links"]
            self.assertEqual((link["target"] and (link["target"]["prescription"], link["target"]["prescriptionVersion"]),
                              got["reference_state"], link["target_key"]), (target, state, "drugB"))

    def test_unverified_or_foreign_references_are_not_linked(self):
        for ref, state in (({"patient_id": 11}, "verified"), ({"order_id": 999}, "verified"),
                           ({"kind": "same_pack", "target_key": "x"}, "partial_unavailable"),
                           ({"kind": "other"}, "partial_unavailable"),
                           ({"kind": "inquiry", "inquiry_id": 999}, "partial_unavailable")):
            with self.subTest(ref=ref):
                got = self.detail(self.evidence(**ref))
                self.assertEqual((got["links"], got["reference_state"]), ([], state))
        restricted = self.detail(self.evidence(source_prescription_id=90),
                                 rx=_rx(2, source_id=7), viewer=_viewer(allowed_origins=[7]))
        self.assertEqual(restricted["links"], [])
        for references in (1, [None], [self.evidence()["references"][0], "x"]):
            with self.subTest(references=references), self.assertRaises(InvalidFields):
                self.detail({"references": references})

    def test_clerk_gets_only_presence_and_state(self):
        clerk = _viewer("core.clerk")
        rich = self.detail({**self.evidence(), "unavailable_sources": ["old_pack"]}, viewer=clerk)
        self.assertEqual(rich, self.detail({}, viewer=clerk))
        self.assertEqual((rich["role"], set(rich)), ("general", {"role", "has_order", "order"}))
        self.assertEqual(set(rich["order"]), {"order_id", "patient_id", "prescription_id", "status", "step", "voided"})
        self.assertIsNone(self.detail({}, viewer=_viewer(allowed_patient_ids=[11])))

    def test_unknown_states_stay_visible_and_inputs_are_untouched(self):
        self.assertEqual(self.detail({})["diff"]["review_status"], "no_review_needed")
        for evidence in (None, {"unavailable_sources": ["old_pack"]}):
            self.assertEqual(self.detail(evidence)["diff"]["review_status"], "partial_unavailable")

    def test_narcotic_pca_and_open_inquiry_each_require_review(self):
        order = _order(blocked_reasons=[{"kind": "narcotic_pca", "reason": "narcotic_pca_unconfirmed"}])
        inputs = (order, _rx(2), self.evidence())
        before = copy.deepcopy(inputs)
        inquiry = {"inquiries": self.evidence()["inquiries"]}
        for case, evidence in ((order, {}), (_order(), inquiry)):
            got = handoff.instruction_detail(case, _rx(2), viewer=_viewer(), evidence=evidence)
            self.assertEqual(got["diff"]["review_status"], "review_required")
        # 行リンクは版の一致だけで決める。未確認の PCA は確認済みにしない。
        got = handoff.instruction_detail(order, inputs[1], viewer=_viewer(), evidence=inputs[2], instruction_version=3)
        self.assertEqual((got["diff"]["review_status"], got["links"][0]["line"]), ("review_required", 2))
        self.assertEqual(inputs, before)


class GuardTest(unittest.TestCase):
    def response(self, rx=None, **record):
        rx = rx or _rx(2)
        return {"record": _order(current_version=rx["version"], current_digest=dispensing.content_digest(rx),
                                 **record), "prescription": rx}

    def stamp(self, response=None, **kwargs):
        return handoff.display_stamp(response or self.response(), **{"viewer": _viewer(), "session_key": "s1",
            "generation": 1, "instruction_version": 3, "evidence_version": 1, **kwargs})

    def check(self, shown, latest, **kwargs):
        return handoff.check_display(shown, latest=latest, **{"generation": 1, "order_id": 200,
            "viewer": _viewer(), "session_key": "s1", **kwargs})

    def test_same_reading_is_kept(self):
        shown = self.stamp()
        self.assertEqual(self.check(shown, self.stamp()), {"state": "current", "discard": False, "reasons": []})

    def test_late_changed_or_unreadable_display_is_discarded(self):
        shown, fresh = self.stamp(), self.stamp
        new_rx = _rx(3, lines=[{"drug_name": "合成薬B"}, {"drug_name": "合成薬A"}])
        cases = (
            (fresh(), {"order_id": 201, "generation": 2}, "order_switched"),
            (fresh(), {"generation": 2}, "superseded"),
            (fresh(self.response(new_rx)), {}, "digest_changed"),
            (fresh(self.response(_rx(3))), {}, "prescription_version_changed"),
            (fresh(self.response(version=3)), {}, "order_version_changed"),
            (fresh(self.response(status="cancelled")), {}, "status_changed"),
            (fresh(self.response(voided=True)), {}, "voided_changed"),
            (fresh(instruction_version=4), {}, "instruction_version_changed"),
            (fresh(evidence_version=2), {}, "evidence_version_changed"),
            (shown, {"viewer": None}, "viewer_changed"),
            (shown, {"session_key": "s2"}, "viewer_changed"),
            *((shown, {"viewer": viewer}, "viewer_changed") for viewer in (
                _viewer(staff_id=2), _viewer("core.clerk"), _viewer(allowed_patient_ids=[11]),
                _viewer(permission_changed=True))),
            (None, {}, "unverifiable"), (shown, {"read_failed": True}, "read_failed"),
        )
        for latest, kwargs, reason in cases:
            with self.subTest(reason=reason, kwargs=kwargs):
                got = self.check(shown, latest, **kwargs)
                self.assertTrue(got["discard"])
                self.assertIn(reason, got["reasons"])
                self.assertNotEqual(got["state"], "current")

    def test_incomplete_or_bool_stamps_are_not_trusted(self):
        shown = self.stamp()
        partial = {key: value for key, value in shown.items() if key != "digest"}
        for first, latest in ((partial, partial), ({**shown, "generation": True}, shown),
                              (shown, {**shown, "evidence_version": True})):
            self.assertTrue(self.check(first, latest)["discard"])

    def test_mixed_old_prescription_and_new_record_is_refused(self):
        mixed = {**self.response(_rx(3)), "prescription": _rx(2)}
        self.assertIsNone(self.stamp(mixed))
        self.assertIsNone(self.stamp(viewer=_viewer(allowed_patient_ids=[11])))
        self.assertIsNone(self.stamp({"record": None, "prescription": _rx()}))
        for key in ("generation", "evidence_version", "instruction_version"):
            with self.subTest(key=key), self.assertRaises(InvalidFields):
                self.stamp(**{key: True})


if __name__ == "__main__":
    unittest.main()
