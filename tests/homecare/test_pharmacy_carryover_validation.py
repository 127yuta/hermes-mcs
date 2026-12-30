"""引継ぎの選択と根拠の再照合。すべて架空の処方で、DB・時計・通信を使わない。"""
from copy import deepcopy
from unittest import TestCase

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_write_requests as receipts
from mcs_util import payload_hash
import pharmacy_carryover_validation as validation
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


def ref(number, scope="line"):
    return {"scope": scope, "number": number}


def course(day):
    lines = [line(f"合成薬{n}", n, drug_code=f"69000000{n}", days=7, timings=["morning"], per_day=1,
                  started_on=day, ended_on=prescriptions.period_end(day, 7), one_pack=True, comment="")
             for n in (1, 2)]
    return {"patient_id": 11, "institution": "合成医院", "department": "合成科", "effective_source_id": 7,
            "issued_on": day, "prescriber": "", "prescription_kind": "regular", "lines": lines,
            "prep_groups": [], "mixes": [], "entry_method": "manual", "voided_at": None}


def example(route="manual"):
    source = dict(course("2026-12-01"), prescription_id=23, version=4, instruction_state="empty")
    current = dict(course("2026-12-08"), prescription_id=None)
    identity = {k: source[k] for k in ("patient_id", "prescription_id", "version")}
    residual = {**identity, "counts": [], "places": [],
                "supply": {"scope": "source", "source": "source:7", "forecast": None, "adjustments": []}}
    references = {"patient_id": 11, "current": None, "current_version": None, "matches": [], "unresolved": []}
    snapshot = {"source": source, "current": current, "references": references, "residual": residual,
                "digest": payload_hash("合成の確認内容"), "has_unresolved_paper": False, "windows": []}
    request = {**identity, "source_key": "source:7", "targets": []}
    body = {"values": {"patient_id": 11}, "carryover": request}
    for pos, stored in enumerate((3, 8), 1):
        source["lines"][pos - 1]["position"] = stored
        match = {"prescription_id": 23, "version": 4, "position": pos, "stored_position": stored}
        references["matches"].append({"position": pos, "source": match, "reasons": []})
        window = {"target": ref(pos), "source": ref(pos), "on": "2026-12-01", "through": "2026-12-14"}
        fields = ["started_on", "ended_on"]
        request["targets"].append({**deepcopy(window), "fields": fields})
        snapshot["windows"].append({**identity, **window, "events": {k: [] for k in validation.EVENTS},
                                    "values": {k: current["lines"][pos - 1][k] for k in fields}})
    if route in ("rx", "techo"):
        current.update(entry_method="read", read_source_kind=route, read_source_version="11" if route == "rx" else "08")
        body["read"] = {"id": "synthetic-only"}
    elif route != "manual":
        current.update(entry_method="copy", copied_from=23, copy_origin={"kind": route, "source_version": 4})
        body["values"]["copied_from"] = 23
        body["expected_source_version"] = 4
        if route == "previous_do":
            body["expected_previous_key"] = "source:7"
    return body, snapshot


def reviewed(body, snapshot):
    return {**body, "expected_digest": validation.review(body, snapshot)["digest"]}


def order(**extra):
    return {"kind": "packing", "targets": [ref(1)], "status": "confirmed", "origin": {"kind": "manual"},
            "value": {"method": "one_pack"}, **extra}


def apply_default(body, snapshot):
    chosen = {"revision": 5, "effective_on": "2026-12-07"}
    snapshot["defaults"] = [{"patient_id": 11, **chosen}]
    item, window = body["carryover"]["targets"][0], snapshot["windows"][0]
    item.update(default=chosen, fields=[*item["fields"], "one_pack"])
    window.update(default_fields=["one_pack"])
    window["values"]["one_pack"] = True


def apply_adjustment(body, snapshot):
    chosen = {"adjustment_id": 61, "version": 2}
    correction = {**chosen, "adjusted_on": "2026-12-08"}
    other = {"adjustment_id": 62, "version": 3, "adjusted_on": "2026-12-12"}
    active = {"basis_prescription_id": 23, "active": True, "cancelled_at": None, "period_conflict": False}
    snapshot["residual"]["supply"].update(
        adjustments=[{**active, **correction, "kind": "runout", "observation_id": 9, "observation_version": 3},
                     {**active, **other, "kind": "next", "observation_id": None, "observation_version": None}],
        observations=[{"observation_id": 9, "version": 3, "visit_status": "done", "old_version": False}],
        forecast={"prescription_id": 23, "issue_versions": [[23, 4]],
                  "dates": {"runout": {"correction": correction}, "next": {"correction": other}}})
    body["carryover"]["targets"][0]["adjustment"] = chosen
    snapshot["windows"][0].update(adjustment_fields=["started_on"], adjustment={"kind": "runout", **chosen})


def expired(*reasons, number=1):
    return [{"target": ref(number), "reasons": sorted(reasons)}]


class TestProvenance(TestCase):
    def reject(self, body, snap, **case):
        with self.subTest(**case), self.assertRaises(InvalidFields):
            validation.review(body, snap)

    def test_registration_origins_are_distinct_and_read_text_is_never_adopted(self):
        digests = set()
        origins = {"manual": {"entry_method": "manual"},
                   "rx": {"entry_method": "read", "read_source_kind": "rx", "read_source_version": "11"},
                   "techo": {"entry_method": "read", "read_source_kind": "techo", "read_source_version": "08"}}
        for kind in ("previous_do", "history"):
            origins[kind] = {"entry_method": "copy", "copied_from": 23, "copy_origin": {"kind": kind, "source_version": 4}}
        for route, expected in origins.items():
            with self.subTest(route=route):
                body, snap = example(route)
                snap["current"]["paper_origin"] = {"original": "合成の読取原文"}
                original = deepcopy((body, snap))
                checked = validation.review(body, snap)
                self.assertEqual(checked["context"]["origin"], expected)
                self.assertNotIn("合成の読取原文", str(checked))
                digests.add(checked["digest"])
                self.assertEqual(validation.recheck({**body, "expected_digest": checked["digest"]}, snap, snap), [])
                checked["carryover"]["targets"][0]["values"].clear()
                checked["context"]["origin"].clear()
                self.assertEqual(original, (body, snap))
        self.assertEqual(len(digests), 5)

    def test_route_forgery_and_format_version_mixups(self):
        for route in ("manual", "rx", "techo"):
            for field in ("copied_from", "copy_origin", "entry_method"):
                body, snap = example(route)
                body["values"][field] = 23
                self.reject(body, snap, route=route, field=field)
        for route, change in (("rx", {"read_source_version": "08"}), ("techo", {"read_source_version": 4}),
                              ("manual", {"copied_from": 23}), ("previous_do", {"copied_from": True}),
                              ("history", {"copy_origin": {"kind": "previous_do", "source_version": 4}})):
            body, snap = example(route)
            snap["current"].update(change)
            self.reject(body, snap, change=change)
        body, snap = example("previous_do")
        self.reject(dict(body, expected_previous_key="source:8"), snap)
        body, snap = example("history")
        self.assertRaises(Conflict, validation.review, dict(body, expected_source_version=3), snap)

    def test_prescription_id_and_version_are_checked_in_each_projection(self):
        for part, change in (("source", {"patient_id": 22}), ("source", {"voided_at": 1}),
                             ("current", {"effective_source_id": 9}), ("current", {"department": "別科"}),
                             ("residual", {"version": 3}), ("references", {"patient_id": 22}),
                             ("references", {"current_version": 4}), ("references", {"unresolved": [{"reason": "unreadable"}]}),
                             ("source", {"unreadable_targets": ["lines.1"]}), ("source", {"instruction_state": "unavailable"})):
            body, snap = example()
            snap[part].update(change)
            self.reject(body, snap, part=part, change=change)
        for name in ("patient_id", "prescription_id", "version", "position", "stored_position"):
            body, snap = example()
            snap["references"]["matches"][0]["source"][name] = True if name == "position" else 99
            self.reject(body, snap, name=name)

    def test_correction_and_period_confirmation_never_use_the_previous_version_as_current(self):
        body, snap = example("history")
        body = {"id": 52, "expected_version": 6, "carryover": body["carryover"]}
        snap["current"].update(prescription_id=52, current_version=6)
        snap["references"].update(current=52, current_version=6)
        checked = reviewed(body, snap)
        self.assertEqual(validation.recheck(checked, snap, snap), [])
        snap["current"]["copy_row_ids"] = [2, 1]  # Correction references the immediate previous edition.
        self.assertEqual(validation.recheck(checked, snap, snap), [])
        self.reject(body, {**snap, "current": dict(snap["current"], copy_row_ids=[1, None])})
        self.reject({**body, "expected_version": 4}, snap)
        snap["current"]["version"] = 4
        self.reject(body, snap)

    def test_declared_manual_row_or_wrong_patient_cannot_be_rebound(self):
        body, snap = example("previous_do")
        for change in ({"copy_row_ids": [None, 2]}, {"regular_copy": {"positions": [2, 1]}}):
            self.reject(body, {**snap, "current": {**snap["current"], **change}}, change=change)
        for change in ({"expected_patient_id": 12}, {"expected_patient_version": 4}):
            self.reject({**body, **change}, {**snap, "patient_version": 7}, change=change)

    def test_reordered_rows_keep_the_source_edition_and_sparse_stored_positions(self):
        body, snap = example()
        snap["current"]["lines"].reverse()
        first, second = snap["references"]["matches"]
        first["source"], second["source"] = second["source"], first["source"]
        for n, (item, window) in enumerate(zip(body["carryover"]["targets"], snap["windows"], strict=True)):
            item["source"] = window["source"] = ref(2 - n)
        item = validation.review(body, snap)["carryover"]["targets"][0]
        self.assertEqual(item["rows"], [{"position": 1, "source": {
            "prescription_id": 23, "version": 4, "position": 2, "stored_position": 8}}])
        snap["source"].update(instruction_state="present", instructions=[order()])
        carried = order(origin={"kind": "prescription", "id": 23, "version": 4}, targets=[ref(2)])
        snap["current"].update(entry_method="copy", copied_from=23, copy_origin={"kind": "history", "source_version": 4},
                               prescription_id=52, current_version=6, copy_row_ids=[1, 2], instructions=[carried])
        snap["references"].update(current=52, current_version=6)
        body = {"id": 52, "expected_version": 6, "carryover": body["carryover"]}
        self.assertEqual(validation.recheck(reviewed(body, snap), snap, snap), [])
        latest = deepcopy(snap)
        latest["references"]["matches"][1].update(source=None, reasons=["stop"])
        self.assertEqual(validation.recheck(reviewed(body, snap), snap, latest), expired("rows", number=2))
        carried["targets"] = [ref(1)]
        self.reject(body, snap)

    def test_review_rejects_unknown_instructions_but_keeps_checked_absence_distinct(self):
        body, snap = example()
        empty = validation.review(body, snap)["digest"]
        snap["source"]["instruction_state"] = "cleared"
        self.assertNotEqual(validation.review(body, snap)["digest"], empty)
        del snap["source"]["instruction_state"]
        self.reject(body, snap)

    def test_empty_timing_selection_is_explicit_and_unknown_or_duplicate_slots_are_invalid(self):
        body, snap = example()
        body["carryover"]["targets"][0]["fields"] = ["timings"]
        snap["current"]["lines"][0]["timings"] = []
        snap["windows"][0]["values"]["timings"] = []
        result = validation.review(body, snap)
        self.assertEqual(result["carryover"]["targets"][0]["values"], {"timings": []})
        for bad in (None, ["unknown"], ["morning", "morning"]):
            snap["source"]["lines"][0]["timings"] = bad
            self.reject(body, snap, timings=bad)

    def test_absent_legacy_request_and_opaque_correction(self):
        base = {"digest": "legacy"}
        self.assertEqual(validation.review({}, base), base)
        self.assertEqual(validation.recheck({}, base, {}), [])
        before = {"carryover": {"future": {"key": 2}}, "note": "", "prescription_kind": "regular",
                  "lines": [{"extra": True}, {}], "copy_row_ids": [2, 1]}
        after = validation.preserve_correction(before, {"note": "合成の訂正"})
        self.assertEqual(after, {**before, "note": "合成の訂正"})
        after["carryover"].clear()
        self.assertTrue(before["carryover"])
        self.assertEqual(validation.preserve_correction(before, {"copy_row_ids": [1, 2]})["carryover"], before["carryover"])
        for patch in ({"lines": [{}, {}]}, {"copy_row_ids": [1, None]}, {"copy_row_ids": [2, 1]}, {"prescription_kind": "temporary"}):
            self.assertRaisesRegex(ValueError, "stale_client", validation.preserve_correction, before, patch)

    def test_incomplete_and_unresolved_targets_are_not_empty_reviews(self):
        for edit in (lambda b, s: b.update(carryover=None), lambda b, s: b["carryover"].update(targets=[]),
                     lambda b, s: b["carryover"].update(copied_from=23),
                     lambda b, s: b["carryover"]["targets"][0].update(fields=["read_source_kind"]),
                     lambda b, s: b["carryover"]["targets"][0].update(through="2026-11-30"),
                     lambda b, s: b["carryover"]["targets"][0].update(target=ref(True)),
                     lambda b, s: b["carryover"]["targets"].append(b["carryover"]["targets"][0]),
                     lambda b, s: s["windows"][0].update(version=3),
                     lambda b, s: s["windows"][0]["events"].pop("papers"),
                     lambda b, s: s["windows"][0]["events"].update(inquiries=None),
                     lambda b, s: s["windows"][0]["values"].update(started_on=None),
                     lambda b, s: s["references"]["matches"][0].update(source=None, reasons=["stop"]),
                     lambda b, s: s["references"]["matches"].pop(), lambda b, s: s.update(has_unresolved_paper=True)):
            body, snap = example()
            edit(body, snap)
            self.reject(body, snap, case=edit.__code__.co_firstlineno)

    def test_instruction_target_and_approval_must_be_checked_again(self):
        origin = {"kind": "prescription", "id": 23, "version": 4}
        body, snap = example("previous_do")
        snap["source"].update(instruction_state="present", instructions=[order()])
        snap["current"]["instructions"] = [order(origin=origin)]
        validation.review(body, snap)
        for item in (order(origin={**origin, "version": 3}), order(origin=origin, targets=[ref(2)]),
                     order(origin={**origin, "id": 52}), order(origin={"kind": "manual", "id": 23}),
                     order(origin={"kind": "dispensing", "id": 23, "version": 4}),
                     *(order(status=s) for s in ("unknown", "none", "conflict", "not_applicable", "omitted"))):
            snap["current"]["instructions"] = [item]
            self.reject(body, snap, item=item)
        old = order(kind="processing", value={"method": "crush", "confirmation": {
            "status": "confirmed", "confirmed_by": 55, "evidence_version": "合成1", "evidence_date": "2026-12-01"}})
        snap["source"]["instructions"] = [old]
        for kind in (origin, {"kind": "manual"}):
            snap["current"]["instructions"] = [{**old, "origin": kind}]
            self.reject(body, snap, origin=kind)

    def test_qr_and_manual_can_only_refer_to_a_previous_instruction(self):
        for route in ("rx", "techo", "manual"):
            body, snap = example(route)
            snap["source"].update(instruction_state="present", instructions=[order()])
            result = validation.review(body, snap)
            self.assertEqual(result["reference_only"], [1])
            self.assertNotIn("instructions", result["carryover"])
            snap["current"]["instructions"] = [order(origin={"kind": "prescription", "id": 23, "version": 4})]
            self.reject(body, snap, route=route)

    def test_group_requires_all_members_in_both_editions(self):
        body, snap = example()
        for course in (snap["source"], snap["current"]):
            course["prep_groups"] = [{"group_no": 1, "positions": [1, 2], "kind": "one_pack", "timings": ["morning"]}]
        item, window = body["carryover"]["targets"][0], snap["windows"][0]
        for row in (item, window):
            row.update(target=ref(1, "group"), source=ref(1, "group"))
        item["fields"] = ["timings", "kind"]
        window["values"] = {"kind": "one_pack", "timings": ["morning"]}
        selected = validation.review(body, snap)["carryover"]["targets"]
        self.assertIn(window["values"], [t["values"] for t in selected])
        snap["current"]["prep_groups"][0]["positions"] = [1]
        self.reject(body, snap)

    def test_mixture_cannot_swap_the_order_of_a_written_ratio(self):
        body, snap = example()
        for course in (snap["source"], snap["current"]):
            for row in course["lines"]:
                row.update(mix_no=1, rp_no=1)
            course["mixes"] = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2"}]
        body["carryover"]["targets"].pop()
        item, window = body["carryover"]["targets"][0], snap["windows"][0]
        for row in (item, window):
            row.update(target=ref(1, "mix"), source=ref(1, "mix"))
        item["fields"] = ["ratio_text"]
        window["values"] = {"ratio_text": "1:2"}
        validation.review(body, snap)
        first, second = snap["references"]["matches"]
        first["source"], second["source"] = second["source"], first["source"]
        self.reject(body, snap)


class TestRecheck(TestCase):
    def setUp(self):
        self.body, self.snap = example()

    def changed(self, latest):
        return validation.recheck(reviewed(self.body, self.snap), self.snap, latest)

    def test_reviewed_patient_version_cannot_be_dropped(self):
        self.snap["patient_version"] = 3
        latest = dict(self.snap, patient_version=4)
        self.assertEqual(self.changed(latest), [])
        checked = reviewed(dict(self.body, expected_patient_version=3), self.snap)
        self.assertEqual(validation.recheck(checked, self.snap, self.snap), [])
        self.assertRaises(InvalidFields, validation.recheck, checked, self.snap, latest)
        del checked["expected_patient_version"]
        self.assertRaises(InvalidFields, validation.recheck, checked, self.snap, latest)

    def test_only_explicitly_adopted_fields_and_no_digest_bypass(self):
        result = validation.review(self.body, self.snap)
        self.assertEqual(set(result["carryover"]["targets"][0]["values"]), {"started_on", "ended_on"})
        for digest in (None, "", self.snap["digest"], "0" * 64):
            with self.subTest(digest=digest), self.assertRaises(InvalidFields) as caught:
                validation.recheck({**self.body, "expected_digest": digest}, self.snap, self.snap)
            self.assertEqual(caught.exception.fields, ["expected_digest"])
        self.assertRaises(InvalidFields, validation.recheck, self.body, self.snap, self.snap)
        changed = reviewed(self.body, self.snap)
        changed["carryover"]["targets"][0]["fields"].remove("started_on")
        self.assertRaises(InvalidFields, validation.recheck, changed, self.snap, self.snap)

    def test_deterministic_sets_include_the_empty_interval_and_combine_with_the_base_digest(self):
        rows = [{"id": 70, "version": 2}, {"id": 71, "version": 1}]
        self.snap["windows"][0]["events"]["papers"] = rows
        old = validation.review(self.body, self.snap)["digest"]
        self.body["carryover"]["targets"].reverse()
        rows.reverse()
        self.assertEqual(validation.review(self.body, self.snap)["digest"], old)
        for name in ("on", "through"):
            body, snap = deepcopy((self.body, self.snap))
            snap["windows"][1][name] = body["carryover"]["targets"][0][name] = "2026-12-07"
            self.assertNotEqual(validation.review(body, snap)["digest"], old)
        combined = {**self.snap, "digest": payload_hash("合成の手帳との照合")}
        self.assertNotEqual(validation.review(self.body, combined)["digest"], old)
        self.assertRaises(Conflict, self.changed, combined)

    def test_new_events_in_previously_empty_intervals_only_affect_their_targets(self):
        for key in ("temporary", "stops", "inquiries", "admissions", "discharges", "receipts", "papers", "periods"):
            latest = deepcopy(self.snap)
            latest["windows"][0]["events"][key].append({"id": 60, "version": 1, "starts_on": "2026-12-14"})
            with self.subTest(key=key):
                self.assertEqual(self.changed(latest), expired(key))
        latest["references"]["matches"][0].update(source=None, reasons=["stop"])
        self.assertEqual(self.changed(latest), expired("periods", "rows"))

    def test_partial_reflection_released_receipt_discharge_and_period_revisions(self):
        for key, change in (("inquiries", {"reflected_scope": "partial", "reflected_prescription_id": 23,
                                           "reflected_version": 4}), ("discharges", {"version": 2}),
                            ("receipts", {"linked": False}), ("periods", {"version": 2}),
                            ("periods", {"cancelled_at": 1})):
            old = deepcopy(self.snap)
            old["windows"][1]["events"][key].append({"id": 12, "version": 1})
            latest = deepcopy(old)
            latest["windows"][1]["events"][key][0].update(change)
            with self.subTest(key=key, change=change):
                self.assertEqual(validation.recheck(reviewed(self.body, old), old, latest), expired(key, number=2))
        latest["windows"][1]["events"][key].clear()
        self.assertEqual(validation.recheck(reviewed(self.body, old), old, latest), expired(key, number=2))

    def test_counts_recounts_uses_and_cancellations_bind_the_actual_line(self):
        item = {"item_key": 40, "version": 1, "candidate_lines": [1], "quantity": 0, "recounted_on": None,
                "uses": [], "removals": []}
        self.snap["residual"]["counts"] = [item]
        for change in ({"version": 2}, {"recounted_on": "2026-12-05"}, {"quantity": None}):
            latest = deepcopy(self.snap)
            latest["residual"]["counts"][0].update(change)
            self.assertEqual(self.changed(latest), expired("counts"))
        use = {"use_id": 1, "version": 1, "prescription_id": 23, "prescription_version": 4,
               "line_no": 1, "cancelled_at": None, "used_quantity": 1}
        latest = deepcopy(self.snap)
        latest["residual"]["counts"][0]["uses"] = [use]
        self.assertEqual(self.changed(latest), expired("counts"))
        self.snap = deepcopy(latest)
        use.update(version=2, cancelled_at=5)
        self.assertEqual(self.changed(latest), expired("counts"))

    def test_observation_uses_the_stored_position_not_the_display_number(self):
        latest = deepcopy(self.snap)
        link = {"prescription_id": 23, "prescription_version": 4, "position": 8}
        latest["residual"]["places"] = [{"observation_id": 1, "version": 1, "targets": [link],
                                         "starts_on": "", "ends_on": ""}]
        self.assertEqual(self.changed(latest), expired("places", number=2))
        link["prescription_version"] = 3
        self.assertEqual(self.changed(latest), [])

    def test_applied_adjustment_is_live_and_matches_the_observation_and_edition(self):
        apply_adjustment(self.body, self.snap)
        for key, change in (("adjustments", {"active": False}), ("adjustments", {"period_conflict": True}),
                            ("adjustments", {"cancelled_at": 2}), ("observations", {"old_version": True}),
                            ("observations", {"version": 4})):
            latest = deepcopy(self.snap)
            latest["residual"]["supply"][key][0].update(change)
            with self.subTest(key=key, change=change):
                self.assertEqual(self.changed(latest), expired("adjustment"))
                self.assertRaises(InvalidFields, validation.review, self.body, latest)
        latest = deepcopy(self.snap)
        latest["residual"]["supply"]["forecast"]["issue_versions"] = [[23, 3]]
        self.assertEqual(self.changed(latest), expired("adjustment"))

    def test_adjustment_must_be_the_one_used_for_the_proposal(self):
        apply_adjustment(self.body, self.snap)
        for change in ({"kind": "next"}, {"adjustment_id": 62}, {"version": 3}):
            latest = deepcopy(self.snap)
            latest["windows"][0]["adjustment"].update(change)
            self.assertEqual(self.changed(latest), expired("adjustment"))
            self.assertRaises(InvalidFields, validation.review, self.body, latest)
        self.body["carryover"]["targets"][0]["adjustment"] = {"adjustment_id": 62, "version": 3}
        self.assertRaises(InvalidFields, validation.review, self.body, self.snap)

    def test_only_applied_effective_defaults_expire(self):
        apply_default(self.body, self.snap)
        latest = deepcopy(self.snap)
        latest["defaults"].append({"patient_id": 11, "revision": 6, "effective_on": "2026-12-09"})
        self.assertEqual(self.changed(latest), [])
        latest["defaults"][-1]["effective_on"] = "2026-12-07"
        self.assertEqual(self.changed(latest), expired("default"))
        self.assertRaises(InvalidFields, validation.review, self.body, latest)

    def test_manual_overrides_keep_their_values_and_lose_only_their_own_origin(self):
        apply_default(self.body, self.snap)
        self.body["carryover"]["targets"][0]["manual"] = ["one_pack"]
        self.snap["current"]["lines"][0]["started_on"] = "2026-12-09"
        old = deepcopy(self.snap)
        target = validation.review(self.body, self.snap)["carryover"]["targets"][0]
        self.assertEqual(target["values"], {"ended_on": "2026-12-14"})
        self.assertNotIn("default", target)
        latest = deepcopy(self.snap)
        latest["defaults"][0]["revision"] += 1
        self.assertEqual(self.changed(latest), [])
        latest["windows"][0]["events"]["stops"] = [{"id": 7, "version": 1}]
        self.assertEqual(self.changed(latest), expired("stops"))
        self.body["carryover"]["targets"][0]["manual"].append("ended_on")
        self.assertEqual(self.changed(latest), [])
        self.assertEqual(self.snap, old)

    def test_merge_rechecks_the_series_even_when_the_previous_version_does_not_change(self):
        self.body, self.snap = example("previous_do")
        latest = deepcopy(self.snap)
        latest["source"]["effective_source_id"] = latest["current"]["effective_source_id"] = 8
        latest["residual"]["supply"]["source"] = "source:8"
        self.assertEqual(self.changed(latest), expired("source") + expired("source", number=2))

    def test_new_source_edition_cannot_be_substituted_for_the_reviewed_edition(self):
        latest = deepcopy(self.snap)
        latest["source"]["version"] = latest["residual"]["version"] = 5
        for window, match in zip(latest["windows"], latest["references"]["matches"], strict=True):
            window["version"] = match["source"]["version"] = 5
        self.assertRaisesRegex(Conflict, "version_conflict", self.changed, latest)

    def test_group_or_row_changed_without_a_version_increment_and_wrong_source_version(self):
        latest = deepcopy(self.snap)
        latest["source"]["lines"][0]["timings"] = ["noon"]
        latest["source"]["prep_groups"] = [{"group_no": 1, "kind": "crush", "positions": [2], "timings": []}]
        self.assertEqual(self.changed(latest), expired("rows") + expired("groups", number=2))
        self.body["carryover"]["version"] = 3
        self.assertRaisesRegex(Conflict, "version_conflict", validation.review, self.body, latest)

    def test_unrelated_updates_and_viewing_defaults_do_not_expire_the_review(self):
        latest = deepcopy(self.snap)
        latest["defaults"] = [{"patient_id": 11, "effective_on": "2026-12-07", "revision": 9}]
        latest["references"]["unresolved"].append({"prescription_id": 55, "reason": "same_day"})
        latest["residual"]["revision"] = payload_hash("合成の別明細")
        latest["windows"][0]["events"]["stops"] = [
            {"id": 1, "version": 1, **change} for change in
            ({"department": "別科"}, {"patient_id": 12}, {"source_key": "source:9"},
             {"starts_on": "2026-12-15"}, {"ends_on": "2026-11-30"})]
        self.assertEqual(self.changed(latest), [])

    def test_replay_is_not_a_fresh_review_or_permission_to_recreate(self):
        body = dict(reviewed(self.body, self.snap), actor=31, request_key="1796083200000-0000000000000001")
        saved = {"patient_id": 11, "prescription_id": 79, "version": 2, "voided_at": None}
        receipt = {"record": saved, "request_key": body["request_key"],
                   "digest": receipts._digest("pharmacy/prescription.create", body, 31)}
        self.assertFalse(validation.check_replay(body, None, None, staff_id=31))
        self.assertTrue(validation.check_replay(dict(body, entry_stats={}), receipt, saved, staff_id=31))
        for changed in (dict(body, confirm_periods=True), dict(body, actor=32)):
            self.assertRaises(InvalidFields, validation.check_replay, changed, receipt, saved, staff_id=31)
        for current in (dict(saved, version=3), dict(saved, voided_at=1), dict(saved, patient_id=12), None):
            with self.assertRaisesRegex(Conflict, "version_conflict"):
                validation.check_replay(body, receipt, current, staff_id=31)
        new_key = dict(body, request_key="1796083200000-0000000000000002")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            validation.check_replay(new_key, receipt, saved, staff_id=31)
