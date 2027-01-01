"""照会の両側の保存・取消と、処方で確認できた必要量の境界。すべて一時台帳の合成例。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from unittest import TestCase

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_api as api
import pharmacy_prescriptions as prescriptions
import test_pharmacy_residual_reconciliation as fixture
from test_pharmacy_residual_reconciliation import draft, drug


class ResidualAllocation(TestCase):
    def pair(self, *, link=True):
        source = self.issue()
        target = self.issue(drug(days=21, ended_on="2027-01-24"), institution="合成反映先")
        item = self.count(14)
        if link:
            self.resolve(source, target, residual_item_key=item["item_key"])
        return source, target, item

    def assert_shared(self, papers, use_id):
        for paper in papers:
            read = self.read(paper)
            self.assertEqual(read, self.read(paper))
            active = [u["use_id"] for u in read["uses"] if u["state"] == "active"]
            self.assertEqual(active, [] if use_id is None else [use_id])
            self.assertEqual(read["lines"][0]["use_id"], use_id)
            self.assertEqual(self.evidence(paper)["counts"][0]["remaining"], 14 if use_id is None else 7)

    def test_replay_from_either_end_writes_nothing_and_only_the_original_use_can_be_cancelled(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.setUp()
                a, b, item = self.pair()
                first, other = (b, a) if reverse else (a, b)
                self.use(other, item, preview=True, days=7)
                used = self.use(first, item, used_quantity=7)
                self.assert_shared((a, b), used["uses"][0]["use_id"])
                before = self.db.total_changes
                with self.assertRaisesRegex(Conflict, "version_conflict"):
                    self.use(other, item, days=7)
                for paper in (first, other):
                    for preview in (True, False):
                        for amount in (7, 6):
                            with self.assertRaisesRegex(Conflict, "residual_duplicate"):
                                self.use(paper, used, preview=preview, used_quantity=amount)
                    with self.assertRaisesRegex(Conflict, "residual_duplicate"):
                        self.read(paper, draft_uses=[draft(used, days=7)])
                with self.assertRaises(Conflict):
                    self.use(other, used, reason="別の処方では取り消せない")
                self.assertEqual(self.db.total_changes, before)
                cancelled = self.use(first, used, reason="合成の訂正")
                self.assert_shared((a, b), None)
                with self.assertRaises(Conflict):
                    self.use(first, cancelled, reason="再送")
                self.assertEqual(self.use(other, cancelled, days=7)["remaining"], 7)

    def test_late_link_retains_a_single_use_and_flags_two_existing_uses_without_auto_reversal(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                self.setUp()
                a, b, item = self.pair(link=False)
                used = self.use(a, item, days=7)
                first = used["uses"][0]["use_id"]
                if duplicate:
                    used = self.use(b, used, days=7)
                self.resolve(a, b, residual_item_key=item["item_key"])
                if duplicate:
                    for paper in (a, b):
                        result = self.read(paper)
                        self.assertEqual([u["state"] for u in result["uses"]], ["recheck", "recheck"])
                        self.assertIn("residual_duplicate", result["lines"][0]["reasons"])
                        self.assertIsNone(result["lines"][0]["use_id"])
                        self.assertEqual(self.evidence(paper)["counts"][0]["remaining"], 0)
                    used = self.use(b, used, reason="合成の重複を訂正")
                self.assert_shared((a, b), first)
                with self.assertRaisesRegex(Conflict, "residual_duplicate"):
                    self.use(b, used, days=7)

    def test_two_connections_cannot_commit_the_same_allocation(self):
        a, b, item = self.pair()
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        barrier = Barrier(2)

        def save(paper):
            with closing(kit.connect(path)) as db:
                body = dict(item_key=item["item_key"], expected_version=item["version"], days=7,
                            prescription=paper["prescription_id"], prescription_version=paper["version"],
                            used_at="2027-01-04T11:00")
                barrier.wait(timeout=10)
                try:
                    return api.write(db, "residual.use", body, actor=self.actor, registry=kit.REGISTRY)["record"]["remaining"]
                except Conflict as exc:
                    return str(exc)

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(save, (a, b)), [7, "version_conflict"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.residual.use'").fetchone()[0], 1)

    def test_reordered_target_does_not_claim_the_other_drug_or_an_independent_prescription(self):
        z = drug(drug_name="合成薬Z", drug_code="690000002")
        a = self.issue(drug(), z)
        b = self.issue(z, drug(days=21, rp_no=2, ended_on=None), institution="合成反映先")
        c = self.issue(institution="合成別紙", issued_on="2027-01-05")
        item = self.count(14)
        self.resolve(a, b, scope="合成薬A", residual_item_key=item["item_key"])
        used = self.use(a, item, days=7)
        untouched, target = self.read(b)["lines"]
        self.assertIsNone(untouched["use_id"])
        self.assertEqual(target["use_id"], used["uses"][0]["use_id"])
        self.assertEqual(self.use(c, used, days=7)["remaining"], 0)
        other = self.count(14, drug_name="合成薬Z", drug_code="690000002")
        self.assertEqual(self.use(b, self.use(a, other, days=7), days=7)["remaining"], 0)

    def test_confirmed_total_applies_equally_to_quantity_days_draft_and_registration(self):
        rx = self.issue(drug(amount="2"))
        item = self.count(60)
        for request in (dict(days=27), dict(days=28), dict(used_quantity=55.5), dict(used_quantity=56)):
            self.use(rx, item, preview=True, **request)
            self.read(rx, draft_uses=[draft(item, **request)])
        before = self.db.total_changes
        for request in (dict(days=29), dict(used_quantity=56.5), dict(used_quantity=59)):
            with self.assertRaises(InvalidFields):
                self.read(rx, draft_uses=[draft(item, **request)])
            for preview in (True, False):
                with self.assertRaises(InvalidFields):
                    self.use(rx, item, preview=preview, **request)
        self.assertEqual(self.db.total_changes, before)
        used = self.use(rx, item, days=28)
        self.assertEqual((used["quantity"], used["remaining"]), (60, 4))
        self.assertEqual(self.use(rx, used, reason="合成の取消")["remaining"], 60)

    def test_dose_correction_invalidates_a_preview_and_only_the_corrected_amount_is_available(self):
        rx = self.issue(drug(amount="2"))
        item = self.count(60)
        self.use(rx, item, preview=True, days=28)
        corrected = prescriptions.update(self.db, rx["prescription_id"], {
            "lines": [drug(amount="0.5")], "prep_groups": [], "mixes": []}, expected_version=rx["version"], actor=self.actor)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.use(rx, item, days=28)
        with self.assertRaises(InvalidFields):
            self.use(corrected, item, used_quantity=14.5)
        self.assertEqual(self.use(corrected, item, days=28)["remaining"], 46)

    def test_an_old_excess_is_retained_for_cancellation_but_has_no_automatic_course(self):
        rx = self.issue(drug(amount="2"))
        used = self.use(rx, self.count(60), days=28)
        self.db.execute("UPDATE pharmacy_residual_uses SET used_quantity=58,suggested_days=29 WHERE use_id=?",
                        (used["uses"][0]["use_id"],))
        seen = self.read(rx)
        self.assertEqual((seen["uses"][0]["used_quantity"], seen["uses"][0]["state"]), (58, "recheck"))
        row, = seen["lines"]
        self.assertIn("residual_overallocated", row["reasons"])
        self.assertIsNone(row["active_days"])
        self.assertIsNone(row["planned_days"])
        self.assertEqual(self.use(rx, used, reason="過去の超過分を訂正")["remaining"], 60)

    def test_an_edit_to_the_destination_does_not_free_the_existing_use(self):
        a, b, item = self.pair()
        used = self.use(a, item, days=7)
        changed = prescriptions.update(self.db, b["prescription_id"], {
            "lines": [drug(days=20, ended_on=None)], "prep_groups": [], "mixes": []},
            expected_version=b["version"], actor=self.actor)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.use(b, used, days=7)
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.use(changed, used, days=7)
        row, = self.read(changed)["lines"]
        self.assertIn("residual_allocation_unconfirmed", row["reasons"])
        self.assertIsNone(row["active_days"])

    def distinct_pair(self, *, with_other=False):
        other = [drug(drug_name="合成薬Z", drug_code="690000002", rp_no=2)] if with_other else []
        a = self.issue(drug(), *other)
        b = self.issue(drug(days=21, ended_on="2027-01-24"), *other, institution="合成反映先")
        c = self.issue(institution="合成別紙", issued_on="2027-01-05")
        first = self.count(30, stock_ref="合成別包A")
        second = self.count(30, stock_ref="合成別包B")
        self.resolve(a, b, scope="合成薬A" if with_other else "", residual_item_key=first["item_key"])
        return a, b, c, first, second

    def test_distinct_stock_shares_only_the_verified_linked_course_limit(self):
        a, b, c, first, second = self.distinct_pair()
        used = self.use(a, first, used_quantity=20)
        linked, = self.read(b)["uses"]
        self.assertEqual((linked["state"], linked["used_quantity"]), ("active", 20))
        self.assertEqual(used["remaining"], 10)
        before = self.db.total_changes
        for action in (
            lambda: self.read(b, draft_uses=[draft(second, used_quantity=20)]),
            lambda: self.use(b, second, preview=True, used_quantity=20),
            lambda: self.use(b, second, used_quantity=20),
        ):
            with self.assertRaises(InvalidFields) as refused:
                action()
            self.assertEqual(refused.exception.fields, ["lines.1.residual_overallocated", "used_quantity"])
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.use(b, used, preview=True, used_quantity=1)
        self.assertEqual(self.use(b, second, preview=True, used_quantity=8)["used_quantity"], 8)
        self.assertEqual(self.read(b, draft_uses=[draft(second, used_quantity=8)])["draft_uses"][0]["state"],
                         "draft")
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.use(c, second, used_quantity=20)["remaining"], 10)

    def test_linked_use_without_origin_balance_holds_only_that_line_until_cancelled(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                self.setUp()
                a, b, c, first, second = self.distinct_pair(with_other=True)
                source, target = (b, a) if reverse else (a, b)
                # 旧履歴で使用元の残数監査がない場合。現行の試算で得た明細と処方版を保ち、
                # 合成の旧使用だけを直接作る。既存の監査記録は削除しない。
                plan = self.use(source, first, preview=True, used_quantity=20)
                fields = dict(item_key=first["item_key"], patient_id=self.patient, created_by=self.actor,
                              created_at=1, updated_at=1, **plan)
                legacy_id = self.db.execute(
                    "INSERT INTO pharmacy_residual_uses(" + ",".join(fields) + ") VALUES (" +
                    ",".join("?" for _ in fields) + ")", tuple(fields.values())).lastrowid
                self.db.execute("UPDATE pharmacy_residual_items SET version=version+1 WHERE item_key=?",
                                (first["item_key"],))
                legacy = dict(first, version=first["version"] + 1)
                before = self.evidence(target)
                reconciliation = before["reconciliation"]
                old, = reconciliation["uses"]
                self.assertEqual((old["use_id"], old["state"], old["reasons"], old["used_quantity"]),
                                 (legacy_id, "recheck", ["item_version_unknown"], 20))
                self.assertIsNone(old["item_version"])
                self.assertIsNone(old["unit"])
                self.assertIsNone(old["balance_event_id"])
                self.assertIsNone(old["cancelled_at"])
                self.assertEqual(old["line_key"], reconciliation["lines"][0]["line_key"])
                self.assertIsNotNone(old["inquiry_id"])
                self.assertEqual({row["item_key"]: row["remaining"] for row in before["counts"]},
                                 {first["item_key"]: 10, second["item_key"]: 30})
                before_changes = self.db.total_changes
                before_audits = self.db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
                before_history = [tuple(row) for row in self.db.execute(
                    "SELECT * FROM pharmacy_residual_uses ORDER BY use_id")]
                before_stock = [tuple(row) for row in self.db.execute(
                    "SELECT * FROM pharmacy_residual_items ORDER BY item_key")]
                for request in (dict(used_quantity=8), dict(used_quantity=20), dict(days=8)):
                    for operation in (
                        lambda: self.read(target, draft_uses=[draft(second, **request)]),
                        lambda: self.use(target, second, preview=True, **request),
                        lambda: self.use(target, second, **request),
                    ):
                        with self.assertRaises(InvalidFields) as refused:
                            operation()
                        self.assertEqual(refused.exception.fields,
                                         ["lines.1.residual_allocation_unconfirmed", "used_quantity"])
                with self.assertRaisesRegex(Conflict, "residual_duplicate"):
                    self.use(target, legacy, preview=True, used_quantity=1)
                with self.assertRaises(Conflict):
                    self.use(target, legacy, reason="合成の別処方から取消")
                self.assertEqual(self.db.total_changes, before_changes)
                self.assertEqual(self.db.execute("SELECT count(*) FROM audit_events").fetchone()[0], before_audits)
                self.assertEqual([tuple(row) for row in self.db.execute(
                    "SELECT * FROM pharmacy_residual_uses ORDER BY use_id")], before_history)
                self.assertEqual([tuple(row) for row in self.db.execute(
                    "SELECT * FROM pharmacy_residual_items ORDER BY item_key")], before_stock)
                self.assertEqual(self.evidence(target), before)
                # 同じ処方の別の薬も保留しない。実測と使用の記録を別に保つ。
                z = self.count(10, drug_name="合成薬Z", drug_code="690000002", stock_ref="合成別薬包")
                z_used = self.use(target, z, used_quantity=5)
                self.assertEqual((z_used["remaining"], z_used["uses"][0]["line_no"]), (5, 2))
                # 同じ薬・別の処方、別の現物であるため未確認の照会行には該当しない。
                self.assertEqual(self.use(c, second, preview=True, used_quantity=20)["used_quantity"], 20)
                unrelated = self.use(c, second, used_quantity=20)
                self.assertEqual(unrelated["remaining"], 10)
                self.assertEqual(self.use(c, unrelated, reason="合成の対照取消")["remaining"], 30)
                # 元の使用を選んで取り消した後は、全履歴を保持し新たな活用を許す。
                cancelled = self.use(source, legacy, reason="合成の旧使用を確認し取消")
                self.assertEqual(cancelled["remaining"], 30)
                recorded, = (use for use in self.read(target)["uses"] if use["drug_key"] == "690000001")
                self.assertEqual((recorded["use_id"], recorded["state"], recorded["used_quantity"]),
                                 (legacy_id, "cancelled", 20))
                with self.assertRaises(Conflict):
                    self.use(source, cancelled, reason="合成の再取消")
                self.assertEqual(self.use(target, cancelled, preview=True, used_quantity=20)["used_quantity"], 20)
                saved = self.use(target, cancelled, used_quantity=20)
                self.assertEqual(saved["remaining"], 10)
                observed = {row["use_id"]: row["state"] for row in self.read(target)["uses"]}
                self.assertEqual(observed, {legacy_id: "cancelled", saved["uses"][0]["use_id"]: "active",
                                            z_used["uses"][0]["use_id"]: "active"})



for _method in ("setUp", "issue", "movement_time", "count", "use", "read", "evidence", "inquiry", "ask", "resolve"):
    setattr(ResidualAllocation, _method, getattr(fixture.ResidualReconciliation, _method))
