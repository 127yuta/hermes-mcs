"""旧包の回収・再セットの事実を、公開の影響一覧が使う入力へ限定して重ねる。すべて合成。

公開の読取経路は回収などの実績を受け取らないので、どの旧包も未確認のままになる。ここでは影響一覧が
``review_scope`` へ渡した入力をそのまま取り出し、同じ入力に ``handling`` を足した場合の範囲を比べる。
``handling`` は純粋関数の引数だけで、保存も API 入力もしない。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_api
import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_home_observations as home
import pharmacy_pack_review_scope as packs
import pharmacy_prescriptions as rx
from rx_testkit import line

DAY, STOP, LAST = "2026-01-10", "2026-01-11", "2026-01-13"
HOME, FACILITY = "自宅", "施設"
FACTS = ("collection", "removed", "repacked", "reset", "taken")


def _reference(value):
    return packs.Reference(*((value[k]["prescription_id"], value[k]["version"]) for k in ("change", "origin")),
                           (value["observation"]["observation_id"], value["observation"]["version"]),
                           (value["date"], value["timing"]), (value["place_kind"], value["place"]))


class PacketHandlingScope(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(resident=True, auth_method="session", staff_id=self.actor))
        drugs = [line(f"合成薬{name}", n, days=4, amount="2", per_day=2, timings=["morning", "evening"],
                      started_on=DAY, drug_code=f"69000000{n}") for n, name in enumerate("AB", 1)]
        group = dict(group_no=1, kind="one_pack", positions=[1, 2], timings=[], label="合成包", note="")
        self.old = rx.create(self.db, dict(patient_id=self.patient, issued_on=DAY, institution="合成医院",
                             lines=drugs, prep_groups=[group], mixes=[]), actor=self.actor)
        self.key = self.old["prescription_id"]
        self.dispense(1)
        self.visit = homecare_visits.create(self.db, kit.REGISTRY, dict(
            patient_id=self.patient, staff_id=self.actor, kind="pharmacy.home_visit", visit_date=DAY), actor=self.actor)
        read = homecare_api.read(self.db, "pharmacy/home-observations", {"patient": self.patient}, **self.options)
        self.targets = [{k: row[k] for k in (*home._IDS, "digest")} for row in read["targets"]]
        self.seen = {place: self.observe(place) for place in (HOME, FACILITY)}
        stop = dict(relation="stop", previous=dict(prescription_id=self.key, version=1, position=1),
                    timings=["evening"], starts_on=STOP, first_timing="evening", evidence="prescription",
                    confirmation="confirmed")
        values = dict(patient_id=self.patient, issued_on=STOP, institution="合成別院", prep_groups=[], mixes=[],
                      lines=[line("合成薬C", days=4, started_on=STOP, drug_code="690000003")],
                      medication_changes=[stop])
        self.change = rx.create(self.db, values, actor=self.actor, expected_digest=rx.draft(self.db, values)["digest"])

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)["record"]

    def dispense(self, version, **kind):
        order = self.write("dispensing.create", prescription=self.key, expected_version=version, **kind)
        self.write("dispensing.step", id=order["order_id"], step="input", action="done",
                   expected_version=order["version"])

    def observe(self, place, **request):
        values = dict(patient_id=self.patient, visit_id=self.visit["visit_id"], visit_version=self.visit["version"])
        if not request.get("cancelled"):
            values.update(place_kind="calendar", place=place, timing="evening", starts_on=DAY, ends_on=LAST,
                          result="set", source="direct", precision="minute", observed_at=DAY + "T10:00",
                          targets=self.targets)
        return self.write("home-observation.save", request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
                          values=values, **{"expected_version": 0, **request})

    def public(self):
        """公開の影響一覧と、その計算に使われた入力。読取りは何も書かず、実績を渡さない。"""
        calls, real = [], packs.review_scope

        def spy(old, changes, observations, **kwargs):
            self.assertEqual(kwargs, {})
            changes = list(changes)
            calls.append(deepcopy((old, changes, observations)))
            return real(old, changes, observations)

        current = rx.prescription(self.db, self.change["prescription_id"])
        params = dict(patient=self.patient, prescription=current["prescription_id"], version=current["version"])
        count = self.db.total_changes
        with patch.object(packs, "review_scope", spy):
            listing = homecare_api.read(self.db, "pharmacy/change-impact", params, **self.options)
        packets = homecare_api.read(self.db, "pharmacy/change-impact", dict(params, part="packets"), **self.options)
        self.assertEqual(self.db.total_changes, count)
        self.assertEqual(packets["handling"], {})
        self.assertNotIn("pack_review", listing["unavailable"])
        rows = {}
        for item in listing["items"]:
            for review in item.get("pack_review", ()):
                rows[_reference(review["reference"])] = {k: v for k, v in review.items()
                                                         if k not in ("reference", "medication_changes")}
        self.assertTrue(rows)
        for row in rows.values():
            self.assertEqual(row["handling"], {})
            self.assertIn("collection_unknown", row["reasons"])
            self.assertNotEqual(row["group"], "review")
        self.assertEqual(self.scope(calls, {}), rows)
        return rows, calls

    def scope(self, calls, facts):
        """取り出した入力の計算。実績の有無で対象の参照・薬・日付は増減せず、何も書かない。"""
        count, inputs, given = self.db.total_changes, deepcopy(calls), deepcopy(facts)
        rows = {}
        for old, changes, observations in calls:
            for row in packs.review_scope(old, changes, observations, handling=facts):
                rows[row.pop("reference")] = row
        self.assertEqual((self.db.total_changes, calls, facts), (count, inputs, given))
        return rows

    def assert_only(self, calls, baseline, facts):
        """渡した参照だけに実績が付き、ほかは公開と同じ。薬・対象日などは渡す前と変わらない。"""
        rows = self.scope(calls, facts)
        self.assertEqual(rows.keys(), baseline.keys())
        for ref, row in rows.items():
            if ref not in facts:
                self.assertEqual(row, baseline[ref], ref)
                continue
            self.assertEqual(row["handling"], {k: v for k, v in facts[ref].items() if k in FACTS})
            fixed = baseline[ref].keys() - {"group", "reasons", "handling"}
            self.assertEqual({k: row[k] for k in fixed}, {k: baseline[ref][k] for k in fixed})
            self.assertEqual(row.keys(), baseline[ref].keys())  # 残数・包数・服用の推定項目は増えない
        return rows

    def at(self, rows, place, change=None, origin=None, observation=None):
        change = change or (self.change["prescription_id"], 1)
        origin = origin or (self.key, 1)
        observation = observation or (self.seen[place]["observation_id"], 1)
        return {ref for ref in rows if (ref.change, ref.origin, ref.observation, ref.place[1])
                == (change, origin, observation, place)}

    def test_facility_facts_do_not_reach_home_and_each_fact_stays_separate(self):
        baseline, calls = self.public()
        facility, at_home = self.at(baseline, FACILITY), self.at(baseline, HOME)
        self.assertEqual(sorted(ref.moment for ref in facility), [(day, "evening") for day in (STOP, "2026-01-12", LAST)])
        self.assertEqual({ref.moment for ref in at_home}, {ref.moment for ref in facility})
        self.assertEqual(facility | at_home, baseline.keys())
        for ref in baseline:
            self.assertEqual((baseline[ref]["group"], baseline[ref]["reasons"], baseline[ref]["observed_set"]),
                             ("unknown", ["collection_unknown"], True))

        collected = dict(collection="collected")
        cases = [  # 実績、見直し区分、残る理由
            (collected, "review", []),
            (dict(collection="partial"), "unknown", ["partial"]),
            (dict(removed=True), "unknown", ["collection_unknown"]),
            (dict(repacked=True, reset=True), "unknown", ["collection_unknown"]),
            (dict(collected, removed=True), "review", []),
            (dict(collected, repacked=True), "unknown", ["reset_unknown"]),
            (dict(collected, repacked=True, reset=False), "unknown", ["not_reset"]),
            (dict(collected, repacked=True, reset=True), "review", []),
            (dict(collected, received=True, remaining=3), "review", []),
        ]
        for fact, group, reasons in cases:
            with self.subTest(fact=fact):
                rows = self.assert_only(calls, baseline, {ref: fact for ref in facility})
                for ref in facility:
                    self.assertEqual((rows[ref]["group"], rows[ref]["reasons"]), (group, reasons))
        # 1 日分だけ回収しても、同じ場所のほかの日には移らない。
        first = min(facility, key=lambda ref: ref.moment)
        self.assert_only(calls, baseline, {first: collected})

    def test_old_facts_stay_on_the_editions_they_were_given_for(self):
        baseline, calls = self.public()
        facts = {ref: dict(collection="collected", repacked=True, reset=True) for ref in baseline}
        old_refs = set(facts)

        # 変更側の処方の別版が後着する。旧版の参照は履歴に残り、現行版は未確認のまま。
        rx.update(self.db, self.change["prescription_id"], {"note": "合成の訂正"}, actor=self.actor, expected_version=1)
        later, calls = self.public()
        rows = self.assert_only(calls, later, facts)
        self.assertTrue(old_refs <= rows.keys())
        current = self.at(rows, HOME, change=(self.change["prescription_id"], 2)) | self.at(
            rows, FACILITY, change=(self.change["prescription_id"], 2))
        self.assertEqual(current, rows.keys() - old_refs)
        self.assertEqual({ref.moment for ref in current}, {ref.moment for ref in old_refs})
        self.assertEqual({rows[ref]["group"] for ref in old_refs}, {"history"})
        self.assertEqual({(rows[ref]["group"], tuple(rows[ref]["reasons"])) for ref in current},
                         {("unknown", ("collection_unknown",))})

        # 旧包の元の処方を訂正し、訂正後の版の分割調剤を足す。別の原本版の参照へは移らない。
        rx.update(self.db, self.key, {"note": "合成の訂正"}, actor=self.actor, expected_version=1)
        self.dispense(2, kind="partial")
        later, calls = self.public()
        rows = self.assert_only(calls, later, facts)
        self.assertTrue(old_refs <= rows.keys())
        newer = {ref for ref in rows if ref.origin == (self.key, 2)}
        self.assertTrue(newer)
        self.assertFalse(newer & old_refs)
        for ref in newer:
            self.assertEqual((rows[ref]["handling"], rows[ref]["group"] == "review"), ({}, False), ref)
            self.assertTrue({"collection_unknown", "target_unknown"} <= set(rows[ref]["reasons"]), rows[ref])

    def test_corrected_and_cancelled_observations_do_not_receive_old_facts(self):
        baseline, calls = self.public()
        facts = {ref: dict(collection="collected") for ref in baseline}
        home_id, facility_id = self.seen[HOME]["observation_id"], self.seen[FACILITY]["observation_id"]
        corrected = self.observe(HOME, supersedes=home_id, expected_version=1, reason="合成の訂正")
        self.observe(FACILITY, supersedes=facility_id, expected_version=1, cancelled=True, reason="合成の取消")
        later, calls = self.public()
        rows = self.assert_only(calls, later, facts)

        replaced = self.at(rows, HOME, observation=(corrected["observation_id"], corrected["version"]))
        self.assertEqual({ref.moment for ref in replaced}, {ref.moment for ref in self.at(baseline, HOME)})
        for ref in replaced:
            self.assertEqual((rows[ref]["handling"], rows[ref]["group"], rows[ref]["reasons"]),
                             ({}, "unknown", ["collection_unknown"]))
        previous = {ref for ref in rows if ref.observation in ((home_id, 1), (facility_id, 1))}
        self.assertEqual(previous, baseline.keys())
        for ref in previous:
            self.assertEqual((rows[ref]["group"], rows[ref]["current"], rows[ref]["observed_set"]),
                             ("history", False, False), ref)
        for ref in rows.keys() - previous - replaced:  # 取消の記録そのものは回収の確認にならない
            self.assertEqual((rows[ref]["handling"], rows[ref]["group"] == "review"), ({}, False), ref)
