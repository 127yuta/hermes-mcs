"""#1865 回答の反映を確定した後の訂正で、保存済みの期間の選択をどの薬に保つか。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_identity と同じ。同じ剤の A・B で A の扱いを選んで保存し、回答の反映を
確定してから訂正する。B だけの変更では A の期間と手持ちの使用日を保つ。A 自体の変更、別の処方への反映、
監査記録の欠落では採用しない。照会の状態や反映の扱いそのものはここでは確かめない。"""
import time
from unittest import TestCase
import uuid

from rx_testkit import line
import test_pharmacy_residual_course_identity as identity
import test_pharmacy_residual_course_session as session

A, B = identity.A, identity.B
COURSE, SUPPLY = identity.partition.COURSE, identity.partition.SUPPLY
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "course", "choice", "split", "choose", "chosen", "correct", "read_decisions",
          "assert_selected", "assert_review", "use_seven_days")


def _planned(row):
    return row["planned_days"], row["started_on"], row["ended_on"]


class ResidualCourseOtherUpdates(TestCase):
    def resolve(self, status="partial", target=None):
        """薬剤師が A の回答の反映を確定する。``target`` を省くと選択を保存した処方。"""
        target = target or self.stored()
        body = {"id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": status,
                "reflected_prescription_id": target["prescription_id"], "prescription_version": target["version"]}
        if status == "partial":
            body["reflected_scope"] = A
        self.refused("事務", "inquiry.resolve", body, "pharmacist_required")
        self.ok("薬剤師", "inquiry.resolve", body)

    def reflected(self, action, status="partial"):
        """A を選んで保存し、反映を確定する。確定の直後は選択が残っていることを確かめる。"""
        self.choose({1: action})
        self.resolve(status)
        rows, decisions = self.read_decisions()
        self.assert_selected(rows, decisions, 1, self.chosen(), action)

    # ---- B だけの変更 ----
    def note_on_b(self, text="合成のBのメモ"):
        a, b = self.stored()["lines"]
        return self.correct([identity._line(a, a["rp_no"]), identity._line(b, b["rp_no"], comment=text)])

    def period_of_b(self):
        a, b = self.stored()["lines"]
        return self.correct([identity._line(a, a["rp_no"]),
                             identity._line(b, b["rp_no"], days=14, ended_on="2027-01-17")])

    def second_answer_shortens_b(self):
        """別の照会の回答で、薬剤師が B の短縮を選んで分離案を保存する。"""
        self.rx = self.stored()
        self.answer_21_days(B)
        target, spec, answer = self.split([self.choice(2, "shorten")])
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        return self.ok("薬剤師", "prescription.update", body)["record"]

    def assert_a_kept_after(self, change, action):
        before_a = self.stored()["lines"][0]
        corrected = change()
        a = corrected["lines"][0]
        self.assertEqual({k: v for k, v in a.items() if k != "rp_no"},
                         {k: v for k, v in before_a.items() if k != "rp_no"})
        rows, decisions = self.read_decisions()
        with self.subTest("Aの期間"):
            self.assert_selected(rows, decisions, 1, self.chosen(), action)
        if action == "residual_first":
            with self.subTest("手持ちの使用日"):
                self.assertEqual(self.use_seven_days(corrected), (session.DAY, "2027-01-10"))
        self.assertEqual(self.stored()["lines"], corrected["lines"])
        return rows, decisions

    def test_a_note_or_period_correction_of_b_keeps_the_reflected_choice_of_a(self):
        for change in (self.note_on_b, self.period_of_b):
            for action in SUPPLY:
                for status in ("partial", "reflected"):
                    with self.subTest(change=change.__name__, action=action, status=status):
                        self.setUp()
                        self.reflected(action, status)
                        self.assert_a_kept_after(getattr(self, change.__name__), action)

    def test_a_second_answer_shortening_b_keeps_both_choices(self):
        for action in SUPPLY:
            with self.subTest(action=action):
                self.setUp()
                self.reflected(action)
                rows, decisions = self.assert_a_kept_after(self.second_answer_shortens_b, action)
                with self.subTest("Bの期間"):
                    self.assertEqual((decisions.get(2, {}).get("status"), decisions.get(2, {}).get("action")),
                                     ("selected", "shorten"))
                    self.assertEqual(_planned(rows[2]), COURSE["shorten"])

    def test_the_same_corrections_before_reflection_keep_the_choice_of_a(self):
        """対照。反映を確定していなければ、B の訂正の後も A は変わらない。"""
        for change in ("note_on_b", "period_of_b"):
            for action in SUPPLY:
                with self.subTest(change=change, action=action):
                    self.setUp()
                    self.choose({1: action})
                    self.assert_a_kept_after(getattr(self, change), action)

    # ---- 採用しない場合 ----
    def assert_a_not_adopted(self):
        rows, decisions = self.read_decisions()
        self.assert_review(rows, decisions, 1)
        return rows

    def test_changing_a_itself_after_reflection_reviews_a(self):
        changes = {"期間": {"days": 14, "ended_on": "2027-01-17"}, "条件のある備考": {"comment": "不定期"}}
        for name, fields in changes.items():
            for action in SUPPLY:
                with self.subTest(name, action=action):
                    self.setUp()
                    self.reflected(action)
                    a, b = self.stored()["lines"]
                    corrected = self.correct([identity._line(a, a["rp_no"], **fields),
                                              identity._line(b, b["rp_no"])])
                    self.assert_a_not_adopted()
                    self.assertEqual(self.stored()["lines"], corrected["lines"])

    def test_an_answer_reflected_to_another_prescription_is_not_adopted(self):
        for action in SUPPLY:
            with self.subTest(action=action):
                self.setUp()
                self.choose({1: action})
                values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成病院",
                          "department": "合成内科", "issued_on": session.DAY, "prep_groups": [], "mixes": [],
                          "lines": [line(A, 1, amount="2", usage=session.USAGE, days=21, started_on=session.DAY,
                                         ended_on=session.SHORT_END, drug_code="690000001")]}
                digest = self.reading("薬剤師", "prescription.preview", {"values": values})["digest"]
                other = self.ok("薬剤師", "prescription.create", {
                    "values": values, "expected_digest": digest,
                    "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"})["record"]
                self.resolve("reflected", other)
                self.assert_a_not_adopted()
                self.note_on_b()
                self.assert_a_not_adopted()

    def drop_audit(self, kind, entity, index):
        """製品の経路では監査記録を消せない。欠けた状態は、一時DBの保護を外して指定の1件を除いて作る。"""
        events = [row[0] for row in self.db.execute(
            "SELECT rowid FROM audit_events WHERE kind=? AND entity_id=? ORDER BY rowid", (kind, entity))]
        with self.db:
            self.db.execute("DROP TRIGGER audit_events_append_only_delete")
            self.db.execute("DELETE FROM audit_events WHERE rowid=?", (events[index],))

    def test_a_missing_audit_record_after_reflection_is_not_adopted(self):
        # 更新の監査は古い順に、期間の確認(なし)、選択の保存、B のメモ1、B のメモ2。
        for name, kind, index in (("反映の確定", "pharmacy.inquiry.resolve", 0),
                                  ("選択を保存した版", "pharmacy.prescription.update", 0),
                                  ("反映後の中間の版", "pharmacy.prescription.update", 1)):
            with self.subTest(name):
                self.setUp()
                self.reflected("residual_first")
                self.note_on_b("合成のメモ1")
                corrected = self.note_on_b("合成のメモ2")
                entity = self.inquiry["inquiry_id"] if "inquiry" in kind else self.rx["prescription_id"]
                self.drop_audit(kind, entity, index)
                self.assert_a_not_adopted()
                self.assertEqual(self.stored()["lines"], corrected["lines"])


for _name in SHARED:
    setattr(ResidualCourseOtherUpdates, _name, getattr(identity.ResidualCourseIdentity, _name))
