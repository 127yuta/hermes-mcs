"""中断をはさんだ根拠照合の利用者・版・権限と保存しない契約。合成の一時DBのみ。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
import homecare_testkit as kit
import local_chat_pharmacy_read
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_evidence_resume as resume
import pharmacy_sources
from homecare_store import transaction
from techo_testkit import oral_rp
from test_pharmacy_dispensing_ordered_pairs import _pairs
from test_pharmacy_medication_changes import _drug, _world
from test_pharmacy_residual_dispensing import ResidualDispensing, _drug as residual_drug


class ResumeTest(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.now = 1000
        self.store = resume.Store(clock=lambda: self.now)
        self.enterContext(patch.object(resume, "STORE", self.store))
        self.enterContext(patch.object(self.store, "_arm"))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.rx = self.w.create("2026-01-05", [_drug("A", started_on="2026-01-05"), _drug("B", 2)])
        self.base = dict(patient_id=self.w.pid, id=self.rx["prescription_id"], expected_version=self.rx["version"])
        self.session = dict(staff_id=self.w.actor, resident=True, auth_method="session", session_tag="signed-in-A")

    def send(self, action, *, ctx=None, allowed=None, **params):
        before = self.db.total_changes
        try:
            return homecare_api.write(self.db, "pharmacy/prescription.recheck",
                                      {**self.base, "action": action, **params}, registry=kit.REGISTRY,
                                      allowed=allowed, actor_context=self.session if ctx is None else ctx)
        finally:
            self.assertEqual(self.db.total_changes, before)

    def prepare(self):
        reply = self.send("prepare")
        self.assertEqual(set(reply), {"status", "revision", "positions"})
        self.assertEqual(reply["status"], "prepared")
        return reply["revision"]

    def capture(self, *sources):
        reply = self.send("capture", expected_revision=self.prepare(),
                          targets=[dict(position=1, sources=list(sources) or ["counts"])])
        self.assertEqual(set(reply), {"status", "recheck_id"})
        self.assertEqual(reply["status"], "captured")
        return reply["recheck_id"]

    def closed(self, reply):
        self.assertEqual(reply, resume.snapshot.compare(None, None))

    def count(self):
        values = dict(patient_id=self.w.pid, drug_name="合成薬A", quantity=7, unit="錠", reuse=True)
        return self.w.write("residual.save", {"values": values})["record"]

    def test_basis_and_target_only(self):
        count = self.count()
        key = self.capture("counts")
        other = self.capture("prescriptions")
        self.assertEqual(self.send("compare", recheck_id=key)["status"], "unchanged")
        self.w.write("residual.save", dict(values={"quantity": 4}, item_key=count["item_key"],
                                           expected_version=count["version"]))
        result = self.send("compare", recheck_id=key)
        self.assertEqual(set(result["targets"]), {1})
        self.assertEqual(result["targets"][1]["invalidated_axes"], ["current_quantity"])
        self.assertIn("quantity_changed", result["targets"][1]["axes"]["current_quantity"]["reasons"])
        self.assertEqual(self.send("compare", recheck_id=other)["status"], "unchanged")
        raw = json.dumps(result, ensure_ascii=False)
        for value in ("evidence_refs", "合成薬", "signed-in-A", key, "2026-01-05", "staff_id"):
            self.assertNotIn(value, raw)

    def test_count_changed_after_display_before_adoption(self):
        count = self.count()
        shown = self.prepare()
        self.w.write("residual.save", dict(values={"quantity": 4}, item_key=count["item_key"],
                                           expected_version=count["version"]))
        self.closed(self.send("capture", expected_revision=shown, targets=[dict(position=1, sources=["counts"])]))
        self.assertFalse(self.store._entries)
        key = self.capture()
        self.assertEqual(self.send("compare", recheck_id=key)["status"], "unchanged")

    def test_sparse_positions_in_original_line_order_only_on_valid_prepare(self):
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=7 WHERE prescription_id=? AND position=2",
                        (self.base["id"],))
        result = self.send("prepare")
        self.assertEqual(result["positions"], [1, 7])
        self.closed(self.send("prepare", expected_version=self.base["expected_version"] + 1))
        self.closed(self.send("prepare", patient_id=self.w.pid + 1))
        self.closed(self.send("prepare", ctx=dict(self.session, auth_method="none")))
        fields = dict(expected_revision=result["revision"])
        self.closed(self.send("capture", targets=[dict(position=2, sources=["counts"])], **fields))
        reply = self.send("capture", targets=[dict(position=7, sources=["counts"])], **fields)
        self.assertEqual(set(self.send("compare", recheck_id=reply["recheck_id"])["targets"]), {7})

    def test_propagation_to_unselected_peer_only_in_shared_rp(self):
        rx = self.w.create("2026-01-12", [_drug("A"), _drug("B"), _drug("C", 2)])
        self.base.update(id=rx["prescription_id"], expected_version=rx["version"])
        key = self.capture()
        self.count()
        result = self.send("compare", recheck_id=key)
        self.assertEqual(set(result["targets"]), {1, 2})
        self.assertEqual(result["targets"][2]["axes"]["current_quantity"]["propagated_from"], [1])

    def test_change_during_absence_and_no_fetch_on_foreign_owner(self):
        key = self.capture()
        self.count()
        with patch.object(resume.snapshot, "read", side_effect=AssertionError):
            for change in ({"staff_id": self.w.actor + 1}, {"session_tag": "signed-in-B"},
                           {"auth_method": "none"}, {"session_tag": None}):
                self.closed(self.send("compare", ctx={**self.session, **change}, recheck_id=key))
            for change in ({"actor": True}, {"patient_id": self.w.pid + 1}, {"id": self.base["id"] + 1},
                           {"expected_version": self.base["expected_version"] + 1}):
                self.closed(self.send("compare", recheck_id=key, **change))
        self.assertEqual(self.send("compare", recheck_id=key)["status"], "changed")
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.send("compare", recheck_id=key, allowed=set())
        self.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (self.w.actor,))
        self.closed(self.send("compare", recheck_id=key))

    def test_source_merge_and_undo_close_the_old_comparison_on_the_same_prescription_version(self):
        source = self.rx["source_id"]
        with transaction(self.db):
            partner = pharmacy_sources.link_or_create_tx(self.db, "合成統合先", "合成内科")
        self.assertNotEqual(source, partner)

        def verify(new_source, old_key=None):
            self.assertEqual(pharmacy_sources.key_of(self.db, self.rx), new_source)
            current, = self.w.read(id=self.base["id"])["items"]
            self.assertEqual((current["prescription_id"], current["version"]), (self.base["id"], self.base["expected_version"]))
            if old_key is not None:
                self.assertEqual(self.send("compare", recheck_id=old_key), dict(
                    status="uncomparable", comparable=False, revision_changed=None, boundary_reasons=["fetch_failed"],
                    targets={}, groups={}, shared_rps={}))
            key = self.capture("prescriptions")
            self.assertEqual(self.send("compare", recheck_id=key)["status"], "unchanged")
            return key

        before = verify(source)
        merged = self.w.write("source.merge", {"from": source, "into": partner, "note": "合成統合",
                                                "expected_version": 1})["record"]
        during = verify(partner, before)
        self.w.write("source.unmerge", {"id": source, "note": "合成統合解除", "expected_version": merged["version"]})
        verify(source, during)

    def test_logout_discard_expire_and_late_reply(self):
        key = self.capture()
        self.send("discard", recheck_id=key, ctx=dict(self.session, session_tag="signed-in-B"))
        self.assertEqual(self.send("compare", recheck_id=key)["status"], "unchanged")
        self.assertEqual(self.send("discard", recheck_id=key), {"status": "discarded"})
        self.closed(self.send("compare", recheck_id=key))
        key = self.capture()
        self.now += 1800
        self.closed(self.send("compare", recheck_id=key))
        key = self.capture()
        read = resume.snapshot.read

        def leave(*args, **kwargs):
            local_chat_pharmacy_read.signed_out(self.w.actor)
            return read(*args, **kwargs)

        revision = self.prepare()
        with patch.object(resume.snapshot, "read", side_effect=leave):
            self.closed(self.send("compare", recheck_id=key))
            self.closed(self.send("capture", expected_revision=revision, targets=[dict(position=1, sources=["counts"])]))
        self.closed(self.send("compare", recheck_id=key))
        self.assertFalse(self.store._entries or self.store._pending)

    def test_limit_discards_only_the_earliest_capture(self):
        keys = [self.capture() for _ in range(5)]
        self.closed(self.send("compare", recheck_id=keys[0]))
        self.assertEqual(self.send("compare", recheck_id=keys[1])["status"], "unchanged")
        self.assertEqual(len(self.store._entries), 4)

    def test_batched_selected_positions_and_stale_capture(self):
        targets = [dict(position=n, sources=["counts", "inquiries"]) for n in (1, 2)]
        revision = self.prepare()
        self.closed(self.send("capture", targets=targets, expected_revision=revision, expected_version=self.rx["version"] + 1))
        self.closed(self.send("capture", expected_revision=revision, targets=[*targets, dict(position=42, sources=["counts"])]))
        with patch.object(resume.snapshot, "read", wraps=resume.snapshot.read) as read:
            capture = self.send("capture", targets=targets, expected_revision=revision)
            result = self.send("compare", recheck_id=capture["recheck_id"])
            self.assertEqual(set(result["targets"]), {1, 2})
            self.assertEqual(read.call_count, 2)
        self.assertEqual(len(self.store._entries), 1)

    def test_one_and_sixty_adopted_lines_use_the_same_number_of_database_reads(self):
        def measured(action, **values):
            reads = 0

            def trace(statement):
                nonlocal reads
                if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                    reads += 1

            self.db.set_trace_callback(trace)
            try:
                reply = self.send(action, **values)
            finally:
                self.db.set_trace_callback(None)
            self.assertGreater(reads, 0)
            return reply, reads

        # 同一患者の処方数は変えず、各処方で採用する薬の数だけを変える。
        courses = []
        for size in (1, 60):
            drugs = [_drug(chr(65 + n), n + 1) for n in range(size)]
            courses.append(self.w.create("2026-01-08", drugs, institution=f"合成医院{size}"))
        counts = []
        for rx in courses:
            self.base.update(id=rx["prescription_id"], expected_version=rx["version"])
            targets = [dict(position=n, sources=["counts", "inquiries", "prescriptions"])
                       for n in range(1, len(rx["lines"]) + 1)]
            captured, before = measured("capture", targets=targets, expected_revision=self.prepare())
            self.assertEqual(captured["status"], "captured")
            result, after = measured("compare", recheck_id=captured["recheck_id"])
            self.assertEqual(result["status"], "unchanged")
            self.assertEqual(set(result["targets"]), {t["position"] for t in targets})
            counts.append((before, after))
        self.assertEqual(counts[0], counts[1])

    def test_no_client_snapshot_or_unadopted_source(self):
        target = dict(position=1, sources=["counts"])
        cases = [dict(targets=items) for items in ([], [target] * 2, [dict(target, position=True)],
                 [dict(target, sources=[])], [dict(target, sources=["counts", "counts"])],
                 [dict(target, sources=["unknown"])], [dict(target, raw="synthetic")])]
        cases.extend(dict(targets=[target], **change) for change in
                     ({"values": {}}, {"session_tag": "x"}, {"patient_id": True}, {"id": 0},
                      {"expected_version": "1"}, {"request_key": "sample"}, {"recheck_id": "unknown"}))
        revision = self.prepare()
        with patch.object(resume.snapshot, "read", side_effect=AssertionError):
            with self.assertRaises(InvalidFields):
                self.send("capture", targets=[target])
            for params in cases:
                with self.subTest(fields=list(params)), self.assertRaises(InvalidFields):
                    self.send("capture", expected_revision=revision, **params)
            with self.assertRaises(InvalidFields):
                self.send("compare", recheck_id=[])
        self.assertFalse(self.store._entries)

    def test_unmatched_dispensing_rows_allow_prepare_capture_and_scoped_invalidation(self):
        fixture = ResidualDispensing()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        pid = fixture.issue(residual_drug(), residual_drug(2, rp=2))
        fixture.db.execute("UPDATE pharmacy_prescription_lines SET position=5 WHERE prescription_id=? AND position=2",
                           (pid,))
        pairs = [*_pairs(1), {"source_position": 2, "unmatched_reason": "added"},
                 {"prescription_position": 5, "unmatched_reason": "missing"}]
        source = fixture.link(pid, lines=oral_rp(1) + oral_rp(2), pairs=pairs)
        base = dict(patient_id=fixture.patient, id=pid, expected_version=1)
        session = dict(staff_id=fixture.actor, resident=True, auth_method="session", session_tag="signed-in-dispensing")
        with (patch.object(self, "db", fixture.db), patch.object(self, "base", base),
              patch.object(self, "session", session)):
            prepared = self.send("prepare", allowed={11})
            self.assertEqual(prepared["status"], "prepared")
            self.assertEqual(prepared["positions"], [1, 5])
            capture = self.send("capture", expected_revision=prepared["revision"], allowed={11},
                                targets=[dict(position=1, sources=["changes"])])
            self.assertEqual(capture["status"], "captured")
            self.assertEqual(self.send("compare", recheck_id=capture["recheck_id"], allowed={11})["status"], "unchanged")

            with transaction(fixture.db):
                lifecycle.change_tx(fixture.db, kit.REGISTRY, fixture.patient, source,
                                    **fixture.access, expected_patient_version=1, expected_version=2,
                                    action="void", reason="duplicate")
            result = self.send("compare", recheck_id=capture["recheck_id"], allowed={11})
            self.assertEqual(set(result["targets"]), {1})
            self.assertEqual(result["targets"][1]["invalidated_axes"], ["current_quantity"])
            self.assertNotIn("evidence_refs", json.dumps(result))
