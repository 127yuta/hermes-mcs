"""残薬の依頼日数の案と期間の選択肢。一時DBの合成の処方・残薬・照会を使う。認証と担当範囲は呼び出し側の対象。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_course_offer as subject
from rx_testkit import line
from test_pharmacy_medication_changes import _item, _ref, _world

NAME, CODE, START, END = "合成薬A", "690000001", "2027-01-04", "2027-01-31"
KEYS = {"patient_id", "prescription_id", "version", "position", "drug_name", "item_key", "item_version",
        "inquiry_id", "inquiry_version", "days", "status", "reason", "unit", "daily_quantity", "remaining_quantity",
        "on_hand_days", "remainder_quantity", "original_days", "requested_days", "periods", "revision",
        "visit_date", "recorded_at"}


def _span(start, end, days):
    return {"started_on": start, "ended_on": end, "days": days}


BOTH = {"residual_first": {"course": _span(START, END, 28), "supply": _span("2027-01-11", END, 21)},
        "shorten": {"course": _span(START, "2027-01-24", 21), "supply": _span(START, "2027-01-24", 21)}}


DAILY_USAGE = "1日2回朝夕食後"  # 読み取れる連日の用法。読めない文は対照の試験で扱う。


def _drug(name=NAME, **fields):
    values = {"amount": "2", "days": 28, "started_on": START, "ended_on": END, "usage": DAILY_USAGE, **fields}
    return line(name, **values)


class ResidualCourseOffer(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.fresh()

    def fresh(self):
        self.minute = 0
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = kit.connect(folder / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.actor, self.pid = self.w.actor, self.w.pid

    def write(self, op, **body):
        return pharmacy_api.write(self.db, op, body, actor=self.actor, registry=kit.REGISTRY)["record"]

    def prescription(self, *drugs):
        values = {"patient_id": self.pid, "issued_on": START, "lines": list(drugs or (_drug(),))}
        return prescriptions.create(self.db, values, actor=self.actor,
                                    expected_digest=prescriptions.draft(self.db, values)["digest"])

    def count(self, quantity=15, **fields):
        self.minute += 1
        if not fields.get("visit_id"):
            fields.setdefault("counted_at", f"2027-01-04T08:{self.minute:02d}")
        return self.write("residual.save", values={
            "patient_id": self.pid, "drug_name": NAME, "quantity": quantity, "unit": "錠", "reuse": True,
            "code_system": "mhlw_medicine", "drug_code": CODE, **fields})

    def update(self, rx, *drugs, **extra):
        values = {"lines": list(drugs), "prep_groups": [], "mixes": [], **extra}
        return prescriptions.update(
            self.db, rx["prescription_id"], values, expected_version=rx["version"], actor=self.actor,
            expected_digest=prescriptions.draft(self.db, values, prescription_id=rx["prescription_id"],
                                                expected_version=rx["version"])["digest"])

    def resolve(self, inquiry, updated):
        self.write("inquiry.resolve", id=inquiry["inquiry_id"], expected_version=inquiry["version"],
                   status="reflected", reflected_prescription_id=updated["prescription_id"],
                   prescription_version=updated["version"])

    def answered(self, rx, target_drug="", **fields):
        """照会の下書き、送付、回答。回答の反映はしない。"""
        row = self.write("inquiry.save", values={
            "patient_id": self.pid, "prescription_id": rx["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": target_drug, "content": "合成の照会", "rationale": "合成の理由", "to_whom": "合成医",
            "channel": "phone", **fields})
        row = self.write("inquiry.send", id=row["inquiry_id"], expected_version=row["version"],
                         sent_at=START + "T09:00", prescription_version=rx["version"])
        return self.write("inquiry.answer", id=row["inquiry_id"], expected_version=row["version"],
                          answered_at=START + "T10:00", answer="合成の回答", answer_source="合成医")

    def recorded_at(self, item):
        return self.db.execute("SELECT max(at) FROM audit_events WHERE kind='pharmacy.residual.save' AND entity_id=?",
                               (item["item_key"],)).fetchone()[0]

    def current(self, rx):
        return prescriptions.prescription(self.db, rx["prescription_id"], for_review=True, positions=True,
                                          include_empty_instructions=True, include_instruction_state=True)

    def offer(self, rx, position=1, *, inquiry=None, days=None, item_key=None, actor=None, extra=frozenset()):
        request = {"position": position}
        if item_key is not None:
            request["item_key"] = item_key
        if inquiry is not None:
            request.update(inquiry_id=inquiry["inquiry_id"], expected_version=inquiry["version"], days=days)
        current = self.current(rx)
        before = self.db.total_changes
        result = subject.offer(self.db, current, request, actor=actor or self.actor)
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(set(result), KEYS | extra)
        json.dumps(result, allow_nan=False)
        self.assertNotIn("合成の回答", json.dumps(result, ensure_ascii=False))
        return result

    def test_before_an_answer_the_proposal_and_reference_periods_are_shown(self):
        rx = self.prescription()
        item = self.count(15)
        result = self.offer(rx)
        self.assertEqual({key: result[key] for key in KEYS - {"revision", "periods"}}, {
            "patient_id": self.pid, "prescription_id": rx["prescription_id"], "version": rx["version"],
            "position": 1, "drug_name": NAME, "item_key": item["item_key"], "item_version": item["version"],
            "inquiry_id": None, "inquiry_version": None, "days": None, "status": "proposed", "reason": None,
            "visit_date": None, "recorded_at": self.recorded_at(item),
            "unit": "錠", "daily_quantity": 2.0, "remaining_quantity": 15.0, "on_hand_days": 7,
            "remainder_quantity": 1.0, "original_days": 28, "requested_days": 21})
        self.assertEqual(result["periods"], BOTH)
        # 自動で選んだ残薬を指定し直しても、根拠の版は同じ。
        self.assertEqual(self.offer(rx, item_key=item["item_key"])["revision"], result["revision"])

    def test_answered_days_that_match_or_differ_from_the_stock(self):
        rx = self.prescription()
        self.count(15)
        inquiry = self.answered(rx)
        matched = self.offer(rx, inquiry=inquiry, days=21)
        self.assertEqual((matched["inquiry_id"], matched["inquiry_version"], matched["days"], matched["periods"]),
                         (inquiry["inquiry_id"], inquiry["version"], 21, BOTH))
        short = self.offer(rx, inquiry=inquiry, days=14)
        span = _span(START, "2027-01-17", 14)
        self.assertEqual((short["requested_days"], short["periods"]), (21, {"shorten": {"course": span, "supply": span}}))
        self.assertNotEqual(short["revision"], matched["revision"])
        # 7日分を使い切らず、回答で指定した4日分だけを手持ちから充てられる。
        part = self.offer(rx, inquiry=inquiry, days=24)
        span = _span(START, "2027-01-27", 24)
        self.assertEqual((part["requested_days"], part["on_hand_days"], part["remainder_quantity"]), (24, 4, 7))
        self.assertEqual(part["periods"], {"shorten": {"course": span, "supply": span},
                                          "residual_first": {"course": _span(START, END, 28),
                                                             "supply": _span("2027-01-08", END, 24)}})
        self.assertNotEqual(part["revision"], matched["revision"])
        self.assertEqual(self.offer(rx, inquiry=inquiry, days=28)["periods"], {})

    def test_unknown_or_ambiguous_stock_still_allows_only_shortening(self):
        for reason, prepare in (("no_item", lambda: None),
                                ("name_only", lambda: self.count(15, drug_code="", code_system="")),
                                ("unit", lambda: self.count(15, unit="包")),
                                ("no_item", lambda: self.count(15, reuse=False))):
            with self.subTest(reason=reason):
                self.fresh()
                rx = self.prescription()
                prepare()
                self.assertEqual((self.offer(rx)["reason"], self.offer(rx)["periods"]), (reason, {}))
                result = self.offer(rx, inquiry=self.answered(rx), days=21)
                self.assertEqual((result["status"], result["reason"], result["on_hand_days"],
                                  result["requested_days"], result["periods"]),
                                 ("review", reason, None, None, {"shorten": BOTH["shorten"]}))

    def test_a_row_without_an_end_date_gets_days_but_no_period(self):
        rx = self.prescription(_drug(ended_on=None))
        self.count(15)
        for result in (self.offer(rx), self.offer(rx, inquiry=self.answered(rx), days=21)):
            self.assertEqual((result["status"], result["requested_days"], result["periods"]), ("proposed", 21, {}))

    def test_irregular_directions_get_neither_days_nor_periods(self):
        for usage in ("不定期", "合成用法", "隔日朝食後", "毎朝"):
            with self.subTest(usage=usage):
                self.fresh()
                rx = self.prescription(_drug(usage=usage))
                self.count(15)
                for result in (self.offer(rx), self.offer(rx, inquiry=self.answered(rx), days=21)):
                    self.assertEqual((result["status"], result["requested_days"], result["periods"]),
                                     ("review", None, {}))

    def test_a_conditional_note_offers_neither_days_nor_periods(self):
        for comment in ("デイサービスの日のみ服用", "症状のある時のみ服用", "飲めるときに服用"):
            with self.subTest(comment=comment):
                self.fresh()
                rx = self.prescription(_drug(comment=comment))
                self.count(15)
                for result in (self.offer(rx), self.offer(rx, inquiry=self.answered(rx), days=21)):
                    self.assertEqual((result["status"], result["requested_days"], result["periods"]),
                                     ("review", None, {}))

    def test_a_contact_note_keeps_the_periods(self):
        rx = self.prescription(_drug(comment="受診は不定期、水のみで服用"))
        self.count(15)
        self.assertEqual(self.offer(rx)["periods"], BOTH)

    def test_used_stock_and_stopped_rows_offer_no_period(self):
        rx = self.prescription()
        item = self.count(20)
        inquiry = self.answered(rx)
        self.write("residual.use", item_key=item["item_key"], expected_version=item["version"],
                   prescription=rx["prescription_id"], prescription_version=rx["version"], used_quantity=4, used_at=START + "T08:02")
        # 使用済みの残薬は、他の予約と残りの数量も一緒に返す。
        used = self.offer(rx, inquiry=inquiry, days=21,
                          extra={"reserved_elsewhere", "used_quantity", "available_quantity"})
        self.assertEqual((used["reason"], used["periods"]), ("already_used", {}))
        self.assertEqual((used["reserved_elsewhere"], used["used_quantity"], used["available_quantity"]), (0.0, 4.0, 16.0))

        self.fresh()
        rx = self.prescription()
        self.count(15)
        inquiry = self.answered(rx)
        self.w.create("2027-01-05", [line("合成薬Z", drug_code="690000026", days=3, amount="1")], kind="temporary",
                      changes=[_item("stop", previous=_ref(rx))])
        stopped = self.offer(rx, inquiry=inquiry, days=21)
        self.assertEqual((stopped["reason"], stopped["periods"]), ("medication_change", {}))

    def test_a_prescription_already_reduced_by_an_answer_is_not_reduced_again(self):
        # 対象薬を書いた照会は行まで反映を確かめられ、書かない照会は確かめられない。どちらも引き直さない。
        for target_drug in (NAME, ""):
            with self.subTest(target_drug=target_drug):
                self.fresh()
                rx = self.prescription()
                self.count(15)
                inquiry = self.answered(rx, target_drug)
                updated = self.update(rx, _drug(days=21, ended_on="2027-01-24"))
                self.resolve(inquiry, updated)
                result = self.offer(updated)
                self.assertEqual((result["status"], result["reason"], result["requested_days"], result["periods"]),
                                 ("review", "days_adjusted", None, {}))
                # 反映済みの照会は、次の案の回答として受け付けない。
                with self.assertRaisesRegex(Conflict, "version_conflict"):
                    self.offer(updated, inquiry=inquiry, days=14)

    def test_old_or_missing_answers_conflict(self):
        rx = self.prescription()
        self.count(15)
        inquiry = self.answered(rx)
        newer = self.write("inquiry.answer", id=inquiry["inquiry_id"], expected_version=inquiry["version"],
                           answered_at=START + "T11:00", answer="合成の訂正した回答", answer_source="合成医",
                           reason="合成の訂正")
        self.assertEqual(self.offer(rx, inquiry=newer, days=21)["inquiry_version"], newer["version"])
        for wrong in (inquiry, dict(newer, inquiry_id=newer["inquiry_id"] + 1)):
            with self.subTest(wrong=wrong["inquiry_id"]), self.assertRaisesRegex(Conflict, "version_conflict"):
                self.offer(rx, inquiry=wrong, days=21)
        # 処方を直した後は、前の版へ送った回答を使わない。
        updated = self.update(rx, _drug(), note="合成の訂正")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.offer(updated, inquiry=newer, days=21)

    def test_requests_are_checked_strictly(self):
        rx = self.prescription()
        item = self.count(15)
        current = self.current(rx)
        before = self.db.total_changes
        good = {"position": 1, "inquiry_id": 1, "expected_version": 1, "days": 21}
        for request in (None, [], {}, {"position": 0}, {"position": 2}, {"position": True}, {"position": "1"},
                        {"position": 1, "item_key": item["item_key"] + 1}, {"position": 1, "item_key": None},
                        {"position": 1, "days": 21}, {key: good[key] for key in ("position", "inquiry_id", "days")},
                        dict(good, days=0), dict(good, days=1.5), dict(good, note="合成")):
            with self.subTest(request=request):
                with self.assertRaises(InvalidFields) as refused:
                    subject.offer(self.db, current, request, actor=self.actor)
                self.assertEqual(refused.exception.fields, ["residual_course_preview"])
        self.assertEqual(self.db.total_changes, before)

    def test_rows_of_one_product_and_the_revision_of_the_evidence(self):
        rx = self.prescription(_drug(), _drug(rp_no=2, amount="1", usage="1日1回朝食後"))
        self.count(15)
        for position in (1, 2):
            result = self.offer(rx, position, inquiry=self.answered(rx), days=21)
            self.assertEqual((result["reason"], sorted(result["periods"])), ("duplicate_lines", ["shorten"]))

        self.fresh()
        rx = self.prescription(_drug(), _drug("合成薬B", rp_no=2, drug_code="690000002"))
        first = self.count(15)
        offered = self.offer(rx)
        # 別の薬の残薬は、案の版を変えない。
        self.count(9, drug_name="合成薬B", drug_code="690000002")
        self.assertEqual(self.offer(rx)["revision"], offered["revision"])
        self.assertNotEqual(self.offer(rx, actor=self.actor + 1)["revision"], offered["revision"])
        # 同じ量の数え直しは新しい版。古い残薬を指定すると保留になる。
        second = self.count(15)
        recounted = self.offer(rx)
        self.assertEqual((recounted["item_key"], recounted["requested_days"]), (second["item_key"], 21))
        self.assertNotEqual(recounted["revision"], offered["revision"])
        old = self.offer(rx, item_key=first["item_key"])
        self.assertEqual((old["reason"], old["periods"]), ("recounted", {}))

    def test_an_answer_not_yet_reflected_is_not_reduced_twice(self):
        # 回答どおりに処方を直し、照会の結果を確定する前でも引き直さない。変えていない薬は提案する。
        for target_drug, linked in (("", False), (NAME, False), ("", True)):
            with self.subTest(target_drug=target_drug, linked=linked):
                self.fresh()
                other = _drug("合成薬B", rp_no=2, drug_code="690000002")
                rx = self.prescription(_drug(), other)
                item = self.count(15)
                self.count(15, drug_name="合成薬B", drug_code="690000002")
                self.answered(rx, target_drug, **({"residual_item_key": item["item_key"]} if linked else {}))
                self.assertEqual(self.offer(rx)["requested_days"], 21)
                updated = self.update(rx, _drug(days=21, ended_on="2027-01-24"), other)
                result = self.offer(updated)
                self.assertEqual((result["status"], result["reason"], result["requested_days"], result["periods"]),
                                 ("review", "days_adjusted", None, {}))
                self.assertEqual((self.offer(updated, 2)["status"], self.offer(updated, 2)["periods"]),
                                 ("proposed", BOTH))

    def test_a_reflected_answer_holds_only_the_shortened_drug(self):
        other = _drug("合成薬B", rp_no=2, drug_code="690000002")
        rx = self.prescription(_drug(), other)
        self.count(15)
        self.count(15, drug_name="合成薬B", drug_code="690000002")
        inquiry = self.answered(rx)
        updated = self.update(rx, _drug(days=21, ended_on="2027-01-24"), other)
        self.resolve(inquiry, updated)
        self.assertEqual(self.offer(updated)["reason"], "days_adjusted")
        self.assertEqual((self.offer(updated, 2)["status"], self.offer(updated, 2)["periods"]), ("proposed", BOTH))

    def test_the_answered_inquiry_must_concern_the_row(self):
        rx = self.prescription(_drug(), _drug("合成薬B", rp_no=2, drug_code="690000002"))
        first = self.count(15)
        second = self.count(15, drug_name="合成薬B", drug_code="690000002")

        def refused(inquiry, position):
            with self.assertRaises(InvalidFields) as error:
                self.offer(rx, position, inquiry=inquiry, days=21)
            self.assertEqual(error.exception.fields, ["residual_course_preview"])

        for fields in ({"target_drug": "合成薬B"}, {"residual_item_key": second["item_key"]},
                       {"target_drug": "合成薬A、合成薬B", "residual_item_key": second["item_key"]},
                       {"target_drug": "合成薬A", "residual_item_key": second["item_key"]}):
            with self.subTest(fields=fields):
                inquiry = self.answered(rx, **fields)
                refused(inquiry, 1)
                if fields.get("target_drug") != "合成薬A":
                    self.assertEqual(self.offer(rx, 2, inquiry=inquiry, days=21)["periods"], BOTH)
        linked = self.answered(rx, residual_item_key=first["item_key"])
        self.assertEqual(self.offer(rx, inquiry=linked, days=21)["periods"], BOTH)
        refused(linked, 2)
        refused(self.answered(rx, category="interaction"), 1)
        # 自由記述の対象は読み解かない。薬剤師が指定した行で扱う。
        for target in ("合成の服薬の相談", "合成薬A、合成薬B", ""):
            inquiry = self.answered(rx, target)
            for position in (1, 2):
                self.assertEqual(self.offer(rx, position, inquiry=inquiry, days=21)["periods"], BOTH)

    def test_resolving_a_later_negative_check_does_not_restore_the_old_offer_revision(self):
        rx = self.prescription()
        self.count(15)
        initial = self.offer(rx)
        seen = visits.create(self.db, kit.REGISTRY, {"patient_id": self.pid, "staff_id": self.actor,
                             "kind": "pharmacy.home_visit", "visit_date": "2027-01-10", "status": "done"},
                             actor=self.actor)
        self.write("residual.check", expected_version=0,
                   values={"patient_id": self.pid, "visit_id": seen["visit_id"], "state": "none"})
        held = self.offer(rx)
        self.assertEqual((held["status"], held["reason"]), ("review", "declared_none"))
        self.assertNotIn("residual_first", held["periods"])
        visits.update(self.db, kit.REGISTRY, seen["visit_id"], {"status": "cancelled"}, actor=self.actor,
                      expected_version=seen["version"])
        restored = self.offer(rx)
        self.assertEqual((restored["remaining_quantity"], restored["periods"]), (15, BOTH))
        self.assertEqual(len({r["revision"] for r in (initial, held, restored)}), 3)

    def test_the_count_date_is_returned_and_bound_to_the_revision(self):
        rx = self.prescription()
        visit = visits.create(self.db, kit.REGISTRY, {"patient_id": self.pid, "staff_id": self.actor,
                              "kind": "pharmacy.home_visit", "visit_date": "2027-01-10", "status": "done"},
                              actor=self.actor)
        item = self.count(15, visit_id=visit["visit_id"])
        result = self.offer(rx)
        # 計数日が開始日と違っても、記録上の残量で提案する。経過した日数では減らさない。
        self.assertEqual((result["visit_date"], result["recorded_at"], result["status"],
                          result["remaining_quantity"], result["periods"]),
                         ("2027-01-10", self.recorded_at(item), "proposed", 15.0, BOTH))
        related = subject.residuals.related_items
        for table, column, value, key in (("visits", "visit_date", "2027-01-11", item["visit_id"]),
                                          ("audit_events", "at", result["recorded_at"] + 1, None)):
            with self.subTest(column=column):
                before = self.offer(rx)["revision"]
                if key is None:
                    with patch.object(subject.residuals, "related_items", side_effect=lambda *args: [
                            dict(row, recorded_at=value) for row in related(*args)]):
                        after = self.offer(rx)["revision"]
                else:
                    self.db.execute("UPDATE visits SET visit_date=? WHERE visit_id=?", (value, key))
                    after = self.offer(rx)["revision"]
                self.assertNotEqual(after, before)

    def test_a_target_that_only_partly_names_a_drug_is_refused(self):
        maker, other = "合成薬B「甲」", "合成薬B「乙」"

        def second(name, rp_no=2, code="690000002"):
            return _drug(name, rp_no=rp_no, drug_code=code)

        for drugs, target, allowed in (
                ((_drug(), second(maker)), "合成薬B", ()),
                ((_drug(), second("合成薬B")), maker, ()),
                ((_drug(), second(maker), second(other, 3, "690000003")), "合成薬B", ()),
                ((_drug(), second(maker)), maker, (2,))):
            with self.subTest(target=target, drugs=[drug["drug_name"] for drug in drugs]):
                self.fresh()
                rx = self.prescription(*drugs)
                inquiry = self.answered(rx, target)
                for position in range(1, len(drugs) + 1):
                    if position in allowed:
                        self.assertIn("shorten", self.offer(rx, position, inquiry=inquiry, days=21)["periods"])
                    else:
                        with self.assertRaises(InvalidFields):
                            self.offer(rx, position, inquiry=inquiry, days=21)

    def test_the_record_of_the_inquiry_is_the_only_evidence_of_its_answer(self):
        rx = self.prescription()
        first = self.count(15)
        inquiry = self.answered(rx, residual_item_key=first["item_key"])
        offered = self.offer(rx, inquiry=inquiry, days=21)
        self.assertEqual((offered["item_key"], offered["periods"]), (first["item_key"], BOTH))
        self.assertEqual(self.offer(rx, inquiry=inquiry, days=21, item_key=first["item_key"])["revision"],
                         offered["revision"])
        # 後で数え直しても、回答の根拠は差し替えない。
        second = self.count(15)
        kept = self.offer(rx, inquiry=inquiry, days=21)
        self.assertEqual((kept["item_key"], kept["reason"], kept["requested_days"], kept["periods"]),
                         (first["item_key"], "recounted", None, {"shorten": BOTH["shorten"]}))
        with self.assertRaises(InvalidFields):
            self.offer(rx, inquiry=inquiry, days=21, item_key=second["item_key"])
        for column, value in (("reuse", 0), ("removed", 1)):
            with self.subTest(column=column):
                self.fresh()
                rx = self.prescription()
                first = self.count(15)
                inquiry = self.answered(rx, residual_item_key=first["item_key"])
                self.db.execute(f"UPDATE pharmacy_residual_items SET {column}=? WHERE item_key=?",
                                (value, first["item_key"]))
                result = self.offer(rx, inquiry=inquiry, days=21)
                self.assertEqual((result["item_key"], result["status"], result["requested_days"], result["periods"]),
                                 (first["item_key"], "review", None, {"shorten": BOTH["shorten"]}))

    def test_an_answer_with_an_unreadable_sent_edition_holds_the_rows_it_may_concern(self):
        other = _drug("合成薬B", rp_no=2, drug_code="690000002")
        for target, linked, held in (("", False, (1, 2)), (NAME, False, (1,)), ("", True, (1,)),
                                     ("合成の相談", True, (1, 2)), ("合成薬B", False, (2,))):
            for unreadable in (None, {"unreadable_targets": ["lines.1"]}):
                with self.subTest(target=target, linked=linked, unreadable=unreadable):
                    self.fresh()
                    rx = self.prescription(_drug(), other)
                    item = self.count(15)
                    self.count(15, drug_name="合成薬B", drug_code="690000002")
                    self.answered(rx, target, **({"residual_item_key": item["item_key"]} if linked else {}))
                    updated = self.update(rx, _drug(days=21, ended_on="2027-01-24"),
                                          {**other, "days": 21, "ended_on": "2027-01-24"})
                    with patch.object(subject.inquiries, "_sent_prescription", return_value=unreadable):
                        for position in (1, 2):
                            result = self.offer(updated, position)
                            if position in held:
                                self.assertEqual((result["reason"], result["requested_days"], result["periods"]),
                                                 ("days_adjusted", None, {}))
                            else:
                                self.assertEqual((result["status"], result["requested_days"]), ("proposed", 14))
