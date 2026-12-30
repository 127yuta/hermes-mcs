"""#1735 C05・L02。前回交付しなかった薬の欠落を、明示記録がある場合とない場合に分ける。すべて合成。

二つの経路は別物で、片方の結果をもう片方の実測にしない。
- 明示記録あり: 純粋判定 `pharmacy_zero_dispense_followups.evaluate` に合成の調整記録を渡すだけ。
  調整記録の保存とAPI接続（#1856）は製品にないため、製品全体では測っていない。
- 明示記録なし: 製品の `prescription.preview`。直前の処方版との記載の差だけを示し、理由は持たない。

C05の正解表は12/7の前回より前の処方を持たない。純粋判定は元処方・調整した回・今回の順に発行日が進むことを
求めるため、候補の検査では11/9の元処方をここで補い、補わない形は保留になることも確かめる。
純粋判定の結果は根拠のIDだけで、正解表の「前々回28日と前回0」という表示は検査しない。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
from pharmacy_zero_dispense_followups import evaluate
from rx_testkit import line
from rx_timeline_cases import replay
from test_pharmacy_medication_changes import _world

CODES = {"test-A-1": "690000101", "test-Z-1": "690000791"}
SOURCE_DAY = "2026-11-09"  # L02の継続指示の日。C05では補った元処方の日。
ACCESS = dict(patient_id=7, authorized=True)
REF = dict(source_prescription_id=31, source_prescription_version=1, source_position=1)


def _drugs(case, *keys):
    rows = []
    for number, key in enumerate(keys, 1):
        spec = case["lines"][key]
        rows.append(line(spec["name"], number, drug_code=CODES[spec["product"]], amount=spec["daily"],
                         unit=spec["unit"], days=spec["days"], timings=spec["timings"], per_day=1,
                         usage="1日1回朝食後"))
    return rows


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

    def only_candidate(self, result, record):
        candidate, = result["candidates"]
        # 元の行と根拠だけを返す。日数・開始日・追加する行は持たない。
        self.assertEqual(candidate, dict(REF, revision=candidate["revision"], evidence=[{
            key: record[key] for key in ("adjustment_id", "version", "prescription_id", "prescription_version",
                                         "outcome")}]))
        self.assertEqual([result[key] for key in ("references", "excluded", "unresolved")], [[], [], []])

    def nothing(self, result):
        self.assertEqual([result[key] for key in ("candidates", "references", "excluded", "unresolved")],
                         [[], [], [], []])

    def test_c05_undelivered_full_amount_needs_an_explicit_record(self):
        case = replay("C05")
        event, = case["events"]
        self.assertEqual((event["detail"]["prescribed"], event["detail"]["delivered"]), (28, 0))
        self.assertIsNone(case["entry"]["reason"])
        both = _drugs(case, "A", "Z")
        source = _paper(case, 31, SOURCE_DAY, both)
        previous = _paper(case, 32, case["previous"]["issued_on"], both)
        current = _paper(case, 35, case["entry"]["issued_on"], _drugs(case, "Z"))
        record = _record(previous, "not_dispensed")

        self.only_candidate(self.judge([source, previous, current], [record]), record)
        self.nothing(self.judge([source, previous, current], []))

        # 正解表のままの「前回の処方そのものを減数した」形は、元処方と調整した回が同じ日になり保留する。
        same = dict(record, source_prescription_id=32)
        result = self.judge([previous, current], [same])
        self.assertEqual(result["unresolved"], [dict(REF, source_prescription_id=32, reason="period_unknown")])
        self.assertEqual(result["candidates"], [])

    def test_l02_omission_in_the_previous_edition_is_found_only_from_its_record(self):
        case = replay("L02")
        edition = case["previous"]["version"]
        self.assertEqual(case["events"][1]["detail"], {"edition": 2, "reason": "residual", "delivered": 0})
        source = _paper(case, 31, SOURCE_DAY, _drugs(case, "A", "Z"))
        old = _paper(case, 32, case["previous"]["issued_on"], _drugs(case, "A", "Z"))
        previous = _paper(case, 32, case["previous"]["issued_on"], _drugs(case, "Z"), version=edition)
        current = _paper(case, 35, case["entry"]["issued_on"], _drugs(case, "Z"), version=case["entry"]["version"])
        papers = [source, old, previous, current]
        record = _record(previous, "removed")

        self.only_candidate(self.judge(papers, [record]), record)
        self.nothing(self.judge(papers, []))
        # 別の患者の同じ記録は使わない。旧版に付いた記録は現在の版の根拠にしない。
        self.nothing(self.judge(papers, [dict(record, patient_id=8)]))
        stale = self.judge(papers, [dict(record, prescription_version=1)])
        self.assertEqual((stale["candidates"], stale["unresolved"]), ([], [dict(REF, reason="previous_changed")]))


class OmissionWithoutRecordProductRoute(TestCase):
    """調整の明示記録がないときの製品の経路。"""

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "omission.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def create(self, case, day, *keys):
        entry = case["entry"]
        return self.w.create(day, _drugs(case, *keys), institution=entry["institution"],
                             department=entry["department"])

    def preview_current(self, case):
        entry = case["entry"]
        values = self.w.values(entry["issued_on"], _drugs(case, "Z"), institution=entry["institution"],
                               department=entry["department"])
        sent, before = deepcopy(values), self.db.total_changes
        shown = self.w.write("prescription.preview", {"values": values})
        self.assertEqual((self.db.total_changes, values), (before, sent))
        self.assertEqual([row["drug_name"] for row in shown["lines"]], ["合成薬Z"])
        return shown

    def test_c05_previous_listing_shows_the_missing_drug_without_a_reason(self):
        case = replay("C05")
        previous = self.create(case, case["previous"]["issued_on"], "A", "Z")
        stored = self.w.saved_course(previous)
        shown = self.preview_current(case)
        self.assertEqual(shown["previous"]["prescription_id"], previous["prescription_id"])
        self.assertEqual([(row["position"], row["state"]) for row in shown["marks"]["missing"]], [(1, "missing")])
        self.assertIn("合成薬A", shown["marks"]["missing"][0]["text"])
        self.assertNotIn("残薬", str(shown["differences"]))
        self.assertEqual(self.w.saved_course(previous), stored)

    def test_l02_previous_edition_without_the_drug_leaves_nothing_to_flag(self):
        case = replay("L02")
        source = self.create(case, SOURCE_DAY, "A", "Z")
        previous = self.create(case, case["previous"]["issued_on"], "A", "Z")
        previous = self.w.update(previous, lines=_drugs(case, "Z"), prep_groups=[], mixes=[])
        self.assertEqual(previous["version"], case["previous"]["version"])
        stored = [self.w.saved_course(rx) for rx in (source, previous)]

        shown = self.preview_current(case)
        # 直前版との差にはAが出ない。欠落を理由から追うには明示記録（未接続）が要る。
        self.assertEqual(shown["previous"]["prescription_id"], previous["prescription_id"])
        self.assertEqual((shown["marks"]["missing"], shown["differences"]), ([], []))
        self.assertEqual([self.w.saved_course(rx) for rx in (source, previous)], stored)
