"""#1764 合成の一時DBで、処方・版・時点ごとの引継ぎと再照合を検証する。"""
from copy import deepcopy
from itertools import product
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_links
import homecare_settings
from homecare_store import Conflict, read_snapshot, transaction
import homecare_testkit as kit
import pharmacy_api as api
import pharmacy_carryover as carry
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_dispensing_sources as sources
import pharmacy_medication_review as review
import pharmacy_read_session as session
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_evidence as residual_evidence
from rx_testkit import line as prescription_line
from rx_timeline_cases import CASES, replay
from techo_testkit import encode, example, oral_rp
import test_pharmacy_care_transitions as care
from test_pharmacy_medication_changes import _copy, _drug, _item, _packing, _ref, _world


def _group(number, *members, timings=(), kind="one_pack"):
    return {"kind": kind, "group_no": number, "positions": list(members), "timings": list(timings)}


def _references(old, draft, order):
    """固定した #1748 のサーバー内応答。元行を名前・今回順から求めない。"""
    matches = []
    for i, pos in enumerate(order, 1):
        ref = dict(_ref(old, pos), stored_position=pos) if pos else None
        matches.append({"position": i, "source": ref, "reasons": [] if ref else ["no_unique_match"]})
    return {"patient_id": old["patient_id"], "current": draft.get("prescription_id"),
            "current_version": draft.get("version", draft.get("current_version")), "matches": matches, "unresolved": []}


def _rows(result):
    return {r["row_key"]: r for r in result["rows"]}


def _pack(row, timing="morning"):
    return [(r["starts_on"], r["ends_on"], r["eligible"]) for r in row["packing"] if r["timing"] == timing]


def _twice_daily(keys, days):
    return [_drug(k, i, days=days, slots=("morning", "evening"), amount="2") for i, k in enumerate(keys, 1)]


def _specific_week(start, end, dates, *, position=1):
    """同じ7暦日の指示を、両端の明記と片端・暦日数の組合せで表す。"""
    rule = care._daily(None, None, position=position)
    value = {"pattern": "specific_dates", "dates": dates}
    started = dict(value, start_basis="specified_date")
    return (dict(rule, starts_on=start, ends_on=end, value=started),
            dict(rule, starts_on=start, value=dict(started, calendar_days=7)),
            dict(rule, ends_on=end, value=dict(value, calendar_days=7)))


def _january_hold(*bounds):
    """28日分のうち、指定した初日と末日の組ごとに保留する期待値。"""
    intervals = []
    start = 1
    for first, last in zip(bounds[::2], bounds[1::2], strict=True):
        intervals.extend(((start, first - 1, True), (first, last, False)))
        start = last + 1
    intervals.append((start, 28, True))
    return [(f"2027-01-{a:02}", f"2027-01-{b:02}", eligible) for a, b, eligible in intervals if a <= b]


class _ResidualBook:
    """同じ処方に結び付けた自局の調剤記録。交付・受取の実績は作らない。"""

    usage = "１日１回朝食後　服用"

    def __init__(self, case, ctx):
        w = case.w
        self.db, self.actor = case.db, w.actor
        self.patient = w.pid = kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        ctx.staff_id, ctx.allowed = self.actor, {11}
        self.access = dict(actor=self.actor, allowed=ctx.allowed, expected_patient_version=1)
        case.enterContext(patch.object(session, "STORE", session.Store()))
        case.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        case.enterContext(patch("pharmacy_rx_products._lookup", self._lookup))
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成試験", admin=True, resident=True)

    @staticmethod
    def _lookup(codes):
        names = {"690000001": "合成薬A", "690000002": "合成薬B"}
        return {code: dict(name=names[code], unit="錠", form_code="1", generic_name="", generic=False)
                for code in codes if code in names}

    def drugs(self, keys="A", **extra):
        return [_drug(key, i, usage=self.usage, code="1011000400000000", **extra) for i, key in enumerate(keys, 1)]

    def link(self, rx, *, date="R081204", days=21, amount="1", swapped=False):
        rows = example(date=date)[:7]
        pairs = []
        for i, line in enumerate(rx["lines"], 1):
            target = 3 - i if swapped else i
            rows += oral_rp(i, name=line["drug_name"], code=line["drug_code"], usage=self.usage,
                            days=days if target == 1 else 28, amount=amount if target == 1 else "1")
            pairs.append(dict(source_position=i, prescription_position=target))
        result = session.scan(self.db, kit.REGISTRY, {"patient_id": self.patient, "symbols": [(encode(rows), None)]},
                              actor=self.actor, staff_id=self.actor, allowed=self.access["allowed"])
        draft, = result["drafts"]
        with transaction(self.db):
            doc = sources.create_tx(self.db, kit.REGISTRY, self.patient, draft["read_id"], **self.access)
            lifecycle.change_tx(self.db, kit.REGISTRY, self.patient, doc["read_source_id"], action="link",
                                expected_version=1, prescription_id=rx["prescription_id"],
                                prescription_version=rx["version"], pairs=pairs, **self.access)
        return doc["read_source_id"]

    def unlink(self, key):
        with transaction(self.db):
            lifecycle.change_tx(self.db, kit.REGISTRY, self.patient, key, action="unlink", reason="wrong_link",
                                expected_version=2, **self.access)


class TestCarryover(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.context = SimpleNamespace(allowed=None, care_events=None)
        self.actor = self.w.actor

    def previous(self, drugs, *, start="2026-12-18", **fields):
        self.patient = self.w.pid
        old = self.w.create(start, [dict(line, started_on=start) for line in drugs], **fields)
        return prescriptions.confirm_periods(self.db, old["prescription_id"], expected_version=old["version"],
                                             registry=kit.REGISTRY, actor=self.actor)

    def draft(self, drugs, *, day="2027-01-01", **fields):
        return prescriptions.draft(self.db, self.w.values(day, drugs, **fields))

    def read(self, old, draft, keys, order=None, *, refs=None, **kwargs):
        before, changes = deepcopy(draft), self.db.total_changes
        try:
            with read_snapshot(self.db):
                if refs is None and order is not None:
                    refs = _references(old, draft, order)
                elif refs is None:
                    refs = (review.regular_references(self.db, self.patient, draft) if "version" in draft
                            else review.preview_references(self.db, draft, {}))
                return carry.read(self.db, draft, refs, self.context, row_keys=list(keys), **kwargs)
        finally:
            self.assertEqual(changes, self.db.total_changes)
            self.assertEqual(draft, before)

    def count(self, old, pos=1):
        line = old["lines"][pos - 1]
        values = {key: line[key] for key in ("drug_name", "code_system", "drug_code")}
        values.update(patient_id=self.w.pid, quantity=7, unit="錠", reuse=True)
        return api.write(self.db, "residual.save", {"values": values}, actor=self.actor)["record"]

    def _windows(self, old, drugs, keys, **fields):
        """#1748 の実際の初日・全期間の応答を、保存前と保存後の両方で照合する。"""
        for saved in (False, True):
            current = (self.w.saved_course(self.w.create("2027-01-01", drugs, **fields)) if saved
                       else self.draft(drugs, **fields))
            full = (review.regular_references(self.db, self.patient, current, through="2027-01-28") if saved
                    else review.preview_references(self.db, current, {"through": "2027-01-28"}))
            for refs in (None, full):
                yield _rows(self.read(old, current, keys, refs=refs)), full["matches"]

    def _overlap_case(self):
        """A と C は開始日を、A と B は包装を共有。D はどちらも独立。"""
        self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
        before, drugs = _twice_daily("ACBD", 14), _twice_daily("DBAC", 28)
        for line in before[1:] + drugs[3:]:
            line["rp_no"] -= 1
        old = self.previous(before, prep_groups=[_group(1, 1, 3), _group(2, 2), _group(3, 4)])
        return old, drugs

    def _check_overlap(self, rows, *, morning=None, evening=None, reason="relation_missing"):
        full = [("2027-01-01", "2027-01-28", True)]
        self.assertIn(reason, rows["A"]["period"]["reasons"])
        self.assertIn("shared_period", rows["C"]["period"]["reasons"])
        for key in "AC":
            self.assertIsNone(rows[key]["period"]["next_start"])
        for key in "BD":
            self.assertEqual(rows[key]["period"]["next_start"], "2027-01-01")
        for slot, held in (("morning", morning), ("evening", evening)):
            for key in "AB":
                self.assertEqual(_pack(rows[key], slot), _january_hold(*held) if held else full)
            for key in "CD":
                self.assertEqual(_pack(rows[key], slot), full)

    def test_overlap_current_sibling_without_relation_or_with_unlinked_continuation(self):
        for continuation in (False, True):
            with self.subTest(continuation=continuation):
                old, drugs = self._overlap_case()
                extra = _drug("A", 4, amount="2", days=3, started_on="2027-01-05", ended_on="2027-01-07")
                changes = [_item(position=5, role="continue", start="2027-01-05", ends_on="2027-01-07")]
                for rows, matches in self._windows(old, drugs + [extra], "DBACX", changes=changes if continuation else []):
                    self.assertIn("relation_missing", matches[2]["reasons"])
                    self._check_overlap(rows, morning=(5, 7))
                    self.assertFalse(rows["X"]["period"]["eligible"])
                    fact, = [f for f in rows["A"]["evidence"] if f["kind"] == "prescription"]
                    self.assertEqual(fact["reference"]["position"], 5)
                    self.assertEqual((fact["timing"], fact["starts_on"], fact["ends_on"]),
                                     ("morning", "2027-01-05", "2027-01-07"))
                source, = self.w.regular("2027-01-06")
                for n in (3, 5):
                    self.assertIn("relation_missing", source["rows"][n - 1]["checks"][0]["reasons"])

    def test_overlap_unknown_start_cannot_expire_by_issue_date_or_keep_an_older_revision(self):
        for issued, saved in product(("2026-12-12", "2026-12-22"), (False, True)):
            with self.subTest(issued=issued, saved=saved):
                old, drugs = self._overlap_case()
                current = self.w.saved_course(self.w.create("2027-01-01", drugs)) if saved else self.draft(drugs)
                initial = self.read(old, current, "DBAC")
                self.assertEqual(_rows(initial)["A"]["period"]["next_start"], "2027-01-01")
                self.w.create(issued, [_drug("A", days=3)], kind="temporary")
                full = review.regular_references(self.db, self.patient, current, through="2027-01-28")
                for refs in (None, full):
                    result = self.read(old, current, "DBAC", refs=refs)
                    self.assertEqual(result["history"]["changes"], "present")
                    self._check_overlap(_rows(result), morning=(1, 28))
                    with self.assertRaises(Conflict):
                        self.read(old, current, "DBAC", refs=refs, revision=initial["revision"])

    def test_overlap_an_entered_end_still_limits_an_unknown_start(self):
        old, drugs = self._overlap_case()
        self.w.create("2026-12-12", [_drug("A", days=3, ended_on="2027-01-07")], kind="temporary")
        for rows, _ in self._windows(old, drugs, "DBAC"):
            self._check_overlap(rows, morning=(1, 7))

    def test_overlap_self_stop_of_a_temporary_row_without_role_is_effective_at_its_slot(self):
        for timings, evening in (([], (5, 7)), (["morning"], (5, 19))):
            with self.subTest(timings=timings):
                old, drugs = self._overlap_case()
                extra = dict(_twice_daily("A", 15)[0], started_on="2027-01-05", ended_on="2027-01-19")
                stop = _item("stop", previous={"position": 1}, start="2027-01-08", timings=timings)
                self.w.create("2027-01-03", [extra], kind="temporary", changes=[stop])
                for rows, _ in self._windows(old, drugs, "DBAC"):
                    self._check_overlap(rows, morning=(5, 7), evening=evening)

    def test_overlap_temporary_schedule_uses_independent_slot_bounds(self):
        old, drugs = self._overlap_case()
        schedules = [care._daily(5, 7), care._daily(8, 10, timing="evening")]
        self.w.create("2027-01-03", _twice_daily("A", 6), kind="temporary", instructions=schedules)
        for day, held in ((4, []), (7, ["morning"]), (8, ["evening"]), (11, [])):
            source, = self.w.regular(f"2027-01-{day:02}")
            self.assertEqual([c["timing"] for c in source["rows"][0]["checks"] if c["reasons"]], held)
        for rows, _ in self._windows(old, drugs, "DBAC"):
            self._check_overlap(rows, morning=(5, 7), evening=(8, 10))

    def test_overlap_prn_uses_each_confirmed_instruction_window(self):
        old, drugs = self._overlap_case()
        prn = prescription_line("合成薬A", 1, form="2", usage="発熱時", times=3, days=None, per_day=None,
                                timings=["morning", "evening"], drug_code="690000001")
        schedules = [care._daily(5, None), care._daily(8, None, timing="evening")]
        for rule in schedules:
            rule["value"] = dict(pattern="prn_conditional", condition="発熱時", calendar_days=3)
        self.w.create("2027-01-03", [prn], kind="temporary", instructions=schedules)
        for day, held in ((4, []), (7, ["morning"]), (8, ["evening"]), (11, [])):
            source, = self.w.regular(f"2027-01-{day:02}")
            self.assertEqual([c["timing"] for c in source["rows"][0]["checks"] if c["reasons"]], held)
        for rows, _ in self._windows(old, drugs, "DBAC"):
            self._check_overlap(rows, morning=(5, 7), evening=(8, 10))

    def test_overlap_calendar_days_limit_only_the_morning_before_the_line_end(self):
        old, drugs = self._overlap_case()
        extra = dict(_twice_daily("A", 6)[0], started_on="2027-01-05", ended_on="2027-01-10")
        morning = care._daily(5, None)
        morning["value"]["calendar_days"] = 3
        self.w.create("2027-01-03", [extra], kind="temporary", instructions=[morning, care._daily(8, 10, timing="evening")])
        for day, held in ((7, "morning"), (8, "evening"), (10, "evening"), (11, None)):
            source, = self.w.regular(f"2027-01-{day:02}")
            checks = source["rows"][0]["checks"]
            self.assertEqual([c["timing"] for c in checks if "relation_missing" in c["reasons"]], [held] if held else [])
        for rows, _ in self._windows(old, drugs, "DBAC"):
            self._check_overlap(rows, morning=(5, 7), evening=(8, 10))

    def test_overlap_confirmed_slot_periods_do_not_expand_for_the_same_dose_or_frequency(self):
        for field, single in (("quantity", "2"), ("quantity", ""), ("equivalent", ""), ("per_day", "")):
            with self.subTest(field=field, single=single):
                old, drugs = self._overlap_case()
                extra = _drug("A", 4, amount="4", single=single, slots=("morning", "evening"), days=6,
                              started_on="2027-01-05", ended_on="2027-01-10")
                schedules = [care._daily(5, 7, position=5), care._daily(8, 10, position=5, timing="evening")]
                if field in ("quantity", "equivalent"):
                    schedules = [care._quantity(schedules[0], "2"),
                                 care._quantity(schedules[1], "4/2" if field == "equivalent" else "2")]
                    if field == "equivalent":
                        schedules[1]["targets"] = [{"scope": "rp", "number": 4}]
                else:
                    for rule in schedules:
                        rule["value"]["per_day"] = 1
                for rows, _ in self._windows(old, drugs + [extra], "DBACX", instructions=schedules):
                    self._check_overlap(rows, morning=(5, 7), evening=(8, 10))

    def test_overlap_unlinked_other_source_preserves_the_pack_and_its_start(self):
        for kind, explicit in product(("regular", "temporary"), (False, True)):
            with self.subTest(kind=kind, explicit=explicit):
                old, drugs = self._overlap_case()
                extra = _drug("A", amount="2", days=3, started_on="2027-01-05", ended_on="2027-01-07")
                changes = [_item(start="2027-01-05", ends_on="2027-01-07")] if explicit else []
                self.w.create("2027-01-05", [extra], kind=kind, institution="合成別院", changes=changes)
                for rows, matches in self._windows(old, drugs, "DBAC"):
                    self.assertEqual(matches[2]["reasons"], [])
                    for row in rows.values():
                        self.assertEqual(row["period"]["next_start"], "2027-01-01")
                        for timing in ("morning", "evening"):
                            self.assertEqual(_pack(row, timing), _january_hold())

    def test_overlap_other_source_can_still_name_the_previous_line(self):
        old, drugs = self._overlap_case()
        bridge = _item("add", role="bridge", previous=_ref(old), start="2027-01-05", ends_on="2027-01-07")
        self.w.create("2027-01-03", [_drug("A", slots=("evening",))], kind="temporary",
                      institution="合成別院", changes=[bridge])
        for rows, matches in self._windows(old, drugs, "DBAC"):
            self.assertIn("bridge_overlap", matches[2]["reasons"])
            self._check_overlap(rows, morning=(5, 7), evening=(5, 7), reason="bridge_overlap")

    def test_overlap_same_day_other_source_checks_changed_rows_and_incomparable_codes(self):
        for saved, uncertain, explicit in product((False, True), repeat=3):
            with self.subTest(saved=saved, uncertain=uncertain, explicit=explicit):
                old, drugs = self._overlap_case()
                current = self.w.saved_course(self.w.create("2027-01-01", drugs)) if saved else self.draft(drugs)
                initial = self.read(old, current, "DBAC")
                self.assertEqual(_rows(initial)["A"]["period"]["next_start"], "2027-01-01")
                extra = _drug("A", days=3, started_on="2027-01-05", ended_on="2027-01-07")
                if uncertain:
                    extra.update(code_system="yj", drug_code="9990000F1001", drug_name="合成薬Ａ")
                changes = [_item(start="2027-01-05", ends_on="2027-01-07")] if explicit else []
                peer = self.w.create(old["issued_on"], [extra], kind="temporary", institution="合成別院", changes=changes)
                source, = self.w.regular(old["issued_on"])
                paper, = source["fill_basis"]["same_day"]
                self.assertEqual((paper["overlap"], paper["uncertain"]), ([], [1]) if uncertain else ([1], []))
                rows = _rows(self.read(old, current, "DBAC"))
                self._check_overlap(rows, morning=(5, 7), reason="same_day")
                self.assertEqual(rows["A"]["source"]["prescription_id"], old["prescription_id"])
                self.assertTrue(any(f["reference"]["prescription_id"] == peer["prescription_id"]
                                    for f in rows["A"]["evidence"] if "same_day" in f["reasons"]))
                with self.assertRaisesRegex(Conflict, "version_conflict"):
                    self.read(old, current, "DBAC", revision=initial["revision"])

    def test_overlap_same_day_order_checks_only_its_effective_slots_and_products(self):
        old, drugs = self._overlap_case()
        extra = _twice_daily("A", 28)[0]
        other = dict(_drug("Z", 2), drug_name="合成薬Ｄ")
        changes = [_item(start="2027-01-05", ends_on="2027-01-12", first_timing="evening"),
                   _item("stop", previous={"position": 1}, start="2027-01-08", timings=["morning"])]
        self.w.create("2027-01-01", [extra, other], kind="temporary", institution="合成別院", changes=changes)
        for rows, _ in self._windows(old, drugs, "DBAC"):
            self._check_overlap(rows, morning=(6, 7), evening=(5, 12), reason="same_day")

    def test_overlap_frequency_change_keeps_the_regular_course_before_and_after(self):
        schedules = ({"pattern": "every_other_day"}, {"pattern": "weekdays", "weekdays": ["tue", "thu"]},
                     {"pattern": "specific_dates", "dates": ["2027-01-05", "2027-01-07"]})
        for value, basis in product(schedules, ("continue", "dated", "previous")):
            with self.subTest(pattern=value["pattern"], basis=basis):
                old, drugs = self._overlap_case()
                drugs.extend([_drug("A", 4, amount="2", days=3, started_on="2027-01-10", ended_on="2027-01-12"),
                              _drug("A", 5, amount="3", days=2, started_on="2027-01-02", ended_on="2027-01-03"),
                              _drug("A", 6, amount="4", days=1, started_on="2027-01-06", ended_on="2027-01-06")])
                order = _item(position=3, role="continue", start="2027-01-01", ends_on="2027-01-28")
                if basis == "dated":
                    for line in drugs[2:4]:
                        line.update(started_on="2027-01-01", ended_on="2027-01-28")
                rule = dict(care._daily(5, 7, position=3), value=value)
                if basis == "dated" and value["pattern"] == "specific_dates":
                    rule = dict(care._daily(None, None, position=3), value=value)
                changes = [] if basis == "previous" else [order]
                for rows, matches in self._windows(old, drugs, "DBACXYZ", changes=changes, instructions=[rule]):
                    self._check_overlap(rows, morning=(2, 3, 5, 7, 10, 12))
                    self.assertIn("relation_missing", matches[2]["reasons"])
                    # 6日は変更の範囲内だが非服用日。別の行と重なるのは変更の前後だけ。
                    self.assertEqual({f["reference"]["position"] for f in rows["A"]["evidence"]
                                      if f["kind"] == "prescription"}, {5, 6})
                source, = self.w.regular("2027-01-11")
                for n in (3, 5):
                    self.assertIn("relation_missing", source["rows"][n - 1]["checks"][0]["reasons"])

    def _check_specific_week(self, dates, extra_day):
        rules = _specific_week("2027-01-05", "2027-01-11", dates, position=3)
        for rule, extra in product(rules, (None, extra_day)):
            with self.subTest(rule=rule, extra=extra):
                old, drugs = self._overlap_case()
                if extra:
                    drugs.append(_drug("A", 4, amount="2", days=1, started_on=extra, ended_on=extra))
                for rows, matches in self._windows(old, drugs, "DBACX" if extra else "DBAC", instructions=[rule]):
                    self.assertNotIn("relation_missing", matches[2]["reasons"])
                    self.assertNotIn("relation_missing", rows["A"]["period"]["reasons"])
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), _january_hold(5, 11))
                        self.assertEqual(_pack(rows[key], "evening"), _january_hold())

    def test_specific_dates_keep_the_entire_calendar_window_after_the_last_dose(self):
        self._check_specific_week(["2027-01-05", "2027-01-07"], "2027-01-09")

    def test_specific_dates_hold_the_shared_pack_before_the_first_dose_without_counting_a_dose(self):
        self._check_specific_week(["2027-01-07", "2027-01-09"], "2027-01-06")

    def test_temporary_order_checks_the_matched_current_dose_days(self):
        for sibling, day in product((False, True), (6, 7)):
            with self.subTest(sibling=sibling, day=day):
                old, drugs = self._overlap_case()
                date = f"2027-01-{day:02}"
                extra = _drug("A", 4 if sibling else 1, amount="2", days=1, started_on=date, ended_on=date)
                order = _item(position=5 if sibling else 1, role="temporary", start=date, ends_on=date)
                if sibling:
                    drugs.append(extra)
                else:
                    self.w.create("2027-01-03", [extra], kind="temporary", changes=[order])
                rule = care._schedule(5, 11, dates=[7, 9], position=3)
                for rows, matches in self._windows(old, drugs, "DBACX" if sibling else "DBAC",
                                                   instructions=[rule], changes=[order] if sibling else []):
                    overlap = day == 7
                    self.assertEqual("relation_missing" in matches[2]["reasons"], overlap)
                    self.assertEqual(matches[2]["source"], None if overlap else dict(_ref(old), stored_position=1))
                    self.assertEqual("relation_missing" in rows["A"]["period"]["reasons"], overlap)
                    conflicts = [f for f in rows["A"]["evidence"] if "relation_missing" in f["reasons"]]
                    self.assertEqual([(f["timing"], f["starts_on"], f["ends_on"]) for f in conflicts],
                                     [("morning", date, date)] if overlap else [])
                    if not overlap:
                        self.assertEqual(rows["A"]["source"], matches[2]["source"])
                        self.assertEqual(_pack(rows["B"]), _january_hold(5, 11))
                    self.assertEqual(_pack(rows["B"], "evening"), _january_hold())

    def test_current_dose_days_preserve_an_earlier_overlap_when_the_previous_period_is_unconfirmed(self):
        self.patient = self.w.pid
        old = self.w.create("2026-12-18", [_drug("A", days=14, started_on="2026-12-18")])
        day = "2026-12-25"
        extra = self.w.create(day, [_drug("A", days=1, started_on=day)], kind="temporary")
        rule = care._schedule(5, 11, dates=[7, 9])
        for rows, _ in self._windows(old, [_drug("A")], "A", instructions=[rule]):
            prior, = [f for f in rows["A"]["evidence"] if "relation_missing" in f["reasons"]]
            self.assertEqual(prior["reference"], _ref(extra))
            self.assertEqual((prior["starts_on"], prior["ends_on"]), (day, day))

    def test_previous_temporary_sibling_uses_current_dose_days_but_a_regular_duplicate_still_needs_review(self):
        for day, role, linked in ((6, "temporary", False), (7, "temporary", False), (6, "continue", False),
                                  (6, "temporary", True), (7, "temporary", True)):
            with self.subTest(day=day, role=role, linked=linked):
                self.patient = self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                when = f"2027-01-{day:02}"
                regular = _drug("A", days=14, started_on="2026-12-18", ended_on="2026-12-31")
                extra = _drug("A", 2, amount="2", days=1, started_on=when, ended_on=when)
                order = _item(position=2, role=role, start=when, ends_on=when)
                if linked:
                    earlier = self.w.create("2026-12-01", [_drug("A", days=1, started_on=when, ended_on=when)],
                                            kind="temporary", institution="合成別院")
                    order.update(relation="add", previous=_ref(earlier))
                rx = self.w.create("2026-12-18", [regular, extra], changes=[order], prep_groups=[_group(1, 1)])
                old = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                                     registry=kit.REGISTRY, actor=self.actor)
                rule = care._schedule(5, 11, dates=[7, 9])
                for rows, matches in self._windows(old, [_drug("A")], "A", instructions=[rule]):
                    overlap = day == 7 or role == "continue"
                    self.assertEqual(matches[0]["source"], None if overlap else dict(_ref(old), stored_position=1))
                    self.assertEqual("relation_missing" in matches[0]["reasons"], overlap)
                    facts = [f for f in rows["A"]["evidence"] if "relation_missing" in f["reasons"]]
                    self.assertEqual([(f["starts_on"], f["ends_on"]) for f in facts], [(when, when)] if overlap else [])
                    if not overlap:
                        self.assertEqual(rows["A"]["source"], matches[0]["source"])
                        self.assertEqual(_pack(rows["A"]), _january_hold(5, 11))

    def test_previous_specific_dates_use_the_calendar_window_for_the_next_regular_course(self):
        for rule in _specific_week("2026-12-25", "2026-12-31", ["2026-12-25", "2026-12-27"]):
            with self.subTest(rule=rule):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("A", 14), prep_groups=[_group(1, 1)], instructions=[rule])
                for rows, _ in self._windows(old, _twice_daily("A", 28), "A"):
                    period = rows["A"]["period"]
                    self.assertEqual({p["timing"]: (p["starts_on"], p["ends_on"]) for p in period["previous"]},
                                     {"morning": ("2026-12-25", "2026-12-31"), "evening": ("2026-12-18", "2026-12-31")})
                    self.assertIsNone(period["next_start"])
                    for timing in ("morning", "evening"):
                        self.assertEqual(_pack(rows["A"], timing), _january_hold())

    def test_overlap_normal_course_uses_the_confirmed_end_instead_of_the_issue_day(self):
        old = self.previous([_drug("A", days=17)], prep_groups=[_group(1, 1)])
        drugs = [_drug("A", days=14), _drug("A", 2, days=3, amount="2", started_on="2027-01-01"),
                 _drug("A", 3, days=3, amount="3", started_on="2027-01-18")]
        rule = dict(care._daily(5, 7), value={"pattern": "every_other_day"})
        for rows, matches in self._windows(old, drugs, "AXY", instructions=[rule]):
            self.assertNotIn("relation_missing", matches[0]["reasons"])
            self.assertNotIn("relation_missing", rows["A"]["period"]["reasons"])
            self.assertEqual(_pack(rows["A"]), [("2027-01-04", "2027-01-04", True),
                                               ("2027-01-05", "2027-01-07", False),
                                               ("2027-01-08", "2027-01-17", True)])

    def test_overlap_short_dose_change_does_not_truncate_the_regular_morning(self):
        change = care._quantity(care._daily(5, 7, position=3), "2")
        dose = change["value"]["quantity"]
        for value in (change["value"], {"pattern": "daily", "per_day": 2},
                      {"pattern": "every_other_day", "quantity": dose},
                      {"pattern": "titration", "steps": [{"quantity": dose, "days": 1},
                                                          {"quantity": dict(dose, amount="3"), "days": 2}]},
                      {"pattern": "specific_dates", "dates": ["2027-01-05", "2027-01-07"], "quantity": dose}):
            with self.subTest(pattern=value["pattern"], per_day=value.get("per_day")):
                old, drugs = self._overlap_case()
                extra = _drug("A", 4, amount="2", days=3, started_on="2027-01-10", ended_on="2027-01-12")
                for rows, matches in self._windows(old, drugs + [extra], "DBACX", instructions=[dict(change, value=value)]):
                    self._check_overlap(rows, morning=(5, 7, 10, 12))
                    self.assertIn("relation_missing", matches[2]["reasons"])
                    holds = [p["reasons"] for p in rows["A"]["packing"] if not p["eligible"]]
                    self.assertEqual(holds, [["schedule_changed"], ["relation_missing"]])
                source, = self.w.regular("2027-01-11")
                for n in (3, 5):
                    self.assertIn("relation_missing", source["rows"][n - 1]["checks"][0]["reasons"])

    def test_overlap_current_dates_without_a_dose_change_preserve_the_gap(self):
        old, drugs = self._overlap_case()
        extra = _drug("A", 4, amount="2", days=2)
        dates = care._quantity(care._schedule(5, 10, dates=[5, 10], position=5), "2")
        for rows, _ in self._windows(old, drugs + [extra], "DBACX", instructions=[dates]):
            self._check_overlap(rows, morning=(5, 5, 10, 10))

    def test_overlap_renewed_morning_survives_an_expired_evening_on_the_same_line(self):
        day, start = "2027-01-01", "2026-12-18"
        for role, end in product(("temporary", "bridge"), (None, "2026-12-31")):
            with self.subTest(role=role, end=end):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                drugs = [_drug(key, n) for n, key in enumerate("ABD", 1)]
                extra = _drug("A", 4, slots=("morning", "evening"), amount="4")
                changes = [_item(position=4, role="continue", start=start, timings=["morning"]),
                           _item(position=4, role=role, start=start, ends_on="2026-12-20", timings=["evening"])]
                groups = [_group(1, 1, 2), _group(2, 3)]
                old = self.previous([dict(line, days=14, ended_on=end) for line in drugs + [extra]],
                                    prep_groups=groups + [_group(3, 4)], changes=changes)
                for params in ({}, {"issued_on": day}):
                    source, = self.w.regular(day, **params)
                    self.assertEqual(source["positions"], [2, 3])
                    for n in (1, 4):
                        self.assertIn("relation_missing", source["rows"][n - 1]["checks"][0]["reasons"])
                    self.assertEqual(source["rows"][3]["checks"][1]["reasons"], [role])
                    request = _copy(self.w, source, day, [dict(line, one_pack=True) for line in drugs],
                                    positions=[1, 2, 3], prep_groups=groups)
                    request["values"]["regular_copy"].update(params)
                    with self.assertRaises(InvalidFields) as caught:
                        self.w.write("prescription.preview", request)
                    self.assertEqual(caught.exception.fields, ["regular_copy.positions"])
                for rows, matches in self._windows(old, drugs, "ABD"):
                    self.assertIn("relation_missing", matches[0]["reasons"])
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), _january_hold(1, 28))
                    self.assertEqual(_pack(rows["D"]), _january_hold())

    def test_overlap_evening_temporary_does_not_clear_a_previous_morning_duplicate(self):
        before = [dict(line, ended_on="2026-12-31") for line in _twice_daily("ABD", 14)]
        before.append(_drug("A", 4, slots=("morning", "evening"), amount="4", days=14, ended_on="2026-12-31"))
        old = self.previous(before, prep_groups=[_group(1, 1, 2), _group(2, 3), _group(3, 4)])
        extra = _drug("A", slots=("evening",), days=3)
        self.w.create("2027-01-02", [extra], kind="temporary",
                      changes=[_item(start="2027-01-05", ends_on="2027-01-07")])
        for rows, _ in self._windows(old, _twice_daily("ABD", 28), "ABD"):
            for key in "AB":
                self.assertEqual(_pack(rows[key]), _january_hold(1, 28))
            self.assertEqual(_pack(rows["A"], "evening"), [
                ("2027-01-01", "2027-01-04", False), ("2027-01-05", "2027-01-07", False),
                ("2027-01-08", "2027-01-28", False)])
            self.assertTrue(all("relation_missing" in p["reasons"] for p in rows["A"]["packing"]))
            self.assertEqual([p["timing"] for p in rows["A"]["packing"] if "intervening_change" in p["reasons"]],
                             ["evening"])
            self.assertEqual(_pack(rows["B"], "evening"), _january_hold(1, 28))
            for slot in ("morning", "evening"):
                self.assertEqual(_pack(rows["D"], slot), [("2027-01-01", "2027-01-28", True)])

    def test_overlap_temporary_course_keeps_gaps_between_ranges_and_specific_doses(self):
        dates = care._schedule(5, 10, dates=[5, 10])
        for schedules, days, bounds, bridge in (
            ([care._daily(5, 7), care._daily(10, 12)], 6, (5, 7, 10, 12), False),
            ([dates], 2, (5, 5, 10, 10), False), ([dates], 2, (5, 5, 10, 10), True),
        ):
            with self.subTest(bounds=bounds, bridge=bridge):
                old, drugs = self._overlap_case()
                changes = [_item(role="bridge", start="2027-01-02")] if bridge else []
                self.w.create("2027-01-02", [_drug("A", days=days)], kind="temporary",
                              instructions=schedules, changes=changes)
                for day in range(2, 14):
                    source, = self.w.regular(f"2027-01-{day:02}")
                    blocked = 5 <= day <= bounds[1] or 10 <= day <= bounds[3]
                    self.assertEqual(1 in source["positions"], not blocked, day)
                for rows, _ in self._windows(old, drugs, "DBAC"):
                    self._check_overlap(rows, morning=bounds, evening=bounds if bridge else None,
                                        reason="bridge_overlap" if bridge else "relation_missing")

    def test_overlap_confirmed_dose_days_limit_temporary_and_bridge_warnings(self):
        for value, end in (({"pattern": "every_other_day"}, 7), ({"pattern": "weekdays", "weekdays": ["tue"]}, 12)):
            for role in (None, "temporary", "bridge"):
                with self.subTest(pattern=value["pattern"], role=role):
                    old, drugs = self._overlap_case()
                    rule = dict(care._daily(5, end), value=value)
                    changes = [_item(role=role, start="2027-01-02")] if role else []
                    self.w.create("2027-01-02", [_drug("A", days=2)], kind="temporary", instructions=[rule], changes=changes)
                    self.assertIn(1, self.w.regular("2027-01-06")[0]["positions"])
                    self.assertNotIn(1, self.w.regular("2027-01-06", through="2027-01-13")[0]["positions"])
                    for day in (5, end):
                        self.assertNotIn(1, self.w.regular(f"2027-01-{day:02}")[0]["positions"])
                    bounds = (5, 5, end, end)
                    for rows, _ in self._windows(old, drugs, "DBAC"):
                        self._check_overlap(rows, morning=bounds, evening=bounds if role == "bridge" else None,
                                            reason="bridge_overlap" if role == "bridge" else "relation_missing")

    def test_temporary_calendar_week_counts_back_from_the_instruction_end_not_the_line_start(self):
        cases = (({"pattern": "every_other_day", "dose_days": 4}, (5, 5, 7, 7, 9, 9, 11, 11)),
                 ({"pattern": "weekdays", "weekdays": ["mon"], "dose_days": 1}, (11, 11)),
                 ({"pattern": "daily", "dose_days": 7}, (5, 11)))
        for sibling, (value, held) in product((False, True), cases):
            with self.subTest(sibling=sibling, pattern=value["pattern"]):
                old, drugs = self._overlap_case()
                extra = _drug("A", 4 if sibling else 1, amount="2", days=8,
                              started_on="2027-01-04", ended_on="2027-01-11")
                rule = dict(care._daily(None, 11, position=5 if sibling else 1), value=dict(value, calendar_days=7))
                if sibling:
                    drugs.append(extra)
                    order = _item(position=5, start="2027-01-04", ends_on="2027-01-11")
                    fields = {"instructions": [rule], "changes": [order]}
                else:
                    self.w.create("2027-01-03", [extra], kind="temporary", instructions=[rule])
                    fields = {}
                for rows, matches in self._windows(old, drugs, "DBACX" if sibling else "DBAC", **fields):
                    self.assertIn("relation_missing", matches[2]["reasons"])
                    self._check_overlap(rows, morning=held)

    def test_impossible_weekdays_cannot_exclude_an_overlap_after_completing_either_boundary(self):
        for start, end, weekday, doses in ((None, 11, "tue", 1), (5, None, "mon", 1), (None, 11, "wed", 2)):
            with self.subTest(start=start, end=end, weekday=weekday, doses=doses):
                old, drugs = self._overlap_case()
                extra = _drug("A", days=7, started_on="2027-01-05", ended_on="2027-01-11")
                value = {"pattern": "weekdays", "weekdays": [weekday], "calendar_days": 6, "dose_days": doses}
                explicit = dict(care._daily(start or 6, end or 10), value=value)
                with self.assertRaises(InvalidFields) as caught:
                    self.draft([extra], day="2027-01-03", kind="temporary", instructions=[explicit])
                field = "weekdays" if doses == 1 else "dose_days"
                self.assertEqual(caught.exception.fields, [f"instructions.1.{field}"])
                rule = dict(care._daily(start, end), value=value)
                self.w.create("2027-01-03", [extra], kind="temporary", instructions=[rule])
                for rows, matches in self._windows(old, drugs, "DBAC"):
                    self.assertIn("relation_missing", matches[2]["reasons"])
                    self._check_overlap(rows, morning=(5, 11))

    def test_unknown_start_still_checks_weekdays_against_the_declared_calendar_window(self):
        for first, weekday, doses, held in ((6, "tue", 1, (6, 11)), (5, "tue", 1, (5, 11)),
                                             (6, "wed", 2, (6, 11)), (6, "wed", 1, (6, 6))):
            with self.subTest(first=first, weekday=weekday, doses=doses):
                old, drugs = self._overlap_case()
                start = f"2027-01-{first:02}"
                extra = _drug("A", days=12 - first, started_on=start, ended_on="2027-01-11")
                value = {"pattern": "weekdays", "start_basis": "unknown", "weekdays": [weekday],
                         "calendar_days": 6, "dose_days": doses}
                self.w.create(start, [extra], kind="temporary", instructions=[dict(care._daily(None, 11), value=value)])
                for rows, matches in self._windows(old, drugs, "DBAC"):
                    self.assertIn("relation_missing", matches[2]["reasons"])
                    self._check_overlap(rows, morning=held)

    def test_impossible_weekdays_cannot_shorten_a_shared_regular_pack(self):
        held = [("2027-01-05", "2027-01-11", False)]
        valid = [("2027-01-05", "2027-01-05", True), ("2027-01-06", "2027-01-11", False)]
        for start, end, weekday, doses, expected in ((None, 11, "tue", 1, held), (5, None, "mon", 1, held),
                                                    (None, 11, "wed", 2, held), (None, 11, "wed", 1, valid)):
            with self.subTest(start=start, end=end, weekday=weekday, doses=doses):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("AB", 14), start="2026-12-22", prep_groups=[_group(1, 1, 2)])
                value = {"pattern": "weekdays", "weekdays": [weekday], "calendar_days": 6, "dose_days": doses}
                rule = care._quantity(dict(care._daily(start, end), value=value), "2")
                for rows, _ in self._windows(old, _twice_daily("AB", 7), "AB", instructions=[rule]):
                    self.assertIsNone(rows["A"]["period"]["next_start"])
                    self.assertEqual(rows["B"]["period"]["next_start"], "2027-01-05")
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), expected)
                        self.assertEqual(_pack(rows[key], "evening"), [("2027-01-05", "2027-01-11", True)])

    def test_overlap_structured_interval_requires_a_confirmed_first_day(self):
        for step, confirmed in ((2, True), (3, True), (19, True), (2, False)):
            with self.subTest(step=step, confirmed=confirmed):
                old, drugs = self._overlap_case()
                end = 5 + step
                extra = _drug("A", days=2, interval_days=step, started_on="2027-01-05", ended_on=f"2027-01-{end:02}")
                rx = self.w.create("2027-01-03", [extra], kind="temporary")
                if confirmed:
                    prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                                  registry=kit.REGISTRY, actor=self.actor)
                for day in sorted({5, 6, end - 1, end}):
                    source, = self.w.regular(f"2027-01-{day:02}")
                    self.assertEqual(1 in source["positions"], confirmed and 5 < day < end)
                through, = self.w.regular("2027-01-06", through="2027-01-27")
                self.assertNotIn(1, through["positions"])
                for rows, _ in self._windows(old, drugs, "DBAC"):
                    self._check_overlap(rows, morning=(5, 5, end, end) if confirmed else (5, end))

    def test_correction_preview_uses_the_interval_only_if_saving_keeps_confirmation(self):
        old, drugs = self._overlap_case()
        for line in drugs:
            line.update(started_on="2027-01-01", ended_on="2027-01-28", interval_days=None)
        drugs.append(_drug("A", 4, amount="2", days=2, interval_days=2, started_on="2027-01-05", ended_on="2027-01-07"))
        rx = self.w.create("2027-01-01", drugs)
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                           registry=kit.REGISTRY, actor=self.actor)
        confirmed_at = rx["period_confirmed_at"]

        def check(current, retained):
            day = {"on": "2027-01-06"}
            refs = (review.regular_references(self.db, self.patient, current, **day) if "version" in current
                    else review.preview_references(self.db, current, day))
            self.assertEqual("relation_missing" in refs["matches"][2]["reasons"], not retained)
            rows = _rows(self.read(old, current, "DBACX", refs=refs))
            for key in "AB":
                self.assertEqual(_pack(rows[key]), _january_hold(5, 5, 7, 7) if retained else _january_hold(5, 8))
                self.assertEqual(_pack(rows[key], "evening"), _january_hold())

        check(rx, True)
        drugs[-1].update(interval_days=3, ended_on="2027-01-08")
        correction = {"lines": drugs, "prep_groups": [], "mixes": []}
        for fields, retained in (({"note": "合成メモ"}, True), (correction, False)):
            draft = prescriptions.draft(self.db, fields, prescription_id=rx["prescription_id"],
                                        expected_version=rx["version"])
            check(draft, retained)
            rx = self.w.update(rx, **fields)
            self.assertEqual(rx["period_confirmed_at"], confirmed_at if retained else None)
            check(rx, retained)

    def test_overlap_direct_addition_uses_the_extra_dose_days_and_stop(self):
        for stopped, pending in ((False, False), (True, False), (False, True)):
            with self.subTest(stopped=stopped, pending=pending):
                old, drugs = self._overlap_case()
                addition = _item("add", previous=_ref(old), start="2027-01-05", ends_on="2027-01-07")
                if stopped or pending:
                    addition["timings"] = ["morning"]
                if pending:
                    addition.update(confirmation="pending", evidence="unknown", pending_reason="evidence")
                changes = [addition]
                if stopped:
                    changes.append(_item("stop", previous={"position": 1}, start="2027-01-06", timings=["morning"]))
                rule = dict(care._daily(5, 7), value={"pattern": "every_other_day"})
                rx = self.w.create("2027-01-03", [_drug("A", days=2)], kind="temporary",
                                   changes=changes, instructions=[rule])
                event = self.w.detail(rx, "2027-01-07")["events"][0]
                self.assertEqual(event["timings"]["morning"]["applies"],
                                 "review" if pending else "before" if stopped else "both")
                for rows, matches in self._windows(old, drugs, "DBAC"):
                    self.assertIn("intervening_change", matches[2]["reasons"])
                    if pending:
                        self.assertIn("pending", rows["A"]["period"]["reasons"])
                        self.assertEqual(_pack(rows["B"]), _january_hold(5, 28))
                    else:
                        self._check_overlap(rows, morning=(5, 5) if stopped else (5, 5, 7, 7),
                                            reason="intervening_change")

    def test_overlap_addition_stopped_before_its_first_dose_keeps_only_the_history(self):
        old, drugs = self._overlap_case()
        changes = [_item("add", previous=_ref(old), start="2027-01-06", ends_on="2027-01-07", timings=["morning"]),
                   _item("stop", previous={"position": 1}, start="2027-01-07")]
        rule = dict(care._daily(5, 7), value={"pattern": "every_other_day"})
        self.w.create("2027-01-03", [_drug("A", days=2)], kind="temporary", changes=changes, instructions=[rule])
        for rows, matches in self._windows(old, drugs, "DBAC"):
            self.assertIn("intervening_change", matches[2]["reasons"])
            self._check_overlap(rows, reason="intervening_change")
            fact, = [f for f in rows["A"]["evidence"] if f["kind"] == "medication_change"]
            self.assertFalse(fact["packing"])

    def test_overlap_confirmed_dose_days_cover_all_weeks_despite_an_unrelated_unknown_end(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14), _drug("D", 3, days=14, interval_days=2)],
                            prep_groups=[_group(1, 1, 2), _group(2, 3)])
        rule = dict(care._daily(5, None), value={"pattern": "weekdays", "weekdays": ["tue"]})
        self.w.create("2027-01-02", [_drug("A", days=4)], kind="temporary", instructions=[rule])
        drugs = [_drug("A"), _drug("B", 2), _drug("D", 3, interval_days=2)]
        for rows, _ in self._windows(old, drugs, "ABD"):
            self.assertIsNone(rows["D"]["period"]["next_start"])
            for key in "AB":
                self.assertEqual(_pack(rows[key]), _january_hold(5, 5, 12, 12, 19, 19, 26, 26))

    def test_overlap_confirmed_dose_days_do_not_anchor_an_unknown_alternation_at_issue(self):
        for days in ({}, {"calendar_days": 3, "dose_days": 2}):
            with self.subTest(days=days):
                old, drugs = self._overlap_case()
                rule = dict(care._daily(None, 7), value={"pattern": "every_other_day", "start_basis": "unknown", **days})
                self.w.create("2027-01-05", [_drug("A", days=2)], kind="temporary", instructions=[rule])
                self.assertNotIn(1, self.w.regular("2027-01-06")[0]["positions"])
                for rows, _ in self._windows(old, drugs, "DBAC"):
                    self._check_overlap(rows, morning=(5, 7))

    def test_overlap_schedules_and_stop_limit_the_same_current_or_temporary_course(self):
        for current in (False, True):
            with self.subTest(current=current):
                old, drugs = self._overlap_case()
                n = 5 if current else 1
                extra = _drug("A", 4 if current else 1, amount="4", days=6, slots=("morning", "evening"))
                schedules = [care._daily(5, 7, position=n), care._daily(8, 10, position=n, timing="evening")]
                changes = [_item(position=n, role="continue", start="2027-01-02"),
                           _item("stop", previous={"position": n}, start="2027-01-10", timings=["evening"])]
                fields = {"changes": changes, "instructions": schedules}
                if current:
                    drugs.append(extra)
                else:
                    self.w.create("2027-01-02", [extra], kind="temporary", **fields)
                for rows, _ in self._windows(old, drugs, "DBACX" if current else "DBAC", **(fields if current else {})):
                    self._check_overlap(rows, morning=(5, 7), evening=(8, 9))

    def test_overlap_evening_conflict_cannot_hide_a_mismatched_source(self):
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                old, drugs = self._overlap_case()
                changes = [_item(kind, previous=_ref(old), start="2027-01-05", timings=["evening"])
                           for kind in ("stop", "hold")]
                if mismatch:
                    earlier = self.w.create("2026-12-01", _twice_daily("A", 14))
                    changes.append(_item(role="continue", previous=_ref(earlier), position=3, start="2027-01-01"))
                for rows, matches in self._windows(old, drugs, "DBAC", changes=changes):
                    self.assertIn("conflict", matches[2]["reasons"])
                    if mismatch:
                        self.assertIsNone(rows["A"]["source"])
                        self.assertTrue(all(not p["source"] for p in rows["A"]["packing"]))
                        self.assertFalse(any(p["eligible"] for key in "AB" for p in rows[key]["packing"]))
                        self.assertIsNone(rows["C"]["period"]["next_start"])
                        self.assertTrue(all(p["eligible"] for key in "CD" for p in rows[key]["packing"]))
                    else:
                        self._check_overlap(rows, evening=(5, 28), reason="conflict")
                        self.assertEqual(rows["A"]["packing"][0]["source"], dict(_ref(old), stored_position=1))

    def test_sibling_overlaps_only_its_active_doses_or_bridge_dates(self):
        boundary = {"first_timing": "evening", "last_timing": "morning"}
        pending = {"confirmation": "pending", "pending_reason": "evidence"}
        for role, fields, morning, evening in (
            ("temporary", {}, (5, 7), None), ("bridge", {}, (5, 7), (5, 7)),
            ("temporary", boundary, (6, 7), (5, 6)), ("bridge", boundary, (5, 7), (5, 7)),
            ("continue", pending, (5, 7), None),
        ):
            with self.subTest(role=role, fields=fields):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("ABD", 14), prep_groups=[_group(1, 1, 2), _group(2, 3)])
                extra = _item(role=role, position=4, start="2027-01-05", ends_on="2027-01-07", **fields)
                slots = ("morning", "evening") if "first_timing" in fields else ("morning",)
                drugs = _twice_daily("DBA", 28) + [_drug("A", 4, amount=str(2 * len(slots)), slots=slots, days=3)]
                for rows, matches in self._windows(old, drugs, "DBAX", changes=[extra]):
                    if role == "continue":
                        self.assertIn("pending", rows["A"]["period"]["reasons"])
                    else:
                        reason = "bridge_overlap" if role == "bridge" else "relation_missing"
                        self.assertIn(reason, matches[2]["reasons"])
                        self.assertIn(reason, rows["A"]["period"]["reasons"])
                    self.assertIsNone(rows["A"]["period"]["next_start"])
                    self.assertTrue(rows["B"]["period"]["eligible"])
                    self.assertFalse(rows["X"]["period"]["eligible"])
                    for slot, held in (("morning", morning), ("evening", evening)):
                        for key in "AB":
                            self.assertEqual(_pack(rows[key], slot), _january_hold(*held) if held else
                                             [("2027-01-01", "2027-01-28", True)])
                        self.assertEqual(_pack(rows["D"], slot), [("2027-01-01", "2027-01-28", True)])

    def test_temporary_sibling_does_not_resolve_an_independent_overlap_in_the_previous_edition(self):
        old = self.previous([_drug("A", days=14), _drug("A", 2, amount="3", days=14), _drug("D", 3, days=14)],
                            prep_groups=[_group(1, 1), _group(2, 2), _group(3, 3)])
        drugs = [_drug("A"), _drug("D", 2), _drug("A", 3, amount="2", days=3)]
        extra = _item(position=3, start="2027-01-05", ends_on="2027-01-07")
        for rows, matches in self._windows(old, drugs, "ADX", changes=[extra]):
            self.assertEqual(matches[0]["reasons"], ["relation_missing"])
            self.assertIsNone(rows["A"]["period"]["next_start"])
            self.assertTrue(rows["A"]["packing"])
            self.assertFalse(any(p["eligible"] for p in rows["A"]["packing"]))
            self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])

    def test_unlinked_continuation_expires_after_its_last_dose_in_either_edition(self):
        for prior, limited in product((False, True), repeat=2):
            with self.subTest(prior=prior, limited=limited):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                rule = _item(role="continue", start="2026-12-18" if prior else "2027-01-01")
                if limited:
                    rule.update(ends_on="2027-01-07", last_timing="morning")
                old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1, 2)],
                                    changes=[rule] if prior else [])
                for rows, matches in self._windows(old, _twice_daily("AB", 28), "AB", changes=[] if prior else [rule]):
                    self.assertEqual("ended" in matches[0]["reasons"], limited)
                    self.assertEqual("ended" in rows["A"]["period"]["reasons"], limited)
                    self.assertEqual(rows["A"]["period"]["next_start"], None if limited else "2027-01-01")
                    self.assertTrue(rows["B"]["period"]["eligible"])
                    for key in "AB":
                        for slot, first in (("morning", 8), ("evening", 7)):
                            self.assertEqual(_pack(rows[key], slot), _january_hold(first, 28) if limited else
                                             [("2027-01-01", "2027-01-28", True)])

    def test_two_continuations_leave_only_the_gap_uncovered(self):
        old = self.previous([_drug("A", days=14)], prep_groups=[_group(1, 1)])
        rules = [_item(role="continue", start="2027-01-10"),
                 _item(role="continue", start="2027-01-01", ends_on="2027-01-07")]
        for rows, matches in self._windows(old, [_drug("A")], "A", changes=rules):
            self.assertEqual(matches[0]["reasons"], ["ended", "future"])
            self.assertEqual(_pack(rows["A"]), _january_hold(8, 9))
            self.assertIsNone(rows["A"]["period"]["next_start"])

    def test_earlier_temporary_paper_is_checked_by_course_dates_and_invalidates_only_a_real_overlap(self):
        for issued, start, days in (("2026-12-15", "2026-12-15", 24), ("2026-12-15", "2027-01-05", 3),
                                    ("2026-12-22", "2027-01-05", 3)):
            with self.subTest(issued=issued, start=start):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1, 2)])
                current = self.draft(_twice_daily("AB", 28))
                initial = self.read(old, current, "AB")
                self.w.create("2026-12-12", [_drug("A", started_on="2026-12-12", days=6)], kind="temporary")
                self.w.create("2026-12-13", [_drug("A", started_on="2027-01-29", days=3)], kind="temporary")
                self.w.create("2026-12-14", [_drug("A")])
                self.assertEqual(initial, self.read(old, current, "AB", revision=initial["revision"]))
                end = "2027-01-07" if issued == "2026-12-22" or days == 24 else None
                self.w.create(issued, [_drug("A", started_on=start, ended_on=end, days=days)], kind="temporary")
                with self.assertRaises(Conflict):
                    self.read(old, current, "AB", revision=initial["revision"])
                for refs in (None, review.preview_references(self.db, current, {"through": "2027-01-28"})):
                    result = self.read(old, current, "AB", refs=refs)
                    self.assertEqual(result["history"]["changes"], "present")
                    rows = _rows(result)
                    self.assertIn("relation_missing", rows["A"]["period"]["reasons"])
                    self.assertTrue(rows["B"]["period"]["eligible"])
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), _january_hold(5 if days == 3 else 1, 7))
                        self.assertEqual(_pack(rows[key], "evening"), [("2027-01-01", "2027-01-28", True)])

    def test_pending_evening_stop_or_hold_preserves_the_shared_morning(self):
        for relation, day in product(("stop", "hold"), ("2027-01-01", "2027-01-05")):
            with self.subTest(relation=relation, day=day):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1, 2)])
                order = _item(relation, start=day, previous=_ref(old), timings=["evening"],
                              confirmation="pending", pending_reason="evidence")
                for rows, matches in self._windows(old, _twice_daily("AB", 28), "AB", changes=[order]):
                    self.assertIn("pending", matches[0]["reasons"])
                    self.assertIsNone(rows["A"]["period"]["next_start"])
                    self.assertTrue(rows["B"]["period"]["eligible"])
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-28", True)])
                        self.assertEqual(_pack(rows[key], "evening"), _january_hold(int(day[-2:]), 28))

    def test_stop_on_the_earlier_edition_follows_the_verified_row_and_timing_after_reordering(self):
        old = self.previous(_twice_daily("ABD", 14), prep_groups=[_group(1, 1, 2), _group(2, 3)])
        first = self.w.create("2027-01-01", _twice_daily("ADB", 14))
        stop = _item("stop", start="2027-01-05", previous=_ref(first), timings=["evening"])
        fields = {"lines": _twice_daily("DAB", 28), "prep_groups": [], "mixes": [], "medication_changes": [stop]}
        for saved in (False, True):
            current = (self.w.saved_course(self.w.update(first, **fields)) if saved else
                       prescriptions.draft(self.db, fields, prescription_id=first["prescription_id"],
                                           expected_version=first["version"]))
            full = review.regular_references(self.db, self.patient, current, through="2027-01-28")
            self.assertEqual(full["matches"][1]["reasons"], ["previous_changed"])
            for refs in (None, full):
                rows = _rows(self.read(old, current, "DAB", refs=refs))
                self.assertIn("previous_changed", rows["A"]["period"]["reasons"])
                for key in "AB":
                    self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-28", True)])
                    self.assertEqual(_pack(rows[key], "evening"), _january_hold(5, 28))
                self.assertTrue(rows["D"]["period"]["eligible"])
                self.assertTrue(all(p["eligible"] for p in rows["D"]["packing"]))

    def test_stale_stop_still_blocks_confirmation_but_only_affects_packs_from_its_effective_slot(self):
        for day in (15, 29):
            with self.subTest(day=day):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1, 2)])
                start = f"2027-01-{day}"
                stop = _item("stop", previous=_ref(old), start=start, timings=["evening"])
                change = self.w.create("2026-12-26", [_drug("F", started_on="2026-12-26")], kind="temporary",
                                       changes=[stop])
                revised = self.w.update(old, note="合成の訂正")
                event, = self.w.detail(change, "2027-01-01")["events"]
                self.assertIn("previous_changed", event["issues"])
                with self.assertRaises(Conflict) as caught:
                    prescriptions.confirm_periods(self.db, change["prescription_id"], expected_version=change["version"],
                                                  registry=kit.REGISTRY, actor=self.actor)
                self.assertEqual(caught.exception.fields, ["medication_changes.1.previous"])
                for rows, matches in self._windows(revised, _twice_daily("AB", 28), "AB"):
                    self.assertEqual("previous_changed" in matches[0]["reasons"], day == 15)
                    facts = [f for f in rows["A"]["evidence"] if "previous_changed" in f["reasons"]]
                    self.assertEqual([(f["timing"], f["starts_on"]) for f in facts],
                                     [("evening", start)] if day == 15 else [])
                    self.assertEqual(rows["A"]["period"]["next_start"], None if day == 15 else "2027-01-01")
                    evening = _january_hold(15, 28) if day == 15 else _january_hold()
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), _january_hold())
                        self.assertEqual(_pack(rows[key], "evening"), evening)

    def test_stop_after_the_last_day_of_one_row_does_not_follow_the_longer_row(self):
        for target, days in product(("previous", "corrected", "current"), (14, 15)):
            with self.subTest(target=target, days=days):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1), _group(2, 2)])
                drugs = _twice_daily("BA", 28)
                drugs[1]["days"] = days
                stop = _item("stop", start="2027-01-15", timings=["evening"], previous={"position": 2})
                changes = [stop] if target == "current" else []
                if target != "current":
                    self.w.create("2026-12-26", [_drug("F")], kind="temporary", changes=[dict(stop, previous=_ref(old))])
                    if target == "corrected":
                        old = self.w.update(old, note="合成の訂正")
                    # 今回の行を伴わない複製元の照会では、開始日の候補範囲全体で中止を検査する。
                    candidate, = self.w.regular("2027-01-01", issued_on="2027-01-01", through="2027-01-28")
                    self.assertNotIn(1, candidate["positions"])
                for rows, matches in self._windows(old, drugs, "BA", changes=changes):
                    active = days == 15
                    self.assertEqual(matches[1]["source"], None if active else dict(_ref(old), stored_position=1))
                    self.assertEqual(rows["A"]["period"]["next_start"], None if active else "2027-01-01")
                    self.assertEqual(_pack(rows["A"]), [("2027-01-01", f"2027-01-{days}", True)])
                    evening = [("2027-01-01", "2027-01-14", True)]
                    if active:
                        evening.append(("2027-01-15", "2027-01-15", False))
                    self.assertEqual(_pack(rows["A"], "evening"), evening)
                    self.assertEqual(rows["B"]["period"]["next_start"], "2027-01-01")
                    for slot in ("morning", "evening"):
                        self.assertEqual(_pack(rows["B"], slot), _january_hold())

    def test_schedule_calendar_days_and_entered_end_use_the_same_inclusive_boundary(self):
        old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1, 2)])
        for end, dated in product((7, None), (False, True)):
            rule = care._quantity(care._daily(4, end), "2")
            if not end:
                rule["value"]["calendar_days"] = 4
            drugs = _twice_daily("AB", 28)
            if dated:
                drugs[0].update(started_on="2027-01-01", ended_on="2027-01-28")
            rows = _rows(self.read(old, self.draft(drugs, instructions=[rule]), "AB"))
            for key in "AB":
                self.assertEqual(_pack(rows[key]), _january_hold(4, 7))
                self.assertEqual(_pack(rows[key], "evening"), [("2027-01-01", "2027-01-28", True)])
            # 服用日数を照合しても、同じ量で毎日服用する指示だけでは保留しない。
            rule["value"] = {k: v for k, v in rule["value"].items() if k != "quantity"}
            rule["value"]["dose_days"] = 4
            stable = self.read(old, self.draft(drugs, instructions=[rule]), "AB")
            self.assertTrue(all(p["eligible"] for row in stable["rows"] for p in row["packing"]))

    def test_regular_continuation_is_superseded_even_after_the_temporary_course_ends(self):
        old = self.previous([_drug("A", days=14)], prep_groups=[_group(1, 1)])
        draft = self.draft([_drug("A")])
        initial = self.read(old, draft, "A")
        self.assertEqual(initial["rows"][0]["period"]["next_start"], "2027-01-01")
        self.assertEqual(_pack(initial["rows"][0]), [("2027-01-01", "2027-01-28", True)])
        change = _item(start="2027-01-05", ends_on="2027-01-07", previous=_ref(old), role="continue")
        self.w.create("2027-01-05", [_drug("A", amount="2", days=3)], kind="temporary", changes=[change])
        full = review.preview_references(self.db, draft, {"through": "2027-01-28"})
        self.assertIn("superseded", full["matches"][0]["reasons"])
        with self.assertRaises(Conflict):
            self.read(old, draft, "A", revision=initial["revision"])
        for refs in (None, full):
            row, = self.read(old, draft, "A", refs=refs)["rows"]
            self.assertIn("superseded", row["period"]["reasons"])
            self.assertIsNone(row["period"]["next_start"])
            self.assertEqual(_pack(row), [("2027-01-01", "2027-01-04", True), ("2027-01-05", "2027-01-28", False)])

    def test_regular_pending_sibling_blocks_only_the_overlapping_product_and_timing(self):
        old = self.previous([_drug("A", days=14), _drug("A", 2, slots=("evening",), days=14)],
                            prep_groups=[_group(1, 1), _group(2, 2)])
        pending = _item(position=2, start="2027-01-04", confirmation="pending", pending_reason="relation",
                        role="unknown", relation="unknown")
        drugs = [_drug("A", slots=("evening",)), _drug("A", 2, amount="2"), _drug("A", 3)]
        for saved in (False, True):
            current = (self.w.saved_course(self.w.create("2027-01-01", drugs, changes=[pending])) if saved
                       else self.draft(drugs, changes=[pending]))
            rows = _rows(self.read(old, current, "EXM"))
            self.assertIn("pending", rows["M"]["period"]["reasons"])
            self.assertEqual(_pack(rows["M"]), [("2027-01-01", "2027-01-03", True), ("2027-01-04", "2027-01-28", False)])
            self.assertTrue(rows["E"]["period"]["eligible"])
            self.assertEqual(_pack(rows["E"], "evening"), [("2027-01-01", "2027-01-28", True)])

    def test_regular_dose_frequency_and_unknown_instruction_follow_the_shared_pack_only(self):
        old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABD", 1)],
                            prep_groups=[_group(1, 1, 2), _group(2, 3)])
        drugs = [_drug(k, i) for i, k in enumerate("DBA", 1)]
        dose = {"amount": "2", "unit": "錠", "basis": "product", "meaning": "single"}
        same = care._daily(4, 7, position=3)
        same["value"]["quantity"] = dict(dose, amount="1")
        stable = _rows(self.read(old, self.draft(drugs, instructions=[same]), "DBA"))
        self.assertTrue(all(_pack(r) == [("2027-01-01", "2027-01-28", True)] for r in stable.values()))
        for value in ({"pattern": "daily", "quantity": dose}, {"pattern": "every_other_day"}, None):
            with self.subTest(value=value):
                order = care._schedule(4, 7, position=3)
                if value:
                    order.update(status="confirmed", value=value)
                rows = _rows(self.read(old, self.draft(drugs, instructions=[order]), "DBA"))
                for key in "AB":
                    self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                       ("2027-01-04", "2027-01-07", False),
                                                       ("2027-01-08", "2027-01-28", True)])
                self.assertFalse(rows["A"]["period"]["eligible"])
                self.assertTrue(rows["B"]["period"]["eligible"])
                self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])

    def test_same_single_dose_for_every_slot_keeps_the_pack_only_for_matching_daily_periods(self):
        both = [care._quantity(care._daily(None, None, timing=None), "1")]
        split = [care._quantity(care._daily(None, None, timing=slot), "1") for slot in ("morning", "evening")]
        morning = care._quantity(care._daily(5, 11), "1")
        evening = care._quantity(care._daily(None, 11, timing="evening"), "1")
        evening["value"]["calendar_days"] = 7
        later = care._quantity(care._daily(12, 18, timing="evening"), "1")
        other = care._quantity(care._daily(5, 11, timing="evening", position=2), "1")
        for prior, current, am, pm in (
            (both, split, (), ()), (split, both, (), ()), (split, [evening, morning], (), ()),
            (both, [morning], (5, 11), ()), (both, [morning, later], (5, 11), (12, 18)),
            (both, [morning, care._quantity(evening, "2")], (5, 11), (5, 11)),
            (both, [morning, other], (5, 11), (5, 11)),
        ):
            with self.subTest(prior=prior, current=current):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous(_twice_daily("AB", 14), prep_groups=[_group(1, 1, 2)], instructions=prior)
                for rows, _ in self._windows(old, _twice_daily("AB", 28), "AB", instructions=current):
                    self.assertIsNone(rows["A"]["period"]["next_start"])
                    self.assertEqual("schedule_changed" in rows["A"]["period"]["reasons"], bool(am or pm))
                    for key in "AB":
                        self.assertEqual(_pack(rows[key]), _january_hold(*am))
                        self.assertEqual(_pack(rows[key], "evening"), _january_hold(*pm))

    def test_split_doses_compare_exact_amounts_and_resolved_single_line_targets(self):
        for amount, scope, dated, shared, held in (
            ("1/2", "line", False, False, ()), ("0.5", "rp", False, False, ()),
            ("2/4", "rp", True, False, ()), ("0.50001", "rp", True, False, (5, 11)),
            ("1/2", "rp", True, True, (5, 11)),
        ):
            with self.subTest(amount=amount, scope=scope, dated=dated, shared=shared):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                drugs = [_drug(k, 1 if shared else i, slots=("morning", "evening")) for i, k in enumerate("AB", 1)]
                old = self.previous([dict(line, days=14) for line in drugs], prep_groups=[_group(1, 1, 2)])
                am = care._quantity(care._daily(5 if dated else None, None), "0.5")
                pm = care._quantity(care._daily(None, 11 if dated else None, timing="evening"), amount)
                pm["targets"][0]["scope"] = scope
                if dated:
                    for rule in (am, pm):
                        rule["value"]["calendar_days"] = 7
                for rows, _ in self._windows(old, drugs, "AB", instructions=[pm, am]):
                    self.assertIsNone(rows["A"]["period"]["next_start"])
                    self.assertEqual("schedule_changed" in rows["A"]["period"]["reasons"], bool(held))
                    for key, slot in product("AB", ("morning", "evening")):
                        self.assertEqual(_pack(rows[key], slot), _january_hold(*held))

    def test_line_and_split_doses_check_the_original_timing_count_even_without_per_day(self):
        am = care._quantity(care._daily(None, None), "0.5")
        pm = care._quantity(care._daily(None, None, timing="evening"), "1/2")
        conflict = {"amount": "2", "single": "0.5"}
        for fields, rules, eligible in (
            (conflict, [am, pm], False), (conflict, [am], False), (conflict, [], False),
            ({"amount": "1.5", "portions": ["0.5"] * 3}, [am, pm], False),
            ({"supplements": [{"kind": "5", "text": "毎日1回。"}]}, [am, pm], False),
            ({"single": "1/2"}, [am, pm], True), ({"single": "1/2"}, [], True),
        ):
            with self.subTest(fields=fields, rules=rules):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                drugs = _twice_daily("ABD", 28)
                drugs[0] = dict(_drug("A", slots=("morning", "evening"), **fields), per_day=None)
                old = self.previous([dict(line, days=14) for line in drugs], prep_groups=[_group(1, 1, 2), _group(2, 3)])
                for rows, _ in self._windows(old, drugs, "ABD", instructions=rules):
                    self.assertEqual("timing_count" in rows["A"]["period"]["reasons"], not eligible)
                    self.assertEqual("schedule_changed" in rows["A"]["period"]["reasons"], bool(rules) and not eligible)
                    for key, slot in product("ABD", ("morning", "evening")):
                        expected = ((None, None, False) if key == "A" and not eligible
                                    else ("2027-01-01", "2027-01-28", key == "D" or eligible))
                        self.assertEqual(_pack(rows[key], slot), [expected])

    def test_split_doses_compare_the_period_resolved_on_the_target_line(self):
        for start, end, fields, eligible in (
            (None, 11, {}, True), (5, None, {}, True), (None, None, {}, True), (5, 11, {}, True),
            (None, 11, {"dose_days": 7}, True), (None, 11, {"dose_days": 6}, False),
            (None, 11, {"start_basis": "unknown"}, False),
        ):
            with self.subTest(start=start, end=end, fields=fields):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                drugs = [_drug(k, i, slots=("morning", "evening"), days=7) for i, k in enumerate("AB", 1)]
                old = self.previous([dict(line, days=14) for line in drugs], start="2026-12-22",
                                    prep_groups=[_group(1, 1, 2)])
                drugs[0].update(started_on="2027-01-05", ended_on="2027-01-11")
                am = care._quantity(care._daily(start, end), "0.5")
                am["value"].update(fields)
                pm = care._quantity(care._daily(5, 11, timing="evening"), "1/2")
                for rows, _ in self._windows(old, drugs, "AB", instructions=[am, pm]):
                    self.assertEqual("schedule_changed" in rows["A"]["period"]["reasons"], not eligible)
                    for key, slot in product("AB", ("morning", "evening")):
                        self.assertEqual(_pack(rows[key], slot), [("2027-01-05", "2027-01-11", eligible)])

    def test_regular_pack_members_end_on_their_own_last_day(self):
        old = self.previous([_drug(k, i, days=14) for i, k in enumerate("AB", 1)], prep_groups=[_group(1, 1, 2)])
        rows = _rows(self.read(old, self.draft([_drug("B", days=14), _drug("A", 2)]), "BA"))
        self.assertEqual(_pack(rows["B"]), [("2027-01-01", "2027-01-14", True)])
        self.assertEqual(_pack(rows["A"]), [("2027-01-01", "2027-01-14", True), ("2027-01-15", "2027-01-28", False)])
        self.assertEqual([p["members"] for p in rows["A"]["packing"]], [["B", "A"], ["A"]])
        self.assertIn("composition_changed", rows["A"]["packing"][1]["reasons"])

    def test_regular_conflicting_runout_invalidates_the_date_and_revision_only(self):
        old = self.previous([_drug("A", days=14, ended_on="2026-12-31")], prep_groups=[_group(1, 1)])
        draft = self.draft([_drug("A")])
        initial = self.read(old, draft, "A")
        self.assertEqual(initial["rows"][0]["period"]["next_start"], "2027-01-01")
        api.write(self.db, "supply.adjust", {"patient": self.patient, "kind": "runout", "date": "2027-01-08",
                  "reason": "合成の補正", "basis_prescription": old["prescription_id"],
                  "expected_basis_version": old["version"]}, actor=self.actor, registry=kit.REGISTRY)
        correction, = residual_evidence.read(self.db, self.patient, old["prescription_id"])["supply"]["adjustments"]
        self.assertTrue(correction["active"] and correction["period_conflict"])
        with self.assertRaises(Conflict):
            self.read(old, draft, "A", revision=initial["revision"])
        row, = self.read(old, draft, "A")["rows"]
        self.assertIsNone(row["period"]["next_start"])
        self.assertIn("period_conflict", row["period"]["reasons"])
        self.assertEqual(_pack(row), [("2027-01-01", "2027-01-28", True)])
        api.write(self.db, "supply.clear", {"id": correction["adjustment_id"], "expected_version": correction["version"]},
                  actor=self.actor, registry=kit.REGISTRY)
        self.assertEqual(self.read(old, draft, "A")["rows"][0]["period"]["next_start"], "2027-01-01")

    def test_regular_evening_stop_on_the_first_day_keeps_the_morning_in_preview_and_after_save(self):
        def drugs(days):
            return [_drug(k, i, days=days, slots=("morning", "evening"), amount="2") for i, k in enumerate("AB", 1)]
        old = self.previous(drugs(14), prep_groups=[_group(1, 1, 2)])
        stop = _item("stop", start="2027-01-01", previous=_ref(old), timings=["evening"])
        draft = self.draft(drugs(28), changes=[stop])
        refs = review.preview_references(self.db, draft, {})
        self.assertIsNone(refs["matches"][0]["source"])
        self.assertIn("stop", refs["matches"][0]["reasons"])
        used = review.preview_references(self.db, draft, {"used": str(old["prescription_id"])})
        self.assertFalse(any(p["eligible"] for r in self.read(old, draft, "AB", refs=used)["rows"] for p in r["packing"]))
        for saved in (False, True):
            current = self.w.saved_course(self.w.create("2027-01-01", drugs(28), changes=[stop])) if saved else draft
            rows = _rows(self.read(old, current, "AB"))
            self.assertIsNone(rows["A"]["source"])
            self.assertEqual(rows["A"]["packing"][0]["source"], dict(_ref(old), stored_position=1))
            self.assertFalse(rows["A"]["period"]["eligible"])
            self.assertTrue(rows["B"]["period"]["eligible"])
            for key in "AB":
                self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-28", True)])
                self.assertEqual(_pack(rows[key], "evening"), [("2027-01-01", "2027-01-28", False)])

    def test_regular_residual_use_needs_the_exact_adjustment_and_never_reduces_the_new_quantity(self):
        book = _ResidualBook(self, self.context)
        old = self.previous(book.drugs(), start="2026-12-04", prep_groups=[_group(1, 1)])
        item = self.count(old)
        api.write(self.db, "residual.use", {"item_key": item["item_key"], "expected_version": item["version"],
                  "prescription": old["prescription_id"], "prescription_version": old["version"], "days": 7},
                  actor=self.actor, registry=kit.REGISTRY)
        draft = self.draft(book.drugs())

        def check(expected):
            result = self.read(old, draft, "A")
            row, = result["rows"]
            self.assertEqual(row["quantity"]["current"]["days"], 28)
            self.assertFalse(row["quantity"]["eligible"])
            self.assertEqual(row["period"]["next_start"], expected)
            self.assertEqual(_pack(row), [("2027-01-01", "2027-01-28", True)])
            return result["revision"]

        check(None)
        key = book.link(old)
        revision = check("2027-01-01")
        self.context.staff_id = None
        check(None)
        self.context.staff_id = self.actor
        book.unlink(key)
        check(None)
        with self.assertRaises(Conflict):
            self.read(old, draft, "A", revision=revision)

    def test_c03_c04_two_sources_do_not_explain_one_use_even_when_the_first_matches(self):
        book = _ResidualBook(self, self.context)
        old = self.previous(book.drugs("AB"), start="2027-01-04")
        item = self.count(old)
        api.write(self.db, "residual.use", {"item_key": item["item_key"], "expected_version": item["version"],
                  "prescription": old["prescription_id"], "prescription_version": old["version"], "days": 7},
                  actor=self.actor, registry=kit.REGISTRY)
        current = self.draft(book.drugs("AB"), day="2027-02-01")

        def starts():
            result = self.read(old, current, "AB")
            self.assertFalse(result["actual"])
            self.assertEqual([row["quantity"]["current"]["days"] for row in result["rows"]], [28, 28])
            return [row["period"]["next_start"] for row in result["rows"]]

        book.link(old, date="R090104")
        self.assertEqual(starts(), ["2027-02-01", "2027-02-01"])
        duplicate = book.link(old, date="R090104", days=20)
        self.assertEqual(starts(), [None, "2027-02-01"])
        book.unlink(duplicate)
        self.assertEqual(starts(), ["2027-02-01", "2027-02-01"])

    def test_fixed_l01_physical_pack_date_group_and_pack_group_are_independent(self):
        seen = set()
        for variant in CASES["L01"]["variants"]:
            with self.subTest(variant=variant["id"]):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                case = replay("L01", variant["id"])
                lines, entry, previous = case["lines"], case["entry"], case["previous"]
                same = lines["A"]["rp"] == lines["B"]["rp"]
                shared = lines["A"]["group"] == lines["B"]["group"]
                present = case["stock"][0]["state"] == "present"
                seen.add((same, shared, present))
                groups = [_group(1, 1, 2)] if shared else [_group(1, 1), _group(2, 2)]
                groups.append(_group(len(groups) + 1, 3))
                old = self.previous([_drug("A"), _drug("B", 1 if same else 2), _drug("D", 2 if same else 3)],
                                    start=previous["started_on"], prep_groups=groups)
                self.count(old)
                targets = (1, 2) if shared else (2,)
                pack = care.CareTransitions.observe(self, old, positions=targets)
                if not present:
                    care.CareTransitions.observe(self, old, previous=pack, cancelled=True)
                # 前回の朝の包と今回の夕を識別する。時点を変えたBに朝の元行を割り当てない。
                change = _item(entry["relation"], start=entry["issued_on"], first_timing=entry["timing"]["B"],
                               previous=_ref(old, 2), role="continue", position=3, ends_on="2027-01-31")
                temp = _item(start=entry["issued_on"], position=2, ends_on="2027-01-06")
                draft = self.draft([_drug("D"), _drug("C", 2, days=lines["C"]["days"]),
                                    _drug("B", 3, slots=("evening",)), _drug("A", 4, days=entry["prescribed_days"]["A"])],
                                   day=entry["issued_on"], changes=[temp, change])
                rows = _rows(self.read(old, draft, "DCBA", [3, None, None, 1]))
                self.assertEqual(rows["A"]["quantity"]["current"]["days"], 28)
                self.assertFalse(rows["A"]["period"]["eligible"])
                self.assertEqual(rows["A"]["packing"][0]["eligible"], not shared)
                self.assertFalse(rows["B"]["packing"][0]["eligible"])
                self.assertFalse(rows["C"]["period"]["eligible"])
                self.assertEqual(rows["C"]["quantity"]["current"]["days"], 3)
                self.assertTrue(rows["D"]["packing"][0]["eligible"])
                self.assertEqual(rows["D"]["period"]["next_start"], "2027-01-04")
                self.assertFalse(any(row["quantity"]["eligible"] for row in rows.values()))
                self.assertEqual(any(e["kind"] == "home-observations" for e in rows["A"]["evidence"]), shared and present)
        self.assertEqual(seen, set(product((False, True), repeat=3)))

    def test_l01_eight_combinations_include_a_shared_sibling_and_an_independent_drug(self):
        for residual, change, temporary in product((False, True), repeat=3):
            with self.subTest(residual=residual, change=change, temporary=temporary):
                self.w.pid = kit.patient(self.db, self.actor)["patient_id"]
                old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABED", 1)],
                                    prep_groups=[_group(1, 1), _group(2, 2, 3), _group(3, 4)])
                if residual:
                    self.count(old)
                drugs = [_drug(k, i) for i, k in enumerate("DEBA", 1)]
                changes = []
                if change:
                    changes.append(_item("stop", start="2027-01-04", previous=_ref(old, 2)))
                if temporary:
                    drugs.append(_drug("C", 5, days=3))
                    changes.append(_item(position=5, start="2027-01-01", ends_on="2027-01-03"))
                draft = self.draft(drugs, changes=changes)
                rows = _rows(self.read(old, draft, "DEBAC" if temporary else "DEBA", [4, 3, 2, 1] + [None] * temporary))
                self.assertEqual(rows["A"]["period"]["eligible"], not residual)
                self.assertTrue(rows["A"]["packing"][0]["eligible"])
                for key in "BE":
                    self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                       ("2027-01-04", "2027-01-28", False)] if change else
                                     [("2027-01-01", "2027-01-28", True)])
                self.assertEqual(rows["B"]["period"]["eligible"], not change)
                self.assertTrue(rows["E"]["period"]["eligible"])
                self.assertEqual(rows["D"]["period"]["next_start"], "2027-01-01")
                self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])
                if temporary:
                    self.assertIn("temporary", rows["C"]["period"]["reasons"])

    def test_extension_and_new_reservation_recheck_only_the_shared_evening(self):
        def drugs(days):
            return [_drug(k, i, days=days, slots=("morning", "evening"), amount="2") for i, k in enumerate("AB", 1)]
        old = self.previous(drugs(14), prep_groups=[_group(1, 1, 2, timings=["evening"]),
                                                   _group(2, 1, timings=["morning"]), _group(3, 2, timings=["morning"])])
        short, long = self.draft(drugs(14)), self.draft(drugs(28))
        before = self.read(old, long, "AB", [1, 2])
        self.assertEqual(before, self.read(old, long, "AB", [1, 2], revision=before["revision"]))
        self.assertFalse(before["approval"] or before["actual"])
        self.w.create("2026-12-26", [_drug("F")], kind="temporary",
                      changes=[_item("stop", start="2027-01-15", previous=_ref(old), timings=["evening"])])
        with self.assertRaises(Conflict):
            self.read(old, long, "AB", [1, 2], revision=before["revision"])
        short_rows = _rows(self.read(old, short, "AB", [1, 2]))
        self.assertTrue(short_rows["A"]["period"]["eligible"])
        longer = self.read(old, long, "AB", [1, 2])
        rows = _rows(longer)
        for key in "AB":
            self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-28", True)])
            self.assertEqual(_pack(rows[key], "evening"), [("2027-01-01", "2027-01-14", True),
                                                           ("2027-01-15", "2027-01-28", False)])
        self.assertIn("stop", rows["A"]["period"]["reasons"])
        self.assertTrue(rows["B"]["period"]["eligible"])
        kit.visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "staff_id": self.actor,
                          "kind": "pharmacy.home_visit", "visit_date": "2027-01-08"}, actor=self.actor)
        self.assertEqual(longer, self.read(old, long, "AB", [1, 2], revision=longer["revision"]))

    def test_limited_pack_explicit_removal_and_edited_dates_are_not_overwritten(self):
        old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABCD", 1)],
                            prep_groups=[_group(1, 1), _group(2, 2), _group(3, 4)],
                            instructions=[_packing(3, starts_on="2026-12-18", ends_on="2026-12-31")])
        draft = self.draft([_drug("C"), _drug("A", 2, days=21), _drug("D", 3, started_on="2027-01-02"),
                            _drug("B", 4)], instructions=[_packing(4)])
        rows = _rows(self.read(old, draft, "CADB", [3, 1, 4, 2],
                               protected={"A": {"packing": "cleared", "quantity": "manual"}}))
        self.assertEqual(rows["A"]["quantity"]["current"]["days"], 21)
        self.assertFalse(rows["A"]["packing"][0]["eligible"])
        self.assertTrue(rows["A"]["period"]["eligible"])
        self.assertIn("packing_conflict", rows["B"]["packing"][0]["reasons"])
        self.assertIn("limited_packing", rows["C"]["packing"][0]["reasons"])
        self.assertIn("period_conflict", rows["D"]["period"]["reasons"])
        self.assertTrue(rows["D"]["packing"][0]["eligible"])

    def test_same_product_two_times_ambiguous_count_inquiry_and_same_day_paper(self):
        old = self.previous([_drug("A", days=14), _drug("A", 2, slots=("evening",), days=14),
                             _drug("D", 3, days=14)], prep_groups=[_group(1, 1), _group(2, 2), _group(3, 3)])
        draft = self.draft([_drug("A", slots=("evening",)), _drug("D", 2), _drug("A", 3)])
        self.count(old)
        rows = _rows(self.read(old, draft, "EDM", [2, 3, 1]))
        for key, pos in (("M", 1), ("E", 2)):
            self.assertEqual(rows[key]["source"]["position"], pos)
            self.assertIn("multiple_lines", rows[key]["period"]["reasons"])
            self.assertTrue(rows[key]["packing"][0]["eligible"])
        self.assertTrue(rows["D"]["period"]["eligible"])
        self.w.write("inquiry.save", {"values": {"patient_id": self.patient, "prescription_id": old["prescription_id"],
                     "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "合成の未照合"}})
        rows = _rows(self.read(old, draft, "EDM", [2, 3, 1]))
        self.assertIn("inquiry_pending", rows["E"]["period"]["reasons"])
        self.assertTrue(rows["D"]["period"]["eligible"])
        self.w.create("2027-01-01", [_drug("A", slots=("evening",))], kind="temporary", institution="合成別院")
        rows = _rows(self.read(old, draft, "EDM", [2, 3, 1]))
        self.assertIn("same_day", rows["E"]["packing"][0]["reasons"])
        self.assertTrue(rows["M"]["packing"][0]["eligible"] and rows["D"]["period"]["eligible"])

    def test_period_confirmation_survives_correction_but_not_carryover(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14)], prep_groups=[_group(1, 1), _group(2, 2)])
        changed = self.w.update(old, lines=[_drug("A", days=14, amount="2", started_on="2026-12-18", one_pack=True),
                                            _drug("B", 2, days=14, started_on="2026-12-18", one_pack=True)],
                                prep_groups=old["prep_groups"], mixes=[])
        self.assertEqual(changed["period_confirmed_at"], old["period_confirmed_at"])
        draft = self.draft([_drug("B"), _drug("A", 2, amount="2")])
        with self.assertRaises(Conflict):
            self.read(old, draft, "BA", [2, 1])
        rows = _rows(self.read(changed, draft, "BA", [2, 1]))
        self.assertIn("corrected_course", rows["A"]["period"]["reasons"])
        self.assertFalse(rows["A"]["packing"][0]["eligible"])
        self.assertTrue(rows["B"]["period"]["eligible"])
        self.assertTrue(rows["B"]["packing"][0]["eligible"])

    def test_before_start_gap_backdated_conflict_and_withdrawal(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14)], prep_groups=[_group(1, 1), _group(2, 2)])
        draft = self.draft([_drug("A"), _drug("B", 2)], day="2027-01-04")
        changes = [_item("stop", start="2026-12-10", previous=_ref(old, 1)),
                   _item("hold", start="2026-12-10", previous=_ref(old, 1)),
                   _item("hold", start="2027-01-02", previous=_ref(old, 2), ends_on="2027-01-03")]
        order = self.w.create("2027-01-08", [_drug("Z")], kind="temporary", changes=changes)
        rows = _rows(self.read(old, draft, "AB", [1, 2]))
        self.assertIn("conflict", rows["A"]["period"]["reasons"])
        self.assertIn("hold", rows["B"]["period"]["reasons"])
        self.w.update(order, medication_changes=[], medication_withdrawals=[
            {"number": i, "reason": "correction"} for i in (1, 2, 3)])
        for row in self.read(old, draft, "AB", [1, 2])["rows"]:
            self.assertNotIn("intervening_change", row["period"]["reasons"])

    def test_scope_ambiguous_stale_and_unavailable_do_not_guess_or_write(self):
        old = self.previous([_drug("A", days=14)], prep_groups=[_group(1, 1)])
        draft = self.draft([_drug("A")])
        self.context.allowed = set()
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(old, draft, "A", [1])
        self.context.allowed = None
        other = kit.patient(self.db, self.actor)["patient_id"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(old, dict(draft, patient_id=other), "A", [1])
        with patch("pharmacy_residual_evidence.read", side_effect=sqlite3.OperationalError("synthetic")):
            result = self.read(old, draft, "A", [1])
        self.assertEqual(result["history"]["residuals"], "failed")
        self.assertIn("history_unchecked", result["rows"][0]["period"]["reasons"])
        self.assertFalse(result["rows"][0]["packing"][0]["eligible"])
        duplicate = self.draft([_drug("A"), _drug("A", 2)])
        rows = self.read(old, duplicate, "AB", [1, 1])["rows"]
        self.assertTrue(all(r["source"] is None and not r["period"]["eligible"] for r in rows))
        with self.assertRaises(InvalidFields):
            self.read(old, duplicate, "AA", [1, 1])
        self.assertIsNone(self.read(old, draft, "A", [None])["rows"][0]["source"])

    def test_shared_dates_and_shared_packs_do_not_propagate_to_each_other(self):
        old = self.previous([_drug("A", days=14), _drug("B", 1, days=14), _drug("C", 2, days=14)],
                            prep_groups=[_group(1, 1, 3), _group(2, 2)])
        self.count(old)
        draft = self.draft([_drug("B"), _drug("A"), _drug("C", 2)])
        rows = _rows(self.read(old, draft, "BAC", [2, 1, 3]))
        self.assertIn("shared_period", rows["B"]["period"]["reasons"])
        self.assertTrue(rows["C"]["period"]["eligible"])
        self.assertTrue(all(row["packing"][0]["eligible"] for row in rows.values()))
        cleared = _rows(self.read(old, draft, "BAC", [2, 1, 3], protected={"C": {"packing": "cleared"}}))
        self.assertIn("shared_packing", cleared["A"]["packing"][0]["reasons"])
        self.assertTrue(cleared["B"]["packing"][0]["eligible"])

    def test_overlapping_pack_and_mixture_recheck_their_component_only(self):
        def mixed(days):
            return [_drug("A", days=days, mix_no=1), _drug("B", days=days, mix_no=1),
                    _drug("C", 2, days=days), _drug("D", 3, days=days)]
        mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:1"}]
        old = self.previous(mixed(14), prep_groups=[_group(1, 1), _group(2, 2, 3), _group(3, 4)], mixes=mixes)
        draft = self.draft(mixed(28), mixes=mixes, changes=[_item("stop", start="2027-01-04", previous=_ref(old, 3))])
        rows = _rows(self.read(old, draft, "ABCD", [1, 2, 3, 4]))
        for key in "ABC":
            self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                ("2027-01-04", "2027-01-28", False)])
            self.assertEqual(rows[key]["packing"][0]["members"], ["A", "B", "C"])
        self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])

    def test_previous_do_and_per_slot_clear_do_not_become_automatic_values(self):
        old = self.previous([_drug("A", slots=("morning", "evening"), amount="2", days=14)],
                            prep_groups=[_group(1, 1)])
        key = self.w.regular("2027-01-01")[0]["source_key"]
        values = self.w.values("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2", one_pack=False)],
                               copied_from=old["prescription_id"])
        draft = prescriptions.draft(self.db, values, expected_source_version=old["version"], expected_previous_key=key)
        row, = self.read(old, draft, "A", protected={"A": {"packing": {"evening": "cleared"}}})["rows"]
        self.assertEqual(row["quantity"]["origin"], "previous_do")
        self.assertFalse(row["quantity"]["eligible"])
        self.assertEqual(_pack(row), [("2027-01-01", "2027-01-28", True)])
        self.assertEqual(_pack(row, "evening"), [("2027-01-01", "2027-01-28", False)])

    def test_legacy_missing_evidence_and_voided_source_are_not_fallback_candidates(self):
        from rx_testkit import historical

        legacy = historical(self.db, self.w.values("2026-12-01", [
            {"drug_name": "合成薬A", "usage": "合成用法", "days": 28, "line_kind": "regular"}]), actor=self.actor)
        draft = self.draft([_drug("A")])
        result = self.read(legacy, draft, "A", [1])
        self.assertEqual(result["history"]["source"], "unknown")
        self.assertIn("history_unchecked", result["rows"][0]["period"]["reasons"])
        old = self.previous([_drug("A", days=14)], prep_groups=[_group(1, 1)])
        prescriptions.void(self.db, old["prescription_id"], "entry_error", "合成取消",
                           expected_version=old["version"], actor=self.actor)
        with self.assertRaises(Conflict):
            self.read(old, draft, "A", [1])

    def test_duplicate_rows_without_a_unique_key_cannot_bind_even_with_an_explicit_pair(self):
        old = self.previous([_drug("A", days=14), _drug("A", 2, days=14)])
        draft = self.draft([_drug("A"), _drug("A", 2)])
        for row in self.read(old, draft, "AB", [1, 2])["rows"]:
            self.assertIsNone(row["source"])
            self.assertFalse(row["period"]["eligible"])

    def test_both_qr_readers_use_the_verified_reversed_order_before_registration(self):
        import homecare_settings
        from homecare_store import transaction
        import pharmacy_read_session as session
        import rx_origin_cases as origin
        from test_pharmacy_paper_trace import _raw

        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成試験", admin=True, resident=True)
        store = session.Store()
        self.addCleanup(store.discard_staff, self.actor)
        self.enterContext(patch("pharmacy_rx_products._lookup", origin.lookup))
        self.enterContext(patch.object(session, "_candidate_lookup", return_value={}))
        cases = origin.cases(_raw)
        for name in ("repeated_paper", "repeated_book"):
            with self.subTest(name=name):
                self.w.pid = kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
                # 元の合成例の「朝夕」と「朝」は朝が重なる。今回は別々の「夕」と「朝」にする。
                (raw, _), = cases[name].symbols
                text = raw.decode("cp932").replace("１日２回朝夕食後　服用", "１日１回夕食後　服用")
                text = text.replace("111,1,1,,１日１回夕食後　服用,2", "111,1,1,,１日１回夕食後　服用,1")
                body = {"patient_id": self.w.pid, "symbols": [(text.encode("cp932"), None)], "unreadable": 0}
                scan, = session.scan(self.db, kit.REGISTRY, body, actor=self.actor, staff_id=self.actor,
                                     allowed=None, store=store)["drafts"]
                record = scan["record"]
                header = {k: record[k] for k in ("institution", "department", "prescriber")}
                drugs = [dict(d, rp_no=i) for i, d in enumerate(record["lines"], 1)]
                old = self.previous([dict(d, days=14) for d in drugs], start="2026-12-03",
                                    prep_groups=[_group(i, i) for i in (1, 2, 3)], **header)
                self.count(old)
                values = self.w.values("2026-12-17", [dict(d, rp_no=i) for i, d in enumerate(reversed(drugs), 1)],
                                       **header)
                read = session.verify(self.db, kit.REGISTRY, {"id": scan["read_id"], "row_ids": [3, 2, 1]},
                                      values, staff_id=self.actor, allowed=None, store=store)
                draft = prescriptions.draft(self.db, values, read=read)
                rows = _rows(self.read(old, draft, "MBA"))
                self.assertEqual([rows[k]["source"]["position"] for k in "MBA"], [3, 2, 1])
                self.assertEqual([rows[k]["period"]["eligible"] for k in "MBA"], [False, True, False])
                self.assertTrue(all(row["quantity"]["origin"] == "original" for row in rows.values()))
                if name == "repeated_paper":
                    self.assertEqual(carry.line_keys(draft), list(reversed(carry.line_keys(old))))
                    self.assertNotEqual(carry.line_keys(draft, same_prescription=True),
                                        list(reversed(carry.line_keys(old, same_prescription=True))))
                    self.assertEqual(rows["M"]["quantity"]["original"]["origin_position"], 3)
                self.assertTrue(rows["B"]["packing"][0]["eligible"])
                self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_prescriptions WHERE patient_id=?",
                                                 (self.w.pid,)).fetchone()[0], 1)

    def test_only_the_verified_empty_instruction_list_allows_saved_daily_carryover(self):
        old = self.previous([_drug("A", days=14)])
        record = self.w.create("2027-01-01", [_drug("A")])
        self.assertNotIn("instructions", record)
        unread, = self.read(old, record, "A")["rows"]
        self.assertIsNone(unread["period"]["next_start"])
        self.assertIn("not_daily", unread["period"]["reasons"])
        saved = self.w.saved_course(record)
        self.assertEqual((saved["instruction_state"], saved["instructions"]), ("empty", []))
        checked, = self.read(old, saved, "A")["rows"]
        self.assertEqual(checked["period"]["next_start"], "2027-01-01")

    def test_saved_revision_rechecks_its_own_inquiry_and_row_keys(self):
        old = self.previous([_drug("A", days=14), _drug("B", 2, days=14)], prep_groups=[_group(1, 1), _group(2, 2)])
        current = self.w.saved_course(self.w.create("2027-01-01", [_drug("B"), _drug("A", 2)]))
        first = self.read(old, current, "BA", [2, 1])
        self.assertTrue(all(row["period"]["eligible"] for row in first["rows"]))
        self.w.write("inquiry.save", {"values": {"patient_id": self.patient, "prescription_id": current["prescription_id"],
                     "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "合成確認"}})
        with self.assertRaises(Conflict):
            self.read(old, current, "BA", [2, 1], revision=first["revision"])
        rows = _rows(self.read(old, current, "BA", [2, 1]))
        self.assertTrue(rows["B"]["period"]["eligible"])
        self.assertIn("inquiry_pending", rows["A"]["period"]["reasons"])
        self.assertTrue(rows["A"]["packing"][0]["eligible"])
        self.w.update(current, note="合成訂正")
        with self.assertRaises(Conflict):
            self.read(old, current, "BA", [2, 1])

    def test_shared_group_is_evaluated_only_at_a_members_own_timing(self):
        old = self.previous([_drug("A", slots=("morning", "evening"), amount="2", days=14),
                             _drug("B", 2, slots=("evening",), days=14)], prep_groups=[_group(1, 1, 2)])
        draft = self.draft([_drug("A", slots=("morning", "evening"), amount="2"), _drug("B", 2, slots=("evening",))])
        rows = _rows(self.read(old, draft, "AB", [1, 2], protected={"B": {"packing": "manual"}}))
        self.assertEqual(_pack(rows["A"]), [("2027-01-01", "2027-01-28", True)])
        self.assertEqual(_pack(rows["A"], "evening"), [("2027-01-01", "2027-01-28", False)])
        self.assertIn("shared_packing", rows["A"]["packing"][1]["reasons"])

    def test_dated_group_instruction_does_not_become_an_unlimited_group_mark(self):
        order = _packing(1, starts_on="2026-12-18", ends_on="2027-01-03",
                         value={"method": "one_pack"}, targets=[{"scope": "group", "number": 1}])
        old = self.previous([_drug(k, i, days=14) for i, k in enumerate("ABD", 1)],
                            prep_groups=[_group(1, 1, 2), _group(2, 3)], instructions=[order])
        draft = self.draft([_drug(k, i) for i, k in enumerate("DBA", 1)])
        rows = _rows(self.read(old, draft, "DBA", [3, 2, 1]))
        for key in "AB":
            self.assertEqual(_pack(rows[key]), [("2027-01-01", "2027-01-03", True),
                                                ("2027-01-04", "2027-01-28", False)])
            self.assertIn("limited_packing", rows[key]["packing"][1]["reasons"])
            self.assertTrue(rows[key]["period"]["eligible"])
        self.assertEqual(_pack(rows["D"]), [("2027-01-01", "2027-01-28", True)])
