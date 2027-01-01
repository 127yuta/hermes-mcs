"""#1858 前回由来の期間の欄を、登録と期間確定の取引内で照合する。すべて架空の患者と一時DB。"""
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_absences
import homecare_history
import homecare_testkit as kit
import pharmacy_api
import pharmacy_carryover_registration as registration
import pharmacy_prescriptions as prescriptions
import pharmacy_receipts
import pharmacy_registration_evidence as evidence
import pharmacy_sources
from test_pharmacy_medication_changes import _drug, _packing, _world
from test_pharmacy_regular_history import _Routes

START, END = "2026-12-08", "2026-12-14"


class CarryoverRegistration(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        old = self.w.create("2026-12-01", [_drug("A", days=7, started_on="2026-12-01", ended_on="2026-12-07"),
                                           _drug("B", days=7, started_on="2026-12-01", ended_on="2026-12-07")])
        self.old = self.confirm(old)

    def confirm(self, rx):
        return self.w.write("prescription.confirm-periods",
                            {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def adopted(self, *, manual=(), lines=(1, 2), fields=("started_on", "ended_on"), **item):
        targets = [{"target": {"scope": "line", "number": n}, "source": {"scope": "line", "number": n},
                    "on": START, "through": END, "fields": list(fields), "manual": list(manual), **item}
                   for n in lines]
        return {"patient_id": self.w.pid, "source_key": f"source:{self.source_id()}",
                "prescription_id": self.old["prescription_id"], "version": self.old["version"], "targets": targets}

    def source_id(self):
        return self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                               (self.old["prescription_id"],)).fetchone()[0]

    def values(self, start=START, end=END, **extra):
        return self.w.values(START, [_drug(key, days=7, started_on=start, ended_on=end) for key in "AB"], **extra)

    def declared(self, carryover):
        """画面が送る由来。引き継いだ開始日は自動、手で直した欄は打ち直しと申告する。"""
        origins = ["manual_retype_auto", "manual_retype_auto"]
        for item in carryover["targets"]:
            if "started_on" not in item["manual"]:
                origins[item["target"]["number"] - 1] = "auto"
        version = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()[0]
        return {"carryover": carryover, "period_origins": [{"origin": value} for value in origins],
                "period_context": {"generation": 1, "auto_used": True}, "expected_patient_version": version}

    def body(self, carryover=None, **params):
        return self.w.request(self.values(), **self.declared(carryover or self.adopted()), **params)

    def create(self, body):
        return self.w.write("prescription.create", body)["record"]

    def saved(self, rx):
        raw = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                              "AND entity_id=?", (rx["prescription_id"],)).fetchone()[0]
        return json.loads(raw).get("carryover")

    def counts(self):
        return [self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in
                ("pharmacy_prescriptions", "pharmacy_dispensing_orders", "audit_events", "write_requests")]

    def ledger(self):
        """全表の内容。職員セッションの利用時刻は業務の書込みに数えない。"""
        tables = [name for name, in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        rows = {name: [dict(row) for row in self.db.execute(f'SELECT * FROM "{name}"')] for name in tables}
        for session in rows["staff_sessions"]:
            del session["last_used_at"]
        return rows

    def refused(self, error, body):
        before = self.counts()
        with self.assertRaises(error) as caught:
            self.create(body)
        self.assertEqual(self.counts(), before)
        return caught.exception

    def temporary(self, **extra):
        return self.w.create("2026-12-09", [_drug("C", days=3, started_on="2026-12-09", ended_on="2026-12-11")],
                             kind="temporary", **extra)

    def receipt(self):
        with patch("pharmacy_episodes.settle_entry_work"):
            self.db.execute("BEGIN IMMEDIATE")
            row = pharmacy_receipts.record_tx(self.db, {"patient_id": self.w.pid, "channel": "fax",
                                                        "received_at": "2026-12-09T10:00"}, actor=self.w.actor)
            pharmacy_receipts.link_tx(self.db, row["receipt_id"], self.old["prescription_id"],
                                      expected_version=row["version"], actor=self.w.actor)
            self.db.execute("COMMIT")

    def admission(self):
        homecare_absences.create(self.db, {"patient_id": self.w.pid, "kind": "hospital", "started_on": "2026-12-10"},
                                 actor=self.w.actor)

    def test_registration_keeps_evidence_only_in_the_audit_and_confirms_unchanged(self):
        preview = self.w.write("prescription.preview", {"values": self.values()})
        body = self.body()
        self.assertNotEqual(body["expected_digest"], preview["digest"])
        changes = self.db.total_changes
        self.w.write("prescription.preview", {"values": self.values(), **self.declared(self.adopted())})
        self.assertEqual(self.db.total_changes, changes)
        record = self.create(body)
        self.assertNotIn("carryover", record)
        self.assertEqual([item["values"] for item in self.saved(record)["targets"]],
                         [{"started_on": START, "ended_on": END}] * 2)
        # 同じ要求の再送は一度の登録に戻る。
        self.assertEqual(self.create(body), record)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], 2)
        self.assertEqual(self.confirm(record)["version"], record["version"] + 1)

    def test_preview_traces_only_the_dates_actually_adopted_before_a_future_transfer(self):
        from test_pharmacy_transfer_continuation import transfer

        self.old = self.w.update(self.old, lines=self.old["lines"], prep_groups=[], mixes=[],
                                 medication_changes=[transfer(1, "2026-12-15"), transfer(2, "2026-12-16")])
        params = self.declared(self.adopted(lines=(1,)))
        data = dict(values=self.values(), entry_summary=True, next_regular_outlook=True)
        before = self.db.total_changes
        rows = self.w.write("prescription.preview", {**data, **params})["next_regular_outlook"]
        manual = self.w.write("prescription.preview", data)["next_regular_outlook"]
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(rows["status"], "ready", rows)
        self.assertEqual(manual["status"], "ready", manual)
        self.assertEqual([r.get("transfer_on") for r in manual["details"]], [None, None])
        self.assertEqual([r.get("transfer_on") for r in rows["details"]], ["2026-12-15", None])
        saved = self.create(self.body(self.adopted(lines=(1,))))
        after = self.w.write("prescription.preview", {
            "id": saved["prescription_id"], "expected_version": saved["version"], "values": {"note": "合成"},
            "next_regular_outlook": True, "entry_summary": True})["next_regular_outlook"]
        self.assertEqual([r.get("transfer_on") for r in after["details"]], ["2026-12-15", None])

    def test_registration_and_confirmation_in_one_transaction(self):
        record = self.create(self.body(confirm_periods=True))
        self.assertEqual(record["version"], 2)
        self.assertIsNotNone(record["period_confirmed_at"])
        self.assertIsNotNone(self.saved(record))

    def test_late_zero_dispense_binds_product_not_source_ordinal(self):
        source = self.w.create("2026-11-03", [_drug("C"), _drug("A", 2)])
        body = self.body(self.adopted(lines=(1,)))
        values = dict(patient_id=self.w.pid, prescription_id=self.old["prescription_id"],
                      prescription_version=self.old["version"], source_prescription_id=source["prescription_id"],
                      source_prescription_version=source["version"], source_position=2, outcome="not_dispensed",
                      role="continue", scope="linked", reason="合成の非交付")
        self.w.write("zero-dispense.save", dict(values=values, request_key=f"{int(time.time()*1000)}-synthetic-zero-001"))
        self.refused((InvalidFields, Conflict), body)
        previous = registration._source(self.db, self.old["prescription_id"])
        ctx = SimpleNamespace(staff_id=self.w.actor, allowed=None)
        _, _, documents = registration.period_evidence(self.db, previous, ctx)
        self.assertIn("residual_review", documents[1][1])
        self.assertNotIn(2, documents)

    def test_evidence_added_after_the_review_leaves_nothing_saved(self):
        for change in (self.temporary, self.receipt, self.admission):
            with self.subTest(change=change.__name__):
                self.setUp()
                body = self.body()
                change()
                # 受取の関連付けは前回の版も進めるため、版の不一致として止まる。
                self.refused((InvalidFields, Conflict), body)

    def test_evidence_added_after_registration_stops_the_confirmation(self):
        for change in (self.temporary, self.receipt, self.admission):
            with self.subTest(change=change.__name__):
                self.setUp()
                record = self.create(self.body())
                change()
                before = self.counts()
                with self.assertRaises(Conflict):
                    self.confirm(record)
                self.assertEqual(self.counts(), before)

    def test_voided_source_stops_the_confirmation(self):
        record = self.create(self.body())
        prescriptions.void(self.db, self.old["prescription_id"], "entry_error", "合成の取消",
                           expected_version=self.old["version"], actor=self.w.actor)
        with self.assertRaises(Conflict):
            self.confirm(record)

    def test_unrelated_updates_do_not_stop_the_confirmation(self):
        record = self.create(self.body())
        self.temporary(department="合成別科")
        other = kit.patient(self.db, self.w.actor)["patient_id"]
        homecare_absences.create(self.db, {"patient_id": other, "kind": "hospital", "started_on": "2026-12-10"},
                                 actor=self.w.actor)
        # 前回のメモだけの訂正は版を進めるが、採用した期間の根拠は変えない。
        self.w.update(self.old, note="合成メモ")
        self.confirm(record)

    def test_hand_corrected_periods_drop_their_provenance(self):
        record = self.create(self.body())
        self.admission()
        lines = [_drug(key, days=7, started_on="2026-12-09", ended_on="2026-12-15") for key in "AB"]
        record = self.w.update(record, lines=lines, prep_groups=[], mixes=[])
        self.confirm(record)

    def test_fields_entered_by_hand_are_not_recorded(self):
        record = self.create(self.body(self.adopted(manual=("started_on", "ended_on"))))
        self.assertIsNone(self.saved(record))
        self.admission()
        self.confirm(record)

    def test_registration_without_carryover_is_unchanged(self):
        record = self.create(self.w.request(self.values()))
        self.assertIsNone(self.saved(record))
        self.temporary()
        self.admission()
        self.confirm(record)

    def test_another_kind_of_evidence_joins_the_digest_and_the_audit(self):
        def stub(db, body, draft, read, ctx, *, base):
            return f"{base}:{body['stub']}", {"note": body["stub"]}, {}

        plain = self.w.write("prescription.preview", {"values": self.values()})["digest"]
        with patch.dict(evidence.KINDS, {"stub": stub}):
            body = self.w.request(self.values(), stub="synthetic")
            self.assertEqual(body["expected_digest"], f"{plain}:synthetic")
            record = self.create(body)
        raw = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                              "AND entity_id=?", (record["prescription_id"],)).fetchone()[0]
        self.assertEqual(json.loads(raw)["stub"], {"note": "synthetic"})
        self.assertNotIn("stub", record)

    def rejected_adoption(self, carryover, values=None):
        """確認ダイジェストを使わないプレビューで、引継ぎ自体の拒否を確かめる。"""
        with self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription.preview", {"values": values or self.values(), "carryover": carryover})
        self.assertEqual(caught.exception.fields, ["carryover"])

    def test_requests_the_server_cannot_prove_are_refused(self):
        good = self.body()
        cases = {
            "default": {"default": {"revision": 1, "effective_on": START}},
            "adjustment": {"adjustment": {"adjustment_id": 1, "version": 1}},
            "field": {"fields": ["one_pack"]},
            "scope": {"target": {"scope": "group", "number": 1}},
            "window": {"through": "2026-12-15"},
            "source_row": {"source": {"scope": "line", "number": 2}},
        }
        for name, change in cases.items():
            with self.subTest(name=name):
                carryover = self.adopted()
                carryover["targets"][0].update(change)
                self.rejected_adoption(carryover)
        with self.subTest(name="request_key"):
            self.refused(InvalidFields, {key: value for key, value in good.items() if key != "request_key"})
        with self.subTest(name="update"), self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription.update", {"id": self.old["prescription_id"], "values": {},
                                                 "expected_version": self.old["version"], "carryover": {}})
        self.assertEqual(caught.exception.fields, ["carryover"])

    def test_paper_on_either_side_is_refused(self):
        paper = {"expires_on": "2026-12-20"}
        self.rejected_adoption(self.adopted(), self.values(paper_origin=paper))
        # 処方QRで読み取った前回は、原指示の欄がなくても紙に由来する。読取元は保存後に変えられないので読取りを差し替える。
        source = registration._source
        with patch("pharmacy_carryover_registration._source",
                   side_effect=lambda db, key: {**source(db, key), "read_source_kind": "rx"}):
            self.rejected_adoption(self.adopted())
        self.w.write("prescription.preview", {"values": self.values(), **self.declared(self.adopted())})
        self.old = self.confirm(self.w.create("2026-12-02", [
            _drug(name, days=6, started_on="2026-12-02", ended_on="2026-12-07") for name in "AB"],
            paper_origin=paper))
        self.rejected_adoption(self.adopted())

    def test_another_date_in_the_same_rp_blocks_the_adoption(self):
        values = self.values()
        values["lines"][1].update(started_on="2026-12-09", ended_on="2026-12-15")
        with self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription.preview", {"values": values, "carryover": self.adopted(lines=(1,))})
        self.assertEqual(caught.exception.fields, ["lines.2.ended_on", "lines.2.started_on"])

    def test_an_unconfirmed_previous_period_has_no_proposal(self):
        self.old = self.w.update(self.old, lines=[_drug(key, days=7, started_on="2026-12-02",
                                                        ended_on="2026-12-08") for key in "AB"],
                                 prep_groups=[], mixes=[])
        self.assertIsNone(self.old["period_confirmed_at"])
        with self.assertRaises(InvalidFields):
            self.body()

    def start_request(self, *, values=None, **extra):
        return {"values": values or self.values(None, None, copied_from=self.old["prescription_id"]),
                "expected_source_version": self.old["version"], "expected_previous_key": f"source:{self.source_id()}",
                "regular_starts": True, **extra}

    def start_preview(self, body):
        return self.w.write("prescription.preview", body)["regular_starts"]

    def test_start_preview_round_trip_keeps_blank_draft_and_registers_once(self):
        body = self.start_request()
        before, count = json.dumps(body), self.db.total_changes
        plain = self.w.write("prescription.preview", {k: v for k, v in body.items() if k != "regular_starts"})
        result = self.w.write("prescription.preview", body)
        proposal = result.pop("regular_starts")
        self.assertEqual(result, plain)
        self.assertEqual((json.dumps(body), self.db.total_changes), (before, count))
        self.assertEqual(proposal["carryover"], self.adopted())
        for n, line in enumerate(proposal["lines"], 1):
            self.assertEqual(line, {"position": n, "rp_no": 1, "decision": "auto_initial", "reasons": [],
                                    "previous_ended_on": "2026-12-07", "reference_started_on": START})
        body.pop("regular_starts")
        for target in proposal["carryover"]["targets"]:
            line = body["values"]["lines"][target["target"]["number"] - 1]
            line.update(started_on=target["on"], ended_on=target["through"])
        body.update(self.declared(proposal["carryover"]))
        period = self.w.write("prescription.preview", body)["period_review"]
        self.assertTrue(period["can_register"])
        self.assertFalse(period["initial_checked"])
        request = self.w.request(**body, expected_period_digest=period["digest"])
        record = self.create(request)
        self.assertIsNone(record["period_confirmed_at"])
        self.assertEqual(len(self.saved(record)["targets"]), 2)
        self.assertEqual(self.create(request), record)

    def test_staff_create_checks_the_source_version_and_replays_after_a_previous_amount_correction(self):
        screen = _Routes(self.db, self.w.actor, self.w.pid)
        self.assertEqual([(row["started_on"], row["ended_on"]) for row in self.old["lines"]],
                         [("2026-12-01", "2026-12-07")] * 2)
        self.assertIsNotNone(self.old["period_confirmed_at"])
        body = self.start_request()
        proposal = screen.preview(body)["regular_starts"]
        self.assertEqual([(item["target"]["number"], item["on"], item["through"])
                          for item in proposal["carryover"]["targets"]],
                         [(1, START, END), (2, START, END)])
        body.pop("regular_starts")
        for target in proposal["carryover"]["targets"]:
            line = body["values"]["lines"][target["target"]["number"] - 1]
            line.update(started_on=target["on"], ended_on=target["through"])
        body.update(self.declared(proposal["carryover"]))
        preview = screen.preview(body)
        period = preview["period_review"]
        self.assertEqual([(row["started_on"], row["ended_on"], row["origin"]) for row in period["periods"]],
                         [(START, END, "auto")] * 2)
        self.assertTrue(period["can_register"])
        self.assertTrue(period["can_confirm"])
        self.assertFalse(period["initial_checked"])
        key = f"{int(time.time() * 1000)}-synthetic-carryover-retry"
        request = {**body, "expected_digest": preview["digest"], "expected_period_digest": period["digest"],
                   "confirm_periods": True, "request_key": key}
        # 初回登録前なら、この処方元の最新はまだ写し元。ほかの確認値を固定し、版だけを変える。
        previous = pharmacy_sources.previous_for_patient(self.db, self.w.pid)
        self.assertEqual([item["prescription_id"] for item in previous], [self.old["prescription_id"]])
        before = self.ledger()
        older = dict(request, expected_source_version=request["expected_source_version"] - 1)
        self.assertEqual(screen.request("prescription.create", older, status=409)["error"], "version_conflict")
        self.assertEqual(self.ledger(), before)

        first = screen.request("prescription.create", request)
        record = first["record"]
        self.assertEqual(record["version"], 2)
        self.assertEqual(record["period_confirmed_by"], self.w.actor)
        self.assertIsNotNone(record["period_confirmed_at"])
        self.assertEqual([(row["started_on"], row["ended_on"]) for row in record["lines"]], [(START, END)] * 2)

        lines = [_drug(name, amount=amount, days=7, started_on="2026-12-01", ended_on="2026-12-07")
                 for name, amount in (("A", "2"), ("B", "1"))]
        version = self.old["version"]
        self.old = self.w.update(self.old, lines=lines, prep_groups=[], mixes=[])
        self.assertEqual(self.old["version"], version + 1)
        self.assertEqual([row["dosage"]["amount"] for row in self.old["lines"]], ["2", "1"])
        stored = self.ledger()
        replayed = screen.request("prescription.create", dict(request))
        self.assertEqual(replayed, first)
        self.assertEqual(self.ledger(), stored)

        answer = screen.request("prescription.create", dict(request, request_key=key + "-new"), status=409)
        self.assertEqual(answer["error"], "version_conflict")
        self.assertEqual(self.ledger(), stored)

    def test_start_preview_preserves_explicit_clears_and_dates(self):
        for start, end in ((START, END), (START, None), ("2026-12-09", "2026-12-15")):
            with self.subTest(start=start, end=end):
                values = self.values(start, end, copied_from=self.old["prescription_id"])
                self.assertIsNone(self.start_preview(self.start_request(values=values))["carryover"])

    def test_start_preview_rejects_cleared_origins_per_rp(self):
        context = self.declared(self.adopted())
        context.pop("carryover")
        context["period_context"]["auto_used"] = False
        context["period_origins"] = [{"origin": "cleared"}, {"origin": "unknown_draft"}]
        plan = self.start_preview(self.start_request(**context))
        self.assertIsNone(plan["carryover"])
        self.assertTrue(all(line["decision"] != "auto_initial" for line in plan["lines"]))
        self.assertIn("individual_edit_preserved", plan["lines"][0]["reasons"])

    def test_start_preview_uses_each_end_and_excludes_only_a_past_start(self):
        lines = [_drug("A", 1, days=7, started_on="2026-12-01", ended_on="2026-12-07"),
                 _drug("B", 2, days=7, started_on="2026-12-04", ended_on="2026-12-10")]
        self.old = self.confirm(self.w.update(self.old, lines=lines, prep_groups=[], mixes=[]))
        candidates = [(1, START, END), (2, "2026-12-11", "2026-12-17")]
        for issued, expected in (("2026-12-07", candidates), ("2026-12-09", candidates[1:]),
                                 ("2026-12-11", candidates[1:]), ("2026-12-18", [])):
            with self.subTest(issued=issued):
                drugs = [_drug("A", 1, days=7), _drug("B", 2, days=7)]
                values = self.w.values(issued, drugs, copied_from=self.old["prescription_id"])
                shown = self.start_preview(self.start_request(values=values))
                targets = (shown["carryover"] or {}).get("targets", [])
                self.assertEqual([(i["target"]["number"], i["on"], i["through"]) for i in targets], expected)
                self.assertEqual([i["reference_started_on"] for i in shown["lines"]], [START, "2026-12-11"])
                self.assertEqual([i["position"] for i in shown["lines"] if i["decision"] == "auto_initial"],
                                 [i[0] for i in expected])

    def test_late_start_choices_need_an_unchanged_confirmed_source_and_entire_rp(self):
        body = self.start_request()
        body["values"]["issued_on"] = "2026-12-09"
        before = self.db.total_changes
        proposal = self.start_preview(body)
        self.assertIsNone(proposal["carryover"])
        self.assertEqual(len(proposal["lines"]), 2)
        for row in proposal["lines"]:
            self.assertEqual(row["decision"], "reference_only")
            self.assertEqual(row["before_issued_diff"], 1)
            self.assertTrue(row["paper_source_check_required"])
            self.assertEqual([(c["kind"], c["started_on"]) for c in row["start_choices"]],
                             [("from_previous_next_day", START), ("specify_start_date", None)])
        self.assertEqual(before, self.db.total_changes)
        manual = self.declared(self.adopted())
        manual.pop("carryover")
        manual["period_context"]["auto_used"] = False
        manual["period_origins"] = [{"origin": "cleared"}, {"origin": "unknown_draft"}]
        held = self.start_preview({**body, **manual})
        self.assertFalse(any("start_choices" in row for row in held["lines"]))
        self.admission()
        blocked = self.start_preview(body)
        self.assertIsNone(blocked["carryover"])
        self.assertFalse(any("start_choices" in row for row in blocked["lines"]))

    def test_late_choices_exclude_paper_but_leave_the_reference_for_manual_review(self):
        body = self.start_request()
        body["values"]["issued_on"] = "2026-12-09"
        source = registration._source
        with patch.object(registration, "_source", side_effect=lambda db, key: {**source(db, key), "read_source_kind": "rx"}):
            result = self.start_preview(body)
        self.assertIsNone(result["carryover"])
        self.assertEqual([row["reference_started_on"] for row in result["lines"]], [START, START])
        self.assertFalse(any("start_choices" in row for row in result["lines"]))

    def test_reference_from_another_source_or_edition_is_not_shown_as_the_copied_one(self):
        read = registration.continuation.read
        for field in ("previous_prescription_id", "previous_version"):
            def different(*args, field=field, **kwargs):
                plan = read(*args, **kwargs)
                plan["lines"][0]["basis"][field] += 1
                return plan

            with self.subTest(field=field), patch.object(registration.continuation, "read", side_effect=different):
                body = self.start_request()
                body["values"]["issued_on"] = "2026-12-09"
                result = self.start_preview(body)
                self.assertIsNone(result["carryover"])
                first, second = result["lines"]
                self.assertEqual((first["reference_started_on"], first["previous_ended_on"]), (None, None))
                self.assertEqual((second["reference_started_on"], second["previous_ended_on"]), (START, "2026-12-07"))
                self.assertFalse(any("start_choices" in row for row in result["lines"]))

    def test_shared_rp_with_different_previous_ends_has_no_common_late_start(self):
        a = _drug("A", 1, days=7, started_on="2026-12-01", ended_on="2026-12-07")
        b = _drug("B", 2, days=7, started_on="2026-12-04", ended_on="2026-12-10")
        self.old = self.confirm(self.w.update(self.old, lines=[a, b], prep_groups=[], mixes=[]))
        body = self.start_request()
        body["values"]["issued_on"] = "2026-12-12"
        result = self.start_preview(body)
        self.assertIsNone(result["carryover"])
        self.assertEqual([r["reference_started_on"] for r in result["lines"]], [START, "2026-12-11"])
        self.assertFalse(any("start_choices" in r for r in result["lines"]))

    def test_start_preview_is_only_for_checked_do_and_same_edition(self):
        body = self.start_request()
        for fields in ({"values": self.values(None, None)}, {k: v for k, v in body.items() if k != "expected_previous_key"}):
            self.assertEqual(self.start_preview({**fields, "regular_starts": True}), {"lines": [], "carryover": None})
        with self.assertRaises(InvalidFields):
            self.start_preview(self.start_request(regular_starts=1))
        with self.assertRaises(InvalidFields):
            self.start_preview({"id": self.old["prescription_id"], "expected_version": self.old["version"],
                                "regular_starts": True, "values": self.values()})
        self.old = self.w.update(self.old, lines=[_drug(key, days=7, started_on="2026-12-02",
                                                        ended_on="2026-12-08") for key in "AB"],
                                 prep_groups=[], mixes=[])
        with self.assertRaises((Conflict, InvalidFields)):
            self.start_preview(body)
        self.assertIsNone(self.start_preview(self.start_request())["carryover"])

    def test_start_preview_rechecks_the_source_at_registration(self):
        body = self.start_request()
        carry = self.start_preview(body)["carryover"]
        self.assertIsNotNone(carry)
        request = self.w.request(self.values(copied_from=self.old["prescription_id"]), **self.declared(carry),
                                 expected_source_version=body["expected_source_version"],
                                 expected_previous_key=body["expected_previous_key"])
        self.admission()
        self.refused((InvalidFields, Conflict), request)
        self.assertIsNone(self.start_preview(body)["carryover"])

    def _check_previous_do(self):
        body = self.w.request(self.values(copied_from=self.old["prescription_id"]), **self.declared(self.adopted()),
                              expected_source_version=self.old["version"],
                              expected_previous_key=f"source:{self.source_id()}")
        record = self.create(body)
        self.assertEqual(record["entry_method"], "copy")
        self.assertIsNotNone(self.saved(record))
        self.confirm(record)

    def test_previous_do_keeps_its_route(self):
        self._check_previous_do()

    @patch("pharmacy_read_carryover_registration.RECOVERY", True)
    def test_previous_do_during_read_recovery(self):
        self._check_previous_do()

    def test_dispensing_link_binds_the_combined_review_before_carryover(self):
        """手帳の照合そのものは差し替え、同時登録の確認値を引継ぎ側が包んで照合する接続だけを確かめる。"""
        combined = {"dispensing_link": {"source": {}}, "digest": "b" * 64}
        link = {"read_source_id": 1, "expected_version": 1, "pairs": []}
        with (patch("pharmacy_dispensing_api.review_combined", return_value=combined) as reviewed,
              patch("pharmacy_dispensing_api.link_combined_tx", return_value=None),
              patch("pharmacy_dispensing_api.recheck_combined"),
              patch("pharmacy_paper_lifecycle.three_layer_view", return_value={})):
            body = self.body(dispensing_link=link)
            self.assertNotEqual(body["expected_digest"], combined["digest"])
            self.refused(InvalidFields, {**body, "expected_digest": combined["digest"]})
            record = self.create(body)
        self.assertEqual(reviewed.call_args.kwargs, {"saving": True, "verify_digest": False})
        self.assertIsNotNone(self.saved(record))

    def shifted(self, record, lines):
        return self.w.update(record, lines=lines, prep_groups=[], mixes=[])

    def line(self, key, rp=1, start=START, end=END):
        return _drug(key, rp, days=7, started_on=start, ended_on=end)

    def confirm_refused(self, record):
        before = self.counts()
        with self.assertRaises(Conflict) as caught:
            self.confirm(record)
        self.assertEqual(str(caught.exception), "version_conflict")
        self.assertEqual(self.counts(), before)

    def test_a_row_moved_by_a_correction_is_still_checked(self):
        record = self.create(self.body(self.adopted(lines=(1,))))
        record = self.shifted(record, [self.line("X", 1, "2026-12-09", "2026-12-15"),
                                       self.line("A", 2), self.line("B", 2)])
        self.admission()
        self.confirm_refused(record)

    def test_a_row_moved_below_the_stored_number_is_still_checked(self):
        record = self.create(self.body(self.adopted(lines=(2,))))
        record = self.shifted(record, [self.line("B")])
        self.admission()
        self.confirm_refused(record)

    def test_a_moved_row_with_unchanged_evidence_confirms(self):
        record = self.create(self.body(self.adopted(lines=(1,))))
        record = self.shifted(record, [self.line("X", 1, "2026-12-09", "2026-12-15"),
                                       self.line("A", 2), self.line("B", 2)])
        self.confirm(record)

    def test_a_removed_adopted_drug_stops_the_confirmation(self):
        record = self.create(self.body(self.adopted(lines=(1,))))
        record = self.shifted(record, [self.line("B")])
        self.confirm_refused(record)

    def test_the_same_drug_in_two_rows_has_no_dead_end(self):
        old = self.w.create("2026-12-02", [
            _drug("D", rp, days=6, slots=(slot,), started_on="2026-12-02", ended_on="2026-12-07")
            for rp, slot in ((1, "morning"), (2, "evening"))])
        self.old = self.confirm(old)
        lines = [_drug("D", rp, days=7, slots=(slot,), started_on=START, ended_on=END)
                 for rp, slot in ((1, "morning"), (2, "evening"))]
        values = self.w.values(START, lines)
        record = self.create(self.w.request(values, **self.declared(self.adopted())))
        self.assertEqual(len(self.saved(record)["targets"]), 2)
        self.confirm(record)

    def mixed_course(self, *, confirm=False, evening_amount="2", adopt=(1,)):
        """同じ薬の朝夕に同日を設定し、指定した行だけを前回から採用する。"""
        old = self.w.create("2026-12-02", [
            _drug("D", rp, days=6, slots=(slot,), started_on="2026-12-02", ended_on="2026-12-07")
            for rp, slot in ((1, "morning"), (2, "evening"))])
        self.old = self.confirm(old)
        lines = [_drug("D", 1, days=7, slots=("morning",), started_on=START, ended_on=END),
                 _drug("D", 2, days=7, slots=("evening",), amount=evening_amount, started_on=START, ended_on=END)]
        params = self.declared(self.adopted(lines=adopt))
        if confirm:
            params["confirm_periods"] = True
        return self.create(self.w.request(self.w.values(START, lines), **params))

    def test_manual_same_day_course_is_not_mistaken_for_auto_adoption(self):
        for at_once in (True, False):
            with self.subTest(confirm_at_registration=at_once):
                self.setUp()
                record = self.mixed_course(confirm=at_once)
                confirmed = record if at_once else self.confirm(record)
                self.assertIsNotNone(confirmed["period_confirmed_at"])
                evening = _drug("D", 1, days=7, slots=("evening",), amount="2", started_on=START, ended_on=END)
                morning = _drug("D", 2, days=7, slots=("morning",), started_on=START, ended_on=END)
                moved = self.shifted(confirmed, [evening, morning])
                self.assertEqual(moved["period_confirmed_at"], confirmed["period_confirmed_at"])

    def test_manual_same_day_course_increase_after_confirmation_keeps_confirmation(self):
        record = self.mixed_course(confirm=True, evening_amount="1")
        morning = _drug("D", 1, days=7, slots=("morning",), started_on=START, ended_on=END)
        evening = _drug("D", 2, days=7, slots=("evening",), amount="2", started_on=START, ended_on=END)
        changed = self.check_correction(record, {"lines": [morning, evening], "prep_groups": [], "mixes": []},
                                        invalidated=False)
        self.assertIsNotNone(changed["period_confirmed_at"])

    def test_new_same_product_course_can_be_reviewed_only_for_the_original_adoption(self):
        for change, reversed_order in (({"interval_days": 2}, False), ({"interval_days": 2}, True),
                                       ({"drug_name": "合成薬D別表記"}, False)):
            with self.subTest(change=change, reversed_order=reversed_order):
                self.setUp()
                self.old = self.confirm(self.w.create("2026-12-02", [
                    _drug("D", days=6, started_on="2026-12-02", ended_on="2026-12-07")]))
                first = self.line("D")
                params = self.declared(self.adopted(lines=(1,)))
                params["period_origins"].pop()
                record = self.create(self.w.request(self.w.values(START, [first]), **params))
                second = dict(self.line("D", 2, "2026-12-09", "2026-12-15"), **change)
                lines = [dict(second, rp_no=1), dict(first, rp_no=2)] if reversed_order else [first, second]
                corrected = self.shifted(record, lines)
                self.assert_reviewable(corrected, [2 if reversed_order else 1])

    def test_changed_course_requires_review_if_an_adopted_date_remains(self):
        for change in ("dose", "evening", "new_morning", "changed_dates"):
            with self.subTest(change=change):
                self.setUp()
                record = self.create(self.body(self.adopted(lines=(1,)), confirm_periods=True))
                target = _drug("A", days=7, amount="2", started_on=START, ended_on=END)
                if change in ("evening", "new_morning"):
                    target = _drug("A", days=7, slots=("evening",), started_on=START, ended_on=END)
                if change == "changed_dates":
                    target.update(started_on="2026-12-09", ended_on="2026-12-15")
                rows = [target, self.line("B", 2)]
                if change == "new_morning":
                    rows.append(self.line("A", 3, "2026-12-09", "2026-12-15"))
                saved = self.shifted(record, rows)
                self.assertIsNone(saved["period_confirmed_at"])
                if change == "changed_dates":
                    self.assertIsNone(self.period_review(saved))
                    self.confirm(saved)
                else:
                    self.assert_reviewable(saved, [1])

    def assert_reviewable(self, saved, positions):
        self.confirm_refused(saved)
        writes = self.db.total_changes
        review = self.period_review(saved)
        self.assertEqual(self.db.total_changes, writes)
        self.assertEqual(review["positions"], positions)
        self.assertEqual(review["reason"], "basis_changed")
        confirmed = self.w.write("prescription.confirm-periods", {
            **self.period_request(saved), "carryover_review_digest": review["digest"]})["record"]
        self.assertEqual(confirmed["period_confirmed_by"], self.w.actor)
        self.assertEqual(confirmed["lines"], saved["lines"])

    def test_one_of_two_adopted_courses_keeps_the_dates_after_a_dose_change(self):
        for slot, order in (("morning", 1), ("evening", 2), ("morning", 2), ("evening", 1)):
            with self.subTest(slot=slot, order=order):
                self.setUp()
                record = self.mixed_course(confirm=True, evening_amount="1", adopt=(1, 2))
                other = "morning" if slot == "evening" else "evening"
                changed = _drug("D", order, days=7, slots=(slot,), amount="2", started_on=START, ended_on=END)
                manual = _drug("D", 3 - order, days=7, slots=(other,), started_on="2026-12-09", ended_on="2026-12-15")
                saved = self.shifted(record, [changed, manual] if order == 1 else [manual, changed])
                self.assertIsNone(saved["period_confirmed_at"])
                self.assert_reviewable(saved, [order])

    def test_recheck_the_set_of_adopted_dates_when_both_doses_change(self):
        for mode in ("both", "morning", "neither", "copy", "missing"):
            for reverse in (False, True):
                with self.subTest(mode=mode, reverse=reverse):
                    self.setUp()
                    record = self.mixed_course(confirm=True, evening_amount="1", adopt=(1, 2))
                    slots = ["morning", "morning" if mode == "copy" else "evening"]
                    if mode == "missing":
                        slots.pop()
                    if reverse:
                        slots.reverse()
                    rows, kept = [], []
                    for rp, slot in enumerate(slots, 1):
                        retain = mode != "neither" and (mode != "morning" or slot == "morning")
                        start, end = (START, END) if retain else ("2026-12-09", "2026-12-15")
                        rows.append(_drug("D", rp, days=7, slots=(slot,), amount="2", started_on=start, ended_on=end))
                        if retain:
                            kept.append(rp)
                    saved = self.shifted(record, rows)
                    self.assertIsNone(saved["period_confirmed_at"])
                    if mode in ("copy", "missing"):
                        with self.assertRaises(Conflict):
                            self.period_review(saved)
                    elif kept:
                        self.assert_reviewable(saved, kept)
                    else:
                        self.assertIsNone(self.period_review(saved))
                        self.confirm(saved)

    def test_changed_course_duplicated_with_a_different_date_cannot_be_reviewed(self):
        for order in ((1, 2, 3), (3, 1, 2)):
            with self.subTest(order=order):
                self.setUp()
                record = self.mixed_course(confirm=True)
                rows = [
                    _drug("D", 1, days=7, slots=("morning",), started_on="2026-12-09", ended_on="2026-12-15"),
                    _drug("D", 2, days=7, slots=("evening",), started_on=START, ended_on=END),
                    _drug("D", 3, days=7, slots=("evening",), started_on="2026-12-09", ended_on="2026-12-15"),
                ]
                saved = self.shifted(record, [dict(rows[i - 1], rp_no=rp) for rp, i in enumerate(order, 1)])
                self.assertIsNone(saved["period_confirmed_at"])
                writes = self.db.total_changes
                with self.assertRaises(Conflict):
                    self.period_review(saved)
                self.confirm_refused(saved)
                self.assertEqual(self.db.total_changes, writes)

    def test_one_new_course_cannot_claim_two_dates_of_displaced_targets(self):
        record = self.mixed_course(confirm=True, evening_amount="1", adopt=(1, 2))
        manual = [_drug("D", rp, days=7, slots=(slot,), started_on="2026-12-09", ended_on="2026-12-15")
                  for rp, slot in ((1, "morning"), (2, "evening"))]
        new = _drug("D", 3, days=7, slots=("noon",), amount="2", started_on=START, ended_on=END)
        saved = self.shifted(record, [*manual, new])
        with self.assertRaises(Conflict):
            self.period_review(saved)

    def test_changed_same_product_courses_do_not_exchange_review_targets(self):
        record = self.mixed_course(confirm=True)
        evening = _drug("D", 1, days=7, slots=("evening",), amount="2", started_on=START, ended_on=END)
        morning = _drug("D", 2, days=7, slots=("morning",), amount="3", started_on=START, ended_on=END)
        corrected = self.shifted(record, [evening, morning])
        self.assert_reviewable(corrected, [2])
        self.setUp()
        record = self.mixed_course(confirm=True)
        evening["dosage"]["amount"] = "4"
        ambiguous = self.shifted(record, [morning | {"rp_no": 1}, evening | {"rp_no": 2}])
        with self.assertRaises(Conflict):
            self.period_review(ambiguous)

    def test_mixed_course_keeps_adopted_row_protections(self):
        for name in ("dose", "missing", "duplicated"):
            with self.subTest(change=name):
                self.setUp()
                record = self.mixed_course(confirm=name == "dose")
                morning = _drug("D", 1, days=7, slots=("morning",), started_on=START, ended_on=END)
                evening = _drug("D", 2, days=7, slots=("evening",), amount="2", started_on=START, ended_on=END)
                if name == "dose":
                    increased = dict(morning, dosage={**morning["dosage"], "amount": "2"})
                    change = {"lines": [increased, evening], "prep_groups": [], "mixes": []}
                    request = {**self.period_request(record), "values": change}
                    preview = self.w.write("prescription.preview", request)
                    self.assertTrue(preview["carryover_invalidated"])
                    saved = self.w.write("prescription.update", {**request, "expected_digest": preview["digest"]})["record"]
                    self.assertIsNone(saved["period_confirmed_at"])
                    self.assert_reviewable(saved, [1])
                elif name == "missing":
                    moved = self.shifted(record, [dict(evening, rp_no=1)])
                    self.confirm_refused(moved)
                else:
                    duplicate = _drug("D", 3, days=7, slots=("morning",), started_on=START, ended_on=END)
                    moved = self.shifted(record, [morning, evening, duplicate])
                    self.confirm_refused(moved)

    def test_confirming_a_temporary_first_is_not_a_change(self):
        other = self.temporary()
        record = self.create(self.body())
        self.confirm(other)
        self.confirm(record)

    def test_a_changed_temporary_still_stops_the_confirmation(self):
        other = self.temporary()
        record = self.create(self.body())
        self.w.update(other, lines=[_drug("C", days=3, started_on="2026-12-10", ended_on="2026-12-12")],
                      issued_on="2026-12-10", prep_groups=[], mixes=[])
        self.confirm_refused(record)

    def test_a_changed_temporary_start_date_alone_stops_the_confirmation(self):
        other = self.temporary()
        record = self.create(self.body())
        self.w.update(other, lines=[_drug("C", days=3, started_on="2026-12-10", ended_on="2026-12-12")],
                      prep_groups=[], mixes=[])
        self.confirm_refused(record)

    def test_a_second_row_of_the_adopted_drug_stops_the_confirmation(self):
        record = self.create(self.body(self.adopted(lines=(1,))))
        record = self.shifted(record, [self.line("A"), self.line("B"),
                                       self.line("A", 2, "2026-12-09", "2026-12-15")])
        self.confirm_refused(record)

    def test_residual_stock_cannot_be_adopted_over_or_added_later(self):
        """残量のある現物は引継ぎを止めるため、今回の処方への使用が照合値だけを変える流れは起こらない。"""
        body = self.body()
        record = self.create(body)
        drug = _drug("A")
        item = pharmacy_api.write(self.db, "residual.save", {"values": {
            "patient_id": self.w.pid, "drug_name": drug["drug_name"], "quantity": 14, "unit": "錠", "reuse": True,
            "code_system": drug["code_system"], "drug_code": drug["drug_code"]}}, actor=self.w.actor)["record"]
        self.confirm_refused(record)
        self.assertEqual(item["quantity"], 14)
        self.rejected_adoption(self.adopted())

    def temporary_of(self, key, start="2026-11-28", days=3, end="2026-11-30"):
        line = _drug(key, days=days, started_on=start, ended_on=end)
        return self.w.create(start, [line], kind="temporary")

    def corrected(self, other, key, days, end):
        start = other["lines"][0]["started_on"]
        return self.w.update(other, lines=[_drug(key, days=days, started_on=start, ended_on=end)],
                             prep_groups=[], mixes=[])

    def test_a_corrected_temporary_of_the_adopted_drug_stops_the_confirmation(self):
        cases = {"drug": (("C", "2026-12-09", 3, "2026-12-11"), ("A", 3, "2026-12-11")),
                 "extension": (("A",), ("A", 12, "2026-12-09"))}
        for name, (before, after) in cases.items():
            with self.subTest(change=name):
                # 訂正後の臨時が先にあれば、引継ぎそのものを拒否する。
                self.setUp()
                self.corrected(self.temporary_of(*before), *after)
                self.rejected_adoption(self.adopted())
                self.setUp()
                other = self.temporary_of(*before)
                record = self.create(self.body())
                self.corrected(other, *after)
                self.confirm_refused(record)

    def test_an_extended_temporary_of_an_unrelated_drug_is_not_a_change(self):
        self.corrected(self.temporary_of("C"), "C", 12, "2026-12-09")
        self.create(self.body())
        self.setUp()
        other = self.temporary_of("C")
        record = self.create(self.body())
        self.corrected(other, "C", 12, "2026-12-09")
        self.confirm(record)

    def test_a_corrected_current_prescription_outside_the_adoption_conditions_stops_the_confirmation(self):
        lines = [_drug(key, days=14, started_on=START, ended_on=END) for key in "AB"]
        for name, change in {"kind": {"prescription_kind": "temporary"}, "department": {"department": "合成別科"},
                             "days": {"lines": lines, "prep_groups": [], "mixes": []}}.items():
            with self.subTest(change=name):
                self.setUp()
                self.rejected_adoption(self.adopted(), {**self.values(), **change})
                record = self.create(self.body())
                self.confirm_refused(self.w.update(record, **change))

    def test_the_change_log_does_not_show_the_evidence(self):
        self.create(self.body())
        shown = homecare_history.audit_log(self.db, registry=kit.REGISTRY)
        self.assertIn("pharmacy.prescription.create", json.dumps(shown))
        self.assertNotIn("carryover", json.dumps(shown))

    def test_invalid_evidence_rows_stop_as_a_version_conflict(self):
        record = self.create(self.body())
        events = registration._events

        def broken(*args):
            found = events(*args)
            found["periods"] = [{}]
            return found

        with patch("pharmacy_carryover_registration._events", broken):
            self.confirm_refused(record)

    def period_request(self, record):
        return {"id": record["prescription_id"], "expected_version": record["version"]}

    def period_review(self, record, **options):
        request = {**self.period_request(record), "review_carryover": True}
        return self.w.write("prescription.preview", request, **options)["carryover_review"]

    def test_empty_instruction_check_rejects_another_edition_or_unavailable_read(self):
        record = self.create(self.body())
        self.assertNotIn("instructions", record)
        self.assertIsNone(self.period_review(record))
        read_source = registration._source
        for change in ({"version": record["version"] + 1}, {"patient_id": self.w.pid + 1},
                       {"instruction_state": "unavailable"}, {"instruction_state": "unreadable"},
                       {"instructions": [_packing(1)]}):
            def incomplete(db, key):
                source = read_source(db, key)
                return {**source, **change} if key == record["prescription_id"] else source

            with self.subTest(change=change), patch.object(registration, "_source", incomplete):
                with self.assertRaises(Conflict):
                    self.period_review(record)
                self.confirm_refused(record)

    def test_only_corrections_breaking_adopted_periods_remove_confirmation(self):
        for name, change in {
            "amount": {"lines": [_drug("A", amount="2", days=7, started_on=START, ended_on=END), self.line("B")],
                       "prep_groups": [], "mixes": []},
            "timing": {"lines": [dict(self.line(k), timings=["evening"]) for k in "AB"], "prep_groups": [], "mixes": []},
            "department": {"department": "合成別科"},
            "kind": {"prescription_kind": "temporary"},
        }.items():
            with self.subTest(name=name):
                self.setUp()
                record = self.create(self.body(confirm_periods=True))
                request = {**self.period_request(record), "values": change}
                preview = self.w.write("prescription.preview", request)
                self.assertTrue(preview["carryover_invalidated"])
                self.assertFalse(preview["period_confirmation_kept"])
                saved = self.w.write("prescription.update", {**request, "expected_digest": preview["digest"]})["record"]
                self.assertIsNone(saved["period_confirmed_at"])
                self.assertIsNone(saved["period_confirmed_by"])
                self.assertEqual([(row["started_on"], row["ended_on"]) for row in saved["lines"]], [(START, END)] * 2)
                self.confirm_refused(saved)
                self.assertEqual(prescriptions.prescription(self.db, self.old["prescription_id"])["version"],
                                 self.old["version"])

    def test_confirmation_survives_movement_memo_and_manual_entry(self):
        record = self.create(self.body(confirm_periods=True))
        moved = self.shifted(record, [self.line("B"), self.line("A")])
        self.assertEqual(moved["period_confirmed_at"], record["period_confirmed_at"])
        self.admission()
        memo = self.w.update(moved, note="合成メモ")
        self.assertEqual(memo["period_confirmed_at"], record["period_confirmed_at"])
        changed = self.w.update(memo, department="合成別科")
        self.assertEqual(changed["period_confirmed_at"], record["period_confirmed_at"])
        self.assertIsNotNone(self.period_review(changed))
        self.setUp()
        manual = self.create(self.w.request(self.values(), confirm_periods=True))
        changed = self.w.update(manual, department="合成別科")
        self.assertEqual(changed["period_confirmed_at"], manual["period_confirmed_at"])
        self.assertIsNone(self.period_review(changed))

    def check_correction(self, record, change, *, invalidated):
        request = {**self.period_request(record), "values": change}
        preview = self.w.write("prescription.preview", request)
        saved = self.w.write("prescription.update", {**request, "expected_digest": preview["digest"]})["record"]
        self.assertEqual(self.period_review(saved) is not None, invalidated)
        self.assertEqual(preview["carryover_invalidated"], invalidated)
        self.assertEqual(preview["period_confirmation_kept"], not invalidated)
        self.assertEqual(saved["period_confirmed_at"], None if invalidated else record["period_confirmed_at"])
        return saved

    def test_supplement_rp(self):
        for initial, updated, shared in (("ABC", "BCA", False), ("AB", "AB", True)):
            with self.subTest(initial=initial):
                self.setUp()

                def drug(key, rp, shared=shared):
                    row = self.line(key, rp)
                    if key == "A" or shared:
                        row["direction"]["supplements"] = [{"kind": "7", "text": "1回1錠"}]
                    return row

                previous = [dict(drug(k, i), days=6, started_on="2026-12-02", ended_on="2026-12-07")
                            for i, k in enumerate("AB", 1)]
                self.old = self.confirm(self.w.create("2026-12-02", previous))
                declared = self.declared(self.adopted(lines=(1,)))
                if not shared:
                    declared["period_origins"].append({"origin": "manual_retype_auto"})
                values = self.w.values(START, [drug(k, 1 if k == "A" else 2) for k in initial])
                record = self.create(self.w.request(values, confirm_periods=True, **declared))
                lines = [drug(k, 2 if k == "A" and not shared else 1) for k in updated]
                self.check_correction(record, {"lines": lines, "prep_groups": [], "mixes": []}, invalidated=shared)

    def test_first_paper(self):
        record = self.create(self.body(confirm_periods=True))
        paper = {"issued_on": START, "lines": [
            {"origin_key": f"1:{i}", "origin_position": i, "rp_no": 1, "drug_name": row["drug_name"],
             "drug_code": row["drug_code"], "code_system": row["code_system"], "usage": row["usage"],
             "days": 7, "amount": "1", "unit": "錠", "potency": "1"}
            for i, row in enumerate(record["lines"], 1)]}
        self.check_correction(record, {"paper_origin": paper}, invalidated=True)

    def test_clear_instructions(self):
        values = self.values(instructions=[_packing(1)])
        record = self.create(self.w.request(values, confirm_periods=True, **self.declared(self.adopted())))
        with patch.object(registration, "continuation_of", wraps=registration.continuation_of) as read:
            saved = self.check_correction(record, {"instructions": []}, invalidated=False)
        drafts = [call.args[1] for call in read.call_args_list if "current_version" in call.args[1]]
        self.assertTrue(drafts)
        self.assertFalse(saved.get("instructions"))
        for draft in drafts:
            self.assertFalse(draft.get("instructions"))

    def test_correction_digest_covers_the_confirmation_decision(self):
        record = self.create(self.body(confirm_periods=True))
        request = self.w.request({"department": "合成別科"}, editing=record)
        self.admission()
        before = self.counts()
        with self.assertRaises(InvalidFields) as caught:
            self.w.write("prescription.update", request)
        self.assertEqual(caught.exception.fields, ["expected_digest"])
        self.assertEqual(before, self.counts())

    def test_explicit_review_is_bound_to_actor_version_and_evidence(self):
        record = self.create(self.body(self.adopted(lines=(1,))))
        original = self.saved(record)
        changed = self.w.update(record, department="合成別科")
        self.confirm_refused(changed)
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        other = kit.staff(self.db, self.w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
        writes = self.db.total_changes
        review = self.period_review(changed)
        self.assertEqual(review["positions"], [1])
        self.assertEqual(review["reason"], "basis_changed")
        self.assertEqual(self.db.total_changes, writes)
        request = {**self.period_request(changed), "carryover_review_digest": review["digest"]}
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.period_review(changed, allowed=set())
        with self.assertRaisesRegex(ValueError, "pharmacist_required"):
            self.period_review(changed, actor=clerk)
        with self.assertRaises(ValueError):
            self.w.write("prescription.confirm-periods", request, actor=clerk)
        with self.assertRaises(Conflict):
            self.w.write("prescription.confirm-periods", request, actor=other)
        with self.assertRaises(Conflict):
            self.w.write("prescription.confirm-periods", {**request, "expected_version": record["version"]})
        self.assertEqual(self.db.total_changes, writes)
        self.admission()
        with self.assertRaises(Conflict):
            self.w.write("prescription.confirm-periods", request)
        reviewed = self.period_review(changed)
        request["carryover_review_digest"] = reviewed["digest"]
        done = self.w.write("prescription.confirm-periods", request)["record"]
        self.assertEqual(done["period_confirmed_by"], self.w.actor)
        self.assertEqual(done["version"], changed["version"] + 1)
        self.assertEqual(self.saved(done), original)
        audit = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.confirm-periods' "
                                "AND entity_id=?", (done["prescription_id"],)).fetchone()[0]
        self.assertEqual(json.loads(audit)["carryover_review"], reviewed)
        self.assertIsNone(self.period_review(done))
        self.assertEqual(self.w.update(done, department="合成別科2")["period_confirmed_at"], done["period_confirmed_at"])

    def test_effective_source_change_blocks_confirmation_even_without_another_prescription(self):
        import pharmacy_sources

        record = self.create(self.body())
        self.assertEqual(self.saved(record)["source_key"], f"source:{self.source_id()}")
        self.db.execute("BEGIN IMMEDIATE")
        into = pharmacy_sources.link_or_create_tx(self.db, "合成別医院", "合成内科")
        self.db.execute("COMMIT")
        self.w.write("source.merge", {"from": self.source_id(), "into": into, "note": "合成統合", "expected_version": 1})
        self.confirm_refused(record)
        self.assertEqual(self.period_review(record)["positions"], [1, 2])

    def test_old_audit_without_effective_key_still_checks_its_proofs(self):
        record = self.create(self.body())
        old = self.saved(record)
        del old["source_key"]
        with patch.object(registration, "_saved", return_value=old):
            self.assertIsNone(self.period_review(record))
            self.admission()
            self.confirm_refused(record)

    def test_copied_and_corrected_issue_dates_use_the_reviewed_edition(self):
        body = self.w.request(self.values(copied_from=self.old["prescription_id"]), **self.declared(self.adopted()),
                              expected_source_version=self.old["version"], expected_previous_key=f"source:{self.source_id()}",
                              confirm_periods=True)
        record = self.create(body)
        memo = self.w.update(record, note="合成メモ")
        self.assertEqual(memo["period_confirmed_at"], record["period_confirmed_at"])
        self.assertIsNone(self.w.update(memo, department="合成別科")["period_confirmed_at"])
        self.setUp()
        record = self.create(self.body(confirm_periods=True))
        edited = self.w.update(record, issued_on="2026-12-07")
        self.assertEqual(edited["period_confirmed_at"], record["period_confirmed_at"])
        self.assertIsNone(self.period_review(edited))

    def test_legacy_correction_cannot_keep_a_broken_confirmation(self):
        record = self.create(self.body(confirm_periods=True))
        request = {**self.period_request(record), "values": {"department": "合成別科"}}
        edited = self.w.write("prescription.update", request)["record"]
        self.assertIsNone(edited["period_confirmed_at"])
        self.confirm_refused(edited)
