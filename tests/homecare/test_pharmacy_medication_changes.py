"""薬品行と服用時点ごとの変更、旧版の扱い、定期候補。入力は全て合成。"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
import homecare_store
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_dispensing
import pharmacy_prescriptions as prescriptions
from rx_separate_testkit import separate_decision
from rx_testkit import line
from rx_timeline_cases import replay


def _drug(key, rp=1, *, amount="1", slots=("morning",), days=28, **extra):
    return line("合成薬" + key, rp, drug_code=f"6900000{ord(key) - 64:02}", amount=amount, days=days,
                per_day=len(slots), timings=list(slots), **extra)


def _item(relation="none", *, start="2027-01-06", **fields):
    target = {} if relation in ("stop", "hold") else {"role": "temporary", "position": 1}
    return {**target, "relation": relation, "starts_on": start, "confirmation": "confirmed",
            "evidence": "prescription", **fields}


def _ref(rx, position=1):
    return {"prescription_id": rx["prescription_id"], "version": rx["version"], "position": position}


def _copy(w, source, day, lines, *, positions=None, **fields):
    values = w.values(day, lines, copied_from=source["prescription_id"], **fields)
    request = {"values": values, "expected_source_version": source["version"]}
    if positions is not None:
        request["expected_previous_key"] = source["source_key"]
        values["regular_copy"] = {"on": day, "through": day, "revision": source["revision"], "positions": positions}
    return request


def _packing(number, **fields):
    return {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": number}], "value": {"method": "separate"}, **fields}


@contextmanager
def _world(db):
    with (patch("pharmacy_rx_products._lookup", return_value={}),
          patch("pharmacy_copy.generic_resolver", return_value=None)):
        yield _World(db)


class _World:
    def __init__(self, db, *, staff_and_patient=None):
        self.db = db
        self.actor, self.pid = staff_and_patient or kit.staff_and_patient(db)
        self.serial = 0

    def write(self, op, body, *, actor=None, allowed=None, method="session"):
        actor = actor or self.actor
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": actor, **body}, registry=kit.REGISTRY,
                                  allowed=allowed, actor_context={"staff_id": actor, "resident": True, "auth_method": method})

    def read(self, *, allowed=None, **params):
        return homecare_api.read(self.db, "pharmacy/prescriptions", {"patient": self.pid, **params},
                                 registry=kit.REGISTRY, allowed=allowed)

    def detail(self, rx, day="2027-01-06", **params):
        return self.read(part="medication-changes", id=rx["prescription_id"], version=rx["version"], on=day, **params)

    def regular(self, day="2027-01-04", **params):
        return self.read(part="previous-regular", on=day, **params)["items"]

    def values(self, day, drugs, *, kind="regular", changes=None, **extra):
        values = {"patient_id": self.pid, "issued_on": day, "institution": "合成診療所", "department": "合成内科",
                  "prescription_kind": kind, "lines": drugs, "prep_groups": [], "mixes": [], **extra}
        if changes is not None:
            values["medication_changes"] = changes
        return values

    def request(self, values, *, editing=None, **params):
        body = {"values": values, **params}
        if editing:
            body.update(id=editing["prescription_id"], expected_version=editing["version"])
        preview = self.write("prescription.preview", body)
        if "registration" in preview:
            body.update(separate_decision(preview))
        else:
            body.update(expected_digest=preview["digest"])
        if not editing:
            self.serial += 1
            body["request_key"] = f"{int(time.time() * 1000)}-synthetic-rx-{self.serial:04}"
        return body

    def create(self, day, drugs, **params):
        values = self.values(day, drugs, **params)
        return self.write("prescription.create", self.request(values))["record"]

    def saved_course(self, record):
        """引継ぎ判定に渡す保存版は、登録応答で省略される空の指示も明示して読み直す。"""
        rx = prescriptions.prescription(self.db, record["prescription_id"], for_review=True,
                                        include_instruction_state=True, include_empty_instructions=True)
        assert (rx["patient_id"], rx["version"]) == (record["patient_id"], record["version"])
        return rx

    def update(self, rx, **fields):
        return self.write("prescription.update", self.request(fields, editing=rx))["record"]


def _timeline(w, case):
    """Use the catalog's row identities, dates and amounts. Never derive the expected outcome from the product."""
    data = replay(case)
    entry, detail = data["entry"], data["events"][0]["detail"]

    def drug(key, pos):
        source = data["lines"][key]
        return _drug(source["name"][-1], pos, slots=source["timings"], days=source["days"], amount=source["daily"])

    if case == "E01":
        return w.create(data["previous"]["issued_on"], [drug("A", 1), drug("C", 2)],
                        changes=[_item(position=2, start=data["events"][0]["effective"][:10],
                                       ends_on=data["previous"]["ends"]["C"])])
    if case in ("E02", "E06"):
        old = w.create(data["previous"]["issued_on"], [drug("A", 1)] + ([drug("Z", 2)] if case == "E06" else []))
        if case == "E02":
            w.create(detail["issued_on"], [drug("B", 1)], kind="temporary")
        else:
            w.create(detail["from"], [drug("T", 1)], kind="temporary",
                     changes=[_item(role="bridge", start=detail["from"], ends_on=detail["through"])])
        return old
    change = _item(entry["relation"], position=2, previous={"position": 1}, start=detail["start"], ends_on="2027-01-08")
    return w.create(entry["issued_on"], [drug("A", 1), drug("T", 2), drug("Z", 3)], changes=[change])


def _answered_resume(w, old):
    rx = w.create("2027-01-04", [_drug("A")])
    key = rx["prescription_id"]
    qid = w.write("inquiry.save", {"values": {
        "patient_id": w.pid, "prescription_id": key, "kind": "inquiry", "category": "other", "channel": "phone",
        "content": "合成の照会", "rationale": "合成の検討", "to_whom": "合成医師"}})["record"]["inquiry_id"]
    w.write("inquiry.send", {"id": qid, "expected_version": 1, "sent_at": "2027-01-04T10:00"})
    w.write("inquiry.answer", {"id": qid, "expected_version": 2, "answered_at": "2027-01-04T11:00",
                               "answer": "合成の再開指示", "answer_source": "電話"})
    cause = w.write("change-cause.create", {
        "prescription_id": key, "expected_prescription_version": 1, "inquiry_id": qid, "expected_target_version": 3})["record"]
    reason = w.write("change-reason.create", {
        "patient": w.pid, "prescription_id": key, "prescription_version": 1, "position": 1,
        "previous_id": old["prescription_id"], "previous_version": 1, "previous_position": 1, "change_kind": "other",
        "reason_kind": "explicit", "cause_id": cause["cause_id"], "target_version": 3, "source_field": "answer",
        "source_quote": "合成の再開指示", "speaker": "合成医師", "stated_on": "2027-01-04",
        "confirmation": "confirmed", "expected_head": 0})["record"]
    item = _item("resume", previous=_ref(old), role="continue", start="2027-01-09", evidence="change_reason",
                 reason_id=reason["reason_id"], reason_version=reason["version"])
    return w.update(rx, medication_changes=[item]), qid


def test_existing_prescriptions_keep_the_same_public_shape_after_migration(tmp_path):
    core, pharmacy = kit.REGISTRY.modules
    prior = kit.through(pharmacy, "medication_changes", tmp_path / "previous", before=True)
    path = tmp_path / "synthetic.db"
    with closing(homecare_store.connect(path, [core, prior])) as db, _world(db) as w:
        old = w.create("2026-12-07", [_drug("A")])
    with closing(kit.connect(path)) as db:
        assert prescriptions.prescription(db, old["prescription_id"]) == old
        assert db.execute("SELECT medication_changes FROM pharmacy_prescriptions").fetchone()[0] is None
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


class TestPaperMedicationChanges(TestCase):
    def test_removed_paper_row_with_the_same_directions_as_the_corrected_row(self):
        import test_pharmacy_paper_trace as trace

        for kept in (1, 2):
            for bound in (True, False):
                with self.subTest(kept=kept, bound=bound):
                    case = trace.TestPaperTrace()
                    try:
                        case.setUp()
                        self._check_paper_rows(case, kept, bound)
                    finally:
                        case.doCleanups()

    def _check_paper_rows(self, case, kept, bound):
        # どちらの原行も同じ用法・用量で、補足や分割指示にも違いがない。
        def course(rp):
            return [f"101,{rp},1,,14", f"102,{rp},7,14", f"111,{rp},1,,１日１回朝食後　服用,1",
                    f"201,{rp},1,1,2,690000001,合成薬A錠５ｍｇ,1,1,錠"]

        case._split_case(*course(2), first=course(1))
        old = case.save(case.request("split", row_ids=(1, 2)))
        w = _World(case.db, staff_and_patient=(case.actor, case.pid))
        excluded = 3 - kept
        origin = {**old["paper_origin"], "trace": {"row_ids": [kept], "excluded": [excluded]}}
        edit = {"paper_origin": origin, "lines": [dict(old["lines"][kept - 1], rp_no=1)], "prep_groups": [], "mixes": []}
        current = w.update(old, **edit, medication_changes=[_item(role="new")] if bound else [])
        changes = current["medication_changes"] if bound else []
        for field in ("drug_code", "usage", "days", "dosage"):
            for original in old["lines"]:
                self.assertEqual(current["lines"][0][field], original[field])
        for previous in (_ref(current), _ref(old, kept)):
            retained = _item("hold", previous=previous)
            request = {"id": current["prescription_id"], "expected_version": current["version"],
                       "values": dict(edit, medication_changes=[*changes, retained])}
            for op in ("prescription.preview", "prescription.update"):
                with self.assertRaises(InvalidFields) as rejected:
                    w.write(op, request)
                assert rejected.exception.fields == [f"medication_changes.{len(changes) + 1}.previous"]
        for edition, ids in ((old, [1, 2]), (current, [kept])):
            assert [row["line"]["origin_position"] for row in w.detail(edition)["lines"]] == ids
        removed = _item("hold", previous=_ref(old, excluded))
        saved = w.update(current, **edit, medication_changes=[*changes, removed])
        assert saved["medication_changes"] == [*changes, dict(removed, timings=[])]
        assert "origin_position" not in saved["lines"][0]
        assert saved["paper_origin"]["trace"] == origin["trace"]


class TestMedicationChanges(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = kit.connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def _reject_copy(self, request, field):
        with self.assertRaises(InvalidFields) as preview:
            self.w.write("prescription.preview", request)
        with self.assertRaises(InvalidFields) as save:
            self.w.write("prescription.create", {**request, "request_key": f"{int(time.time() * 1000)}-synthetic-refused",
                                                  "expected_digest": "invalid"})
        assert preview.exception.fields == save.exception.fields == [field]

    def test_total_in_a_correction_needs_the_previous_editions_actual_period(self):
        w = self.w
        for period, applies in (({}, "review"), ({"started_on": "2027-01-01", "ended_on": "2027-01-28"}, "before")):
            w.pid = kit.patient(self.db, w.actor)["patient_id"]
            old = w.create("2027-01-01", [_drug("A", amount="2", **period)])
            item = _item("total", previous=_ref(old), role="continue", ends_on="2027-01-07")
            rx = w.update(old, lines=[_drug("A")], prep_groups=[], mixes=[], medication_changes=[item])
            event, = w.detail(rx, "2027-01-08")["events"]
            assert event["before"]["version"] == 1 and event["after"]["version"] == 2
            assert [event[side]["line"]["dosage"]["amount"] for side in ("before", "after")] == ["2", "1"]
            assert event["timings"]["morning"] == {"state": "ended", "applies": applies}
            source, = w.regular("2027-01-08")
            assert not source["positions"]
            if not period:
                assert source["rows"][0]["checks"][0]["reasons"] == ["continuation_unknown"]

    def test_correction_of_one_dose_does_not_retarget_the_other_slot_of_the_same_product(self):
        w = self.w
        evening = _drug("A", 2, slots=("evening",))
        old = w.create("2027-01-01", [_drug("A", amount="2"), evening])
        change = _item("total", previous=_ref(old), role="continue", position=2)
        lines = [dict(evening, rp_no=1), _drug("A", 2)]
        rx = w.update(old, lines=lines, prep_groups=[], mixes=[], medication_changes=[change])
        event, = w.detail(rx)["events"]
        assert event["issues"] == [] and event["timings"]["evening"]["state"] == "unaffected"
        assert event["timings"]["morning"]["applies"] == "after"
        day = "2027-01-06"
        source, = w.regular(day)
        assert source["positions"] == [1, 2] and source["rows"][0]["references"] == []
        w.write("prescription.create", w.request(**_copy(w, source, day, lines, positions=[1, 2])))

    def test_stopping_a_retained_row_requires_its_position_in_the_correction(self):
        w = self.w
        day = "2027-01-06"
        for reorder in (False, True):
            with self.subTest(reorder=reorder):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                morning, evening = _drug("A", amount="2"), _drug("A", 2, slots=("evening",))
                old = w.create("2027-01-01", [morning, evening])
                lines = [dict(evening, rp_no=1), dict(morning, rp_no=2)] if reorder else [morning, evening]
                fields = {"lines": lines, "prep_groups": [], "mixes": []} if reorder else {}
                stop = _item("stop", previous=_ref(old))
                edit = {"id": old["prescription_id"], "expected_version": old["version"],
                        "values": dict(fields, medication_changes=[stop])}
                for op in ("prescription.preview", "prescription.update"):
                    with self.assertRaises(InvalidFields) as rejected:
                        w.write(op, edit)
                    assert rejected.exception.fields == ["medication_changes.1.previous"]
                target, remaining = (2, 1) if reorder else (1, 2)
                rx = w.update(old, **fields, medication_changes=[dict(stop, previous={"position": target})])
                event, = w.detail(rx, day)["events"]
                assert event["timings"]["morning"] == {"state": "active", "applies": "none"}
                assert event["timings"]["evening"]["state"] == "unaffected"
                source, = w.regular(day)
                assert source["positions"] == [remaining] and source["excluded_count"] == 1
                self._reject_copy(_copy(w, source, day, lines, positions=[1, 2]), "regular_copy.positions")
                request = _copy(w, source, day, [dict(evening, rp_no=1)], positions=[remaining])
                w.write("prescription.create", w.request(**request))

    def test_stop_can_still_point_to_a_removed_row_in_an_earlier_edition(self):
        w = self.w
        evening = _drug("A", slots=("evening",))
        old = w.create("2027-01-01", [_drug("A", amount="2"), dict(evening, rp_no=2)])
        edited = w.update(old, lines=[evening], prep_groups=[], mixes=[])
        rx = w.update(edited, medication_changes=[_item("stop", previous=_ref(old))])
        event, = w.detail(rx)["events"]
        assert event["before"]["version"] == 1 and event["before"]["line"]["dosage"]["amount"] == "2"
        assert event["timings"]["morning"] == {"state": "active", "applies": "none"}
        source, = w.regular("2027-01-06")
        assert source["positions"] == [1] and source["rows"][0]["references"] == []
        w.write("prescription.create", w.request(**_copy(w, source, "2027-01-06", [evening], positions=[1])))

    def test_one_earlier_row_matches_one_course_but_not_two_after_reviewing_the_dose(self):
        w = self.w
        first = _drug("A", days=7, started_on="2027-01-01", ended_on="2027-01-07")
        old = w.create("2027-01-01", [first])
        current = w.update(old, lines=[first, first], prep_groups=[], mixes=[])
        hold = _item("hold", previous=_ref(old))
        for change in ({"dosage": dict(first["dosage"], amount="1.01")},
                       {"rp_no": 2, "started_on": "2027-01-02"}, {"rp_no": 2, "ended_on": "2027-01-08"}):
            values = {"lines": [first, {**first, **change}], "prep_groups": [], "mixes": [], "medication_changes": [hold]}
            request = {"id": current["prescription_id"], "expected_version": current["version"], "values": values}
            for op in ("prescription.preview", "prescription.update"):
                with self.assertRaises(InvalidFields) as rejected:
                    w.write(op, request)
                assert rejected.exception.fields == ["medication_changes.1.previous"]
        for amount in ("1.0", "０１．００", "1"):
            second = dict(first, dosage=dict(first["dosage"], amount=amount))
            current = w.update(current, lines=[first, second], prep_groups=[], mixes=[], medication_changes=[hold])
            assert current["lines"][1]["dosage"]["amount"] == "1"
            assert current["medication_changes"][0]["previous"] == _ref(old)

    def test_repeated_courses_need_the_same_positions_and_mixes_to_be_retained(self):
        w = self.w
        mixed = [_drug("A", mix_no=1), _drug("A"), _drug("B", mix_no=1)]
        old = w.create("2027-01-01", mixed, mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2"}])
        current = w.update(old, note="合成メモ")
        assert [row["line"]["mix_no"] for row in w.detail(old)["lines"]] == [1, None, 1]
        hold = _item("hold", previous=_ref(old, 2))
        with self.assertRaises(InvalidFields) as rejected:
            w.update(current, medication_changes=[hold])
        assert rejected.exception.fields == ["medication_changes.1.previous"]
        for keys in ("AAB", "A"):
            plain = [_drug(key, mixing=None, mix_no=None) for key in keys]
            current = w.update(current, lines=plain, prep_groups=[], mixes=[], medication_changes=[hold])
            event, = w.detail(current)["events"]
            assert (event["before"]["version"], event["before"]["position"]) == (1, 2)

    def test_correction_can_reference_the_previous_edition_of_the_current_row_itself(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        change = _item(role="continue", previous=_ref(old))
        rx = w.update(old, medication_changes=[change])
        event, = w.detail(rx)["events"]
        assert [event[side]["version"] for side in ("before", "after")] == [1, 2]
        assert event["timings"]["morning"] == {"state": "active", "applies": "after"}
        assert w.regular("2027-01-06")[0]["positions"] == [1]

    def test_self_correction_reason_uses_the_archived_pair_and_rejects_a_future_edition(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", amount="2")])
        edited = w.update(old, lines=[_drug("A", started_on="2027-01-01")], prep_groups=[], mixes=[])
        reason = w.write("change-reason.create", {
            "patient": w.pid, "prescription_id": edited["prescription_id"], "prescription_version": 2, "position": 1,
            "previous_id": old["prescription_id"], "previous_version": 1, "previous_position": 1,
            "change_kind": "decrease", "reason_kind": "assessment", "assessment": "合成の評価",
            "confirmation": "confirmed", "expected_head": 0})["record"]
        item = _item("total", previous=_ref(old), evidence="change_reason",
                     reason_id=reason["reason_id"], reason_version=reason["version"])
        with self.assertRaises(Conflict):
            w.update(edited, medication_changes=[dict(item, previous={**_ref(old), "version": 3})])
        rx = w.update(edited, medication_changes=[item])
        event, = w.detail(rx)["events"]
        assert event["before"]["version"] == 1 and event["item"]["reason_id"] == reason["reason_id"]
        assert event["issues"] == []
        confirmed = w.write("prescription.confirm-periods", {
            "id": rx["prescription_id"], "expected_version": rx["version"]})["record"]
        assert confirmed["period_confirmed_by"] == w.actor and confirmed["medication_changes"] == rx["medication_changes"]

    def test_injection_directions_survive_the_selected_edition_and_the_registered_hold(self):
        w = self.w
        directions = {"route": "intravenous", "administration": "合成の投与方法"}
        old = w.create("2027-01-01", [line("合成注射薬", form="5", unit="袋", **directions)])
        rx = w.create("2027-01-06", [_drug("B")], changes=[_item("hold", previous=_ref(old))])
        w.update(old, note="合成の訂正")
        for row in (w.detail(old)["lines"][0], w.detail(rx)["events"][0]["before"]):
            assert row["version"] == 1
            assert directions.items() <= row["line"].items()

    def test_stale_external_reference_still_holds_only_the_referenced_slot(self):
        w = self.w
        evening = _drug("A", 2, slots=("evening",))
        old = w.create("2027-01-01", [_drug("A", amount="2"), evening])
        stop = _item("stop", previous=_ref(old))
        change = w.create("2027-01-03", [_drug("Z")], kind="temporary", changes=[stop])
        w.update(old, lines=[dict(evening, rp_no=1), _drug("A", 2)], prep_groups=[], mixes=[])
        event, = w.detail(change)["events"]
        assert event["issues"] == ["previous_changed"]
        assert event["timings"]["evening"]["state"] == "unaffected"
        source, = w.regular("2027-01-06")
        assert source["positions"] == [1] and source["rows"][1]["checks"][0]["reasons"] == ["previous_changed"]

    def test_later_stop_follows_both_sides_and_only_the_affected_timing(self):
        w = self.w
        slots = ("morning", "evening")
        for relation, stop_side, initial, remaining in (
                ("add", "old", "both", "after"), ("add", "new", "both", "before"),
                ("switch", "old", "after", "after"), ("switch", "new", "after", "none")):
            with self.subTest(relation=relation, stop_side=stop_side):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", slots=slots)])
                change = _item(relation, previous=_ref(old), role="new", start="2027-01-04")
                new = w.create("2027-01-03", [_drug("A" if relation == "add" else "B", slots=slots)], changes=[change])
                target = _ref(old if stop_side == "old" else new)
                w.create("2027-01-05", [_drug("Z")], kind="temporary",
                         changes=[_item("stop", previous=target, first_timing="evening")])
                event = w.detail(new)["events"][0]
                assert event["timings"]["morning"]["applies"] == initial
                assert event["timings"]["evening"]["applies"] == remaining
                assert w.detail(new, "2027-01-07")["events"][0]["timings"]["morning"]["applies"] == remaining
                assert w.regular("2027-01-07")[0]["positions"] == ([1] if stop_side == "old" else [])

    def test_restart_only_covers_the_specified_slots_of_the_new_row(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2027-01-01", [_drug("A", slots=slots)])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        restart = _item("resume", previous=_ref(old), role="continue", timings=["evening"])
        rx = w.create("2027-01-03", [_drug("A", slots=slots)], changes=[stop, restart])
        day = "2027-01-07"
        first, second = w.detail(rx, day)["events"]
        assert first["timings"]["morning"] == {"state": "active", "applies": "none"}
        assert second["timings"]["morning"] == {"state": "unaffected", "applies": "none"}
        assert second["timings"]["evening"] == {"state": "active", "applies": "after"}
        source, = w.regular(day)
        assert not source["positions"] and source["review_count"] == 1
        assert [c["status"] for c in source["rows"][0]["checks"]] == ["review", "eligible"]
        self._reject_copy(_copy(w, source, day, [_drug("A", slots=slots)], positions=[1]), "regular_copy.positions")
        w.update(rx, medication_changes=[stop, restart, dict(restart, timings=["morning"])])
        source, = w.regular(day)
        assert source["positions"] == [1]
        w.write("prescription.create", w.request(**_copy(w, source, day, [_drug("A", slots=slots)], positions=[1])))

    def test_dependent_orders_respect_the_referenced_rows_last_slot(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2027-01-01", [_drug("A", slots=slots)])
        restart = _item("resume", role="continue", previous=_ref(old), start="2027-01-03",
                        ends_on="2027-01-05", last_timing="morning")
        rx = w.create("2027-01-02", [_drug("A", slots=slots)], changes=[restart])
        extra = w.create("2027-01-04", [_drug("A", slots=slots, amount="2")], kind="temporary",
                         changes=[_item("add", previous=_ref(rx))])
        boundary, = w.detail(extra, "2027-01-05")["events"]
        assert boundary["timings"]["morning"] == {"state": "future", "applies": "before"}
        assert boundary["timings"]["evening"] == {"state": "future", "applies": "none"}
        event, = w.detail(extra, "2027-01-07")["events"]
        assert all(event["timings"][slot] == {"state": "active", "applies": "after"} for slot in slots)
        assert not w.regular("2027-01-07")[0]["positions"]

    def test_total_continuation_is_shared_by_later_orders_on_the_same_row_only(self):
        w = self.w
        for period, applies in (({}, "review"), ({"started_on": "2027-01-01", "ended_on": "2027-01-07"}, "before")):
            with self.subTest(period=period):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", **period), _drug("Z", 2)])
                total = _item("total", previous=_ref(old), start="2027-01-03", ends_on="2027-01-05")
                w.create("2027-01-02", [_drug("A", amount="2")], kind="temporary", changes=[total])
                stops = [_item("stop", previous=_ref(old, p), start="2027-01-08") for p in (1, 2)]
                w.create("2027-01-04", [_drug("B")], kind="temporary", changes=stops)
                day = "2027-01-07"
                ended, future, other = w.detail(old, day)["events"]
                assert ended["timings"]["morning"] == {"state": "ended", "applies": applies}
                assert future["timings"]["morning"] == {"state": "future", "applies": applies}
                assert other["timings"]["morning"] == {"state": "future", "applies": "before"}
                assert w.regular(day)[0]["positions"] == ([1, 2] if period else [2])
                assert not w.regular("2027-01-08")[0]["positions"]

    def test_expired_total_does_not_restore_a_restart_without_a_confirmed_line_period(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
        w.create("2027-01-02", [_drug("A", amount="2")], changes=[stop, resume])
        total = _item("total", previous=_ref(old), start="2027-01-04", ends_on="2027-01-05")
        w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[total])
        for day, positions in (("2027-01-03", [1]), ("2027-01-04", []), ("2027-01-05", [])):
            assert w.regular(day)[0]["positions"] == positions
        resumed = next(event for event in w.detail(old, "2027-01-06")["events"]
                       if event["item"]["relation"] == "resume")
        assert resumed["timings"]["morning"] == {"state": "active", "applies": "review"}
        for params in ({}, {"issued_on": "2027-01-06"}):
            source, = w.regular("2027-01-06", **params)
            assert source["positions"] == []
            assert source["review_count"] == 1
            assert source["rows"][0]["checks"][0]["reasons"] == ["continuation_unknown"]

    def test_expired_total_checks_a_restart_that_moved_to_another_slot(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
        w.create("2027-01-02", [_drug("A", amount="2", slots=("evening",))], changes=[stop, resume])
        total = _item("total", previous=_ref(old), start="2027-01-04", ends_on="2027-01-05")
        w.create("2027-01-04", [_drug("A", amount="3", slots=("evening",))], kind="temporary", changes=[total])
        resumed = next(event for event in w.detail(old, "2027-01-06", timing="evening")["events"]
                       if event["item"]["relation"] == "resume")
        assert resumed["timings"]["evening"] == {"state": "active", "applies": "review"}
        source, = w.regular("2027-01-06")
        assert source["positions"] == []
        assert source["review_count"] == 1
        assert "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]

    def test_expired_total_can_restore_a_moved_restart_inside_its_confirmed_line_period(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
        restarted = _drug("A", amount="2", slots=("evening",), started_on="2027-01-03", ended_on="2027-01-06")
        w.create("2027-01-02", [restarted], changes=[stop, resume])
        total = _item("total", previous=_ref(old), start="2027-01-04", ends_on="2027-01-05")
        w.create("2027-01-04", [_drug("A", amount="3", slots=("evening",))], kind="temporary", changes=[total])
        resumed = next(event for event in w.detail(old, "2027-01-06", timing="evening")["events"]
                       if event["item"]["relation"] == "resume")
        assert resumed["timings"]["evening"] == {"state": "active", "applies": "after"}
        source, = w.regular("2027-01-06")
        assert source["positions"] == [1]
        assert source["review_count"] == 0

    def test_expired_total_in_the_same_version_checks_a_restart_on_another_prescription(self):
        w = self.w
        for actual_period, positions, applies in (
                ({}, [], "review"),
                ({"started_on": "2027-01-03", "ended_on": "2027-01-07"}, [1], "after")):
            with self.subTest(actual_period=actual_period):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                total = _item("total", previous={"position": 1}, position=2, role="new",
                              start="2027-01-04", ends_on="2027-01-05")
                old = w.create("2027-01-01", [_drug("A"), _drug("A", 2, amount="3")], changes=[total])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
                w.create("2027-01-02", [_drug("A", amount="2", **actual_period)], changes=[stop, resume])
                resumed = next(event for event in w.detail(old, "2027-01-06")["events"]
                               if event["item"]["relation"] == "resume")
                assert resumed["timings"]["morning"] == {"state": "active", "applies": applies}
                source, = w.regular("2027-01-06")
                assert source["positions"] == positions
                unknown = "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]
                assert unknown == (applies == "review")

    def test_expired_total_in_the_same_version_can_return_to_the_original_row(self):
        w = self.w
        total = _item("total", previous={"position": 1}, position=2, role="new",
                      start="2027-01-04", ends_on="2027-01-05")
        old = w.create("2027-01-01", [_drug("A"), _drug("A", 2, amount="3")], changes=[total])
        event, = w.detail(old, "2027-01-06")["events"]
        assert event["timings"]["morning"] == {"state": "ended", "applies": "before"}
        source, = w.regular("2027-01-06")
        assert source["positions"] == [1]
        assert source["review_count"] == 0

    def test_same_version_total_ignores_a_future_restart_when_returning_to_a_new_row(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        created = _item("none", position=1, role="new", start="2027-01-02")
        total = _item("total", previous={"position": 1}, position=2, role="new",
                      start="2027-01-03", ends_on="2027-01-04")
        restart = _item("resume", previous=_ref(old), role="continue", position=1, start="2027-01-10")
        rx = w.create("2027-01-02", [_drug("A", amount="2"), _drug("A", 2, amount="3")],
                      changes=[created, total, restart])
        events = w.detail(rx, "2027-01-05")["events"]
        assert next(event for event in events if event["item"]["relation"] == "none")[
            "timings"]["morning"]["state"] == "active"
        assert next(event for event in events if event["item"]["relation"] == "resume")[
            "timings"]["morning"]["state"] == "future"
        for day in ("2027-01-05", "2027-01-10"):
            source, = w.regular(day)
            assert source["positions"] == [1]
            assert source["review_count"] == 0
            assert all("continuation_unknown" not in check["reasons"]
                       for row in source["rows"] for check in row["checks"])

    def test_same_version_total_ignores_an_expired_restart_after_a_new_row(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        expired = _item("resume", previous=_ref(old), role="continue", position=1,
                        start="2027-01-01", ends_on="2027-01-02")
        created = _item("none", position=1, role="new", start="2027-01-03")
        total = _item("total", previous={"position": 1}, position=2, role="new",
                      start="2027-01-04", ends_on="2027-01-05")
        rx = w.create("2027-01-02", [_drug("A", amount="2"), _drug("A", 2, amount="3")],
                      changes=[expired, created, total])
        events = w.detail(rx, "2027-01-06")["events"]
        assert next(event for event in events if event["item"]["relation"] == "resume")[
            "timings"]["morning"]["state"] == "ended"
        source, = w.regular("2027-01-06")
        assert source["positions"] == [1]
        assert source["review_count"] == 0
        assert all("continuation_unknown" not in check["reasons"]
                   for row in source["rows"] for check in row["checks"])

    def test_same_version_total_does_not_hold_a_restart_retired_before_the_query(self):
        w = self.w
        for expire in (False, True):
            with self.subTest(expire=expire):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A")])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                restart = _item("resume", previous=_ref(old), role="continue", position=1, start="2027-01-03")
                if expire:
                    restart["ends_on"] = "2027-01-05"
                total = _item("total", previous={"position": 1}, position=2, role="new",
                              start="2027-01-04", ends_on="2027-01-05")
                rx = w.create("2027-01-02", [_drug("A", amount="2"), _drug("A", 2, amount="3")],
                              changes=[stop, restart, total])
                if not expire:
                    later_stop = _item("stop", previous=_ref(old), start="2027-01-06")
                    w.create("2027-01-05", [_drug("Z")], kind="temporary", changes=[later_stop])
                events = w.detail(rx, "2027-01-06")["events"]
                resumed = next(event for event in events if event["item"]["relation"] == "resume")
                assert resumed["timings"]["morning"]["state"] == ("ended" if expire else "superseded")
                source, = w.regular("2027-01-06")
                assert source["positions"] == []
                assert source["review_count"] == 0
                assert [row["status"] for row in source["rows"][:2]] == ["excluded", "excluded"]
                assert source["rows"][0]["checks"][0]["reasons"] == (["ended"] if expire else ["stop", "superseded"])
                # 後の中止は戻り先の再開行も取り消すため、総量変更の行は中止として除外する。
                assert source["rows"][1]["checks"][0]["reasons"] == ["ended" if expire else "stop"]

    def test_same_version_total_checks_a_restart_on_a_row_without_named_slots(self):
        w = self.w
        unscheduled = dict(_drug("A"), timings=[], per_day=None)
        old = w.create("2027-01-01", [unscheduled])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        restart = _item("resume", previous=_ref(old), role="continue", position=1, start="2027-01-03")
        total = _item("total", previous={"position": 1}, position=2, role="new",
                      start="2027-01-04", ends_on="2027-01-05")
        restarted = dict(_drug("A", amount="2"), timings=[], per_day=None)
        changed = dict(_drug("A", 2, amount="3"), timings=[], per_day=None)
        rx = w.create("2027-01-02", [restarted, changed], changes=[stop, restart, total])
        resumed = next(event for event in w.detail(rx, "2027-01-06")["events"]
                       if event["item"]["relation"] == "resume")
        assert resumed["timings"]["morning"] == {"state": "active", "applies": "review"}
        source, = w.regular("2027-01-06")
        assert source["positions"] == []
        assert "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]

    def test_expired_total_does_not_hold_a_restart_row_retired_by_a_direct_change(self):
        w = self.w
        for relation in ("stop", "hold", "switch", "replace"):
            for direct_total in (False, True):
                with self.subTest(relation=relation, direct_total=direct_total):
                    w.pid = kit.patient(self.db, w.actor)["patient_id"]
                    old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
                    stop = _item("stop", previous=_ref(old), start="2027-01-02")
                    restart = _item("resume", previous=_ref(old), role="continue", position=1, start="2027-01-03")
                    rx = w.create("2027-01-02", [_drug("A", amount="2")], changes=[stop, restart])
                    total = _item("total", previous=_ref(rx if direct_total else old),
                                  start="2027-01-04", ends_on="2027-01-05")
                    w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[total])
                    later = _item(relation, previous=_ref(rx), start="2027-01-06")
                    if relation == "replace":
                        later["ends_on"] = "2027-01-07"
                    lines = [_drug("B" if relation in ("switch", "replace") else "Z")]
                    w.create("2027-01-05", lines, kind="temporary", changes=[later])
                    resumed = next(event for event in w.detail(rx, "2027-01-06")["events"]
                                   if event["item"]["relation"] == "resume")
                    assert resumed["timings"]["morning"]["state"] == "superseded"
                    source, = w.regular("2027-01-06")
                    assert source["positions"] == []
                    assert source["rows"][0]["checks"][0]["reasons"] == [relation]
                    assert source["review_count"] == (1 if relation in ("hold", "replace") else 0)

    def test_expired_total_does_not_hold_a_none_continuation_retired_by_a_direct_stop(self):
        w = self.w
        for direct_total in (False, True):
            with self.subTest(direct_total=direct_total):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
                continuation = _item("none", previous=_ref(old), role="continue", position=1, start="2027-01-02")
                rx = w.create("2027-01-02", [_drug("A", amount="2")], changes=[continuation])
                total = _item("total", previous=_ref(rx if direct_total else old),
                              start="2027-01-03", ends_on="2027-01-04")
                w.create("2027-01-03", [_drug("A", amount="3")], kind="temporary", changes=[total])
                stop = _item("stop", previous=_ref(rx), start="2027-01-06")
                w.create("2027-01-05", [_drug("Z")], kind="temporary", changes=[stop])
                continued = next(event for event in w.detail(rx, "2027-01-06")["events"]
                                 if event["item"]["relation"] == "none")
                assert continued["timings"]["morning"]["state"] == "superseded"
                source, = w.regular("2027-01-06")
                assert source["positions"] == []
                assert source["review_count"] == 0
                assert source["rows"][0]["checks"][0]["reasons"] == ["stop"]

    def test_same_time_total_and_restart_do_not_depend_on_change_order(self):
        w = self.w
        for total_first in (False, True):
            with self.subTest(total_first=total_first):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A")])
                total = _item("total", previous={"position": 1}, position=2, role="new",
                              start="2027-01-04", ends_on="2027-01-05")
                restart = _item("resume", previous=_ref(old), role="continue", position=1, start="2027-01-04")
                changes = [total, restart] if total_first else [restart, total]
                rx = w.create("2027-01-02", [_drug("A", amount="2"), _drug("A", 2, amount="3")], changes=changes)
                resumed = next(event for event in w.detail(rx, "2027-01-06")["events"]
                               if event["item"]["relation"] == "resume")
                assert resumed["timings"]["morning"] == {"state": "active", "applies": "review"}
                source, = w.regular("2027-01-06")
                assert source["positions"] == []
                assert source["rows"][0]["status"] == "review"
                assert "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]

    def test_expired_total_follows_a_continuation_chain_to_the_actual_row(self):
        w = self.w
        for bounded in (False, True):
            with self.subTest(bounded=bounded):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                restart = _item("resume", previous=_ref(old), role="continue", position=1, start="2027-01-03")
                first = _drug("A", amount="2", started_on="2027-01-03", ended_on="2027-01-28")
                rx1 = w.create("2027-01-02", [first], changes=[stop, restart])
                continuation = _item("none", previous=_ref(rx1), role="continue", position=1, start="2027-01-04")
                second = dict(_drug("A", amount="3"), **({"started_on": "2027-01-04", "ended_on": "2027-01-28"}
                                                         if bounded else {}))
                rx2 = w.create("2027-01-03", [second], changes=[continuation])
                total = _item("total", previous=_ref(old), start="2027-01-05", ends_on="2027-01-06")
                w.create("2027-01-05", [_drug("A", amount="4")], kind="temporary", changes=[total])
                source, = w.regular("2027-01-07")
                assert source["prescription_id"] == rx2["prescription_id"]
                assert source["positions"] == ([1] if bounded else [])
                assert ("continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]) is not bounded

    def test_expired_totals_check_only_the_slots_created_by_a_restart(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2027-01-01", [_drug("A", slots=slots)])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        created = _item("none", position=1, role="new", start="2027-01-02", timings=["morning"])
        resume = _item("resume", previous=_ref(old), role="continue", position=1,
                       start="2027-01-03", timings=["evening"])
        morning_total = _item("total", previous={"position": 1}, position=2, role="new",
                              start="2027-01-04", ends_on="2027-01-05", timings=["morning"])
        evening_total = _item("total", previous={"position": 1}, position=3, role="new",
                              start="2027-01-04", ends_on="2027-01-05", timings=["evening"])
        lines = [_drug("A", amount="2", slots=slots), _drug("A", 2, amount="3"),
                 _drug("A", 3, amount="4", slots=("evening",))]
        w.create("2027-01-02", lines, changes=[stop, created, resume, morning_total, evening_total])
        source, = w.regular("2027-01-06")
        checks = {check["timing"]: check for check in source["rows"][0]["checks"]}
        assert checks["morning"]["status"] == "eligible"
        assert "continuation_unknown" not in checks["morning"]["reasons"]
        assert checks["evening"]["status"] == "review"
        assert "continuation_unknown" in checks["evening"]["reasons"]

    def test_expired_total_can_restore_a_restart_only_inside_its_confirmed_line_period(self):
        w = self.w
        for end, positions, applies in (("2027-01-06", [1], "after"), ("2027-01-05", [], "review")):
            with self.subTest(end=end):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
                restarted = _drug("A", amount="2", started_on="2027-01-03", ended_on=end)
                w.create("2027-01-02", [restarted], changes=[stop, resume])
                total = _item("total", previous=_ref(old), start="2027-01-04", ends_on="2027-01-05")
                w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[total])
                resumed = next(event for event in w.detail(old, "2027-01-06")["events"]
                               if event["item"]["relation"] == "resume")
                assert resumed["timings"]["morning"]["applies"] == applies
                source, = w.regular("2027-01-06")
                assert source["positions"] == positions

    def test_expired_total_checks_the_periods_required_by_each_reference_path(self):
        w = self.w
        confirmed = {"started_on": "2027-01-01", "ended_on": "2027-01-28"}
        restarted_period = {"started_on": "2027-01-03", "ended_on": "2027-01-07"}
        for old_period, direct, actual_period, positions, applies in (
                ({}, False, restarted_period, [], "review"),
                (confirmed, True, restarted_period, [1], "after"),
                (confirmed, True, {}, [], "review")):
            with self.subTest(old_period=old_period, direct=direct, actual_period=actual_period):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", **old_period)])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
                restarted = _drug("A", amount="2", **actual_period)
                rx = w.create("2027-01-02", [restarted], changes=[stop, resume])
                total = _item("total", previous=_ref(rx if direct else old), start="2027-01-04", ends_on="2027-01-05")
                w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[total])
                resumed = next(event for event in w.detail(old, "2027-01-06")["events"]
                               if event["item"]["relation"] == "resume")
                assert resumed["timings"]["morning"]["applies"] == applies
                source, = w.regular("2027-01-06")
                assert source["positions"] == positions
                unknown = "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]
                assert unknown == (applies == "review")

    def test_expired_replace_still_awaits_restart_and_a_later_restart_is_respected(self):
        w = self.w
        for relation, later in (("replace", False), ("total", True)):
            with self.subTest(relation=relation, later=later):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
                w.create("2027-01-02", [_drug("A", amount="2")], changes=[stop, resume])
                limited = _item(relation, previous=_ref(old), start="2027-01-04", ends_on="2027-01-05")
                w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[limited])
                if later:
                    restart = _item("resume", previous=_ref(old), role="continue", start="2027-01-06")
                    w.create("2027-01-05", [_drug("A", amount="4")], changes=[restart])
                events = w.detail(old, "2027-01-06")["events"]
                if relation == "replace":
                    state = next(event for event in events if event["item"]["relation"] == "replace")
                    assert state["timings"]["morning"]["state"] == "awaiting_resume"
                    assert not w.regular("2027-01-06")[0]["positions"]
                else:
                    restart = next(event for event in events if event["item"]["starts_on"] == "2027-01-06")
                    assert restart["timings"]["morning"]["applies"] == "after"
                    assert w.regular("2027-01-06")[0]["positions"] == [1]

    def test_expired_total_does_not_restore_an_unbounded_none_continuation(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
        continuation = _item("none", previous=_ref(old), role="continue", start="2027-01-03")
        rx = w.create("2027-01-02", [_drug("A", amount="2")], changes=[continuation])
        total = _item("total", previous=_ref(old), start="2027-01-04", ends_on="2027-01-05")
        w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[total])
        event, = w.detail(rx, "2027-01-06")["events"]
        assert event["timings"]["morning"]["applies"] == "review"
        source, = w.regular("2027-01-06")
        assert source["positions"] == []
        assert "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]

    def test_expired_total_restores_a_direct_none_continuation_only_inside_its_confirmed_line_period(self):
        w = self.w
        confirmed = {"started_on": "2027-01-03", "ended_on": "2027-01-07"}
        for actual_period, positions, applies in ((confirmed, [1], "after"), ({}, [], "review")):
            with self.subTest(actual_period=actual_period):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01", ended_on="2027-01-28")])
                continuation = _item("none", previous=_ref(old), role="continue", start="2027-01-03")
                rx = w.create("2027-01-02", [_drug("A", amount="2", **actual_period)], changes=[continuation])
                total = _item("total", previous=_ref(rx), start="2027-01-04", ends_on="2027-01-05")
                w.create("2027-01-04", [_drug("A", amount="3")], kind="temporary", changes=[total])
                event = next(event for event in w.detail(rx, "2027-01-06")["events"]
                             if event["item"]["relation"] == "none")
                assert event["timings"]["morning"]["applies"] == applies
                source, = w.regular("2027-01-06")
                assert source["positions"] == positions
                unknown = "continuation_unknown" in source["rows"][0]["checks"][0]["reasons"]
                assert unknown == (applies == "review")

    def test_renewal_compares_rows_even_when_the_old_periods_have_ended(self):
        w = self.w
        prior = {"started_on": "2027-01-01", "ended_on": "2027-01-03"}
        lines = [_drug("A"), _drug("A", 2, amount="2"), _drug("A", 3, slots=("evening",))]
        w.create("2027-01-01", [dict(row, **prior) for row in lines])
        day = "2027-01-04"
        source, = w.regular(day)
        assert source["positions"] == [3] and source["review_count"] == 2
        assert all(row["checks"][0]["reasons"] == ["relation_missing"] for row in source["rows"][:2])
        self._reject_copy(_copy(w, source, day, lines, positions=[1, 2, 3]), "regular_copy.positions")
        request = _copy(w, source, day, [dict(lines[-1], rp_no=1)], positions=[3])
        w.write("prescription.create", w.request(**request))
        assert w.regular(day)[0]["positions"] == [1]

    def test_regular_copy_checks_end_against_the_effective_start(self):
        w = self.w
        w.create("2027-01-01", [_drug("A", ended_on="2027-01-03")])
        day = "2027-01-07"
        source, = w.regular(day)
        assert source["positions"] == [1]
        for start in (None, ""):
            row = _drug("A", started_on=start, ended_on="2027-01-03")
            self._reject_copy(_copy(w, source, day, [row], positions=[1]), "regular_copy.positions")
        current = _drug("A", started_on="", ended_on=day)
        request = _copy(w, source, day, [current, _drug("B", 2, ended_on="2027-01-03")], positions=[1, None])
        saved = w.write("prescription.create", w.request(**request))["record"]
        assert [row["ended_on"] for row in saved["lines"]] == [day, "2027-01-03"]

    def test_ended_and_superseded_restart_cannot_be_copied_even_after_preview(self):
        w = self.w
        for expires in (False, True):
            with self.subTest(expires=expires):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A")])
                item = _item("resume", previous=_ref(old), role="continue", start="2027-01-04")
                if expires:
                    item["ends_on"] = "2027-01-05"
                rx = w.create("2027-01-02", [_drug("A")], changes=[item])
                assert w.regular("2027-01-04")[0]["positions"] == [1]
                day = "2027-01-08"
                if not expires:
                    source, = w.regular(day)
                    body = w.request(**_copy(w, source, day, [_drug("A")], positions=[1]))
                    w.create("2027-01-03", [_drug("Z")], kind="temporary", changes=[_item("stop", previous=_ref(old))])
                    with self.assertRaises(Conflict):
                        w.write("prescription.create", body)
                state = "ended" if expires else "superseded"
                assert w.detail(rx, day)["events"][0]["timings"]["morning"] == {"state": state, "applies": "none"}
                assert not w.regular("2027-01-05", through=day)[0]["positions"]
                source, = w.regular(day)
                assert source["positions"] == [] and state in source["rows"][0]["checks"][0]["reasons"]
                self._reject_copy(_copy(w, source, day, [_drug("A")], positions=[1]), "regular_copy.positions")

    def test_relation_resolves_only_the_named_pair_at_its_timing(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", amount="2")])
        change = _item("total", previous=_ref(old), role="continue")
        lines = [_drug("A"), _drug("A", 2, amount="3"), _drug("A", 3, slots=("evening",)), _drug("Z", 4)]
        w.create("2027-01-03", lines, changes=[change])
        source, = w.regular("2027-01-06")
        assert source["positions"] == [3, 4] and source["review_count"] == 2
        for row in source["rows"][:2]:
            assert row["checks"][0]["reasons"] == ["relation_missing"]
        self._reject_copy(_copy(w, source, "2027-01-06", lines, positions=[1, 2, 3, 4]), "regular_copy.positions")

    def test_stopping_the_restart_does_not_restore_the_original_regular_dose(self):
        w = self.w
        lines = [_drug("A", amount="2"), _drug("Z", 2)]
        old = w.create("2027-01-01", lines)
        stop = _item("stop", previous=_ref(old), start="2027-01-03")
        restart = _item("resume", previous=_ref(old), role="continue", start="2027-01-04")
        new = w.create("2027-01-02", [_drug("A")], kind="temporary", changes=[restart, stop])
        w.create("2027-01-05", [_drug("B")], kind="temporary", changes=[_item("stop", previous=_ref(new))])
        assert w.regular("2027-01-02")[0]["positions"] == [1, 2]
        for day in ("03", "04", "06"):
            date = "2027-01-" + day
            prior, resumed = w.detail(old, date)["events"]
            assert prior["timings"]["morning"]["applies"] == "none"
            assert resumed["timings"]["morning"]["applies"] == ("after" if day == "04" else "none")
            source, = w.regular(date)
            assert source["positions"] == [2] and source["excluded_count"] == 1
        self._reject_copy(_copy(w, source, date, lines, positions=[1, 2]), "regular_copy.positions")
        request = _copy(w, source, date, [_drug("Z")], positions=[2])
        assert w.write("prescription.create", w.request(**request))["record"]["lines"][0]["drug_name"] == "合成薬Z"

    def test_limited_restart_replaces_the_earlier_restart_only_at_its_slots(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2027-01-01", [_drug("A", slots=slots)])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        restart = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
        lines = [_drug("A", amount="2", slots=slots)]
        first = w.create("2027-01-02", lines, changes=[stop, restart])
        second = dict(restart, starts_on="2027-01-04", ends_on="2027-01-05", timings=["morning"])
        w.create("2027-01-04", [_drug("A")], kind="temporary", changes=[second])
        assert w.regular("2027-01-03")[0]["positions"] == [1]
        for day in ("04", "05", "06"):
            date = "2027-01-" + day
            _, earlier, later = w.detail(old, date)["events"]
            assert earlier["timings"]["morning"] == {"state": "superseded", "applies": "none"}
            assert earlier["timings"]["evening"] == {"state": "active", "applies": "after"}
            assert later["timings"]["morning"]["applies"] == ("none" if day == "06" else "after")
            source, = w.regular(date)
            assert [c["status"] for c in source["rows"][0]["checks"]] == ["excluded", "eligible"]
            assert not source["positions"]
        self._reject_copy(_copy(w, source, date, lines, positions=[1]), "regular_copy.positions")
        extra = w.create("2027-01-06", [_drug("A", slots=slots)], kind="temporary",
                         changes=[_item("add", previous=_ref(first))])
        event, = w.detail(extra)["events"]
        assert [event["timings"][s]["applies"] for s in slots] == ["after", "both"]

    def test_restarts_at_a_new_slot_keep_the_original_history_across_prescriptions(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        stop = _item("stop", start="2027-01-02", previous=_ref(old))
        restart = _item("resume", role="continue", start="2027-01-03", previous=_ref(old))
        evening = _drug("A", slots=("evening",), amount="2")
        w.create("2027-01-02", [evening], changes=[restart, stop])
        limited = dict(restart, starts_on="2027-01-05", ends_on="2027-01-06")
        w.create("2027-01-04", [_drug("A", slots=("evening",))], kind="temporary", changes=[limited])
        for day, selected in (("04", [1]), ("05", []), ("07", [])):
            date = "2027-01-" + day
            _, first, second = w.detail(old, date, timing="evening")["events"]
            assert first["timings"]["evening"] == ({"state": "active", "applies": "after"} if day == "04"
                                                   else {"state": "superseded", "applies": "none"})
            assert second["timings"]["evening"]["applies"] == ("after" if day == "05" else "none")
            source, = w.regular(date)
            assert source["positions"] == selected
        self._reject_copy(_copy(w, source, date, [evening], positions=[1]), "regular_copy.positions")

    def test_same_time_restarts_conflict_even_at_a_slot_absent_from_the_original(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        restart = _item("resume", role="continue", start="2027-01-03", previous=_ref(old))
        lines = [_drug("A", slots=("evening",)), _drug("A", 2, slots=("evening",), amount="2")]
        rx = w.create("2027-01-02", lines, changes=[dict(restart, position=2), restart])
        events = w.detail(rx, timing="evening")["events"]
        assert all(e["timings"]["evening"] == {"state": "conflict", "applies": "review"} for e in events)
        assert not w.regular()[0]["positions"]

    def test_moved_restarts_use_the_first_new_dose_across_prescriptions(self):
        w = self.w
        day = "2027-01-06"
        for explicit in ((False, True), (True, False), (True, True), (False, True, False)):
            with self.subTest(explicit=explicit):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A")])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                for n, specified in enumerate(explicit):
                    restart = _item("resume", role="continue", previous=_ref(old))
                    if specified:
                        restart["first_timing"] = "evening"
                    line = _drug("A", amount=str(len(explicit) - n), slots=("evening",))
                    w.create(f"2027-01-0{n + 2}", [line], changes=[restart] if n else [stop, restart])
                stopped, *events = w.detail(old, day)["events"]
                assert stopped["timings"]["morning"] == {"state": "active", "applies": "none"}
                assert len(events) == len(explicit)
                assert all(e["timings"]["evening"] == {"state": "conflict", "applies": "review"} for e in events)
                source, = w.regular(day)
                assert not source["positions"] and source["rows"][0]["checks"][0]["reasons"] == ["conflict"]
                self._reject_copy(_copy(w, source, day, [line], positions=[1]), "regular_copy.positions")

    def test_expired_restart_retires_an_earlier_continuation_on_its_row_only(self):
        w = self.w
        for slots in (("morning",), ("morning", "evening")):
            with self.subTest(slots=slots):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2026-12-31", [_drug("A", slots=slots)])
                ongoing = _item(role="continue", start="2027-01-01")
                restart = _item("resume", role="continue", previous=_ref(old), timings=["morning"],
                                start="2027-01-03", ends_on="2027-01-05")
                lines = [_drug("A", amount="2", slots=slots)]
                rx = w.create("2027-01-01", lines, changes=[restart, ongoing])
                extra = w.create("2027-01-04", [_drug("A", slots=slots)], kind="temporary",
                                 changes=[_item("add", previous=_ref(rx))])
                assert w.regular("2027-01-02")[0]["positions"] == w.regular("2027-01-05")[0]["positions"] == [1]
                day = "2027-01-06"
                first, second, _ = w.detail(rx, day)["events"]
                assert first["timings"]["morning"] == {"state": "superseded", "applies": "none"}
                assert second["timings"]["morning"] == {"state": "ended", "applies": "none"}
                addition, = w.detail(extra, day)["events"]
                assert [addition["timings"][s]["applies"] for s in slots] == ["after", "both"][:len(slots)]
                source, = w.regular(day)
                assert [c["status"] for c in source["rows"][0]["checks"]] == ["excluded", "eligible"][:len(slots)]
                self._reject_copy(_copy(w, source, day, lines, positions=[1]), "regular_copy.positions")

    def test_copy_window_checks_an_intermediate_gap_at_the_last_dose(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2026-12-31", [_drug("A", slots=slots)])
        ongoing = _item(role="continue", start="2027-01-01")
        limited = _item("resume", role="continue", previous=_ref(old), start="2027-01-03",
                        ends_on="2027-01-05", last_timing="morning")
        later = _item("resume", role="continue", previous=_ref(old))
        lines = [_drug("A", slots=slots)]
        rx = w.create("2027-01-01", lines, changes=[later, ongoing, limited])
        day, through = "2027-01-04", "2027-01-06"
        assert w.regular(day)[0]["positions"] == w.regular(through)[0]["positions"] == [1]
        events = w.detail(rx, "2027-01-05")["events"]
        assert [e["timings"]["evening"]["applies"] for e in events] == ["none"] * 3
        source, = w.regular(day, through=through)
        morning, evening = source["rows"][0]["checks"]
        assert morning["status"] == "eligible" and "ended" in evening["reasons"]
        request = _copy(w, source, day, lines, positions=[1])
        request["values"]["regular_copy"]["through"] = through
        self._reject_copy(request, "regular_copy.positions")

    def test_new_regular_invalidates_a_window_preview_even_without_medication_changes(self):
        w = self.w
        on, through = "2027-01-04", "2027-01-08"
        old = w.create("2027-01-01", [_drug("A", amount="3")])
        initial, = w.regular(on, through=through)
        request = _copy(w, initial, on, [_drug("A", amount="3", started_on=through)], positions=[1])
        copy = request["values"]["regular_copy"]
        copy["through"] = through
        preview = w.request(**request)
        latest = w.create("2027-01-06", [_drug("A")])
        changed, = w.regular(on, through=through)
        assert changed["prescription_id"] == old["prescription_id"] and not changed["positions"]
        assert changed["review_count"] == 1 and changed["skipped_count"] == 0
        assert changed["rows"][0]["checks"][0]["reasons"] == ["previous_changed"]
        assert changed["revision"] != initial["revision"]
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            w.write("prescription.preview", request)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            w.write("prescription.create", preview)
        copy["revision"] = changed["revision"]
        self._reject_copy(request, "regular_copy.positions")
        revised = w.update(latest, note="合成の訂正")
        assert w.regular(on, through=through)[0]["revision"] != changed["revision"]
        before, = w.regular(on, through="2027-01-05")
        assert before["prescription_id"] == old["prescription_id"] and before["positions"] == [1]
        for start in ("2027-01-06", through):
            source, = w.regular(start, through=through)
            assert (source["prescription_id"], source["version"]) == (latest["prescription_id"], revised["version"])
            assert source["positions"] == [1] and source["rows"][0]["line"]["dosage"]["amount"] == "1"
        saved = w.write("prescription.create", w.request(**_copy(w, source, through, [_drug("A")], positions=[1])))
        assert saved["record"]["lines"][0]["dosage"]["amount"] == "1"

    def test_intermediate_regular_checks_each_source_and_preserves_unchanged_rows_after_reordering(self):
        w = self.w
        on, through = "2027-01-04", "2027-01-08"
        evening = _drug("A", 2, slots=("evening",))
        lines = [_drug("A", amount="3"), evening, _drug("Z", 3)]
        old = w.create("2027-01-01", lines)
        other = w.create("2027-01-02", lines, institution="合成別院")
        original = w.regular(on, through=through)[0]
        w.create("2027-01-06", [_drug("Z"), evening, _drug("A", 3)])
        last = w.create("2027-01-07", lines)
        sources = {s["prescription_id"]: s for s in w.regular(on, through=through)}
        assert sources[other["prescription_id"]] == original
        source = sources[old["prescription_id"]]
        assert source["positions"] == [2, 3] and source["review_count"] == 1
        assert w.regular(through)[0]["prescription_id"] == last["prescription_id"]
        assert w.regular(through)[0]["positions"] == [1, 2, 3]
        request = _copy(w, source, on, [dict(evening, rp_no=1), _drug("Z", 2)], positions=[2, 3])
        request["values"]["regular_copy"]["through"] = through
        w.write("prescription.create", w.request(**request))

    def test_new_regular_must_be_eligible_at_every_start_date_even_with_the_same_dose(self):
        w = self.w
        on, through = "2027-01-04", "2027-01-08"
        w.create("2027-01-01", [_drug("A"), _drug("Z", 2)])
        latest = w.create("2027-01-05", [_drug("A"), _drug("Z", 2)])
        source, = w.regular(on, through=through)
        assert source["positions"] == [1, 2]
        stop = _item("stop", previous=_ref(latest), start=through)
        w.create("2027-01-07", [_drug("B")], kind="temporary", changes=[stop])
        assert w.regular(on, through="2027-01-07")[0]["positions"] == [1, 2]
        changed, = w.regular(on, through=through)
        assert changed["positions"] == [2] and changed["rows"][0]["checks"][0]["reasons"] == ["previous_changed"]
        assert changed["rows"][0]["references"][0]["number"] == 1

    def test_new_regular_checks_each_drugs_own_preparation_even_without_a_group(self):
        w = self.w
        on, through = "2027-01-04", "2027-01-08"
        outside = {"pack_exclusion": "moisture", "pack_exclusion_note": "合成の指示"}
        for before, after in (
            ({"one_pack": True}, outside),
            (outside, {"one_pack": True}),
            ({"one_pack": True}, {"one_pack": False}),
            ({"mixing": False}, {"mixing": True}),
            (outside, {**outside, "pack_exclusion": "light"}),
            (outside, {**outside, "pack_exclusion_note": "合成の追記"}),
            ({"comment": "合成の調製指示"}, {"comment": ""}),
        ):
            with self.subTest(before=before, after=after):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                w.create("2027-01-01", [_drug("A", **before), _drug("B", 2, **outside)])
                w.create("2027-01-06", [_drug("B", **outside), _drug("A", 2, **after)])
                source, = w.regular(on, through=through)
                assert source["positions"] == [2] and source["review_count"] == 1
                assert source["rows"][0]["checks"][0]["reasons"] == ["previous_changed"]
                assert w.regular(on, through="2027-01-05")[0]["positions"] == [1, 2]
                assert w.regular(through)[0]["positions"] == [1, 2]
                lines = [_drug("A", started_on=through, **before), _drug("B", 2, started_on=through, **outside)]
                request = _copy(w, source, on, lines, positions=[1, 2])
                request["values"]["regular_copy"]["through"] = through
                self._reject_copy(request, "regular_copy.positions")

    def test_same_day_latest_regular_checks_moved_instructions_only_on_their_targets(self):
        w = self.w
        on, through = "2027-01-04", "2027-01-08"
        lines = [_drug("A"), _drug("B", 2), _drug("Z", 3)]
        w.create("2027-01-01", lines, instructions=[_packing(1)])
        w.create(through, [_drug("Z", amount="3")])
        last = w.create(through, lines, instructions=[_packing(2)])
        source, = w.regular(on, through=through)
        assert source["positions"] == [3] and source["review_count"] == 2
        assert w.regular(through)[0]["prescription_id"] == last["prescription_id"]
        assert w.regular(on, through="2027-01-07")[0]["positions"] == [1, 2, 3]

    def test_issue_boundaries_for_short_courses_and_new_regulars_use_a_fixed_query_count(self):
        w = self.w

        def reads(through):
            queries = []
            self.db.set_trace_callback(lambda sql: queries.append(sql.split()[0]))
            try:
                source, = w.regular("2027-01-04", through=through)
            finally:
                self.db.set_trace_callback(None)
            return len(queries), source

        w.create("2027-01-01", [_drug("A")])
        w.create("2027-01-05", [_drug("A")])
        w.create("2027-01-06", [_drug("A", ended_on="2027-01-06")], kind="temporary")
        w.create("2027-01-07", [_drug("A")])
        one, before = reads("2027-01-05")
        many, span = reads("2027-01-08")
        assert one == many and before["positions"] == [1]
        assert not span["positions"] and span["skipped_count"] == 1
        assert "relation_missing" in span["rows"][0]["checks"][0]["reasons"]
        assert w.regular("2027-01-08")[0]["positions"] == [1]

    def test_an_explicit_later_restart_can_reuse_the_same_line_after_expiry(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", amount="2")])
        early = _item("resume", role="continue", previous=_ref(old), start="2027-01-03", ends_on="2027-01-04")
        late = _item("resume", role="continue", previous=_ref(old))
        rx = w.create("2027-01-02", [_drug("A")], changes=[late, early])
        for day, active in (("03", True), ("05", False), ("06", True)):
            date = "2027-01-" + day
            events = w.detail(rx, date)["events"]
            assert sum(e["timings"]["morning"]["applies"] == "after" for e in events) == int(active)
            assert w.regular(date)[0]["positions"] == ([1] if active else [])
        assert not w.regular("2027-01-04", through="2027-01-06")[0]["positions"]

    def test_only_the_latest_explicit_restart_can_be_copied_across_three_doses(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        stop = _item("stop", previous=_ref(old), start="2027-01-02")
        first = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
        limited = dict(first, position=2, starts_on="2027-01-04", ends_on="2027-01-05")
        last = dict(first, position=3, starts_on="2027-01-07")
        lines = [_drug("A", i, amount=amount) for i, amount in enumerate(("2", "1", "3"), 1)]
        rx = w.create("2027-01-02", lines, changes=[last, first, limited, stop])
        for day, expected in (("03", [1]), ("04", [2]), ("05", [2]), ("06", []), ("07", [3])):
            date = "2027-01-" + day
            events = w.detail(rx, date)["events"]
            assert [e["after"]["position"] for e in events if e["timings"]["morning"]["applies"] == "after"] == expected
            source, = w.regular(date)
            assert source["positions"] == expected
            if day == "06":
                assert [e["timings"]["morning"]["state"] for e in events] == [
                    "superseded", "superseded", "ended", "future"]
                self._reject_copy(_copy(w, source, date, [lines[0]], positions=[1]), "regular_copy.positions")
        request = _copy(w, source, date, [_drug("A", amount="3")], positions=[3])
        saved = w.write("prescription.create", w.request(**request))["record"]
        assert saved["lines"][0]["dosage"]["amount"] == "3"

    def test_conflicting_restart_and_stop_do_not_leave_a_previous_restart_eligible(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        first = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
        w.create("2027-01-02", [_drug("A", amount="2")], changes=[first])
        limited = dict(first, starts_on="2027-01-04", ends_on="2027-01-05")
        stop = _item("stop", previous=_ref(old), start="2027-01-04")
        w.create("2027-01-04", [_drug("A")], kind="temporary", changes=[limited, stop])
        for day in ("04", "06"):
            date = "2027-01-" + day
            earlier, *conflict = w.detail(old, date)["events"]
            assert all(e["timings"]["morning"]["state"] == "conflict" for e in conflict)
            assert earlier["timings"]["morning"]["applies"] == "review"
            source, = w.regular(date)
            assert not source["positions"] and source["review_count"] == 1

    def test_later_restart_retires_all_earlier_doses_on_the_same_original_row(self):
        w = self.w
        for relation in ("total", "switch", "replace"):
            with self.subTest(relation=relation):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A")])
                stop = _item("stop", previous=_ref(old), start="2027-01-02")
                first = _item("resume", previous=_ref(old), role="continue", start="2027-01-03")
                changed = _item(relation, previous=_ref(old), role="new", start="2027-01-04", position=2)
                if relation == "replace":
                    changed["ends_on"] = "2027-01-05"
                last = dict(first, position=3, starts_on="2027-01-05", ends_on="2027-01-06")
                lines = [_drug("A", amount="2"), _drug("A" if relation == "total" else "B", 2, amount="3"),
                         _drug("A", 3), _drug("Z", 4)]
                rx = w.create("2027-01-02", lines, changes=[last, changed, first, stop])
                for day, positions in (("03", [1]), ("04", [2]), ("05", [3]), ("06", [3]), ("07", [])):
                    date = "2027-01-" + day
                    events = w.detail(rx, date)["events"]
                    assert [e["after"]["position"] for e in events
                            if e["timings"]["morning"]["applies"] == "after"] == positions
                    source, = w.regular(date)
                    assert source["positions"] == [*positions, 4]
                assert events[1]["timings"]["morning"] == {"state": "superseded", "applies": "none"}
                self._reject_copy(_copy(w, source, date, [lines[0], _drug("Z", 2)], positions=[1, 4]),
                                  "regular_copy.positions")
                w.write("prescription.create", w.request(**_copy(w, source, date, [_drug("Z")], positions=[4])))

    def test_linked_continuation_selects_only_the_current_amount(self):
        w = self.w
        lines = [_drug("A", amount="2"), _drug("A", 2)]
        change = _item(position=2, previous={"position": 1}, role="continue")
        rx = w.create("2027-01-01", lines, changes=[change])
        for day, applies, position in (("05", "before", 1), ("06", "after", 2)):
            date = "2027-01-" + day
            event, = w.detail(rx, date)["events"]
            assert event["timings"]["morning"]["applies"] == applies
            source, = w.regular(date)
            assert source["positions"] == [position]
        self._reject_copy(_copy(w, source, date, lines, positions=[1, 2]), "regular_copy.positions")
        request = _copy(w, source, date, [_drug("A")], positions=[2])
        saved = w.write("prescription.create", w.request(**request))["record"]
        assert [row["dosage"]["amount"] for row in saved["lines"]] == ["1"]

    def test_only_an_effective_addition_resolves_two_independently_active_rows(self):
        w = self.w
        lines = [_drug("A", amount="2"), _drug("A", 2)]
        ongoing = _item(position=2, role="continue", start="2027-01-04")
        for period in ({"start": "2027-01-01", "ends_on": "2027-01-02"}, {"start": "2027-01-09"}):
            with self.subTest(period=period):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                addition = _item("add", previous={"position": 1}, position=2, role="continue", **period)
                w.create("2027-01-01", lines, changes=[ongoing, addition])
                day = "2027-01-05"
                source, = w.regular(day)
                assert all(row["checks"][0]["reasons"] == ["relation_missing"] for row in source["rows"])
                assert source["positions"] == []
                self._reject_copy(_copy(w, source, day, lines, positions=[1, 2]), "regular_copy.positions")

    def test_addition_must_cover_each_slot_where_both_rows_are_active_in_the_window(self):
        w = self.w
        slots = ("morning", "evening")
        lines = [_drug("A", slots=slots, amount="2"), _drug("A", 2, slots=slots)]
        ongoing = _item(position=2, role="continue", start="2027-01-01")
        add = _item("add", previous={"position": 1}, position=2, role="continue", start="2027-01-02",
                    ends_on="2027-01-06", last_timing="morning")
        w.create("2027-01-01", lines, changes=[ongoing, add])
        day = "2027-01-04"
        assert w.regular(day, through="2027-01-05")[0]["positions"] == [1, 2]
        source, = w.regular(day, through="2027-01-06")
        assert not source["positions"] and source["review_count"] == 2
        for row in source["rows"]:
            assert [c["reasons"] for c in row["checks"]] == [[], ["relation_missing"]]
        request = _copy(w, source, day, lines, positions=[1, 2])
        request["values"]["regular_copy"]["through"] = "2027-01-06"
        self._reject_copy(request, "regular_copy.positions")

    def test_overlap_in_a_gap_depends_on_whether_both_rows_still_apply(self):
        w = self.w
        lines = [_drug("A", amount="2"), _drug("A", 2)]
        first = _item("add", previous={"position": 1}, position=2, role="continue", start="2027-01-02",
                      ends_on="2027-01-04")
        later = _item("add", previous={"position": 1}, position=2, role="continue", start="2027-01-06")
        for continued in (True, False):
            with self.subTest(continued=continued):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                changes = [first, later]
                if continued:
                    changes.append(_item(position=2, role="continue", start="2027-01-01"))
                w.create("2027-01-01", lines, changes=changes)
                assert w.regular("2027-01-04")[0]["positions"] == w.regular("2027-01-06")[0]["positions"] == [1, 2]
                source, = w.regular("2027-01-04", through="2027-01-06")
                for row in source["rows"]:
                    assert ("relation_missing" in row["checks"][0]["reasons"]) is continued

    def test_unlinked_short_prescription_overlaps_only_inside_its_actual_period(self):
        w = self.w
        w.create("2027-01-01", [_drug("A")])
        w.create("2027-01-02", [_drug("A", started_on="2027-01-05", ended_on="2027-01-05")], kind="temporary")
        assert w.regular("2027-01-04")[0]["positions"] == w.regular("2027-01-06")[0]["positions"] == [1]
        source, = w.regular("2027-01-04", through="2027-01-06")
        assert not source["positions"] and source["rows"][0]["checks"][0]["reasons"] == ["relation_missing"]

    def test_regular_copy_checks_the_selected_dose_against_the_entire_source_edition(self):
        w = self.w
        day = "2027-01-06"
        lines = [_drug("A", amount="2"), _drug("A", 2)]
        order = _packing(2)
        rx = w.create("2027-01-01", lines, instructions=[order],
                      changes=[_item(position=2, previous={"position": 1}, role="continue")])
        source, = w.regular(day)
        assert source["positions"] == [2]
        origin = {"kind": "prescription", "id": rx["prescription_id"], "version": rx["version"]}
        carried = _packing(1, origin=origin)
        for instructions in ([carried], []):
            self._reject_copy(_copy(w, source, day, [lines[0]], positions=[2], instructions=instructions),
                              "regular_copy.positions")
        ambiguous = _copy(w, source, day, [_drug("A", amount="3")], positions=[2], instructions=[carried])
        self._reject_copy(ambiguous, "regular_copy.positions")
        request = _copy(w, source, day, [_drug("A", days=7)], positions=[2], instructions=[carried])
        saved = w.write("prescription.create", w.request(**request))["record"]
        assert saved["lines"][0]["dosage"]["amount"] == "1" and saved["instructions"] == [carried]

    def test_manual_rows_cannot_consume_the_match_for_an_excluded_dose(self):
        w = self.w
        day = "2027-01-06"
        for copied in (1, 2):
            with self.subTest(copied=copied):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                rx = w.create("2027-01-01", [_drug("A", amount="2"), _drug("A", 2)], instructions=[_packing(2)],
                              changes=[_item(position=2, previous={"position": 1}, role="continue")])
                source, = w.regular(day)
                assert source["positions"] == [2]
                origin = {"kind": "prescription", "id": rx["prescription_id"], "version": 1}
                order = _packing(copied, origin=origin)
                positions = [2, None] if copied == 1 else [None, 2]
                rows = [_drug("A", n, amount="2", days=7 if n == copied else 28) for n in (1, 2)]
                invalid = _copy(w, source, day, rows, positions=positions, instructions=[order])
                self._reject_copy(invalid, "regular_copy.positions")
                rows = [_drug("A", n, days=7 if n == copied else 28) for n in (1, 2)]
                request = _copy(w, source, day, rows, positions=positions, instructions=[order])
                saved = w.write("prescription.create", w.request(**request))["record"]
                assert saved["instructions"] == [order]

    def test_regular_copy_follows_a_reordered_pair_and_an_unambiguous_edit(self):
        w = self.w
        day = "2027-01-06"
        for edited in (False, True):
            with self.subTest(edited=edited):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                add = _item("add", position=2, previous={"position": 1}, role="continue")
                rx = w.create("2027-01-01", [_drug("A", amount="2"), _drug("A", 2)],
                              instructions=[_packing(2)], changes=[add])
                source, = w.regular(day)
                assert source["positions"] == [1, 2]
                origin = {"kind": "prescription", "id": rx["prescription_id"], "version": 1}
                moved = [_drug("A", amount="3" if edited else "1"), _drug("A", 2, amount="2")]
                stale = _copy(w, source, day, moved, positions=[1, 2], instructions=[_packing(2, origin=origin)])
                self._reject_copy(stale, "regular_copy.positions")
                correct = _copy(w, source, day, moved, positions=[2, 1], instructions=[_packing(1, origin=origin)])
                saved = w.write("prescription.create", w.request(**correct))["record"]
                assert saved["instructions"] == [_packing(1, origin=origin)]

    def test_short_temporary_or_bridge_row_stays_excluded_after_its_last_dose(self):
        w = self.w
        day = "2027-01-01"
        for role in ("temporary", "bridge"):
            for end in (None, "2026-12-20"):
                with self.subTest(role=role, end=end):
                    w.pid = kit.patient(self.db, w.actor)["patient_id"]
                    start = "2026-12-18"
                    extra = _drug("A", 2, amount="2", started_on=start, ended_on=end, days=3)
                    w.create(start, [_drug("A"), extra], changes=[_item(position=2, role=role, start=start)])
                    for params in ({}, {"issued_on": day}):
                        source, = w.regular(day, **params)
                        self.assertEqual(source["positions"], [1])
                        self.assertEqual(source["rows"][1]["checks"][0]["reasons"], [role])
                        request = _copy(w, source, day, [_drug("A"), _drug("A", 2, amount="2")], positions=[1, 2])
                        request["values"]["regular_copy"].update(params)
                        self._reject_copy(request, "regular_copy.positions")

    def test_temporary_drug_overlap_uses_dose_slots_but_a_bridge_uses_dates(self):
        w = self.w
        for role, slot, reason in (("temporary", "evening", None), ("temporary", "morning", "relation_missing"),
                                   ("bridge", "evening", "bridge_overlap")):
            for separate in (False, True):
                with self.subTest(role=role, slot=slot, separate=separate):
                    w.pid = kit.patient(self.db, w.actor)["patient_id"]
                    pos = 1 if separate else 2
                    item = _item(role=role, position=pos, start="2027-01-02", ends_on="2027-01-06")
                    extra = _drug("A", pos, slots=(slot,))
                    if separate:
                        w.create("2027-01-01", [_drug("A")])
                        rx = w.create("2027-01-02", [extra], kind="temporary", changes=[item])
                    else:
                        rx = w.create("2027-01-01", [_drug("A"), extra], changes=[item])
                    event, = w.detail(rx)["events"]
                    assert event["timings"]["morning"]["state"] == ("active" if slot == "morning" else "unaffected")
                    source, = w.regular()
                    assert source["rows"][0]["checks"][0]["reasons"] == ([reason] if reason else [])
                    assert source["positions"] == ([] if reason else [1])
                    assert w.regular("2027-01-07")[0]["positions"] == [1]
                    if not reason:
                        request = _copy(w, source, "2027-01-04", [_drug("A")], positions=[1])
                        w.write("prescription.create", w.request(**request))

    def test_bridge_to_an_older_prescription_overlaps_the_latest_regular_on_its_effective_dates(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", slots=("evening",))])
        w.create("2027-01-02", [_drug("A"), _drug("Z", 2)])
        item = _item("total", previous=_ref(old), role="bridge", start="2027-01-04", ends_on="2027-01-06")
        bridge = w.create("2027-01-03", [_drug("A", slots=("evening",))], kind="temporary", changes=[item])
        event, = w.detail(bridge)["events"]
        assert event["timings"]["morning"]["state"] == "unaffected"
        assert event["timings"]["evening"]["applies"] == "after"
        assert w.regular("2027-01-03")[0]["positions"] == w.regular("2027-01-07")[0]["positions"] == [1, 2]
        for day, through in (("03", "07"), ("06", "06")):
            date = "2027-01-" + day
            source, = w.regular(date, through="2027-01-" + through)
            assert source["positions"] == [2]
            assert source["rows"][0]["checks"][0]["reasons"] == ["bridge_overlap"]
            assert source["rows"][0]["references"] == [{"prescription_id": bridge["prescription_id"],
                                                        "version": 1, "number": 1}]
        self._reject_copy(_copy(w, source, date, [_drug("A"), _drug("Z", 2)], positions=[1, 2]),
                          "regular_copy.positions")

    def test_cross_source_bridge_holds_the_named_morning_row_from_its_first_evening(self):
        w = self.w
        day = "2027-01-06"
        lines = [_drug("A", amount="2"), _drug("A", 2, slots=("evening",)), _drug("Z", 3)]
        old = w.create("2027-01-01", lines)
        other = w.create("2027-01-01", [_drug("A")], institution="合成第三院")
        bridge = _item("add", role="bridge", previous=_ref(old), first_timing="evening", ends_on="2027-01-09")
        extra = w.create("2027-01-02", [_drug("A", slots=("evening",))], institution="合成別院",
                         kind="temporary", changes=[bridge])
        w.create("2027-01-03", [_drug("B")], kind="temporary", institution="合成別院",
                 changes=[_item("stop", previous=_ref(extra), start="2027-01-08")])
        event, stop = w.detail(extra, day)["events"]
        assert stop["item"]["relation"] == "stop"
        assert event["timings"]["morning"]["state"] == "future" and event["timings"]["evening"]["state"] == "active"
        for date in ("05", "06", "07", "08"):
            sources = {s["prescription_id"]: s for s in w.regular("2027-01-" + date)}
            assert sources[other["prescription_id"]]["positions"] == [1]
            source = sources[old["prescription_id"]]
            held = date in ("06", "07")
            assert source["positions"] == ([2, 3] if held else [1, 2, 3])
            assert source["rows"][0]["checks"][0]["reasons"] == (["bridge_overlap"] if held else [])
            if date == "06":
                self._reject_copy(_copy(w, source, day, lines, positions=[1, 2, 3]), "regular_copy.positions")
        span, = w.regular("2027-01-05", through="2027-01-08", used=str(other["prescription_id"]))
        assert span["positions"] == [2, 3] and span["skipped_count"] == 0

    def test_direct_unresolved_instruction_is_not_cleared_by_its_end_date(self):
        w = self.w
        for pending in (False, True):
            w.pid = kit.patient(self.db, w.actor)["patient_id"]
            old = w.create("2027-01-01", [_drug("A"), _drug("Z", 2)])
            item = _item("add", previous=_ref(old), start="2027-01-04", ends_on="2027-01-08")
            if pending:
                item.update(evidence="unknown", confirmation="pending", pending_reason="evidence")
            extra = _drug("A", days=5, started_on="2027-01-04", ended_on="2027-01-08")
            w.create("2027-01-03", [extra], kind="temporary", changes=[item])
            for day in ("2027-01-09", "2027-01-25"):
                source, = w.regular(day)
                assert source["positions"] == ([2] if pending else [1, 2])
                assert source["rows"][0]["checks"][0]["reasons"] == (["pending"] if pending else [])

    def test_total_and_pending_for_an_older_row_hold_only_overlapping_doses_in_either_issue_order(self):
        w = self.w
        day = "2027-01-06"
        for issued, skipped in (("2027-01-02", 0), ("2027-01-04", 1)):
            for relation in ("total", "unknown", "replace"):
                with self.subTest(issued=issued, relation=relation):
                    w.pid = kit.patient(self.db, w.actor)["patient_id"]
                    old = w.create("2027-01-01", [_drug("A", amount="2")])
                    lines = [_drug("A", amount="3"), _drug("A", 2, slots=("evening",)), _drug("Z", 3)]
                    latest = w.create("2027-01-03", lines)
                    other = w.create("2027-01-03", [_drug("A")], institution="合成別院")
                    initial, = w.regular(day, used=str(other["prescription_id"]))
                    preview = w.request(**_copy(w, initial, day, lines, positions=[1, 2, 3]))
                    item = _item(relation, previous=_ref(old), start="2027-01-04", ends_on="2027-01-08")
                    if relation == "unknown":
                        item.update(role="unknown", confirmation="pending", pending_reason="relation")
                    extra = w.create(issued, [_drug("A")], kind="temporary", changes=[item])
                    with self.assertRaisesRegex(Conflict, "version_conflict"):
                        w.write("prescription.create", preview)
                    sources = {s["prescription_id"]: s for s in w.regular(day)}
                    assert sources[other["prescription_id"]]["positions"] == [1]
                    source = sources[latest["prescription_id"]]
                    assert source["positions"] == [2, 3] and source["skipped_count"] == skipped
                    assert source["rows"][0]["checks"][0]["reasons"] == ["relation_missing"]
                    assert source["rows"][0]["references"] == [{"prescription_id": extra["prescription_id"],
                                                                "version": 1, "number": 1}]
                    for date in ("2027-01-03", "2027-01-09"):
                        active, = w.regular(date, used=str(other["prescription_id"]))
                        assert active["positions"] == [1, 2, 3]
                    span, = w.regular("2027-01-03", through="2027-01-09", used=str(other["prescription_id"]))
                    assert span["positions"] == [2, 3]
                    self._reject_copy(_copy(w, source, day, lines, positions=[1, 2, 3]), "regular_copy.positions")

    def test_pending_overlap_observes_first_and_last_timing_and_only_a_named_pair_resolves_a_total(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2027-01-01", [_drug("A", slots=slots)])
        pending = _item("unknown", previous=_ref(old), confirmation="pending", pending_reason="relation",
                        first_timing="evening", ends_on="2027-01-07", last_timing="morning")
        w.create("2027-01-03", [_drug("A", slots=slots, amount="3")])
        w.create("2027-01-04", [_drug("A", slots=slots)], kind="temporary", changes=[pending])
        for day, held in (("05", []), ("06", ["evening"]), ("07", ["morning"]), ("08", [])):
            source, = w.regular("2027-01-" + day)
            assert [c["timing"] for c in source["rows"][0]["checks"] if c["reasons"]] == held
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        old = w.create("2027-01-01", [_drug("A")])
        latest = w.create("2027-01-03", [_drug("A", amount="3")])
        total = _item("total", previous=_ref(old), start="2027-01-04", ends_on="2027-01-08")
        pair = _item("add", previous=_ref(latest), start="2027-01-05", ends_on="2027-01-06")
        w.create("2027-01-02", [_drug("A", amount="2")], kind="temporary", changes=[total, pair])
        for day, positions in (("04", []), ("05", [1]), ("06", [1]), ("07", []), ("09", [1])):
            assert w.regular("2027-01-" + day)[0]["positions"] == positions

    def test_an_ordinary_regular_total_in_the_history_does_not_hold_the_next_regular(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        total = _item("total", previous=_ref(old), role="continue", start="2027-01-02")
        w.create("2027-01-02", [_drug("A", amount="2")], changes=[total])
        lines = [_drug("A", amount="3")]
        latest = w.create("2027-01-03", lines)
        source, = w.regular("2027-01-06")
        assert source["prescription_id"] == latest["prescription_id"] and source["positions"] == [1]
        w.write("prescription.create", w.request(**_copy(w, source, "2027-01-06", lines, positions=[1])))

    def test_active_addition_to_an_older_dose_holds_the_new_regular_regardless_of_issue_order(self):
        w = self.w
        day = "2027-01-06"
        for issued, skipped in (("2027-01-02", 0), ("2027-01-04", 1)):
            with self.subTest(issued=issued):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", amount="2")])
                add = _item("add", previous=_ref(old), start="2027-01-04", ends_on="2027-01-08")
                lines = [_drug("A", amount="3"), _drug("A", 2, slots=("evening",))]
                latest = w.create("2027-01-03", lines)
                initial, = w.regular(day)
                preview = w.request(**_copy(w, initial, day, lines, positions=[1, 2]))
                extra = w.create(issued, [_drug("A")], kind="temporary", changes=[add])
                event, = w.detail(extra, day)["events"]
                assert event["timings"]["morning"] == {"state": "active", "applies": "both"}
                assert event["before"]["prescription_id"] == old["prescription_id"]
                with self.assertRaisesRegex(Conflict, "version_conflict"):
                    w.write("prescription.create", preview)
                assert w.regular("2027-01-03")[0]["positions"] == w.regular("2027-01-09")[0]["positions"] == [1, 2]
                assert w.regular("2027-01-03", through="2027-01-09")[0]["positions"] == [2]
                source, = w.regular(day)
                assert source["prescription_id"] == latest["prescription_id"] and source["positions"] == [2]
                assert source["skipped_count"] == len(source["skipped"]) == skipped
                assert source["rows"][0]["checks"][0]["reasons"] == ["relation_missing"]
                assert source["rows"][0]["references"] == [{"prescription_id": extra["prescription_id"],
                                                            "version": 1, "number": 1}]
                self._reject_copy(_copy(w, source, day, lines, positions=[1, 2]), "regular_copy.positions")
                request = _copy(w, source, day, [dict(lines[1], rp_no=1)], positions=[2])
                w.write("prescription.create", w.request(**request))

    def test_early_addition_and_bridge_observe_their_source_period_and_stop(self):
        w = self.w
        for role, slot, reason in (("temporary", "morning", "relation_missing"), ("bridge", "evening", "bridge_overlap")):
            with self.subTest(role=role):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                old = w.create("2027-01-01", [_drug("A", slots=(slot,), amount="2")])
                add = _item("add", previous=_ref(old), role=role, start="2027-01-04", ends_on="2027-01-08")
                extra = w.create("2027-01-02", [_drug("A", slots=(slot,), started_on="2027-01-05")],
                                 kind="temporary", changes=[add])
                latest = w.create("2027-01-03", [_drug("A", amount="3")])
                other = w.create("2027-01-03", [_drug("A", amount="3")], institution="合成別診療所")
                w.create("2027-01-04", [_drug("B")], kind="temporary", changes=[_item("stop", previous=_ref(extra))])
                for day in ("04", "05", "06"):
                    by_id = {s["prescription_id"]: s for s in w.regular("2027-01-" + day)}
                    assert by_id[other["prescription_id"]]["positions"] == [1]
                    source = by_id[latest["prescription_id"]]
                    assert source["rows"][0]["checks"][0]["reasons"] == ([reason] if day == "05" else [])
                    assert source["positions"] == ([] if day == "05" else [1])

    def test_additions_use_batched_source_lookups_and_do_not_hold_the_named_pair(self):
        w = self.w

        def reads(expected):
            queries = []
            self.db.set_trace_callback(lambda sql: queries.append(sql.split()[0]))
            try:
                items = w.regular("2027-01-06")
            finally:
                self.db.set_trace_callback(None)
            assert len(items) == expected and all(item["positions"] == [1] for item in items)
            return len(queries)

        for n in range(4):
            institution = f"合成診療所{n}"
            rx = w.create("2027-01-01", [_drug("A", amount="2")], institution=institution)
            w.create("2027-01-02", [_drug("A")], kind="temporary", institution=institution,
                     changes=[_item("add", previous=_ref(rx))])
            if not n:
                single = reads(1)
        assert reads(4) == single

    def test_early_addition_only_requires_a_relation_to_an_unpaired_active_row(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", amount="2")])
        latest = w.create("2027-01-03", [_drug("A", amount="3")])
        add = _item("add", previous=_ref(old), start="2027-01-04")
        pair = _item("add", previous=_ref(latest), start="2027-01-05")
        w.create("2027-01-02", [_drug("A")], kind="temporary", changes=[add, pair])
        w.create("2027-01-04", [_drug("Z")], kind="temporary", changes=[_item("stop", previous=_ref(latest))])
        assert w.regular("2027-01-04")[0]["rows"][0]["checks"][0]["reasons"] == ["relation_missing"]
        assert w.regular("2027-01-05")[0]["positions"] == [1]
        source, = w.regular("2027-01-06")
        assert source["excluded_count"] == 1 and source["rows"][0]["checks"][0]["reasons"] == ["stop"]

    def test_stopped_bridge_or_temporary_row_only_holds_the_days_it_still_applies(self):
        w = self.w
        for role, slot, reason in (("bridge", "evening", "bridge_overlap"), ("temporary", "morning", "relation_missing")):
            with self.subTest(role=role):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                w.create("2027-01-01", [_drug("A")])
                item = _item(role=role, start="2027-01-03", ends_on="2027-01-08")
                course = w.create("2027-01-02", [_drug("A", slots=(slot,), started_on="2027-01-04")],
                                  kind="temporary", changes=[item])
                w.create("2027-01-03", [_drug("Z")], kind="temporary",
                         changes=[_item("stop", previous=_ref(course), start="2027-01-05")])
                assert w.detail(course)["events"][0]["timings"][slot] == {"state": "superseded", "applies": "none"}
                day = "2027-01-06"
                source, = w.regular(day)
                assert source["positions"] == w.regular("2027-01-03")[0]["positions"] == [1]
                span, = w.regular("2027-01-02", through=day)
                assert span["rows"][0]["checks"][0]["reasons"] == [reason]
                assert w.regular("2027-01-05", through="2027-01-08")[0]["positions"] == [1]
                w.write("prescription.create", w.request(**_copy(w, source, day, [_drug("A")], positions=[1])))

    def test_temporary_overlap_observes_the_first_and_last_dose(self):
        w = self.w
        slots = ("morning", "evening")
        item = _item(position=2, start="2027-01-03", first_timing="evening", ends_on="2027-01-04", last_timing="morning")
        w.create("2027-01-01", [_drug("A", slots=slots), _drug("A", 2, slots=slots)], changes=[item])
        for day, expected in (("03", ["eligible", "review"]), ("04", ["review", "eligible"])):
            source, = w.regular("2027-01-" + day)
            assert [c["status"] for c in source["rows"][0]["checks"]] == expected
        source, = w.regular("2027-01-02", through="2027-01-03")
        assert [c["status"] for c in source["rows"][0]["checks"]] == ["eligible", "review"]

    def test_short_course_between_the_start_choices_still_overlaps_at_its_timing(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        item = _item("resume", previous=_ref(old), role="continue", start="2027-01-04", ends_on="2027-01-05")
        w.create("2027-01-02", [_drug("A"), _drug("A", 2, amount="2"), _drug("A", 3, slots=("evening",))],
                 changes=[item])
        for day in ("03", "06"):
            assert w.regular("2027-01-" + day)[0]["positions"] == [2, 3]
        source, = w.regular("2027-01-03", through="2027-01-06")
        assert source["positions"] == [3]
        assert source["rows"][1]["checks"][0]["reasons"] == ["relation_missing"]

    def test_renumbered_instruction_must_match_the_original_target_and_content(self):
        w = self.w
        b = _packing(2)
        c = _packing(3, value={"method": "separate", "reason": "timing"})
        old = w.create("2027-01-01", [_drug("A"), _drug("B", 2), _drug("C", 3)],
                       changes=[_item(position=2, start="2027-01-01")], instructions=[b, c])
        source, = w.regular()
        assert source["positions"] == [1, 3]
        origin = {"kind": "prescription", "id": old["prescription_id"], "version": 1}
        lines = [_drug("A"), _drug("C", 2)]
        for bad in (dict(b, origin=origin), b):
            self._reject_copy(_copy(w, source, "2027-01-04", lines, positions=[1, 3], instructions=[bad]),
                              "instructions.1.targets")
        correct = dict(c, targets=[{"scope": "line", "number": 2}], origin=origin)
        inserted = [_drug("A"), _drug("D", 2), _drug("C", 3)]
        request = _copy(w, source, "2027-01-04", inserted, positions=[1, None, 3], instructions=[b, dict(c, origin=origin)])
        assert w.write("prescription.preview", request)["instructions"] == request["values"]["instructions"]
        request["values"]["instructions"][0] = dict(b, origin=origin)
        self._reject_copy(request, "instructions.1.targets")
        request = _copy(w, source, "2027-01-04", lines, positions=[1, 3], instructions=[correct])
        saved = w.write("prescription.create", w.request(**request))["record"]
        assert saved["instructions"] == [correct] and saved["lines"][1]["drug_name"] == "合成薬C"

    def test_regular_copy_cannot_shrink_an_instruction_by_reusing_a_group_number(self):
        w = self.w
        for scope in ("group", "rp", "prescription"):
            with self.subTest(scope=scope):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                target = {"scope": scope} if scope == "prescription" else {"scope": scope, "number": 1}
                order = _packing(1, targets=[target])
                group = {"group_no": 1, "kind": "separate", "positions": [1, 2]}
                old = w.create("2027-01-01", [_drug("A"), _drug("B"), _drug("C", 2)],
                               changes=[_item(position=2, start="2027-01-01")], instructions=[order], prep_groups=[group])
                source, = w.regular()
                copied = dict(order, origin={"kind": "prescription", "id": old["prescription_id"], "version": 1})
                request = _copy(w, source, "2027-01-04", [_drug("A"), _drug("C", 2)], positions=[1, 3],
                                prep_groups=[dict(group, positions=[1])], instructions=[copied])
                self._reject_copy(request, "instructions.1.targets")

    def test_preparation_members_are_checked_even_without_additional_instructions(self):
        w = self.w
        day = "2027-01-04"
        group = {"group_no": 1, "kind": "separate", "positions": [1, 2]}
        mixture = {"mix_no": 1, "rp_no": 1, "ratio_text": "1:2:3"}
        w.create("2027-01-01", [_drug(k, mix_no=1) for k in "ABC"], prep_groups=[group], mixes=[mixture],
                 changes=[_item(position=2, start="2027-01-01")])
        source, = w.regular(day)
        assert source["positions"] == [1, 3]
        plain = [_drug(k, mixing=None, mix_no=None) for k in "AC"]
        for members in ([1, 2], [1]):
            request = _copy(w, source, day, plain, positions=[1, 3], prep_groups=[dict(group, positions=members)])
            self._reject_copy(request, "prep_groups.1.positions")
        request = _copy(w, source, day, [_drug(k, mix_no=1) for k in "AC"], positions=[1, 3], mixes=[mixture])
        self._reject_copy(request, "mixes.1")
        inserted = [*plain, _drug("D", mix_no=1), _drug("E", mix_no=1), _drug("F", mix_no=1)]
        request = _copy(w, source, day, inserted, positions=[1, 3, None, None, None],
                        prep_groups=[dict(group, positions=[3, 4])], mixes=[mixture])
        assert w.write("prescription.preview", request)["prep_groups"][0]["positions"] == [3, 4]

    def test_group_renumbering_keeps_members_and_a_ratio_keeps_their_order(self):
        w = self.w
        day = "2027-01-04"
        groups = [{"group_no": i, "kind": "separate", "positions": members}
                  for i, members in enumerate(([2], [1, 3]), 1)]
        mix = {"mix_no": 1, "rp_no": 1, "ratio_text": "1:3"}
        lines = [_drug("A", mix_no=1), _drug("B"), _drug("C", mix_no=1)]
        w.create("2027-01-01", lines, prep_groups=groups, mixes=[mix],
                 changes=[_item(position=2, start="2027-01-01")])
        source, = w.regular(day)
        group = dict(groups[1], group_no=1, positions=[1, 2])
        wrong = _copy(w, source, day, [lines[2], lines[0]], positions=[3, 1], prep_groups=[group], mixes=[mix])
        self._reject_copy(wrong, "mixes.1")
        valid = _copy(w, source, day, [lines[0], lines[2]], positions=[1, 3], prep_groups=[group], mixes=[mix])
        saved = w.write("prescription.create", w.request(**valid))["record"]
        assert saved["prep_groups"][0]["positions"] == [1, 2] and saved["mixes"][0]["ratio_text"] == "1:3"

    def test_history_and_previous_do_follow_unique_targets_and_allow_real_edits(self):
        w = self.w
        for previous_do in (False, True):
            with self.subTest(previous_do=previous_do):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                b = _packing(2)
                c = _packing(3, value={"method": "one_pack"})
                old = w.create("2027-01-01", [_drug("A"), _drug("B", 2), _drug("C", 3)],
                               instructions=[b, c] if previous_do else [b])
                day = "2027-01-04"
                origin = {"kind": "prescription", "id": old["prescription_id"], "version": 1}
                request = _copy(w, old, day, [_drug("A"), _drug("C", 2)], instructions=[dict(b, origin=origin)])
                if previous_do:
                    request["expected_previous_key"] = f"source:{old['source_id']}"
                self._reject_copy(request, "instructions.1.targets")
                if previous_do:
                    correct = dict(c, origin=origin, targets=b["targets"])
                    request["values"]["instructions"] = [correct]
                    assert w.write("prescription.preview", request)["instructions"] == [correct]
                request["values"]["instructions"] = [_packing(2, value={"method": "one_pack"})]
                assert w.write("prescription.preview", request)["instructions"] == request["values"]["instructions"]
                request["values"].update(lines=[_drug("B", days=7), _drug("C", 2)],
                                         instructions=[_packing(1, origin=origin, value={"method": "separate",
                                                                                       "reason": "timing"})])
                saved = w.write("prescription.create", w.request(**request))["record"]
                assert saved["instructions"] == request["values"]["instructions"]

    def test_versioned_copy_does_not_guess_between_identical_source_rows(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A"), _drug("A", 2)], instructions=[_packing(2)])
        origin = {"kind": "prescription", "id": old["prescription_id"], "version": 1}
        self._reject_copy(_copy(w, old, "2027-01-04", [_drug("A")], instructions=[_packing(1, origin=origin)]),
                          "instructions.1.targets")

    def test_editing_copied_content_cannot_remove_limits_or_confirm_an_unknown_order(self):
        w = self.w
        pending = {"kind": "packing", "status": "unknown", "targets": [{"scope": "line", "number": 1}]}
        for previous_do in (False, True):
            with self.subTest(previous_do=previous_do):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                limited = _packing(1, starts_on="2027-01-01", ends_on="2027-01-02")
                dated = dict(_packing(1), kind="schedule", value={"pattern": "specific_dates", "dates": ["2027-01-02"]})
                old = w.create("2027-01-01", [_drug("A"), _drug("Z", 2)], instructions=[
                    limited, dated, dict(pending, origin={"kind": "manual"}, targets=[{"scope": "line", "number": 2}])])
                origin = {"kind": "prescription", "id": old["prescription_id"], "version": old["version"]}
                request = _copy(w, old, "2027-01-04", [_drug("A"), _drug("Z", 2)])
                if previous_do:
                    request["expected_previous_key"] = f"source:{old['source_id']}"
                edited = _packing(1, value={"method": "separate", "reason": "timing"}, origin=origin)
                daily = dict(dated, value={"pattern": "daily"}, origin=origin)
                for item in (_packing(1, origin=origin), edited, _packing(2, origin=origin), daily):
                    request["values"]["instructions"] = [item]
                    self._reject_copy(request, "instructions.1.reconfirm")
                cleared = dict(pending, origin=origin)
                request["values"]["instructions"] = [cleared]
                assert w.write("prescription.preview", request)["instructions"] == [cleared]
                fresh = dict(edited, origin={"kind": "corrected"}, starts_on="2027-01-04", ends_on="2027-01-07")
                request["values"]["instructions"] = [fresh]
                assert w.write("prescription.create", w.request(**request))["record"]["instructions"] == [fresh]

    def test_versioned_copies_reject_old_confirmations_and_periods_but_accept_new_input(self):
        w = self.w
        proof = {"status": "confirmed", "confirmed_by": w.actor, "evidence_version": "合成版1", "evidence_date": "2026-12-01"}
        crush = dict(_packing(1), kind="processing", value={"method": "crush", "confirmation": proof})
        limited = _packing(1, starts_on="2026-12-01", ends_on="2026-12-15")
        old = w.create("2026-12-01", [_drug("A")], instructions=[crush, limited])
        origin = {"kind": "prescription", "id": old["prescription_id"], "version": old["version"]}
        source, = w.regular()
        for positions in (None, [1]):
            for item in (crush, limited):
                for kind in (origin, item["origin"], {"kind": "corrected"}):
                    with self.subTest(positions=positions, item=item["kind"], kind=kind["kind"]):
                        request = _copy(w, source, "2027-01-04", [_drug("A")], positions=positions,
                                        instructions=[dict(item, origin=kind)])
                        self._reject_copy(request, "instructions.1.reconfirm")
        fresh = dict(crush, value={"method": "crush", "confirmation": dict(proof, evidence_date="2027-01-04")})
        current = _packing(1, starts_on="2027-01-04", ends_on="2027-01-07", origin={"kind": "corrected"})
        pending = [dict(crush, origin=origin, value={"method": "crush", "confirmation": {"status": "unconfirmed"}}),
                   {"kind": "packing", "status": "unknown", "targets": limited["targets"], "origin": origin}]
        cleared = _copy(w, source, "2027-01-04", [_drug("A")], positions=[1], instructions=pending)
        assert w.write("prescription.preview", cleared)["instructions"] == pending
        request = _copy(w, source, "2027-01-04", [_drug("A")], positions=[1], instructions=[fresh, current])
        assert w.write("prescription.create", w.request(**request))["record"]["instructions"] == [fresh, current]

    def test_history_copy_requires_a_new_infusion_time(self):
        w = self.w
        drug = line("合成注射", form="5", unit="袋", route="continuous_sc", total_quantity=1, total_unit="袋")
        value = {"route": "continuous_sc", "rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
                 "applied_at": "2027-01-01T09:00"}
        infusion = dict(_packing(1), kind="continuous_infusion", value=value)
        old = w.create("2027-01-01", [drug], instructions=[infusion])
        request = _copy(w, old, "2027-01-04", [drug], instructions=[infusion])
        self._reject_copy(request, "instructions.1.reconfirm")
        new = dict(infusion, value=dict(value, applied_at="2027-01-04T09:00"))
        request["values"]["instructions"] = [new]
        assert w.write("prescription.create", w.request(**request))["record"]["instructions"] == [new]

    def test_implicit_first_dose_conflicts_with_explicit_restart_at_that_same_time(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A")])
        changes = [_item("resume", role="continue", previous=_ref(old), first_timing="morning"),
                   _item("stop", previous=_ref(old))]
        w.create("2027-01-04", [_drug("A")], changes=changes)
        events = w.detail(old)["events"]
        assert [e["timings"]["morning"] for e in events] == [{"state": "conflict", "applies": "review"}] * 2
        source, = w.regular("2027-01-06")
        assert not source["positions"] and source["rows"][0]["checks"][0]["reasons"] == ["conflict"]

    def test_e01_e02_keep_whole_do_and_offer_only_the_explicit_regular_source(self):
        w = self.w
        old = _timeline(w, "E01")
        source, = w.regular()
        assert source["positions"] == [1] and source["excluded_count"] == 1
        assert [row["position"] for row in source["rows"]] == [1, 2]
        assert source["rows"][1]["checks"][0]["reasons"] == ["temporary"]
        assert len(w.read(id=old["prescription_id"])["items"][0]["lines"]) == 2
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        old = _timeline(w, "E02")
        source, = w.regular()
        assert source["prescription_id"] == old["prescription_id"] and source["positions"] == [1]
        assert source["skipped_count"] == 1
        assert source["skipped"][0]["reason"] == "temporary_prescription"
        assert w.read(previous="1")["previous"][0]["prescription_kind"] == "temporary"
        assert w.regular(used=str(old["prescription_id"])) == []

    def test_e03_to_e05_preserve_both_amounts_and_treat_the_boundary_differently(self):
        w = self.w
        for case, during, after in (("E03", "both", "before"), ("E04", "after", "before"), ("E05", "after", "review")):
            w.pid = kit.patient(self.db, w.actor)["patient_id"]
            rx = _timeline(w, case)
            for day, expected in (("05", "before"), ("06", during), ("08", during), ("09", after)):
                event, = w.detail(rx, "2027-01-" + day)["events"]
                assert event["timings"]["morning"]["applies"] == expected
                assert event["timings"]["evening"]["applies"] == "none"
                assert [event[side]["line"]["dosage"]["amount"] for side in ("before", "after")] == ["1", "2"]
                assert event["item"]["relation"] == replay(case)["entry"]["relation"]
            assert w.regular("2027-01-09")[0]["positions"] == ([3] if case == "E05" else [1, 3])

    def test_e06_bridge_evening_overlaps_only_its_product_until_the_last_day(self):
        w = self.w
        _timeline(w, "E06")
        for day in ("04", "05"):
            choice, = w.regular("2027-01-" + day)
            assert choice["positions"] == [2]
            assert choice["rows"][0]["checks"][0]["reasons"] == ["bridge_overlap"]
        assert w.regular("2027-01-06")[0]["positions"] == [1, 2]

    def test_one_timing_is_not_a_whole_line_and_a_stop_can_have_no_new_line(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("A", amount="2", slots=("morning", "evening")), _drug("Z", 2)])
        change = _item("stop", previous=_ref(old), timings=["evening"], first_timing="evening")
        rx = w.create("2027-01-01", [_drug("B")], kind="temporary", changes=[change])
        event, = w.detail(rx)["events"]
        assert event["after"] is None and event["before"]["line"]["dosage"]["amount"] == "2"
        assert event["timings"]["morning"]["applies"] == "before"
        assert event["timings"]["evening"] == {"state": "active", "applies": "none"}
        assert w.regular("2027-01-05")[0]["positions"] == [1, 2]
        source, = w.regular("2027-01-06")
        assert source["positions"] == [2] and source["review_count"] == 1
        assert [c["timing"] for c in source["rows"][0]["checks"]] == ["morning", "evening"]
        assert {c["timing"]: c["status"] for c in source["rows"][0]["checks"]} == {
            "morning": "eligible", "evening": "excluded"}

    def test_reverse_record_order_pause_expiry_restart_and_same_time_conflict(self):
        w = self.w
        slots = ("morning", "evening")
        old = w.create("2026-12-07", [_drug("A", slots=slots, amount="2")])
        resumed = _item("resume", previous=_ref(old), role="continue", start="2027-01-09", first_timing="evening")
        pause = _item("hold", previous=_ref(old), first_timing="evening", ends_on="2027-01-07", last_timing="morning")
        rx = w.create("2027-01-04", [_drug("A", slots=slots)], changes=[resumed, pause])
        a, b = w.detail(rx)["events"]
        assert [a["number"], b["number"]] == [2, 1]
        assert a["timings"]["morning"]["applies"] == "before" and a["timings"]["evening"]["applies"] == "none"
        assert b["timings"]["evening"]["applies"] == "none"
        a, _ = w.detail(rx, "2027-01-07")["events"]
        assert a["timings"]["evening"]["state"] == "awaiting_resume"
        a, b = w.detail(rx, "2027-01-09")["events"]
        assert a["timings"]["morning"]["state"] == "awaiting_resume"
        assert a["timings"]["evening"]["state"] == "superseded" and b["timings"]["evening"]["applies"] == "after"
        assert b["after"]["line"]["dosage"]["amount"] == "1"
        conflict = _item("stop", previous=_ref(old), first_timing="evening", start="2027-01-09")
        w.create("2027-01-05", [_drug("Z")], changes=[conflict], kind="temporary")
        events = w.detail(old, "2027-01-09")["events"]
        assert [event["timings"]["evening"]["state"] for event in events][-2:] == ["conflict", "conflict"]

    def test_evening_changes_keep_both_doses_and_expiry_never_revives_an_ended_course(self):
        w = self.w
        slots = ("morning", "evening")
        for relation, expected in (("add", "both"), ("total", "after"), ("replace", "after"), ("unknown", "review")):
            w.pid = kit.patient(self.db, w.actor)["patient_id"]
            old = w.create("2026-12-07", [_drug("A", slots=slots, amount="2", ended_on="2027-01-08")])
            item = _item(relation, previous=_ref(old), first_timing="evening", ends_on="2027-01-08")
            if relation == "unknown":
                item.update(confirmation="pending", pending_reason="relation")
            rx = w.create("2027-01-04", [_drug("A", slots=slots)], kind="temporary", changes=[item])
            event, = w.detail(rx)["events"]
            assert event["timings"]["morning"]["applies"] == "before"
            assert event["timings"]["evening"]["applies"] == expected
            assert [event[side]["line"]["dosage"]["amount"] for side in ("before", "after")] == ["2", "1"]
            assert w.detail(rx, "2027-01-09")["events"][0]["timings"]["morning"]["applies"] == "review"

    def test_answer_predates_stop_record_and_a_new_answer_does_not_reconfirm_the_old_one(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("A", amount="2")])
        rx, question = _answered_resume(w, old)
        w.create("2027-01-05", [_drug("Z")], changes=[_item("stop", previous=_ref(old))], kind="temporary")
        events = w.detail(old, "2027-01-09")["events"]
        assert [e["timings"]["morning"]["state"] for e in events] == ["superseded", "active"]
        assert "合成の再開指示" not in json.dumps(events, ensure_ascii=False)
        assert w.regular("2027-01-09")[0]["positions"] == [1]
        w.write("inquiry.answer", {"id": question, "expected_version": 3, "answered_at": "2027-01-04T11:00",
                                   "answer": "合成の訂正", "answer_source": "電話", "reason": "記載訂正"})
        assert w.detail(rx, "2027-01-09")["events"][0]["issues"] == ["reason_unavailable"]
        assert w.regular("2027-01-09")[0]["positions"] == []
        revised = _item("resume", role="continue", previous=_ref(old), start="2027-01-11")
        changed = w.update(rx, medication_changes=[revised], medication_withdrawals=[{"number": 1, "reason": "correction"}])
        assert w.detail(rx)["events"][0]["item"]["starts_on"] == "2027-01-09"
        assert w.detail(changed)["events"][0]["item"]["starts_on"] == "2027-01-11"
        assert w.regular("2027-01-09")[0]["positions"] == []
        assert w.regular("2027-01-11")[0]["positions"] == [1]

    def test_late_stop_withdrawal_and_restart_keep_each_original_across_corrections(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("A", amount="2"), _drug("C", 2)])
        rx, question = _answered_resume(w, old)
        # 再開を先に記録し、発効日がそれより前の中止を別の処方で登録する。
        stop = w.create("2027-01-05", [_drug("B")], kind="temporary", changes=[_item("stop", previous=_ref(old))])
        day = "2027-01-09"
        earlier = w.detail(old, "2027-01-05")["events"]
        assert [(e["item"]["relation"], e["timings"]["morning"]["state"]) for e in earlier] == [
            ("stop", "future"), ("resume", "future")]
        stopped, resumed = w.detail(old, day)["events"]
        assert stopped["timings"]["morning"] == {"state": "superseded", "applies": "none"}
        assert resumed["timings"]["morning"] == {"state": "active", "applies": "after"}

        removal = [{"number": 1, "reason": "correction"}]
        clash = w.update(stop, medication_changes=[_item("stop", previous=_ref(old), start=day)], medication_withdrawals=removal)
        both = w.detail(old, day)["events"]
        assert {e["item"]["relation"] for e in both} == {"stop", "resume"}
        assert all(e["timings"]["morning"] == {"state": "conflict", "applies": "review"} for e in both)
        assert w.regular(day)[0]["positions"] == []
        clear = w.update(clash, medication_changes=[], medication_withdrawals=removal)
        assert w.detail(clear, day)["withdrawals"] == [dict(removal[0], version=v) for v in (1, 2)]
        event, = w.detail(old, day)["events"]
        assert event["timings"]["morning"] == {"state": "active", "applies": "after"}
        assert w.regular(day)[0]["positions"] == [1]

        w.write("inquiry.answer", {"id": question, "expected_version": 3, "answered_at": "2027-01-04T11:00",
                                   "answer": "合成の訂正", "answer_source": "電話", "reason": "記載訂正"})
        assert w.detail(rx, day)["events"][0]["issues"] == ["reason_unavailable"]
        assert w.regular(day)[0]["positions"] == []
        restart = _item("resume", role="continue", previous=_ref(old), start="2027-01-11")
        first = w.update(rx, medication_changes=[restart], medication_withdrawals=removal)
        earlier_day = "2027-01-10"
        assert w.regular(earlier_day)[0]["positions"] == []
        revised = w.update(first, medication_changes=[dict(restart, starts_on=earlier_day)], medication_withdrawals=removal)
        assert w.regular(earlier_day)[0]["positions"] == [1]
        moved_item = dict(restart, position=2, starts_on=earlier_day)
        moved = w.update(revised, lines=[_drug("Z"), _drug("A", 2)], prep_groups=[], mixes=[], medication_changes=[moved_item])
        assert w.regular(earlier_day)[0]["positions"] == [1, 2]
        assert [r["version"] for r in w.detail(moved, earlier_day)["withdrawals"]] == [2, 3]

        edited = w.update(old, lines=[_drug("C"), _drug("A", 2, amount="2")], prep_groups=[], mixes=[])
        changed, = w.detail(moved, earlier_day)["events"]
        assert changed["issues"] == ["previous_changed"]
        before = changed["before"]
        assert (before["version"], before["position"], before["line"]["dosage"]["amount"]) == (1, 1, "2")
        assert w.regular(earlier_day)[0]["positions"] == [1]
        relinked = w.update(moved, medication_changes=[dict(moved_item, previous=_ref(edited, 2))], medication_withdrawals=removal)
        final = w.detail(relinked, earlier_day)
        assert [r["version"] for r in final["withdrawals"]] == [2, 3, 5]
        assert final["events"][0]["timings"]["morning"] == {"state": "active", "applies": "after"}
        assert w.regular(earlier_day)[0]["positions"] == [1, 2]
        for record, start, position, previous in ((rx, day, 1, _ref(old)), (first, "2027-01-11", 1, _ref(old)),
                                                 (revised, earlier_day, 1, _ref(old)), (moved, earlier_day, 2, _ref(old)),
                                                 (relinked, earlier_day, 2, _ref(edited, 2))):
            snapshot = w.detail(record, earlier_day)
            assert snapshot["historical"] == (record is not relinked)
            item = snapshot["events"][0]["item"]
            assert (item["starts_on"], item["position"], item["previous"]) == (start, position, previous)

    def test_reorder_correct_withdraw_and_recover_original_version(self):
        w = self.w
        rx = _timeline(w, "E05")
        original, = rx["medication_changes"]
        revised = dict(original, position=1, previous={"position": 2})
        lines = [dict(rx["lines"][n], rp_no=i) for i, n in enumerate((1, 0, 2), 1)]
        values = {"lines": lines, "prep_groups": [], "mixes": []}
        with self.assertRaisesRegex(ValueError, "stale_client"):
            w.update(rx, **values)
        with self.assertRaises(InvalidFields):
            w.update(rx, **values, medication_changes=[original])
        moved = w.update(rx, **values, medication_changes=[revised])
        for record, positions in ((rx, [1, 2]), (moved, [2, 1])):
            event, = w.detail(record)["events"]
            assert [event[side]["position"] for side in ("before", "after")] == positions
            assert event["before"]["line"]["dosage"]["amount"] == "1"
        with self.assertRaises(InvalidFields):
            w.update(moved, medication_changes=[])
        removal = [{"number": 1, "reason": "correction"}]
        updated = w.update(moved, medication_changes=[], medication_withdrawals=removal)
        assert "medication_changes" not in updated
        assert w.detail(updated)["withdrawals"] == [dict(removal[0], version=moved["version"])]
        assert w.detail(moved)["events"][0]["item"] == revised
        assert pharmacy_dispensing.content_digest(moved) != pharmacy_dispensing.content_digest(updated)
        with self.assertRaises(Conflict):
            w.update(moved, medication_changes=[], medication_withdrawals=removal)

    def test_old_editions_are_not_retargeted_or_exposed_after_a_wrong_patient_void(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("A"), _drug("Z", 2)])
        item = _item("switch", previous=_ref(old), role="new")
        rx = w.create("2027-01-03", [_drug("B")], changes=[item], kind="temporary")
        edited = w.update(old, lines=[_drug("Z"), _drug("A", 2)], prep_groups=[], mixes=[])
        event, = w.detail(rx)["events"]
        assert event["before"]["line"]["drug_name"] == "合成薬A"
        assert event["issues"] == ["previous_changed"] and event["timings"]["morning"]["applies"] == "review"
        assert w.regular("2027-01-06")[0]["positions"] == [1]
        with self.assertRaises(Conflict):
            w.create("2027-01-04", [_drug("B")], changes=[item])
        w.write("prescription.void", {"id": old["prescription_id"], "kind": "wrong_patient",
                                      "expected_version": edited["version"]})
        event, = w.detail(rx)["events"]
        assert event["before"] is None and "missing_row" in event["issues"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            w.detail(old)

    def test_period_confirmation_rechecks_a_hold_even_when_only_the_other_drug_remains(self):
        w = self.w
        old = w.create("2027-01-01", [_drug("A", started_on="2027-01-01")])
        reason = w.write("change-reason.create", {
            "patient": w.pid, "prescription_id": old["prescription_id"], "prescription_version": 1,
            "position": 1, "change_kind": "stop", "reason_kind": "assessment", "assessment": "合成の見立て",
            "confirmation": "confirmed", "expected_head": 0})["record"]
        hold = _item("hold", previous=_ref(old), start="2027-01-07", ends_on="2027-01-08", timings=["morning"],
                     evidence="change_reason", reason_id=reason["reason_id"], reason_version=reason["version"])
        rx = w.create("2027-01-06", [_drug("B", started_on="2027-01-06")], kind="temporary", changes=[hold])
        request = {"id": rx["prescription_id"], "expected_version": rx["version"]}
        assert not w.detail(rx, "2027-01-07")["events"][0]["issues"]
        w.write("change-reason.remove", {"patient": w.pid, "id": reason["reason_id"], "expected_version": 1,
                                         "withdrawal": "合成の訂正"})
        event, = w.detail(rx, "2027-01-07")["events"]
        assert event["issues"] == ["reason_unavailable"] and event["timings"]["morning"]["applies"] == "review"
        assert event["item"] == hold and w.regular("2027-01-07")[0]["review_count"] == 1
        with self.assertRaises(Conflict) as refused:
            w.write("prescription.confirm-periods", request)
        assert homecare_api.error_body(refused.exception)["fields"] == ["medication_changes.1.reason_id"]
        saved = prescriptions.prescription(self.db, request["id"])
        assert saved["version"] == rx["version"] and saved["period_confirmed_at"] is None
        assert saved["medication_changes"] == [hold]
        changed = w.update(rx, medication_changes=[], medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])
        confirmed = w.write("prescription.confirm-periods", dict(request, expected_version=changed["version"]))["record"]
        assert confirmed["period_confirmed_by"] == w.actor and "medication_changes" not in confirmed

    def test_checked_reason_points_to_the_exact_existing_row_and_rechecks_withdrawal(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("A"), _drug("B", 2)])
        reason = w.write("change-reason.create", {
            "patient": w.pid, "prescription_id": old["prescription_id"], "prescription_version": 1,
            "position": 1, "change_kind": "stop", "reason_kind": "assessment", "assessment": "合成の見立て",
            "confirmation": "confirmed", "expected_head": 0})["record"]
        item = _item("stop", previous=_ref(old), evidence="change_reason",
                     reason_id=reason["reason_id"], reason_version=reason["version"])
        with self.assertRaises(InvalidFields):
            w.create("2027-01-02", [_drug("Z")], changes=[dict(item, previous=_ref(old, 2))])
        rx = w.create("2027-01-02", [_drug("Z")], changes=[item], kind="temporary")
        assert self.db.execute("SELECT COUNT(*) FROM pharmacy_change_reasons").fetchone()[0] == 1
        assert w.regular("2027-01-06")[0]["positions"] == [2]
        assert "合成の見立て" not in json.dumps(w.detail(rx), ensure_ascii=False)
        w.write("change-reason.remove", {"patient": w.pid, "id": reason["reason_id"], "expected_version": 1,
                                         "withdrawal": "合成の訂正"})
        with self.assertRaises(Conflict) as refused:
            w.write("prescription.preview", {"values": w.values("2027-01-03", [_drug("Z")], changes=[item])})
        assert homecare_api.error_body(refused.exception)["fields"] == ["medication_changes.1.reason_id"]
        assert w.detail(rx)["events"][0]["issues"] == ["reason_unavailable"]
        assert w.regular("2027-01-06")[0]["review_count"] == 1

    def test_receipt_rechecks_actor_and_scope_and_does_not_register_twice(self):
        w = self.w
        clerk = kit.staff(self.db, w.actor)["staff_id"]
        values = w.values("2027-01-04", [_drug("A")], changes=[_item()])
        body = w.request(values)
        with self.assertRaises(InvalidFields):
            w.write("prescription.create", {k: v for k, v in body.items() if k != "request_key"})
        with self.assertRaisesRegex(ValueError, "pharmacist_required"):
            w.write("prescription.create", body, actor=clerk)
        with self.assertRaisesRegex(ValueError, "auth_required"):
            w.write("prescription.create", body, method="none")
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            w.write("prescription.create", body, allowed=set())
        rx = w.write("prescription.create", body)["record"]
        assert w.write("prescription.create", body)["record"] == rx
        assert self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
        assert self.db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='pharmacy.prescription.create'").fetchone()[0] == 1
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            w.detail(rx, allowed=set())
        with self.assertRaises(InvalidFields):
            w.write("prescription.create", {**body, "values": dict(values, medication_changes=[])})
        assert w.update(rx, note="合成メモ")["medication_changes"] == rx["medication_changes"]
        with self.assertRaises(Conflict):
            w.write("prescription.create", body)

    def test_legacy_unknown_pending_and_bad_boundaries(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("A")], kind="")
        assert "medication_changes" not in old and not w.regular()
        unknown = _item("unknown", role="unknown", previous=_ref(old), pending_reason="relation",
                        confirmation="pending", evidence="unknown")
        values = w.values("2027-01-03", [_drug("A")], changes=[unknown])
        clerk = kit.staff(self.db, w.actor)["staff_id"]
        rx = w.write("prescription.create", w.request(values), actor=clerk)["record"]
        event, = w.detail(rx)["events"]
        assert event["item"]["pending_reason"] == "relation"
        assert event["timings"]["morning"]["applies"] == "review" and w.regular("2027-01-06")[0]["positions"] == []
        invalid = ({"position": True}, {"timings": ["morning", "morning"]}, {"timings": ["noon"]},
                   {"starts_on": "2027-02-29"}, {"first_timing": "evening"}, {"ends_on": "2027-01-05"},
                   {"confirmation": "confirmed"}, {"reason_id": 1}, {"previous": {"position": 1}})
        for changed in invalid:
            with self.assertRaises(InvalidFields):
                w.request(dict(values, medication_changes=[dict(unknown, **changed)]))
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        with self.assertRaises(Conflict):
            w.create("2027-01-04", [_drug("A")], changes=[unknown])

    def test_regular_copy_checks_source_timings_and_later_events_and_never_inherits_decisions(self):
        w = self.w
        old = _timeline(w, "E01")
        w.create("2027-01-02", [_drug("B")], kind="temporary")
        source, = w.regular()
        copy = {"on": "2027-01-04", "through": "2027-01-04", "revision": source["revision"], "positions": [1]}
        values = w.values("2027-01-04", [_drug("A")], copied_from=old["prescription_id"], regular_copy=copy)
        params = {"expected_previous_key": source["source_key"], "expected_source_version": source["version"]}
        for changed in ({"regular_copy": dict(copy, positions=[2])}, {"lines": [_drug("A", slots=("evening",))]}):
            with self.assertRaises(InvalidFields):
                w.request({**values, **changed}, **params)
        body = w.request(values, **params)
        w.create("2027-01-03", [_drug("Z")], kind="temporary", changes=[_item("stop", previous=_ref(old))])
        with self.assertRaises(Conflict):
            w.write("prescription.create", body)
        source, = w.regular()
        values["regular_copy"]["revision"] = source["revision"]
        fresh = w.request(values, **params)
        rx = w.write("prescription.create", fresh)["record"]
        assert w.write("prescription.create", fresh)["record"] == rx
        assert "medication_changes" not in rx and rx["period_confirmed_by"] is None
        assert rx["copy_origin"] == {"kind": "previous_do", "source_version": old["version"]}
        audit = self.db.execute("SELECT after_json FROM audit_events WHERE entity_id=? AND kind='pharmacy.prescription.create'",
                                (rx["prescription_id"],)).fetchone()
        assert json.loads(audit[0])["regular_copy"] == values["regular_copy"]
        assert prescriptions.prescription(self.db, old["prescription_id"])["medication_changes"] == old["medication_changes"]
        w.update(old, note="合成の追記")
        with self.assertRaises(Conflict):
            w.write("prescription.create", fresh)

    def test_same_days_prn_bridge_and_time_limited_packaging_are_independent(self):
        w = self.w
        limited = {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
                   "targets": [{"scope": "line", "number": 1}], "starts_on": "2026-12-14",
                   "ends_on": "2026-12-20", "value": {"method": "separate"}}
        prn = line("合成薬D", 3, form="2", drug_code="690000004", times=7, ended_on="2026-12-20")
        old = w.create("2026-12-14", [_drug("A", days=7), _drug("B", 2, days=7), prn],
                       changes=[_item(position=2, start="2026-12-14", ends_on="2026-12-20")],
                       note="合成の調整メモ", instructions=[limited])
        w.create("2027-01-02", [_drug("C", days=7)], kind="temporary",
                 changes=[_item(role="bridge", start="2027-01-02", ends_on="2027-01-08")])
        source, = w.regular()
        assert source["positions"] == [1] and source["excluded_count"] == 2
        assert source["rows"][2]["checks"][0]["reasons"] == ["ended_prn"]
        assert "note" not in source and "instructions" not in source
        assert old["instructions"][0]["targets"] == [{"scope": "line", "number": 1}]
        copied = dict(limited, origin={"kind": "prescription", "id": old["prescription_id"], "version": 1})
        values = w.values("2027-01-04", [_drug("A", days=7)], copied_from=old["prescription_id"],
                          regular_copy={"on": "2027-01-04", "through": "2027-01-04",
                                        "positions": [1], "revision": source["revision"]})
        for fields in ({"instructions": [copied]}, {"instructions": [], "note": old["note"]}):
            with self.assertRaises(InvalidFields):
                w.request({**values, **fields}, expected_source_version=1, expected_previous_key=source["source_key"])

    def test_gaps_use_display_order_and_unknown_overlap_does_not_create_a_relation(self):
        w = self.w
        old = w.create("2026-12-07", [_drug("Z"), _drug("A", 2, amount="2")])
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=8 WHERE position=2")
        item = _item("total", previous=_ref(old, 2), start="2027-01-02", ends_on="2027-01-06")
        rx = w.create("2027-01-01", [_drug("A")], kind="temporary", changes=[item])
        event, = w.detail(rx)["events"]
        assert event["before"]["position"] == 2 and event["before"]["line"]["dosage"]["amount"] == "2"
        assert event["after"]["line"]["dosage"]["amount"] == "1"
        assert w.regular()[0]["positions"] == [1]
        assert w.detail(rx, "2027-01-07")["events"][0]["timings"]["morning"]["applies"] == "review"
        assert w.regular("2027-01-07")[0]["rows"][1]["checks"][0]["reasons"] == ["continuation_unknown"]
        other = w.create("2027-01-07", [_drug("A"), _drug("A", 2, amount="2"), _drug("A", 3, slots=("evening",))])
        assert "medication_changes" not in other
        assert w.regular("2027-01-07")[0]["positions"] == [3]

    def test_preview_source_revision_and_confirmation_rollback(self):
        w = self.w
        base = w.create("2026-12-07", [_drug("A")])
        values = w.values("2027-01-04", [_drug("A")], changes=[_item("add", previous=_ref(base))])
        request = w.request(values)
        with self.assertRaises(InvalidFields):
            w.write("prescription.create", dict(request, confirm_periods=True))
        assert self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0] == 1
        assert not self.db.execute("SELECT 1 FROM write_requests WHERE request_key=?", (request["request_key"],)).fetchone()
        revised = w.update(base, note="合成の再確認")
        for op, body in (("prescription.preview", {"values": values}), ("prescription.create", request)):
            with self.assertRaises(Conflict) as refused:
                w.write(op, body)
            error = homecare_api.error_body(refused.exception)
            assert error["error"] == "version_conflict" and error["fields"] == ["medication_changes.1.previous"]
        values["medication_changes"][0]["previous"] = _ref(revised)
        with self.assertRaises(InvalidFields):
            w.write("prescription.create", request)
        fresh = w.request(values)
        w.write("prescription.create", fresh)
        w.update(revised, note="合成の追記")
        with self.assertRaises(Conflict) as replay:
            w.write("prescription.create", fresh)
        assert "fields" not in homecare_api.error_body(replay.exception)
