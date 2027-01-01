"""同一患者の二つの処方で、手持ちの予定・一部使用・取消を区別する。すべて合成。"""
from unittest import TestCase

from homecare_records import InvalidFields
import pharmacy_residual_reconciliation as reconciliation
import pharmacy_residual_reservations as reservations
import pharmacy_residuals as residuals
import test_pharmacy_residual_course_session as session

DAY = session.DAY


class ResidualReservations(TestCase):
    def pair(self, stock=15):
        self.register(stock)
        first = self.rx
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成別院",
                  "department": "合成内科", "issued_on": DAY,
                  "lines": [{k: v for k, v in line.items() if k in session.prescriptions.LINE_FIELDS}
                            for line in first["lines"]], "prep_groups": [], "mixes": []}
        digest = self.reading("事務", "prescription.preview", {"values": values})["digest"]
        rx = self.ok("事務", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(session.time.time() * 1000)}-{session.uuid.uuid4().hex}"})["record"]
        second = self.ok("薬剤師", "prescription.confirm-periods",
                         {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]
        result = []
        for self.rx in (first, second):
            self.answer_21_days()
            result.append((self.rx, self.inquiry))
        return result

    def plan(self, pair):
        self.rx, self.inquiry = pair
        shown = self.course()
        self.assertIn("residual_first", shown["periods"])
        return self.split_body("residual_first", shown["revision"])

    def save(self, pair, body=None):
        self.rx, self.inquiry = pair
        saved = self.ok("薬剤師", "prescription.update", body or self.plan(pair))["record"]
        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
            "status": "partial", "reflected_prescription_id": saved["prescription_id"],
            "prescription_version": saved["version"], "reflected_scope": session.A})
        return saved

    def allocation(self, pair):
        self.rx, self.inquiry = pair
        seen = self.evidence()
        self.assertEqual(self.decisions(seen)[1]["status"], "selected")
        self.assertNotIn("course_decision", seen["lines"][1])
        return seen["lines"][0]["allocation"]

    def remaining(self, pair):
        self.rx, self.inquiry = pair
        shown = self.course()
        self.assertNotIn("residual_first", shown["periods"])
        return shown["remaining_quantity"], shown["reason"]

    def use(self, rx, amount):
        return dict(item_key=self.stock["item_key"], expected_version=self.stock["version"],
                    prescription=rx["prescription_id"], prescription_version=rx["version"],
                    used_quantity=amount, used_at=DAY + "T11:00", line_no=1)

    def recount(self, *, coded, edit=False):
        values = dict(code_system="mhlw_medicine" if coded else "", drug_code="690000001" if coded else "",
                      quantity=15, counted_at=DAY + "T10:30")
        if edit:
            values["quantity_confirmed"] = True
            body = dict(item_key=self.stock["item_key"], expected_version=self.stock["version"], values=values)
        else:
            body = dict(values=dict(values, patient_id=self.pid, drug_name=session.A, unit="錠", reuse=True))
        self.stock = self.ok("事務", "residual.save", body)["record"]

    def draft(self, rx, amount):
        request = dict(item_key=self.stock["item_key"], item_version=self.stock["version"],
                       line_no=1, used_quantity=amount)
        return reconciliation.read(self.db, self.pid, rx["prescription_id"], actor=self.pharmacist,
                                   allowed={session.ROOM}, registry=session.kit.REGISTRY,
                                   expected_version=rx["version"], draft_uses=[request])

    def test_missing_code_on_the_same_stock_holds_the_reservation_even_after_an_edit(self):
        for edit in (False, True):
            with self.subTest(edit=edit):
                self.setUp()
                a, b = self.pair()
                self.save(a)
                self.recount(coded=False, edit=edit)
                unconfirmed = set()
                rows = residuals.related_items(self.db, self.pid, b[0]["prescription_id"])
                reserved = reservations.reserved_quantities(self.db, self.pid, rows, unconfirmed=unconfirmed)
                self.assertEqual(reserved[self.stock["item_key"]], 14)
                self.assertIn(self.stock["item_key"], unconfirmed)
                self.assertEqual(self.allocation(a)["reason"], "residual_allocation_unconfirmed")
                before = self.ledger()
                for amount in (1, 15):
                    with self.assertRaises(InvalidFields):
                        self.draft(b[0], amount)
                    for op in ("residual.preview", "residual.use"):
                        self.refused("薬剤師", op, self.use(b[0], amount), "invalid_fields")
                self.assertEqual(self.ledger(), before)

    def test_use_from_a_later_coded_count_consumes_the_original_reservation_only_once(self):
        a, b = self.pair()
        saved = self.save(a)
        original = self.stock["item_key"]
        self.recount(coded=True)
        self.assertNotEqual(self.stock["item_key"], original)
        self.assertEqual(self.remaining(b)[0], 1)
        for amount in (6, 14):
            self.stock = self.ok("薬剤師", "residual.use", self.use(saved, amount))["record"]
            status = self.allocation(a)
            self.assertEqual((status["item_key"], status["used_quantity"], status["outstanding_quantity"],
                              status["available_quantity"]), (original, amount, 14 - amount, 15 - amount))
            self.assertEqual(self.remaining(b)[0], 1)
            self.draft(b[0], 1)
            self.reading("薬剤師", "residual.preview", self.use(b[0], 1))
            self.stock = self.ok("薬剤師", "residual.cancel-use", {
                "item_key": self.stock["item_key"], "expected_version": self.stock["version"],
                "prescription": saved["prescription_id"], "reason": "再実測後の合成取消"})["record"]
            self.assertEqual(self.allocation(a)["outstanding_quantity"], 14)
            self.assertEqual(self.remaining(b)[0], 1)
        self.assertEqual(self.ok("薬剤師", "residual.use", self.use(b[0], 1))["record"]["remaining"], 14)

    def test_deliveries_follow_the_verified_use_after_recount(self):
        a, _ = self.pair()
        saved = self.save(a)
        self.recount(coded=True)
        self.stock = self.ok("薬剤師", "residual.use", self.use(saved, 14))["record"]
        for days, reasons in ((21, []), (20, ["delivery_shortage"]), (22, ["delivery_excess"])):
            with self.subTest(days=days):
                result = reconciliation.read(self.db, self.pid, saved["prescription_id"], actor=self.pharmacist,
                                             allowed={session.ROOM}, registry=session.kit.REGISTRY,
                                             expected_version=saved["version"],
                                             explicit_deliveries=[{"position": 1, "days": days}])
                row = result["lines"][0]
                self.assertEqual(row["allocation"]["use_id"], self.stock["uses"][0]["use_id"])
                self.assertNotIn("residual_item_unconfirmed", row["reasons"])
                self.assertEqual(row["delivery_reasons"], reasons)

    def test_only_the_first_saved_choice_can_reserve_fourteen_of_fifteen(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.setUp()
                a, b = self.pair()
                first, second = (b, a) if reverse else (a, b)
                body, stale = self.plan(first), self.plan(second)
                self.assertEqual(self.plan(first), body)
                self.save(first, body)
                self.refused("薬剤師", "prescription.update", stale)
                self.refused("薬剤師", "prescription.update", body)
                self.assertEqual(self.remaining(second), (1, "residual_reserved"))
                for rx, reserved in ((first[0], 0), (second[0], 14)):
                    path = (f"residuals?patient={self.pid}&actor={self.pharmacist}&part=evidence"
                            f"&prescription={rx['prescription_id']}")
                    count, = self.reading("薬剤師", path)["counts"]
                    self.assertEqual((count["remaining"], count["reserved_quantity"], count["available_after_reservations"]),
                                     (15, reserved, 15 - reserved))
                self.assertEqual(self.stored()["lines"][0]["days"], 28)
                self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)
                self.assertEqual(self.db.execute("SELECT quantity,version FROM pharmacy_residual_items").fetchone()[:], (15, 1))
                for op in ("residual.preview", "residual.use"):
                    self.refused("薬剤師", op, self.use(second[0], 2), "invalid_fields")
                allowed = self.reading("薬剤師", "residual.preview", self.use(second[0], 1))
                self.assertEqual(allowed["plan"]["used_quantity"], 1)

    def test_new_reservation_invalidates_a_preview_even_if_one_tablet_still_fits(self):
        a, b = self.pair()
        request = self.use(b[0], 1)
        seen = self.reading("薬剤師", "residual.preview", request)
        self.assertEqual(seen["available_for_prescription"], 15)
        self.save(a)
        before = self.ledger()
        self.refused("薬剤師", "residual.use", dict(request, allocation_revision=seen["allocation_revision"]),
                     "version_conflict")
        self.assertEqual(self.ledger(), before)
        current = self.reading("薬剤師", "residual.preview", request)
        self.assertEqual(current["available_for_prescription"], 1)
        self.ok("薬剤師", "residual.use", dict(request, allocation_revision=current["allocation_revision"]))

    def test_full_reservation_only_opens_the_selected_target(self):
        a, b = self.pair(14)
        saved = self.save(a)

        def listing():
            row, = residuals.listing(self.db, self.pid, None, {"id": self.stock["item_key"]})["items"]
            return row

        row = listing()
        self.assertEqual(row["available_after_reservations"], 0)
        self.assertEqual(row["reserved_for"], [dict(prescription_id=saved["prescription_id"], version=saved["version"],
                                                    line_no=1, quantity=14)])
        self.refused("薬剤師", "residual.preview", self.use(b[0], 1), "invalid_fields")
        self.ok("薬剤師", "residual.use", self.use(saved, 14))
        self.assertEqual(listing()["reserved_for"], [])

    def test_partial_use_full_use_and_cancellation_do_not_double_deduct(self):
        a, b = self.pair()
        saved = self.save(a)
        for used in (6, 14):
            record = self.ok("薬剤師", "residual.use", self.use(saved, used))["record"]
            self.assertEqual(record["remaining"], 15 - used)
            status = self.allocation(a)
            self.assertEqual((status["required_quantity"], status["used_quantity"], status["outstanding_quantity"]),
                             (14, used, 14 - used))
            self.assertEqual(self.remaining(b)[0], 1)
            shown = self.course()
            self.assertEqual((shown["reserved_elsewhere"], shown["used_quantity"], shown["available_quantity"]),
                             (14 - used, used, 1))
            path = f"residuals?patient={self.pid}&actor={self.pharmacist}&part=evidence&prescription={b[0]['prescription_id']}"
            counts = self.reading("薬剤師", path)["counts"]
            item = next(row for row in counts if row["item_key"] == self.stock["item_key"])
            self.assertEqual(item["other_plans"], dict(reserved_elsewhere=14 - used, used_quantity=used,
                                                       available_quantity=1))
            self.stock = self.ok("薬剤師", "residual.cancel-use", {
                "item_key": record["item_key"], "expected_version": record["version"],
                "prescription": saved["prescription_id"], "reason": "合成の訂正"})["record"]
            self.assertEqual(self.allocation(a)["outstanding_quantity"], 14)
            self.assertEqual(self.remaining(b), (1, "residual_reserved"))

    def test_two_fourteen_tablet_plans_can_share_thirty_tablets(self):
        a, b = self.pair(30)
        first = self.save(a)
        self.save(b)
        for pair in (a, b):
            status = self.allocation(pair)
            self.assertEqual((status["outstanding_quantity"], status["reserved_elsewhere"], status["available_quantity"]),
                             (14, 14, 16))
        rows = residuals.related_items(self.db, self.pid, first["prescription_id"])
        self.assertEqual(reservations.reserved_quantities(self.db, self.pid, rows), {self.stock["item_key"]: 28})
        self.ok("薬剤師", "residual.use", self.use(first, 14))
        self.assertEqual(self.allocation(b)["reserved_elsewhere"], 0)
        self.assertEqual(self.allocation(b)["available_quantity"], 16)

    def test_shortening_has_a_twenty_one_day_limit_and_no_reservation(self):
        a, b = self.pair(60)
        self.rx, self.inquiry = a
        body = self.split_body("shorten", self.course()["revision"])
        saved = self.save(a, body)
        self.assertIsNone(self.allocation(a))
        self.rx, self.inquiry = b
        self.assertEqual(self.course()["remaining_quantity"], 60)
        for op in ("residual.preview", "residual.use"):
            self.refused("薬剤師", op, self.use(saved, 42.5), "invalid_fields")
        self.assertEqual(self.ok("薬剤師", "residual.use", self.use(saved, 42))["record"]["remaining"], 18)

    def test_shortage_preserves_the_selection_but_blocks_automatic_carryover(self):
        a, b = self.pair()
        self.save(a)
        before = self.allocation(a)
        self.stock = self.ok("事務", "residual.save", {"item_key": self.stock["item_key"],
                             "expected_version": self.stock["version"], "values": {"quantity": 0}})["record"]
        after = self.allocation(a)
        self.assertNotEqual(after["revision"], before["revision"])
        self.assertEqual((after["status"], after["outstanding_quantity"]), ("review", 14))
        self.assertIsNone(self.evidence()["lines"][0]["planned_days"])
        self.assertEqual(self.remaining(b)[0], 0)

    def test_withdrawal_releases_only_the_unconsumed_reservation(self):
        a, b = self.pair()
        self.ok("薬剤師", "prescription.update", self.plan(a))
        self.assertEqual(self.remaining(b), (1, "residual_reserved"))
        self.ok("薬剤師", "inquiry.withdraw", {"id": a[1]["inquiry_id"], "expected_version": a[1]["version"],
                                              "reason": "合成の取下げ"})
        self.assertEqual(self.course()["remaining_quantity"], 15)
        self.assertIn("residual_first", self.course()["periods"])


for _method in ("setUp", "ok", "ledger", "reading", "refused", "stored", "register", "answer_21_days",
                "request", "answered_request", "course", "split_body", "evidence", "decisions"):
    setattr(ResidualReservations, _method, getattr(session.ResidualCourseSession, _method))
