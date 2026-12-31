"""#1803 朝夕・複数薬・2場所の実包根拠を、公開の読取り入口で確かめる合成試験。

旧処方の薬A・Bを朝夕の一包で調剤し、朝は施設、夕は自宅で確認する。Aは2日目の夕から、Bは3日目の朝から
中止する。同じ名前の薬Aを持つ別の処方は変更が参照しないため、予定にも根拠にも混ぜない。
施設の記録を訂正・取消しても、予定の時点と自宅の根拠は変わらない。
"""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode
import uuid

import homecare_api
import homecare_links
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import local_chat_homecare
import pharmacy_api
import pharmacy_home_observations as home
import pharmacy_prescriptions
from rx_testkit import line

AM, PM = "morning", "evening"
ROUTE = "pharmacy/change-impact"
FACILITY, HOME = "施設", "自宅"


def _day(offset):
    return (date(2026, 1, 10) + timedelta(offset)).isoformat()


def _key():
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _values(found, name):
    """応答のどの階層でも、指定した名前の値を集める。"""
    if isinstance(found, dict):
        return ({found[name]} if name in found else set()).union(*(_values(v, name) for v in found.values()))
    if isinstance(found, list):
        return set().union(*(_values(v, name) for v in found))
    return set()


class PacketPublicMomentsTest(TestCase):
    def course(self, days=5):
        """A・Bと、参照されない同名薬の処方を調剤し、A・Bを別の時点から中止する。"""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = self.db = kit.connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(db.close)
        self.days = days
        self.actor, self.patient = kit.staff_and_patient(db)
        homecare_links.link(db, self.patient, 11, actor=self.actor)
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(resident=True, auth_method="session", staff_id=self.actor))
        self.visit = homecare_visits.create(db, kit.REGISTRY, dict(
            patient_id=self.patient, staff_id=self.actor, kind="pharmacy.home_visit", visit_date=_day(0)),
            actor=self.actor)

        def drug(name, position, code):
            return line(name, position, days=days, per_day=2, timings=[AM, PM], started_on=_day(0), drug_code=code)

        old = self.dispense("合成医院", [drug("合成薬A", 1, "690000001"), drug("合成薬B", 2, "690000002")],
                            prep_groups=[dict(kind="one_pack", group_no=1, positions=[1, 2], timings=[])])
        self.other = self.dispense("合成別医院", [drug("合成薬A", 1, "690000001")])["prescription_id"]
        key = self.old = old["prescription_id"]
        targets = pharmacy_api.read(db, "home-observations", {"patient": str(self.patient)},
                                    registry=kit.REGISTRY)["targets"]
        self.targets = sorted((t for t in targets if t["prescription_id"] == key), key=lambda t: t["position"])
        self.other_targets = [t for t in targets if t["prescription_id"] == self.other]
        self.a, self.b = [self.member(t) for t in self.targets]

        def stop(position, starts_on, first_timing):
            return dict(previous=dict(prescription_id=key, version=1, position=position), relation="stop",
                        starts_on=starts_on, first_timing=first_timing, timings=[], evidence="prescription",
                        confirmation="confirmed")

        self.change = self.create(dict(
            patient_id=self.patient, issued_on=_day(0), institution="合成変更医院",
            medication_changes=[stop(1, _day(1), PM), stop(2, _day(2), AM)],
            lines=[line("合成薬C", days=7, started_on=_day(0), drug_code="690000003")]))["prescription_id"]

    @staticmethod
    def member(target):
        return {k: target.get(k) for k in ("prescription_id", "prescription_version", "position",
                                           "instruction_version")}

    def create(self, values):
        digest = pharmacy_prescriptions.draft(self.db, values)["digest"]
        return pharmacy_prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)["record"]

    def dispense(self, institution, lines, **values):
        rx = self.create(dict(patient_id=self.patient, issued_on=_day(0), institution=institution, lines=lines,
                              **values))
        order = self.write("dispensing.create", prescription=rx["prescription_id"], expected_version=1)
        self.write("dispensing.step", id=order["order_id"], step="input", action="done",
                   expected_version=order["version"])
        return rx

    def save(self, values, **request):
        request = dict(actor=self.actor, request_key=_key(), expected_version=0, values=dict(
            patient_id=self.patient, visit_id=self.visit["visit_id"], visit_version=self.visit["version"],
            **values)) | request
        return pharmacy_api.write(self.db, "home-observation.save", request, actor=self.actor, staff_id=self.actor,
                                  registry=kit.REGISTRY)["record"]

    def observe(self, place, timing, targets, *, count=1, **request):
        return self.save(dict(
            place_kind="box" if place == FACILITY else "calendar", place=place, timing=timing,
            starts_on=_day(0), ends_on=_day(self.days - 1), result="set", source="direct", precision="minute",
            observed_at=_day(0) + "T10:00", targets=[{k: t[k] for k in (*home._IDS, "digest")} for t in targets],
            packet=dict(members=[self.member(t) for t in targets], packets_per_dose=count,
                        starts_on=_day(0), ends_on=_day(self.days - 1))), **request)

    def observe_all(self):
        """対象の薬と同名の別処方を、同じ2場所・服用時点で確認する。"""
        facility = self.observe(FACILITY, AM, self.targets)
        at_home = self.observe(HOME, PM, self.targets)
        others = [self.observe(place, timing, self.other_targets, count=3)
                  for place, timing in ((FACILITY, AM), (HOME, PM))]
        return facility, at_home, {row["observation_id"] for row in others}

    def packets(self, **extra):
        """画面と同じGETの引数で読み、観察を1回で取得し、台帳へ書かないことも確かめる。"""
        query = urlencode(dict(patient=self.patient, prescription=self.change, version=1, part="packets", **extra))
        params = local_chat_homecare._read_params(ROUTE, query)
        before = self.db.total_changes
        with patch.object(home, "_rows", wraps=home._rows) as rows:
            result = homecare_api.read(self.db, ROUTE, params, **self.options)
        self.assertEqual(rows.call_count, 1)
        self.assertEqual(self.db.total_changes, before)
        return result

    def moments(self):
        """Aは2日目の夕が最初で朝はまだ対象外。3日目以降はA・Bとも朝夕。"""
        return [(_day(1), PM)] + [(_day(n), timing) for n in range(2, self.days) for timing in (AM, PM)]

    def evidence(self, result, place):
        found, = [p for p in result["places"] if p["place"] == place]
        return found, [(r["day"], r["timing"], r["observation_id"], r["version"], r["packets"],
                        r["matched_targets"], r["copacked_lines"]) for r in found["candidates"]]

    def assert_plan(self, result):
        first = (_day(1), PM)
        self.assertEqual([(s["day"], s["timing"]) for s in result["slots"]], self.moments())
        for slot in result["slots"]:
            is_first = (slot["day"], slot["timing"]) == first
            drugs = [(1, self.a, "合成薬A")] + ([] if is_first else [(2, self.b, "合成薬B")])
            self.assertEqual(slot["target_lines"], [target for _, target, _ in drugs])
            self.assertEqual(
                [(c["change"]["prescription_id"], c["change"]["version"], c["change"]["number"],
                  c["change"]["relation"], c["target"], c["drug_name"], c["planned_companions"])
                 for c in sorted(slot["changes"], key=lambda c: c["change"]["number"])],
                [(self.change, 1, number, "stop", target, name, [self.b] if is_first else [])
                 for number, target, name in drugs])
        self.assertEqual(result["scheduled_dose_count"], len(self.moments()))
        self.assertEqual((result["pending"], result["incomplete_history"]), ([], False))

    def test_facility_correction_and_cancellation_keep_moments_and_home_evidence(self):
        self.course()
        facility, at_home, other_observations = self.observe_all()

        def rows(seen, version, count, moments):
            only_a = (_day(1), PM)
            return [(day, timing, seen["observation_id"], version, count,
                     [self.a] if (day, timing) == only_a else [self.a, self.b],
                     [self.b] if (day, timing) == only_a else []) for day, timing in moments]

        mornings = [m for m in self.moments() if m[1] == AM]
        evenings = [m for m in self.moments() if m[1] == PM]
        self.assertEqual((len(mornings), len(evenings)), (3, 4))

        def check(result, facility_rows, total):
            self.assert_plan(result)
            self.assertNotIn(self.other, _values(result, "prescription_id"))
            self.assertFalse(other_observations & _values(result, "observation_id"))
            self.assertEqual(result["candidate_packet_count"], total)
            self.assertEqual(result["confirmed_copacked_lines"], [self.b])
            self.assertEqual(result["companion_names"], [dict(self.b, drug_name="合成薬B")])
            place, found = self.evidence(result, HOME)
            self.assertEqual(found, rows(at_home, 1, 1, evenings))
            self.assertEqual((place["place_kind"], place["candidate_packet_count"]), ("calendar", 4))
            if facility_rows:
                self.assertEqual({p["place"] for p in result["places"]}, {HOME, FACILITY})
                self.assertEqual(self.evidence(result, FACILITY)[1], facility_rows)
                self.assertEqual((result["confirmed_slot_count"], result["unconfirmed_slot_count"],
                                  result["complete"], result["unconfirmed"]), (7, 0, True, []))

        first = self.packets()
        check(first, rows(facility, 1, 1, mornings), 7)

        corrected = self.observe(FACILITY, AM, self.targets, count=2, supersedes=facility["observation_id"],
                                 expected_version=1, reason="合成の包数訂正")
        self.assertNotEqual(corrected["observation_id"], facility["observation_id"])
        second = self.packets()
        check(second, rows(corrected, 2, 2, mornings), 10)
        with self.assertRaises(Conflict):
            self.packets(revision=first["revision"])

        self.save({}, supersedes=corrected["observation_id"], expected_version=2, cancelled=True,
                  reason="合成の取消")
        third = self.packets()
        check(third, [], 4)
        with self.assertRaises(Conflict):
            self.packets(revision=second["revision"])
        # 施設の参照だけが消え、自宅の参照と予定の時点はそのまま。訂正前の版は復活しない。
        self.assertEqual(third["places"], [self.evidence(second, HOME)[0]])
        self.assertEqual(third["slots"], first["slots"])
        self.assertEqual((third["confirmed_slot_count"], third["unconfirmed_slot_count"], third["complete"]),
                         (4, 3, False))
        self.assertEqual([(u["day"], u["timing"], u["reason"], u["place"], u["target_lines"], u["observations"])
                          for u in third["unconfirmed"]],
                         [(day, AM, "no_observation", None, [self.a, self.b], []) for day, _ in mornings])

    def test_statement_count_does_not_grow_with_the_number_of_moments(self):
        counts = {}
        for days in (5, 19):
            self.course(days)
            self.observe_all()
            statements = []
            self.db.set_trace_callback(statements.append)
            try:
                result = self.packets()
            finally:
                self.db.set_trace_callback(None)
            self.assert_plan(result)
            self.assertEqual(result["confirmed_slot_count"], len(self.moments()))
            counts[len(result["slots"])] = len(statements)
        self.assertEqual(sorted(counts), [7, 35])
        self.assertGreater(counts[7], 0)
        self.assertEqual(counts[7], counts[35], counts)
