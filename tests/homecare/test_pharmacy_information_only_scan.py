"""残薬確認（421）を含むお薬手帳を公開 prescription.scan で読み、残薬照合の件数と read_id の発行可否を確かめる。すべて合成。

421 は本文を残さず、存在と件数だけを扱う。数えるかは属する調剤の出所（自局、5・11 の作成者）で決まり、
421 自身の作成者（1=医療関係者、2=患者等、8=その他、9=不明）では絞らない。件数は医療関係者の確認件数ではない。
以前の版は 1 だけを数える合否基準だったが、#1796（存在・件数のみ分離保持）と test_pharmacy_techo の
test_notices_leave_counts_without_their_contents_or_entry_dates（作成者 8 も 1 件）に合わせて改めた。"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_settings
import homecare_store
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_residual_adjustments as adjustments
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import INSTITUTION, PATIENT, encode, oral_rp

NON_MEDICAL = ("2", "8", "9")
BODY = "非転記の合成残薬"
LINES = (False, True)  # 421 だけの調剤と、薬品行のある調剤
# 院外処方箋（JAHIS11）の完全合成のコード。患者は台帳の合成患者と一致する。
RX = ("\r\n".join([
    "JAHIS11", "1,1,9100003,13,合成診療所", "4,1,,合成科", "5,,,合成 医師", "11,,合成 花子,", "12,2", "13,3300101",
    "22,99989898", "23,TESTPOLICY,TESTID,1,01", "51,5081217", "81,1,1,合成の指示",
    "101,1,1,,14", "111,1,1,,１日２回朝夕食後　服用,2", "181,1,1,4,合成の指示,,",
    "201,1,1,1,2,690000001,合成薬A錠５ｍｇ,2,1,錠", "281,1,1,1,1,合成の指示,"]) + "\r\n\x1a").encode("cp932")


def book(*, version="JAHISTC08,1", date_by="1", pharmacy_by="1", residual_by=("1",), drugs=False,
         code="9000001", patient=True, notes=()):
    """調剤 1 回分。``residual_by`` は 421 レコードごとの作成者区分、``notes`` は 421 の前に置く注意。"""
    rows = [version, *([PATIENT] if patient else []), f"5,R061201,{date_by}",
            f"11,合成薬局 本店,13,4,{code},,,,{pharmacy_by}", *([INSTITUTION, *oral_rp(1)] if drugs else ()), *notes,
            *(f"421,{BODY}{number},{creator}" for number, creator in enumerate(residual_by, 1))]
    return encode(rows)


def read_ids(answer):
    return [draft["read_id"] for draft in answer["drafts"] if draft.get("read_id")]


class InformationOnlyScanTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        connection = closing(kit.connect(Path(folder.name) / "homecare.db"))
        self.db = connection.__enter__()
        self.addCleanup(connection.__exit__, None, None, None)
        self.admin = kit.first_staff(self.db, admin=True)["staff_id"]
        self.clerk = kit.staff(self.db, self.admin)["staff_id"]
        self.patient = kit.patient(self.db, self.admin, birth_date="1955-01-01")["patient_id"]
        self.other = kit.patient(self.db, self.admin, name="合成 別患者")["patient_id"]
        self.setting(session.SETTING_ENABLED, True)
        self.setting(session.SETTING_CODE, "1349000001")
        self.store = session.Store()
        for target, name, value in ((products, "_lookup", origin.lookup), (session, "STORE", self.store),
                                    (session, "_candidate_lookup", lambda codes, names: {})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.store.discard_staff, self.admin)
        self.addCleanup(self.store.discard_staff, self.clerk)
        self.prescription_id = prescriptions.create(
            self.db, {"patient_id": self.patient, "issued_on": "2027-01-04",
                      "lines": [line("合成薬A錠５ｍｇ", days=28)]}, actor=self.admin)["prescription_id"]

    def setting(self, key, value):
        current = self.db.execute("SELECT version FROM homecare_settings WHERE key=?", (key,)).fetchone()
        with homecare_store.transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.admin, [
                {"key": key, "value": value, "expected_version": current["version"] if current else 0}],
                reason="合成の理由", admin=True, resident=True)

    def scan(self, *raws, scan_id=None, staff=None, actor=None, patient=None, allowed=None):
        """画面の写真経路と同じ公開操作。読取り器の結果だけを合成し、何も保存しないことも確かめる。"""
        staff_id = self.clerk if staff is None else staff
        before = self.db.total_changes
        answer = homecare_api.write(
            self.db, "pharmacy/prescription.scan",
            {"actor": staff_id if actor is None else actor,
             "patient_id": self.patient if patient is None else patient, "scan_id": scan_id,
             "unreadable": 0, "symbols": [(raw, None) for raw in raws]},
            registry=kit.REGISTRY, allowed=allowed,
            actor_context={"staff_id": staff_id, "resident": True, "auth_method": "session"})
        self.assertEqual(self.db.total_changes, before, "読取りで処方・交付・残薬を作った")
        return answer

    def projection(self, answer):
        """読取り結果を残薬照合へ渡す。421 は件数だけが届き、本文・実測の残薬・減数には変わらない。"""
        before = self.db.total_changes
        result = adjustments.read(self.db, self.patient, self.prescription_id, techo_drafts=answer)
        self.assertEqual(self.db.total_changes, before)
        self.assertNotIn(BODY, repr(answer) + repr(result))
        instructions = result["original_instructions"]
        self.assertIs(instructions["applied_reduction"], False)
        techo = instructions["techo_421"]
        self.assertEqual(set(techo), {"present", "count", "converted_to_measured"})
        self.assertIs(techo["converted_to_measured"], False)
        self.assertIs(techo["present"], bool(techo["count"]))
        return result

    def reconciled(self, answer):
        return self.projection(answer)["original_instructions"]["techo_421"]["count"]

    def test_own_information_only_record_keeps_a_count_without_a_draft_or_read_id(self):
        for staff in (self.clerk, self.admin):
            with self.subTest(staff=staff):
                answer = self.scan(book(), staff=staff)
                self.assertEqual((answer["reason"], answer["blocked"], answer["patient"]), ("complete", None, "match"))
                self.assertEqual(answer["drafts"], [])
                self.assertEqual((answer["prescription_count"], answer["rp_count"], answer["line_count"]), (0, 0, 0))
                self.assertEqual(answer["information_only_421"], 1)
                self.assertEqual(self.reconciled(answer), 1)
                # 同じコードの撮り直しで件数は増えない。
                again = self.scan(book(), staff=staff, scan_id=answer["scan_id"])
                self.assertEqual((again["information_only_421"], self.reconciled(again)), (1, 1))

    def test_another_pharmacy_is_never_counted_or_issued(self):
        for drugs in LINES:
            with self.subTest(drugs=drugs):
                answer = self.scan(book(code="9000002", drugs=drugs))
                self.assertNotIn("information_only_421", answer)
                self.assertEqual(read_ids(answer), [])
                self.assertEqual([d["blocked"] for d in answer["drafts"]], ["not_own_pharmacy"] if drugs else [])
                self.assertEqual(self.reconciled(answer), 0)

    def test_without_an_own_pharmacy_code_nothing_is_counted_or_issued(self):
        self.setting(session.SETTING_CODE, "")
        for drugs in LINES:
            with self.subTest(drugs=drugs):
                answer = self.scan(book(drugs=drugs))
                self.assertNotIn("information_only_421", answer)
                self.assertEqual(read_ids(answer), [])
                self.assertEqual(answer["blocked"], "institution_code_unset" if drugs else None)
                self.assertEqual(self.reconciled(answer), 0)

    def test_a_dispensing_without_medical_provenance_is_never_counted_or_issued(self):
        cases = [(field, creator) for field in ("date_by", "pharmacy_by") for creator in NON_MEDICAL]
        for field, creator in cases:
            for drugs in LINES:
                with self.subTest(field=field, creator=creator, drugs=drugs):
                    answer = self.scan(book(**{field: creator}, drugs=drugs))
                    self.assertNotIn("information_only_421", answer)
                    self.assertEqual(read_ids(answer), [])
                    self.assertEqual([d["blocked"] for d in answer["drafts"]],
                                     ["creator_unverified"] if drugs else [])
                    self.assertEqual(self.reconciled(answer), 0)

    def test_a_patient_handover_is_not_this_pharmacy_dispensing(self):
        for drugs in LINES:
            with self.subTest(drugs=drugs):
                answer = self.scan(book(version="JAHISTC08,2", residual_by=("2",), drugs=drugs))
                self.assertEqual(answer["blocked"], "not_dispensed_here")
                self.assertNotIn("information_only_421", answer)
                self.assertEqual(read_ids(answer), [])
                self.assertEqual(self.reconciled(answer), 0)

    def test_the_421_creator_changes_neither_the_count_nor_anything_else(self):
        for drugs in LINES:
            baseline = self.scan(book(residual_by=("1",), drugs=drugs))
            expected = self.projection(baseline)
            for creator in NON_MEDICAL:
                with self.subTest(creator=creator, drugs=drugs):
                    answer = self.scan(book(residual_by=(creator,), drugs=drugs))
                    self.assertEqual(self.reconciled(answer), 1)
                    self.assertEqual(self.projection(answer), expected)
                    self.assertEqual(answer.get("information_only_421", 0), int(not drugs))
                    self.assertEqual(len(read_ids(answer)), int(drugs))
                    self.assertEqual([(d["blocked"], d["record"]) for d in answer["drafts"]],
                                     [(d["blocked"], d["record"]) for d in baseline["drafts"]])

    def test_every_421_record_is_counted_whoever_wrote_it(self):
        for drugs in LINES:
            with self.subTest(drugs=drugs):
                answer = self.scan(book(residual_by=("1", *NON_MEDICAL), drugs=drugs))
                self.assertEqual(len(read_ids(answer)), int(drugs))
                self.assertEqual(self.reconciled(answer), 4)

    def test_patient_written_cautions_leave_the_drug_lines_usable(self):
        notes = ("401,非転記の合成注意,2",)
        plain, = self.scan(book(residual_by=(), drugs=True))["drafts"]
        answer = self.scan(book(residual_by=("2",), drugs=True, notes=notes))
        draft, = answer["drafts"]
        self.assertEqual((draft["blocked"], draft["record"]), (None, plain["record"]))
        self.assertTrue(draft["read_id"])
        self.assertNotIn("非転記の合成注意", repr(answer))
        self.assertEqual(self.reconciled(answer), 1)

    def test_drug_lines_carry_the_count_on_the_draft_and_issue_a_read_id(self):
        answer = self.scan(book(drugs=True))
        draft, = answer["drafts"]
        self.assertIsNone(draft["blocked"])
        self.assertTrue(draft["record"] and draft["read_id"])
        self.assertNotIn("information_only_421", answer)
        self.assertEqual([c["count"] for c in draft["checks"] if c.get("record") == "421"], [1])
        self.assertEqual(self.reconciled(answer), 1)

    def test_an_unverified_patient_is_marked_and_a_different_patient_is_refused(self):
        unverified = self.scan(book(patient=False))
        self.assertEqual((unverified["patient"], unverified["blocked"], unverified["information_only_421"]),
                         ("unknown", None, 1))
        self.assertEqual(self.reconciled(unverified), 1)
        # 未照合の資料は、ほかの資料と一緒には採用しない。
        together = self.scan(book(patient=False), RX)
        self.assertEqual((together["blocked"], read_ids(together)), ("patient_unverified", []))
        self.assertNotIn("information_only_421", together)
        self.assertEqual(self.reconciled(together), 0)
        mismatch = self.scan(book(), patient=self.other)
        self.assertEqual((mismatch["patient"], mismatch["blocked"]), ("mismatch", "patient_mismatch"))
        self.assertNotIn("information_only_421", mismatch)
        self.assertEqual(self.reconciled(mismatch), 0)

    def test_a_paper_prescription_read_together_is_judged_independently(self):
        cases = (("own", {}, "1349000001", 1), ("another_pharmacy", {"code": "9000002"}, "1349000001", 0),
                 ("patient_authored_header", {"date_by": "2"}, "1349000001", 0),
                 ("own_code_unset", {}, "", 0))
        for name, changes, own_code, expected in cases:
            self.setting(session.SETTING_CODE, own_code)
            for order, raws in (("book_first", (book(**changes), RX)), ("paper_first", (RX, book(**changes)))):
                with self.subTest(name=name, order=order):
                    answer = self.scan(*raws)
                    draft, = answer["drafts"]
                    self.assertEqual((answer["blocked"], draft["source_kind"], draft["blocked"]), (None, "rx", None))
                    self.assertTrue(draft["read_id"])
                    self.assertFalse(any(c.get("record") == "421" for c in draft["checks"]))
                    self.assertEqual(answer.get("information_only_421", 0), expected)
                    self.assertEqual(self.reconciled(answer), expected)

    def test_scope_and_operator_are_required_before_any_read_id(self):
        homecare_links.link(self.db, self.patient, 11, actor=self.admin)
        with self.assertRaises(ValueError):
            self.scan(book(drugs=True), allowed={12})
        with self.assertRaisesRegex(ValueError, "^actor_required$"):
            self.scan(book(drugs=True), actor=self.admin)
        self.assertEqual((len(self.store._scans), len(self.store._reads)), (0, 0))
        self.assertEqual(len(read_ids(self.scan(book(drugs=True), allowed={11}))), 1)
