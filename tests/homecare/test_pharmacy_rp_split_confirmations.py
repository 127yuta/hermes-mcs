"""#1865 #1735 C02 短縮しない薬の指示の確認を、剤の分離でもそのまま残す。すべて合成の台帳。"""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

import homecare_records as records
import homecare_testkit as kit
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
import test_pharmacy_pca_transfer as transfer
import test_pharmacy_rp_split_review as review

DAY = "2026-12-01"
HELD = dict(plan=None, error="rp_split.confirmation")


class SplitConfirmations(TestCase):
    # 回答済みの照会、分離案の試算、保存内容の組立ては既存の剤分離の試験と同じ。
    create = review.SplitReview.create
    write = review.SplitReview.write
    inquiry = review.SplitReview.inquiry
    reply = review.SplitReview.reply
    select = review.SplitReview.select
    preview = review.SplitReview.preview
    prepared = review.SplitReview.prepared

    def setUp(self):
        review.SplitReview.setUp(self)
        # 第1剤は内服B・A・C、第2剤は持続注射。Aだけを21日にすると、行は B・C・A・注射の順になる。
        self.spec["days_by_line"] = [dict(position=2, days=21)]
        self.lines = [self.oral("B"), self.oral("A"), self.oral("C"), transfer._drug(2)]
        self.proof = dict(status="confirmed", evidence_date=DAY, evidence_version="合成原本1",
                          confirmed_by=self.actor)

    def oral(self, name, rp=1, **fields):
        return line("合成薬" + name, rp, days=28, started_on=DAY, ended_on="2026-12-28", **fields)

    def pharmacist(self):
        return kit.staff(self.db, self.actor, "合成 薬剤師乙", codes=("pharmacy.pharmacist",))["staff_id"]

    def held(self, **extra):
        """分離案は理由を返して保留し、何も書かない。"""
        self.select(**extra)
        before = self.db.total_changes
        self.assertEqual(self.preview(), HELD)
        self.assertEqual(self.db.total_changes, before)

    def editions(self, rx):
        return [tuple(row) for row in self.db.execute(
            "SELECT version,ordinal,details FROM pharmacy_instructions WHERE owner_kind='prescription' AND owner_id=? "
            "ORDER BY version,ordinal", (rx["prescription_id"],))]

    def test_another_pharmacist_splits_and_every_check_keeps_its_author_evidence_and_date(self):
        crush = transfer._crush(3, self.proof)
        for scope in ("line", "rp"):
            with self.subTest(scope=scope):
                pca = transfer._pca(4, self.proof, scope=scope)
                if scope == "rp":
                    pca["targets"] = [dict(scope="rp", number=2)]
                rx = self.select(instructions=[pca, crush])
                first = self.editions(rx)
                other = self.pharmacist()
                shown = self.write("prescription.preview", staff=other, **self.base, rp_split_preview=self.spec)
                self.assertIsNone(shown["rp_split"]["error"])
                plan = shown["rp_split"]["plan"]
                numbers = {row["old_line"]: row["line_no"] for row in plan["trace"]}
                self.assertEqual(numbers, {1: 1, 2: 3, 3: 2, 4: 4})
                # 持続注射の剤は第2剤から第3剤へ番号が変わる。行と剤の番号のほかは元の指示のまま送る。
                orders = deepcopy(rx["instructions"])
                orders[0]["targets"] = [dict(scope="line", number=4) if scope == "line" else dict(scope="rp", number=3)]
                orders[1]["targets"] = [dict(scope="line", number=2)]
                values = {k: plan[k] for k in ("lines", "prep_groups", "mixes")}
                body = dict(self.base, values=dict(values, instructions=orders), rp_split=self.spec)
                body["expected_digest"] = self.write("prescription.preview", staff=other, **body)["digest"]
                saved = self.write("prescription.update", staff=other, **body)["record"]
                self.assertEqual([(row["drug_name"], row["days"], row["rp_no"]) for row in saved["lines"]],
                                 [("合成薬B", 28, 1), ("合成薬C", 28, 1), ("合成薬A", 21, 2),
                                  ("合成甲注", rx["lines"][3].get("days"), 3)])
                self.assertEqual(saved["instructions"], orders)
                self.assertEqual([item["value"]["confirmation"] for item in saved["instructions"]], [self.proof] * 2)
                # 旧版の指示は残り、監査には元の行との対応が残る。
                self.assertEqual(self.editions(rx)[:len(first)], first)
                event = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update' "
                                        "AND entity_id=?", (rx["prescription_id"],)).fetchone()
                self.assertEqual(sorted(row["old_line"] for row in json.loads(event[0])["rp_split"]["trace"]), [1, 2, 3, 4])
                # 分離後の版を別の薬剤師が複製しても、確認は移らない。
                copied = dict({k: saved[k] for k in ("lines", "prep_groups", "mixes", "instructions")},
                              patient_id=self.patient, issued_on="2026-12-29", copied_from=saved["prescription_id"])
                digest = prescriptions.draft(self.db, copied)["digest"]
                with self.assertRaisesRegex(ValueError, "invalid_fields"):
                    prescriptions.create(self.db, copied, actor=other, expected_digest=digest)

    def test_a_retained_check_survives_its_author_losing_the_qualification(self):
        self.select(instructions=[transfer._pca(4, self.proof)])
        other = self.pharmacist()
        records.update(self.db, "staff", self.actor, {"qualifications": ["core.clerk"]},
                       expected_version=1, actor=self.actor, registry=kit.REGISTRY)
        shown = self.write("prescription.preview", staff=other, **self.base, rp_split_preview=self.spec)
        self.assertIsNone(shown["rp_split"]["error"])

    def test_unconfirmed_and_contraindicated_states_stay_as_they_were(self):
        for status in ("unconfirmed", "unknown", "contraindicated"):
            proof = dict(self.proof, status=status) if status == "contraindicated" else dict(status=status)
            with self.subTest(status=status):
                rx = self.select(instructions=[transfer._crush(3, proof)])
                saved = self.write("prescription.update", **self.prepared(
                    instructions=[transfer._crush(2, proof)]))["record"]
                self.assertEqual(saved["instructions"][0]["value"]["confirmation"],
                                 rx["instructions"][0]["value"]["confirmation"])

    def test_a_check_reaching_the_shortened_drug_stays_held(self):
        for scope, target in [("line", dict(scope="line", number=2)), ("rp", dict(scope="rp", number=1)),
                              ("prescription", dict(scope="prescription"))]:
            for proof in (self.proof, dict(status="unconfirmed")):
                with self.subTest(scope=scope, status=proof["status"]):
                    item = transfer._crush(2, proof)
                    item["targets"] = [target]
                    self.held(instructions=[item])

    def test_ambiguous_correspondence_stays_held(self):
        # 同じ指示の二重登録は登録時に拒否される。同じ薬の行が二つあって位置が動くと、行の対応が定まらない。
        self.lines = [self.oral("B"), self.oral("A"), self.oral("B")]
        self.held(instructions=[transfer._crush(3, self.proof)])

    def test_the_common_check_needs_exactly_one_matching_check(self):
        item = transfer._crush(3, self.proof)
        course = dict(lines=self.lines, prep_groups=[], mixes=[], instructions=[item])
        self.assertTrue(instructions.confirmations_retained(course, course, {2}))
        for name, before, after in [("保存済みが二件", [item, item], [item, item]), ("分離後が二件", [item], [item, item]),
                                    ("分離後に無い", [item], []), ("分離前に無い", [], [item])]:
            with self.subTest(name):
                self.assertFalse(instructions.confirmations_retained(
                    dict(course, instructions=before), dict(course, instructions=after), {2}))

    def test_neither_preview_nor_save_accepts_a_new_or_changed_check(self):
        self.select(instructions=[transfer._pca(4, self.proof)])
        body = self.prepared(instructions=[transfer._pca(4, self.proof)])
        before = self.db.total_changes
        for name, proof in [("同じ薬剤師の別の根拠日", dict(self.proof, evidence_date="2026-12-02")),
                            ("確認を外す", dict(status="unconfirmed"))]:
            altered = deepcopy(body)
            altered["values"]["instructions"] = [transfer._pca(4, proof)]
            for op in ("preview", "update"):
                with self.subTest(name, op=op):
                    self.refused(op, altered)
        self.assertEqual(self.db.total_changes, before)

    def refused(self, op, body):
        if op == "preview":
            body = {k: v for k, v in body.items() if k != "expected_digest"}
        with self.assertRaisesRegex(ValueError, "invalid_fields") as error:
            self.write("prescription." + op, **body)
        self.assertEqual(error.exception.fields, ["rp_split.confirmation"])

    def test_save_collates_the_checks_again(self):
        self.select(instructions=[transfer._crush(3, self.proof)])
        body = self.prepared(instructions=[transfer._crush(2, self.proof)])
        before = self.db.total_changes
        # 試算を通った保存内容でも、保存の取引で同じ判定をやり直して止められる。
        with patch.object(instructions, "confirmations_retained", return_value=False):
            self.refused("update", body)
        self.assertEqual(self.db.total_changes, before)

    def test_an_ordinary_correction_also_refuses_the_check_on_the_shortened_drug(self):
        """分離の判定を外しても、短縮した薬の確認は通常の訂正の照合が引き継がせない。"""
        self.select(instructions=[transfer._crush(2, self.proof)])
        with patch.object(instructions, "confirmations_retained", return_value=True):
            with self.assertRaisesRegex(ValueError, "invalid_fields") as error:
                self.prepared(instructions=[transfer._crush(3, self.proof)])
        self.assertEqual(error.exception.fields, ["instructions.1.reconfirm"])

    def test_a_stored_check_missing_required_values_stays_held(self):
        rx = self.select(instructions=[transfer._pca(4, self.proof)])
        row, = self.db.execute("SELECT details FROM pharmacy_instructions WHERE owner_id=?", (rx["prescription_id"],))
        value = json.loads(row[0])
        del value["concentration"]
        stored = prescriptions.prescription

        def legacy(*args, **kwargs):
            record = stored(*args, **kwargs)
            for item in record.get("instructions", ()):
                item["value"] = value
            return record

        with patch.object(prescriptions, "prescription", legacy):
            self.assertEqual(self.preview(), dict(plan=None, error="instructions.1.targets"))

    def test_a_check_on_a_paper_origin_prescription_is_collated_with_its_source_rows(self):
        self.lines = self.lines[:3]
        crush = transfer._crush(3, self.proof)
        rx = transfer.TestPcaTransfer.create(self, self.lines, crush, paper_codes=[[], [], []])
        self.patient = rx["patient_id"]
        self.base["id"] = rx["prescription_id"]
        self.spec["inquiry_id"] = self.inquiry(rx)["inquiry_id"]
        shown = self.preview()
        self.assertIsNone(shown["error"], shown)
        number = next(row["line_no"] for row in shown["plan"]["trace"] if row["old_line"] == 3)
        self.assertEqual(number, 2)
        origin = deepcopy(rx["paper_origin"])
        origin["trace"]["row_ids"] = [row["original_line"] for row in
                                      sorted(shown["plan"]["trace"], key=lambda row: row["line_no"])]
        saved = self.write("prescription.update", **self.prepared(
            instructions=[transfer._crush(number, self.proof)], paper_origin=origin))["record"]
        self.assertEqual(saved["instructions"][0]["value"]["confirmation"], self.proof)
        self.assertEqual(saved["paper_origin"]["trace"]["row_ids"], origin["trace"]["row_ids"])
