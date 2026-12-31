"""#1871 転院の追記だけの版は、監査にだけ残る登録の根拠が違っても同じ指示として扱う。

公開の処方APIだけを使う完全合成の一時DB。転院を示していない薬Bの継続を、後続の処方から照合する。
行や処方の内容、行の対応が変わった版は、これまでどおり「別の変更あり」にする。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_store import Conflict
import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world

EARLIER, ISSUED, NEXT, ASKED = "2025-12-08", "2026-01-05", "2026-01-20", "2026-01-31"
MOVED, LATER = "2026-02-01", "2026-04-01"
B = "合成薬B"
CODES = ["C1", "C2"]


def transfer(starts_on=MOVED):
    return {"relation": "care_transfer", "position": 1, "starts_on": starts_on, "timings": [],
            "confirmation": "confirmed", "evidence": "pharmacist"}


def drugs(day, *, timed=False):
    split = {"portions": ["1.5", "0.5"]} if timed else {}
    return [_drug("A", 1, slots=("morning", "evening"), amount="2", started_on=day, **split),
            _drug("B", 2, started_on=day)]


class TransferOnlyVersions(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "versions.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def reset(self):
        self.doCleanups()
        self.setUp()

    # ---- 次の薬Aと薬Bを持つ処方の作り方 ----
    def create(self, values, **params):
        return self.w.write("prescription.create", self.w.request(values, **params))["record"]

    def manual(self):
        return self.create(self.w.values(ISSUED, drugs(ISSUED)))

    def previous_do(self, source, **extra):
        return self.create(self.w.values(ISSUED, drugs(ISSUED), copied_from=source["prescription_id"], **extra),
                           expected_source_version=source["version"],
                           expected_previous_key=f"source:{source['source_id']}")

    def history_copy(self):
        return self.previous_do(self.w.create(EARLIER, drugs(EARLIER)))

    def adopted_regular(self):
        source = self.w.create(EARLIER, drugs(EARLIER))
        source = self.w.write("prescription.confirm-periods", {
            "id": source["prescription_id"], "expected_version": source["version"]})["record"]
        item, = self.w.regular(ISSUED)
        request = self.w.request(**_copy(self.w, item, ISSUED, drugs(ISSUED), positions=[1, 2]))
        return self.w.write("prescription.create", request)["record"]

    def timed_copy(self):
        """紙の原指示で時点コードを持つ処方の前回Do。写し先は紙の原本を持たない。"""
        rows = drugs(EARLIER, timed=True)
        paper = {"lines": [dict(
            rp_no=row["rp_no"], drug_name=row["drug_name"], drug_code=row["drug_code"],
            code_system=row["code_system"], usage=row["usage"], days=row["days"], **row["dosage"],
            portion_codes=codes) for row, codes in zip(rows, (CODES, []), strict=True)]}
        source = self.create(self.w.values(EARLIER, rows, paper_origin=paper))
        values = self.w.values(ISSUED, drugs(ISSUED, timed=True), copied_from=source["prescription_id"],
                               copy_row_ids=[1, 2])
        copied = self.create(values, expected_source_version=source["version"],
                             expected_previous_key=f"source:{source['source_id']}")
        self.assertEqual(copied["lines"][0]["portion_codes"], CODES)
        self.assertNotIn("paper_origin", copied)
        return copied

    PATHS = (("手入力", manual, False), ("前回Do", history_copy, False),
             ("前回定期の採用", adopted_regular, False), ("時点コードの前回Do", timed_copy, True))

    # ---- 継続と、複製元の訂正 ----
    def reread(self, rx):
        stored, = self.w.read(id=rx["prescription_id"])["items"]
        return stored

    def continued(self, source, *, timed):
        """``source`` のその版の薬Bを指して、継続を確認した次の処方。"""
        change = _item(role="continue", position=2, start=NEXT, timings=[], previous=_ref(source, 2))
        return self.create(self.w.values(NEXT, drugs(NEXT, timed=timed), changes=[change]))

    def correct(self, rx, *items, timed, lines=None, **fields):
        rx = self.reread(rx)
        if timed:
            fields.setdefault("copy_row_ids", [1, 2])
        return self.w.update(rx, lines=lines or rx["lines"], prep_groups=[], mixes=[],
                             medication_changes=list(items), **fields)

    def other_drug(self, rx):
        """``rx`` の薬Bの前回定期の判定と理由。"""
        item, = [item for item in self.w.regular(ASKED) if item["prescription_id"] == rx["prescription_id"]]
        row, = [row for row in item["rows"] if row["line"]["drug_name"] == B]
        return row["status"], sorted({reason for check in row["checks"] for reason in check["reasons"]})

    def confirm(self, rx):
        rx = self.reread(rx)
        return self.w.write("prescription.confirm-periods", {
            "id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def audited(self, rx, version):
        raw, = self.db.execute(
            "SELECT after_json FROM audit_events WHERE entity_id=? AND kind LIKE 'pharmacy.prescription.%' "
            "AND json_extract(after_json,'$.version')=?", (rx["prescription_id"], version)).fetchone()
        return json.loads(raw)

    # ---- 転院だけの版 ----
    def test_adding_redating_and_withdrawing_keeps_the_other_drug_continued(self):
        for label, make, timed in self.PATHS:
            with self.subTest(label):
                self.reset()
                source = make(self)
                rx = self.confirm(self.continued(source, timed=timed))
                before = self.other_drug(rx)
                self.assertEqual(before, ("eligible", []))
                steps = (("追加", [transfer()], {}),
                         ("日付の訂正", [transfer(LATER)],
                          {"medication_withdrawals": [{"number": 1, "reason": "correction"}]}),
                         ("撤回", [], {"medication_withdrawals": [{"number": 1, "reason": "withdrawn"}]}))
                for step, items, fields in steps:
                    with self.subTest(label=label, step=step):
                        self.correct(source, *items, timed=timed, **fields)
                        self.assertEqual(self.other_drug(rx), before)
                        self.confirm(rx)

    def test_the_audit_of_these_paths_differs_from_the_saved_record(self):
        """上の例が、監査にだけ残る項目の違いを実際に通ることを確かめる。"""
        for label, make, timed, created, corrected in (
                ("前回定期の採用", self.__class__.adopted_regular, False, "regular_copy", None),
                ("時点コードの前回Do", self.__class__.timed_copy, True, "copy_row_ids", "copy_row_ids")):
            with self.subTest(label):
                self.reset()
                source = make(self)
                saved = self.correct(source, transfer(), timed=timed)
                for key, version in ((created, 1), (corrected, saved["version"])):
                    if key:
                        self.assertIn(key, self.audited(source, version))
                        self.assertNotIn(key, self.reread(source))

    # ---- 内容や行の対応が変わった版 ----
    def assert_held(self, rx):
        status, reasons = self.other_drug(rx)
        self.assertEqual(status, "review", reasons)
        self.assertTrue(reasons)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.confirm(rx)

    def test_a_changed_line_with_the_transfer_still_holds_the_other_drug(self):
        for label, make, timed in self.PATHS:
            with self.subTest(label):
                self.reset()
                source = make(self)
                rx = self.confirm(self.continued(source, timed=timed))
                lines = self.reread(source)["lines"]
                self.correct(source, transfer(), timed=timed, lines=[lines[0], dict(lines[1], days=14)])
                self.assert_held(rx)

    def test_a_changed_row_correspondence_with_the_transfer_still_holds_the_other_drug(self):
        """内容が同じでも、薬Bの行を写し元と切り離した版は同じ指示と扱わない。"""
        source = self.timed_copy()
        rx = self.confirm(self.continued(source, timed=True))
        lines = self.reread(source)["lines"]
        saved = self.correct(source, transfer(), timed=True, copy_row_ids=[1, None])
        self.assertEqual(saved["lines"], lines)
        self.assert_held(rx)
