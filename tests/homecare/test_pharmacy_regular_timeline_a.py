"""#1735 #1757 A01〜A06。時系列正解表の入力を公開の処方APIと製品の計算に通す。入力は全て合成。

日付と回数の期待値は正解表から書く。内部の理由コードは、判定を分けるものだけを確かめる。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_store import read_snapshot
import homecare_testkit as kit
import pharmacy_carryover as carry
import pharmacy_medication_review as review
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_continuation as continuation
from rx_timeline_cases import replay
from test_pharmacy_medication_changes import _drug, _item, _world
from test_pharmacy_schedule_proposal import _request

ONE_PACK = "ABCDEFGHIJK"
FIRST, LAST = "2027-01-04", "2027-01-31"
# 日ごとの予定回数まで展開するには、時点と一致する用法コードが要る。
USAGE = {("morning",): ("1011000400000000", "１日１回朝食後　服用"),
         ("morning", "evening"): ("1012040400000000", "１日２回朝夕食後　服用")}


class RegularTimelineA(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    # ---- 正解表の行を画面の入力へ写す ----

    def drugs(self, data, keys, **fields):
        """薬の名前・時点・日数・1日量は正解表の行のまま使う（Rp番号は画面の行順）。``fields`` は薬の記号ごとの日付。"""
        result = []
        for position, key in enumerate(keys, 1):
            line = data["lines"][key]
            code, usage = USAGE[tuple(line["timings"])]
            result.append(_drug(line["name"][-1], position, slots=line["timings"], days=line["days"],
                                amount=line["daily"], code=code, usage=usage, **fields.get(key, {})))
        return result

    def previous(self, data, keys, *, groups=(), confirmed=True):
        """前回の定期。開始と終了は正解表の previous を使い、確定は公開APIで行う。"""
        source = data["previous"]
        dates = {key: {"started_on": source.get("starts", {}).get(key, source["started_on"]),
                       "ended_on": source.get("ends", {}).get(key, source["ended_on"])} for key in keys}
        record = self.w.create(source["issued_on"], self.drugs(data, keys, **dates), prep_groups=list(groups))
        if not confirmed:
            return record
        return self.w.write("prescription.confirm-periods",
                            {"id": record["prescription_id"], "expected_version": record["version"]})["record"]

    def do_body(self, data, old, keys, *, issued, **extra):
        """前回Doの画面入力。日付欄は空のまま、定期開始日の提案を求める。保存済みの一包化の印は画面と同じく写す。"""
        source_id = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                                    (old["prescription_id"],)).fetchone()[0]
        marks = {line["drug_name"]: {"one_pack": line["one_pack"]} for line in old["lines"] if line.get("one_pack")}
        blank = {key: {"started_on": None, "ended_on": None, **marks.get(data["lines"][key]["name"], {})}
                 for key in keys}
        return {"values": self.w.values(issued, self.drugs(data, keys, **blank), copied_from=old["prescription_id"],
                                        **extra),
                "expected_source_version": old["version"], "expected_previous_key": f"source:{source_id}",
                "regular_starts": True}

    def preview(self, body):
        """提案は読取りだけで、何も保存しない。"""
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", body)
        self.assertEqual(self.db.total_changes, before)
        return shown

    def starts(self, body):
        plan = self.preview(body)["regular_starts"]
        return plan, {row["position"]: row for row in plan["lines"]}

    def proposed(self, plan):
        return {t["target"]["number"]: (t["on"], t["through"]) for t in (plan["carryover"] or {}).get("targets", ())}

    def check_start(self, row, decision, start, previous_end, reason=None):
        self.assertEqual((row["decision"], row["reference_started_on"], row["previous_ended_on"]),
                         (decision, start, previous_end))
        if reason:
            self.assertIn(reason, row["reasons"])
        else:
            self.assertEqual(row["reasons"], [])

    # ---- A01〜A06 ----

    def test_a01_twelve_drugs_keep_each_pack_without_reentering_it(self):
        data = replay("A01")
        keys = list(data["lines"])
        self.assertEqual(len(keys), data["expected"]["facts"]["products"])
        packed = [n for n, key in enumerate(keys, 1) if data["lines"][key]["pack"] == "one_pack"]
        self.assertEqual([keys[n - 1] for n in packed], list(ONE_PACK))
        group = {"kind": "one_pack", "group_no": 1, "positions": packed, "timings": ["morning"]}
        apart = {"kind": "separate", "group_no": 2, "positions": [keys.index("Z") + 1], "timings": []}
        old = self.previous(data, keys, groups=[group, apart])
        issued = data["entry"]["issued_on"]
        body = self.do_body(data, old, keys, issued=issued, prep_groups=[group, apart])
        plan, rows = self.starts(body)
        for n in range(1, 13):
            self.check_start(rows[n], "auto_initial", FIRST, "2027-01-03")
        self.assertEqual(self.proposed(plan), {n: (FIRST, LAST) for n in range(1, 13)})

        def packing():
            """今回は調剤方法を何も指定しない手入力の下書きで、前回の包装の引継ぎ結果を読む。"""
            draft = prescriptions.draft(self.db, self.w.values(issued, self.drugs(data, keys)))
            self.assertEqual(draft["prep_groups"], [])
            with read_snapshot(self.db):
                refs = review.preview_references(self.db, draft, {})
                result = carry.read(self.db, draft, refs, SimpleNamespace(allowed=None, care_events=None),
                                    row_keys=list(keys))
            return {r["row_key"]: [(p["previous"], p["members"], p["timing"], p["starts_on"], p["ends_on"], p["eligible"])
                                   for p in r["packing"]] for r in result["rows"]}

        carried = packing()
        for key in ONE_PACK:
            self.assertEqual(carried[key], [(["one_pack"], list(ONE_PACK), "morning", FIRST, LAST, True)], key)
        # 別包のZは別包のまま引き継ぎ、前回の一包化へ混ぜない。
        self.assertEqual(carried["Z"], [(["separate"], ["Z"], "morning", FIRST, LAST, True)])

    def test_a02_each_drug_continues_from_its_own_confirmed_end(self):
        data = replay("A02")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        plan, rows = self.starts(self.do_body(data, old, keys, issued=data["entry"]["issued_on"]))
        expected = data["expected"]["facts"]["starts"]
        a, b, z = (rows[keys.index(key) + 1] for key in "ABZ")
        # 処方日が翌日より後のAは確認待ちの参考値で、Bの遅い日に合わせない。
        self.check_start(a, "reference_only", expected["A"], "2026-12-31", "issued_on_after_next_day")
        self.assertEqual(a["before_issued_diff"], 3)
        self.check_start(b, "auto_initial", expected["B"], "2027-01-07")
        self.check_start(z, "auto_initial", FIRST, "2027-01-03")
        self.assertEqual(self.proposed(plan),
                         {keys.index("B") + 1: (expected["B"], "2027-02-04"), keys.index("Z") + 1: (FIRST, LAST)})

    def test_a03_early_delivery_does_not_move_the_start_to_the_delivery_day(self):
        data = replay("A03")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        issued, delivered = data["entry"]["issued_on"], data["events"][0]["detail"]["delivered_on"]
        body = self.do_body(data, old, keys, issued=issued)
        plan, rows = self.starts(body)
        expected = data["expected"]["facts"]["starts"]["A"]
        for n in (1, 2):
            self.check_start(rows[n], "auto_initial", expected, "2027-01-03")
        self.assertEqual(self.proposed(plan), {n: (expected, LAST) for n in (1, 2)})

        # 公開APIには交付日の入力欄がないので、交付日は純粋な継続判定へ直接渡す。
        def judge(**previous_line):
            entry = {"current_line": {"position": 1, "rp_no": 1, "line_kind": "regular", "days": 28,
                                      "direction": {"form": "1", "supplements": []}},
                     "previous_prescription": {"prescription_id": old["prescription_id"], "version": old["version"],
                                               "prescription_kind": "regular", "delivered_on": delivered,
                                               "period_confirmed_by": old["period_confirmed_by"],
                                               "period_confirmed_at": old["period_confirmed_at"]},
                     "previous_line": {"position": 1, "line_kind": "regular", "days": 28, "delivered_on": delivered,
                                       "direction": {"form": "1", "supplements": []}, **previous_line}}
            return continuation.evaluate_line({"issued_on": issued, "prescription_kind": "regular"}, entry)

        with_period = judge(started_on="2026-12-07", ended_on="2027-01-03")
        self.assertEqual((with_period["decision"], with_period["auto_started_on"]), ("auto_initial", expected))
        without_period = judge()
        self.assertEqual((without_period["decision"], without_period["auto_started_on"],
                          without_period["reference_started_on"]), ("reference_only", None, None))
        self.assertIn("substituted_date_forbidden", without_period["reasons"])

    def test_a04_late_issue_shows_the_gap_and_fills_no_date(self):
        data = replay("A04")
        keys = list(data["lines"])
        old = self.previous(data, keys)
        issued = data["entry"]["issued_on"]
        body = self.do_body(data, old, keys, issued=issued)
        plan, rows = self.starts(body)
        self.assertIsNone(plan["carryover"])
        for n in (1, 2):
            self.check_start(rows[n], "reference_only", FIRST, "2027-01-03", "issued_on_after_next_day")
            self.assertEqual(rows[n]["before_issued_diff"], data["expected"]["facts"]["gap_days"])
            self.assertTrue(rows[n]["paper_source_check_required"])
            self.assertEqual([(c["kind"], c["started_on"]) for c in rows[n]["start_choices"]],
                             [("from_previous_next_day", FIRST), ("specify_start_date", None)])

        # 本人が処方日を開始日に選んでも、1/4〜1/6の服用は作らない。
        for line in body["values"]["lines"]:
            line["started_on"] = issued
        shown = self.preview({"values": body["values"], "schedule_preview": _request({"position": 1, "days": 28})})
        for line in shown["schedule_preview"]["lines"]:
            self.assertEqual((line["after"]["first_dose"]["date"], line["after"]["planned_doses"]), (issued, 28))

    def test_a05_first_evening_does_not_add_the_first_morning(self):
        data = replay("A05")
        keys = list(data["lines"])
        entry = data["entry"]
        start, timing = data["events"][0]["detail"]["date"], entry["first_timing"]
        drugs = self.drugs(data, keys, **{key: {"started_on": start} for key in keys})
        values = self.w.values(entry["issued_on"], drugs)
        full = self.preview({"values": values, "schedule_preview": _request({"position": 1, "days": 28})})
        self.assertEqual(full["schedule_preview"]["lines"][0]["after"]["planned_doses"], 56)

        def check(shown, days):
            last = {28: LAST, 14: "2027-01-17"}[days]
            a, z = shown["schedule_preview"]["lines"]
            self.assertEqual(a["after"]["first_dose"], {"date": start, "timing": "evening"})
            self.assertEqual(a["after"]["last_dose"], {"date": last, "timing": "evening"})
            self.assertEqual((a["before"]["planned_doses"], a["after"]["planned_doses"]), (55, 2 * days - 1))
            # 対照のZは朝だけの28日のまま。
            self.assertEqual((z["before"]["planned_doses"], z["after"]["planned_doses"]), (28, 28))
            self.assertEqual(z["after"]["first_dose"], {"date": start, "timing": "morning"})

        # 画面の行には初回時点の欄がないので、同じ行への明示指示として入力する。
        values = self.w.values(entry["issued_on"], drugs,
                               changes=[_item(role="continue", start=start, first_timing=timing)])
        for days in (28, 14):
            with self.subTest(route="manual", days=days):
                check(self.preview({"values": values, "schedule_preview": _request({"position": 1, "days": days})}), days)

        # 訂正でも、登録済みの版の初回時点を保つ。
        saved = self.w.create(entry["issued_on"], drugs,
                              changes=[_item(role="continue", start=start, first_timing=timing)])
        for days in (28, 14):
            with self.subTest(route="correction", days=days):
                check(self.preview({"id": saved["prescription_id"], "expected_version": saved["version"], "values": {},
                                    "schedule_preview": _request({"position": 1, "days": days})}), days)

    def test_a06_unconfirmed_previous_period_stays_reference_only(self):
        data = replay("A06")
        keys = list(data["lines"])
        ended = data["events"][0]["detail"]["ended_on"]
        self.assertFalse(data["previous"]["confirmed"])
        issued = data["entry"]["issued_on"]
        blank = data["expected"]["facts"]["starts"]["A"]

        def never_confirmed():
            return self.previous(data, keys, confirmed=False)

        def unconfirmed_by_correction():
            """確定した版の期間を訂正すると、確定が外れる。"""
            wrong = {**data, "previous": {**data["previous"], "started_on": "2026-12-06", "ended_on": "2027-01-02"}}
            old = self.previous(wrong, keys)
            dates = {key: {"started_on": data["previous"]["started_on"], "ended_on": ended} for key in keys}
            old = self.w.update(old, lines=self.drugs(data, keys, **dates), prep_groups=[], mixes=[])
            self.assertIsNone(old["period_confirmed_at"])
            return old

        for route in (never_confirmed, unconfirmed_by_correction):
            with self.subTest(route=route.__name__):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old = route()
                body = self.do_body(data, old, keys, issued=issued)
                plan, rows = self.starts(body)
                self.assertIsNone(plan["carryover"])
                for n in (1, 2):
                    # 前回終了と翌日は参考として返るが、開始日の提案にはしない。
                    self.check_start(rows[n], "reference_only", FIRST, ended, "period_unconfirmed")
                    self.assertNotIn("start_choices", rows[n])
                # 同じ入力をそのまま登録しても、推定日は保存されない。
                request = self.w.request(body["values"], expected_source_version=body["expected_source_version"],
                                         expected_previous_key=body["expected_previous_key"])
                record = self.w.write("prescription.create", request)["record"]
                self.assertEqual([(line["started_on"], line["ended_on"]) for line in record["lines"]],
                                 [(blank, None)] * 2)

        # 対照: 前回を確定していれば、同じ入力で自動の初期値になる。
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        confirmed = self.previous(data, keys)
        plan, rows = self.starts(self.do_body(data, confirmed, keys, issued=issued))
        self.assertEqual(self.proposed(plan), {n: (FIRST, LAST) for n in (1, 2)})
