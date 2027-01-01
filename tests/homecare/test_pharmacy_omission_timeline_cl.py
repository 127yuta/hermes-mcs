"""#1735 C05・L02。前回交付しなかった薬を、理由を推測せず自動で戻さないこと。すべて合成。

二つの経路は別物で、片方の結果をもう片方の実測にしない。
- 純粋判定 `pharmacy_zero_dispense_followups.evaluate`: 合成の調整記録を辞書で渡すだけ。
- 製品のAPI: 調整記録なしの次回見通し・保存・再読・前回Doと、記録追加前後の候補を調べる。

次の三つは現在できないことで、正しい動作として固定しない。
- 調整記録がない製品の経路は欠落理由を示せない。L02は直前版にAがないため、欠落自体も出ない。
- C05の定期候補（`regular_copy`）はAも候補に含み、Zだけを指定した保存を受け付けない。
- C05の正解表は12/7より前の処方を持たない。12/7の処方そのものを元処方にすると、純粋判定は候補にできない。
  候補の検査では11/9の元処方をここで補う。

純粋判定は根拠のIDを返すだけで、正解表の「前々回28日と前回0」という表示は検査しない。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
from pharmacy_prescriptions import period_end
from pharmacy_zero_dispense_followups import evaluate
from rx_separate_testkit import separate_decision
from rx_testkit import line
from rx_timeline_cases import replay
from test_pharmacy_medication_changes import _copy, _drug, _world
from test_pharmacy_regular_history import _Routes
from test_pharmacy_zero_dispense_adjustments import _World as ZeroWorld

CODES = {"test-A-1": "690000101", "test-Z-1": "690000791"}
SOURCE_DAY = "2026-11-09"  # L02の継続指示の日。C05では補った元処方の日。
ACCESS = dict(patient_id=7, authorized=True)
REF = dict(source_prescription_id=31, source_prescription_version=1, source_position=1)
BUCKETS = ("candidates", "references", "excluded", "unresolved")


def _drugs(case, *keys, period={}):
    rows = []
    for number, key in enumerate(keys, 1):
        spec = case["lines"][key]
        rows.append(line(spec["name"], number, drug_code=CODES[spec["product"]], amount=spec["daily"],
                         unit=spec["unit"], days=spec["days"], timings=spec["timings"], per_day=1,
                         one_pack=True if spec["pack"] == "one_pack" else None, usage="1日1回朝食後", **period))
    return rows


def _groups(case, *keys):
    """正解表の包装指定。Aは一包化、Zは別包。"""
    return [dict(group_no=number, kind=case["lines"][key]["pack"], positions=[number],
                 timings=case["lines"][key]["timings"]) for number, key in enumerate(keys, 1)]


def _paper(case, ident, day, lines, version=1):
    return dict(ACCESS, prescription_id=ident, version=version, issued_on=day, lines=deepcopy(lines),
                voided_at=None, prescription_kind="regular", original_read=True, source_key=8,
                institution=case["entry"]["institution"], department=case["entry"]["department"])


def _record(previous, outcome):
    return dict(ACCESS, **REF, adjustment_id=4, version=1, prescription_id=previous["prescription_id"],
                prescription_version=previous["version"], category="residual", outcome=outcome, role="continue",
                scope="linked", cancelled_at=None)


class OmissionFollowupPureRule(TestCase):
    """純粋判定だけ。DBもAPIも通らない。"""

    def judge(self, papers, records):
        data = dict(prescriptions=papers, adjustments=records, decisions=[], confirmations=[])
        before = deepcopy(data)
        result = evaluate(7, 35, **data)
        self.assertEqual(data, before)
        self.assertEqual(result["status"], "ok")
        return result

    def only_candidate(self, papers, record):
        result = self.judge(papers, [record])
        candidate, = result["candidates"]
        revision = candidate["revision"]
        self.assertIsInstance(revision, str)
        self.assertTrue(revision)
        # 元の行と根拠だけを返す。日数・開始日・追加する行は持たない。
        self.assertEqual(candidate, dict(REF, revision=revision, evidence=[{
            key: record[key] for key in ("adjustment_id", "version", "prescription_id", "prescription_version",
                                         "outcome")}]))
        self.assertEqual([result[key] for key in BUCKETS[1:]], [[], [], []])
        self.assertEqual(self.judge(papers, [record])["candidates"], [candidate])
        # 今回の版が進むと、以前の確認対象とは別になる。
        newer = [dict(p, version=p["version"] + 1) if p["prescription_id"] == 35 else p for p in papers]
        self.assertNotEqual(self.judge(newer, [record])["candidates"][0]["revision"], revision)

    def nothing(self, papers, records):
        result = self.judge(papers, records)
        self.assertEqual([result[key] for key in BUCKETS], [[], [], [], []])

    def test_c05_candidate_needs_an_explicit_record_and_an_absent_drug(self):
        case = replay("C05")
        event, = case["events"]
        self.assertEqual({k: event["detail"][k] for k in ("prescribed", "delivered", "reason")},
                         {"prescribed": 28, "delivered": 0, "reason": "sufficient_stock"})
        self.assertEqual([(lot["amount"], lot["unit"]) for lot in case["stock"]], [(28, "日分")])
        self.assertEqual((case["entry"]["absent"], case["entry"]["reason"]), (["A"], None))
        self.assertEqual((case["expected"]["targets"], case["expected"]["untouched"]), (["A"], ["Z"]))
        both = _drugs(case, "A", "Z")
        source = _paper(case, 31, SOURCE_DAY, both)
        previous = _paper(case, 32, case["previous"]["issued_on"], both)
        current = _paper(case, 35, case["entry"]["issued_on"], _drugs(case, "Z"))
        record = _record(previous, "not_dispensed")

        self.only_candidate([source, previous, current], record)
        self.nothing([source, previous, current], [])
        listed = self.judge([source, previous, dict(current, lines=both)], [record])
        self.assertEqual((listed["candidates"], listed["excluded"]), ([], [dict(REF, reason="listed")]))

        # 前回の処方そのものを減数した形。候補にできないことは固定せず、黙って落とさないことだけを見る。
        same = self.judge([previous, current], [dict(record, source_prescription_id=32)])
        self.assertEqual(same["excluded"], [])
        self.assertTrue(same["candidates"] or same["unresolved"])

    def test_l02_record_is_not_taken_from_another_patient_or_an_old_edition(self):
        case = replay("L02")
        first, omitted = case["events"]
        self.assertEqual((first["effective"][:10], first["detail"]), (SOURCE_DAY, {"edition": 1, "days": 28}))
        self.assertEqual(omitted["detail"], {"edition": 2, "reason": "residual", "delivered": 0})
        self.assertEqual((case["previous"]["absent"], case["entry"]["absent"]), (["A"], ["A"]))
        source = _paper(case, 31, SOURCE_DAY, _drugs(case, "A", "Z"))
        old = _paper(case, 32, case["previous"]["issued_on"], _drugs(case, "A", "Z"))
        previous = _paper(case, 32, case["previous"]["issued_on"], _drugs(case, "Z"),
                          version=case["previous"]["version"])
        current = _paper(case, 35, case["entry"]["issued_on"], _drugs(case, "Z"), version=case["entry"]["version"])
        papers = [source, old, previous, current]
        record = _record(previous, "removed")

        self.only_candidate(papers, record)
        self.nothing(papers, [])
        self.nothing(papers, [dict(record, patient_id=8)])
        for denied in (dict(patient_id=8), dict(authorized=False), dict(void_kind="wrong_patient", voided_at=1)):
            self.nothing([dict(source, version=2, **denied) if "void_kind" in denied else dict(source, **denied),
                          old, previous, current], [record])
        for changed, records, reason in (
                (papers, [dict(record, prescription_version=1)], "previous_changed"),
                (papers + [dict(source, version=2, voided_at=1)], [record], "source_changed"),
                ([source, old, previous, dict(current, department="合成外科")], [record], "source_changed")):
            result = self.judge(changed, records)
            self.assertEqual((result["candidates"], result["unresolved"]), ([], [dict(REF, reason=reason)]))


class OmissionWithoutRecordProductRoute(TestCase):
    """調整の明示記録がないときと、後から記録が加わったときの製品の経路。"""

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "omission.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def site(self, case):
        return {key: case["entry"][key] for key in ("institution", "department")}

    def create_previous(self, case, day, period):
        return self.w.create(day, _drugs(case, "A", "Z", period=period), prep_groups=_groups(case, "A", "Z"),
                             **self.site(case))

    def previous_period(self, case):
        return {key: case["previous"][key] for key in ("started_on", "ended_on")}

    def reread(self, rx):
        """APIで再読した薬・日数・期間。"""
        item, = self.w.read(id=rx["prescription_id"])["items"]
        return [(row["drug_name"], row["days"], row["started_on"], row["ended_on"]) for row in item["lines"]]

    def current_values(self, case):
        return self.w.values(case["entry"]["issued_on"], _drugs(case, "Z"), prep_groups=_groups(case, "Z"),
                             **self.site(case))

    def assert_only_z(self, case, rows):
        """Zの製品・量・日数・時点はそのままで、期間や一包化は付かない。"""
        spec = case["lines"]["Z"]
        row, = rows
        self.assertEqual((row["drug_name"], row["drug_code"], row["dosage"]["amount"], row["days"], row["timings"]),
                         (spec["name"], CODES[spec["product"]], spec["daily"], spec["days"], spec["timings"]))
        self.assertEqual((row["started_on"], row["ended_on"], row["one_pack"] or False), (None, None, False))

    def preview_current(self, case):
        """試算は何も書かず、Aを行にも次回見通しにも足さない。"""
        values = self.current_values(case)
        sent, before = deepcopy(values), self.db.total_changes
        shown = self.w.write("prescription.preview", {"values": values, "next_regular_outlook": True})
        self.assertEqual((self.db.total_changes, values), (before, sent))
        self.assert_only_z(case, shown["lines"])
        outlook = shown["next_regular_outlook"]
        # 調整記録の取得は成功したが、記録のない欠落から非交付は推定しない。
        self.assertEqual((outlook["status"], outlook["zero_dispense_status"]), ("ready", "ok"))
        self.assertEqual({item["drug_name"] for item in outlook["current"] + outlook["details"]},
                         {case["lines"]["Z"]["name"]})
        self.assertEqual(shown["marks"]["lines"], [])
        self.assertNotIn("合成薬Z", str(shown["differences"]))
        self.assertNotIn("残薬", str(shown["differences"]))
        return shown

    def save_and_reread(self, case, body):
        preview = self.w.write("prescription.preview", body)
        body.update(separate_decision(preview) if "registration" in preview else {"expected_digest": preview["digest"]})
        body["request_key"] = f"{int(time.time() * 1000)}-synthetic-omission-{self.db.total_changes:06}"
        saved = self.w.saved_course(self.w.write("prescription.create", body)["record"])
        self.assert_only_z(case, saved["lines"])
        self.assertEqual([(g["kind"], g["positions"]) for g in saved["prep_groups"]], [("separate", [1])])
        return saved

    def regular_copy(self, case, previous):
        """定期候補からの前回Do。候補の行をすべて指定する形。"""
        day = case["entry"]["issued_on"]
        source, = self.w.regular(day)
        self.assertEqual(source["prescription_id"], previous["prescription_id"])
        return _copy(self.w, source, day, _drugs(case, "Z"), positions=source["positions"],
                     prep_groups=_groups(case, "Z"), **self.site(case))

    def assert_saved_routes(self, case, previous, others, *, regular=False):
        """手入力と前回Do（copied_from）でZだけを保存し、再読しても以前の版が変わらない。"""
        day = case["entry"]["issued_on"]
        stored = [self.w.saved_course(rx) for rx in (previous, *others)]
        shown = [self.reread(rx) for rx in (previous, *others) if rx["patient_id"] == self.w.pid]
        routes = {"manual": lambda: {"values": self.current_values(case)},
                  "do": lambda: _copy(self.w, previous, day, _drugs(case, "Z"), prep_groups=_groups(case, "Z"),
                                      **self.site(case))}
        if regular:
            routes["regular"] = lambda: self.regular_copy(case, previous)
        for name, body in routes.items():
            with self.subTest(route=name):
                saved = self.save_and_reread(case, body())
                if name != "manual":
                    self.assertEqual((saved["entry_method"], saved["copied_from"]),
                                     ("copy", previous["prescription_id"]))
                self.assertEqual([self.w.saved_course(rx) for rx in (previous, *others)], stored)
                self.assertEqual([self.reread(rx) for rx in (previous, *others) if rx["patient_id"] == self.w.pid],
                                 shown)
                # 次の経路が同じ前回版を使えるように、保存した分は取り消す。
                self.void(saved)

    def void(self, rx):
        self.w.write("prescription.void", {"id": rx["prescription_id"], "expected_version": rx["version"],
                                           "kind": "entry_error", "note": "合成"})

    def check_late_record(self, case, outcome):
        source = self.create_previous(case, SOURCE_DAY, {"started_on": SOURCE_DAY, "ended_on": "2026-12-06"})
        period = self.previous_period(case)
        previous = self.create_previous(case, case["previous"]["issued_on"], period)
        if outcome == "removed":
            previous = self.w.update(previous, lines=_drugs(case, "Z", period=period),
                                     prep_groups=_groups(case, "Z"), mixes=[])
        current = self.save_and_reread(case, {"values": self.current_values(case)})
        screen = _Routes(self.db, self.w.actor, self.w.pid)
        path = (f"zero-dispense-followups?patient={self.w.pid}&prescription={current['prescription_id']}"
                f"&version={current['version']}")
        self.assertEqual(screen.request(path)["candidates"], [])
        zero = ZeroWorld(self.db).save_zero(previous, source, outcome=outcome)["record"]
        item, = screen.request(path)["candidates"]
        self.assertEqual((item["state"], item["source_info"]["drug_name"], item["source_prescription_id"]),
                         ("pending", case["lines"]["A"]["name"], source["prescription_id"]))
        evidence, = item["evidence"]
        self.assertEqual((evidence["adjustment_id"], evidence["prescription_version"], evidence["outcome"]),
                         (zero["adjustment_id"], previous["version"], outcome))
        self.assert_only_z(case, self.w.saved_course(current)["lines"])

    def test_c05_listed_but_not_dispensed_after_registration(self):
        self.check_late_record(replay("C05"), "not_dispensed")

    def test_l02_removed_in_the_second_edition_after_registration(self):
        self.check_late_record(replay("L02"), "removed")

    def test_c05_previous_listing_shows_only_the_missing_drug_and_never_revives_it(self):
        case = replay("C05")
        previous = self.create_previous(case, case["previous"]["issued_on"], self.previous_period(case))
        # 別患者・別診療科・取消済みの新しい処方は比較元にしない。
        others = []
        for day, extra in (("2026-12-21", dict(patient_id=kit.patient(self.db, self.w.actor)["patient_id"])),
                           ("2026-12-22", {}), ("2026-12-23", dict(department="合成外科"))):
            values = self.w.values(day, [_drug("B")], **{**self.site(case), **extra})
            others.append(self.w.write("prescription.create", self.w.request(values))["record"])
        self.void(others.pop(1))

        shown = self.preview_current(case)
        self.assertEqual(shown["previous"]["prescription_id"], previous["prescription_id"])
        self.assertEqual(shown["line_pairs"], [[2, 1]])
        self.assertEqual([(row["position"], row["state"]) for row in shown["marks"]["missing"]], [(1, "missing")])
        self.assertEqual([(g["kind"], g["state"], g["previous_positions"]) for g in shown["marks"]["groups"]],
                         [("one_pack", "missing", [1])])
        # 差はAの記載なしと、Aの一包化がなくなったことの二つだけ。
        self.assertEqual(len(shown["differences"]), 2)
        self.assertTrue(all("合成薬A" in text and "合成薬B" not in text for text in shown["differences"]))
        self.assert_saved_routes(case, previous, others)

    def test_l02_missing_drug_is_not_restored_from_an_older_prescription(self):
        case = replay("L02")
        first = case["events"][0]["detail"]
        # 前々回は固定例の継続指示どおり11/9から28日。前回の版の期間とは重ねない。
        earlier = {"started_on": SOURCE_DAY, "ended_on": period_end(SOURCE_DAY, first["days"])}
        self.assertEqual(earlier["ended_on"], "2026-12-06")
        source = self.create_previous(case, SOURCE_DAY, earlier)
        later = self.previous_period(case)
        self.assertEqual(later, {"started_on": "2026-12-07", "ended_on": "2027-01-03"})
        previous = self.create_previous(case, case["previous"]["issued_on"], later)
        previous = self.w.update(previous, lines=_drugs(case, "Z", period=later), prep_groups=_groups(case, "Z"),
                                 mixes=[])
        self.assertEqual(previous["version"], case["previous"]["version"])

        shown = self.preview_current(case)
        self.assertEqual(shown["previous"]["prescription_id"], previous["prescription_id"])
        offered, = self.w.regular(case["entry"]["issued_on"])
        self.assertEqual([row["line"]["drug_name"] for row in offered["rows"]], [case["lines"]["Z"]["name"]])
        kept = [(case["lines"]["A"]["name"], first["days"], *earlier.values()), (case["lines"]["Z"]["name"], first["days"], *earlier.values())]
        latest = [(case["lines"]["Z"]["name"], case["lines"]["Z"]["days"], *later.values())]
        self.assertEqual((self.reread(source), self.reread(previous)), (kept, latest))
        self.assert_saved_routes(case, previous, [source], regular=True)
        self.assertEqual((self.reread(source), self.reread(previous)), (kept, latest))
