"""合成の公開用DBで、患者別の状態表示と人が承認した一室の再確認を区別する。"""
from contextlib import closing
import json
import os
import sqlite3
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_requests as ops
import mcs_requests
import mcs_view
import mcs_view_args
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_unit as unit
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_status
import patient_brief
import patient_context_view

NOW = 1_800_000_000


class TestPatientFreshness(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("mcs_util.HOME", str(self.root)))
        self.path = self.root / "ledger.db"
        self.store = self.enterContext(closing(ledger.Ledger(str(self.path))))
        self.db = self.store.db
        self.inbox = self.root / "cmd"
        self.inbox.mkdir()
        self.enterContext(patch("mcs_util.load_config_checked", return_value={}))
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("patient_context_recheck._patient_lock", side_effect=lambda *a: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch("patient_context_refresh_state.local_llm.resolve", side_effect=AssertionError("no model")))
        with self.db:
            for pid in (1, 2):
                self.db.execute("INSERT INTO patients(project_id,project_type,karte_id,is_archived,patient_name) "
                                "VALUES(?,'medical',?,0,'合成氏名')", (pid, pid))
                self.db.execute("INSERT INTO messages(message_id,project_id,body_text,content_hash,body_state,first_seen) "
                                "VALUES(?,?,'合成本文',?,'full',?)", (pid, pid, "a" * 64, NOW - 60))
                self.artifact(pid, state.KIND, NOW - 300, {}, published=True)
                self.artifact(pid, state.KIND, NOW - 120, {}, published=False)
                self.artifact(pid, state.PROGRESS, NOW, {"quality_state": "held", "quality_hold_key": "test"})
        self.snapshot = ledger.publish_snapshot(str(self.path), str(self.root / "snapshots"))
        self.admin = {"staff_id": 8, "admin": True}
        self.audit = []
        self.handler = SimpleNamespace(
            server=SimpleNamespace(tailnet_host="synthetic", allowed=None, read_only=False,
                                   live_ledger=self.path, command_inbox=self.inbox),
            user=self.admin, _view=lambda: closing(mcs_view.View(self.snapshot)), _csrf_ok=lambda: True,
            _audit=lambda *a, **kw: self.audit.append((a, kw)) is None,
            _error=self.answer, _send=self.answer, _json=self.answer)
        with self.handler._view() as view:
            self.body = {"project_id": 1, "generation_id": view.meta["generation_id"]}

    def artifact(self, pid, kind, stamp, content, **meta):
        self.db.execute("INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) VALUES(?,?,?,'',?,?)",
                        (kind, pid, json.dumps(content), json.dumps({VERSION_KEY: CURRENT_VERSION, **meta}), stamp))

    def answer(self, code, value=None):
        self.result = code, value

    def approval(self):
        ops.context_recheck_preview(self.handler, self.body)
        code, data = self.result
        assert code == 200, data
        assert data["rows"] == 1 and data["other_patients"] == 0 and not list(self.inbox.iterdir())
        assert "合成" not in str((data, self.audit))
        return {key: data[key] for key in ("generation_id", "payload", "payload_hash")}

    def test_status_role_actually_excludes_unrelated_evidence_and_never_returns_text(self):
        evidence = {"project_id": 1, "items": [{"category": c, "text": "合成本文"} for c in ("allergies", "adl")],
                    "coverage": {"inference": {"status": "scan_pending"}}}
        args = mcs_view_args.build_parser("合成").parse_args(
            ["patient_context", "--project", "1", "--view", "status", "--role", "pharmacy"])
        with self.handler._view() as view, patch("patient_context_view.evidence", return_value=evidence):
            all_sections = view.read(args.kind, project=1, view=args.view)
            result = view.read(args.kind, project=1, view=args.view, role=args.role)
        assert len(all_sections["sections"]) == 2
        assert result["sections"] == [{"category": "allergies", "count": 1}]
        assert "合成" not in str(result)
        fresh = result["freshness"]
        assert (fresh["ingested"], fresh["analysis"], fresh["generated"], fresh["published"]) == (
            NOW - 60, "scan_pending", NOW - 120, NOW - 300)
        assert fresh["new_input"] and fresh["next_generation"] == {"state": "open", "at": None}
        with patch("patient_context_quota.next_generation", return_value={"state": "unknown", "at": None}):
            assert patient_context_status.freshness(self.db, 1, evidence, now=NOW)["next_generation"]["at"] is None
        with self.assertRaises(ValueError):
            patient_context_status.freshness(self.db, 2, evidence, now=NOW)

    def test_pause_does_not_promise_a_generation_or_an_unhold(self):
        with self.db:
            self.db.execute("INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) "
                            "VALUES('semantic_control',1,'paused','','{}',?)", (NOW,))
        ev = {"project_id": 1, "coverage": {"inference": {"status": "scan_pending"}}}
        assert patient_context_status.freshness(self.db, 1, ev, now=NOW)["next_generation"] == {"state": "paused", "at": None}

    def test_confirm_rechecks_staff_scope_generation_and_audit(self):
        command = self.approval()
        for owner, key, value, status in (
            (self.handler, "user", {"staff_id": 8, "admin": False}, 403),
            (self.handler, "user", {"staff_id": 9, "admin": True}, 400),
            (self.handler.server, "allowed", {1}, 403),
            (self.handler.server, "read_only", True, 403),
            (self.handler, "_csrf_ok", lambda: False, 403),
            (self.handler, "_audit", lambda *a, **kw: False, 503),
        ):
            with patch.object(owner, key, value):
                ops.context_recheck_confirm(self.handler, command)
                assert self.result[0] == status, self.result
        ops.context_recheck_confirm(self.handler, {**command, "generation_id": "older"})
        assert self.result == (409, "snapshot_changed")
        ops.confirm(self.handler, {k: command[k] for k in ("payload", "payload_hash")})
        assert self.result == (400, "invalid_command")
        assert not list(self.inbox.iterdir())

    def test_only_approved_room_released_and_same_command_is_idempotent(self):
        command = self.approval()
        other = self.db.execute("SELECT content FROM artifacts WHERE kind=? AND project_id=2", (state.PROGRESS,)).fetchone()[0]
        with self.db:
            self.artifact(2, state.KIND, NOW, {}, published=True)
        ops.context_recheck_confirm(self.handler, command)
        assert self.result[0] == 200, self.result
        [queued] = self.inbox.glob("*.json")
        payload = json.loads(queued.read_text())
        assert payload == command["payload"]
        receipt = mcs_requests.apply_command(self.store, payload, cfg={})
        assert receipt["outcome"] == "applied" and receipt["rows"] == 1, receipt
        fence = state._published_version(self.db, 1)
        mcs_requests.apply_command(self.store, payload, cfg={})
        assert state._published_version(self.db, 1) == fence
        assert self.db.execute("SELECT content FROM artifacts WHERE kind=? AND project_id=2", (state.PROGRESS,)).fetchone()[0] == other

    def test_admin_rechecks_failure_without_releasing_publication_wait_or_lost_access(self):
        def refresh():
            self.snapshot = ledger.publish_snapshot(str(self.path), str(self.root / "snapshots"))
            with self.handler._view() as view:
                self.body["generation_id"] = view.meta["generation_id"]

        with self.db:
            self.artifact(1, state.PROGRESS, NOW, {"failure": "patient_context_length_stop", "attempts": 1,
                          "retry_generation": state.RETRY_GENERATION, "checks": state._checks(),
                          "retry_model": "synthetic"})
        refresh()
        with patch.object(readiness.local_llm, "resolve", return_value=(None, "synthetic")):
            command = self.approval()
            assert self.result[1]["released"]["progress"]["failed"] == 1
            receipt = mcs_requests.apply_command(self.store, command["payload"], cfg={})
            assert receipt["outcome"] == "applied"
        refresh()
        ops.context_recheck_preview(self.handler, self.body)
        assert self.result == (409, "nothing_to_release")
        with self.db:
            self.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=1")
        refresh()
        ops.context_recheck_preview(self.handler, self.body)
        assert self.result == (409, "patient_out_of_scope")
        assert state._out_of_scope({"scope": {"fetch_state": "forbidden"}})
        assert not list(self.inbox.iterdir())

    def test_recorded_extraction_is_reusable_until_a_room_is_unlinked_and_linked_again(self):
        def current():
            return sources._snapshot(self.db, 1, {}, hydrate=False, route={"contract": state._contract(), "provider": None})

        (self.root / "data").mkdir()
        hc = self.enterContext(closing(sqlite3.connect(self.root / "data" / "homecare.db")))
        hc.executescript("""
            CREATE TABLE patient_mcs_links(link_id INTEGER PRIMARY KEY, project_id, patient_id, action);
            INSERT INTO patient_mcs_links VALUES(1,1,8,'link');
        """)
        command = self.approval()
        old = current()
        reader = self.enterContext(self.handler._view())
        loads = self.enterContext(patch.object(patient_context_view, "_evidence", return_value={"project_id": 1}))
        held = dict(patient_context_view.evidence(reader.db, 1, cfg={}))
        patient_context_view.evidence(reader.db, 1, cfg={})
        assert loads.call_count == 1
        # Test the restoration boundary, substituting a previously verified extraction signature.
        verified = {1: "b" * 64}
        original = sources._snapshot(self.db, 1, {}, hydrate=False, route=old["route"], recorded=verified)
        meta = {"published": True, "source_sig": original["source_sig"]}
        self.enterContext(patch.object(readiness.context_artifacts, "provenance", return_value={"backend": "local"}))
        self.enterContext(patch.object(sources, "_recorded_source_sigs", return_value=verified))

        def restored():
            return readiness._recorded_publication_snapshot(self.db, 1, {}, meta, current())

        assert restored()["source_sig"] == original["source_sig"]
        hc.executescript("INSERT INTO patient_mcs_links VALUES(2,2,9,'link')")
        assert current()["source_sig"] == old["source_sig"]
        def relink_after_last_write(work):
            self.artifact(1, state.KIND, NOW, {}, published=True)
            hc.executescript("""
                INSERT INTO patient_mcs_links VALUES(3,1,8,'unlink');
                INSERT INTO patient_mcs_links VALUES(4,1,8,'link');
            """)

        with patch.multiple(save, _recheck_guards=lambda _: None, _recheck_provider=lambda _: None,
                            _recheck_inputs=lambda _: None, _record_replacements=lambda _: None,
                            _save_records=lambda _: None, _save_accounting=relink_after_last_write):
            before = state._published_version(self.db, 1)
            work = SimpleNamespace(ledger=self.store, pid=1, admit=lambda: True, snapshot=old, stats={})
            assert save._save_unit(work, os.open(os.devnull, os.O_RDONLY)) == {"status": "source_changed", "done": 0}
            assert state._published_version(self.db, 1) == before
        new = current()
        patient_context_view.evidence(reader.db, 1, cfg={})
        assert loads.call_count == 2
        with self.assertRaisesRegex(ValueError, "patient_context_read_changed"):
            patient_context_view.state_items(reader.db, held)
        assert new["scan_source_sig"] == old["scan_source_sig"]
        assert new["source_sig"] != old["source_sig"] and restored() is None
        self.assertFalse(self.worker_current(old, new))
        self.assertTrue(self.worker_current(new, new))
        receipt = mcs_requests.apply_command(self.store, command["payload"], cfg={})
        assert (receipt["outcome"], receipt["error"]) == ("rejected", "preview_changed")

    def generation_plan(self, pid):
        return {"publication_fence": state._publication_fence(state._overview_rows(self.db, pid))}

    def worker_current(self, snapshot, current):
        work = SimpleNamespace(ledger=self.store, pid=1, cfg={}, lane="A", snapshot=snapshot, source_keys=None,
                               deadline=time.monotonic() + 30, complete=None, selected_source=None, cloud_input=None,
                               frozen_scan_sig=state._scan_sig(self.db, 1), frozen_ver=state._published_version(self.db, 1),
                               generation_plan=self.generation_plan(1), generation_claim=None,
                               admit=lambda: True, answer_stale=lambda latest: True)
        with patch.object(sources, "_snapshot", return_value=current), patch.object(readiness, "_inference_ready", return_value=True):
            return unit._Unit.current(work)

    def test_changed_link_while_releasing_rolls_back_the_approved_row(self):
        command = self.approval()
        before = state._published_version(self.db, 1)
        with patch("patient_context_room_links.revision", side_effect=[None, "another"]):
            receipt = mcs_requests.apply_command(self.store, command["payload"], cfg={})
        assert (receipt["outcome"], receipt["error"]) == ("rejected", "preview_changed")
        assert state._published_version(self.db, 1) == before

    def test_observed_states_do_not_depend_on_the_arrival_of_newer_posts(self):
        # Discontinued access, waiting for publication, a failure and a restarted scan are separate states.
        with self.db:
            self.db.execute("UPDATE artifacts SET created_at=? WHERE project_id=1 AND kind=? AND created_at=?",
                            (NOW, state.KIND, NOW - 120))
        for status in ("out_of_scope", "summary_pending", "failed", "scan_pending"):
            ev = {"project_id": 1, "coverage": {"inference": {"status": status}}}
            if status == "summary_pending":
                ev["coverage"]["inference"]["summary"] = {"current": True, "published": False}
            fresh = patient_context_status.freshness(self.db, 1, ev, now=NOW)
            assert fresh["analysis"] == status
            if status == "summary_pending":
                assert fresh["publication"] == "unpublished"
            if status == "out_of_scope":
                assert fresh["next_generation"] == {"state": "stopped", "at": None}
                assert not fresh["records_known"] and fresh["published"] is None
                panel = patient_brief.section(self.db, 1, "states", cfg={}, now=NOW, evidence=ev)
                assert not panel["states"] and not panel["items"] and "閲覧範囲" in panel["empty"]
            else:
                assert fresh["new_input"] is False
                assert fresh["generated"] == NOW and fresh["published"] == NOW - 300
            with patch.object(self.handler, "user", {"staff_id": 8, "admin": False}):
                ops.context_recheck_preview(self.handler, self.body)
                assert self.result[0] == 403
        assert not list(self.inbox.iterdir())

    def test_save_after_an_edit_rejects_only_the_stale_room_until_reselected(self):
        def snapshot(pid):
            return sources._snapshot(self.db, pid, {}, hydrate=False, route={"contract": state._contract(), "provider": None})

        def select(pid):
            return SimpleNamespace(ledger=self.store, pid=pid, snapshot=snapshot(pid), source_keys=None,
                                   cfg={}, write_proof=None, deadline=time.monotonic() + 30, complete=None,
                                   lane="A", result={}, fresh=None, scans_now="", selected_source=None,
                                   generation_plan=self.generation_plan(pid), generation_claim=None,
                                   frozen_scan_sig="", frozen_ver=state._published_version(self.db, pid),
                                   rescan=False, provider=None)

        def check(work):
            # Isolate the existing save fence from scheduling. Re-read the real input signature.
            verified = ("verified", snapshot(work.pid), {"scan_sig": ""})
            with patch("patient_context_refresh_readiness._readiness_for_write", return_value=verified):
                self.db.execute("BEGIN")
                try:
                    return save._recheck_inputs(work)
                finally:
                    self.db.rollback()

        old, other = select(1), select(2)
        with self.db:
            self.db.execute("UPDATE messages SET content_hash='edited',body_text='訂正済み' WHERE project_id=1")
        assert check(other) is None
        with self.db:
            self.artifact(2, state.KIND, NOW, {}, published=True)
        assert check(old) == {"status": "source_changed", "done": 0}
        assert state._published_version(self.db, 1) == old.frozen_ver
        resumed = select(1)
        assert check(resumed) is None
        with self.db:
            self.artifact(1, state.KIND, NOW, {}, published=True)
        assert check(resumed) == {"status": "source_changed", "done": 0}
        assert check(old) == {"status": "source_changed", "done": 0}

    def test_changed_approval_does_not_follow_relink_edit_or_new_publication(self):
        for n, update in enumerate((
                "UPDATE patients SET karte_id=7 WHERE project_id=1",
                "UPDATE messages SET body_text='訂正済み',content_hash='edited' WHERE project_id=1",
                "UPDATE messages SET body_state='deleted' WHERE project_id=1",
                "UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1",
                "INSERT INTO artifacts(project_id,kind,content,model,meta,created_at) VALUES(1,'semantic_control','paused','','{}',1)",
                None)):
            command = self.approval()
            with self.db:
                if update:
                    self.db.execute(update)
                else:
                    self.artifact(1, state.KIND, NOW, {}, published=True)
            fence = state._published_version(self.db, 1)
            receipt = mcs_requests.apply_command(self.store, command["payload"], cfg={})
            assert (receipt["outcome"], receipt["error"]) == ("rejected", (
                "preview_changed", "preview_changed", "preview_changed", "patient_out_of_scope", "patient_paused",
                "preview_changed")[n]), receipt
            assert state._published_version(self.db, 1) == fence
            with self.db:
                self.db.execute("UPDATE patients SET karte_id=1,fetch_reason=NULL WHERE project_id=1")
                self.db.execute("UPDATE messages SET body_text='合成本文',content_hash=?,body_state='full' WHERE project_id=1", ("a" * 64,))
                self.db.execute("DELETE FROM artifacts WHERE kind='semantic_control' AND project_id=1")
