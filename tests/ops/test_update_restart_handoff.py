"""A crash after the terminal save must only replay the missing standalone restart."""
from contextvars import Context
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from mcs_standalone import service
from ops_testkit import _load
import cloud_policy
import install_options
import update_apply
import update_preflight
import update_execution
import update_journal
import update_lifecycle_context
import update_recovery
import update_services
import settings_migration_receipt as receipts


OLD, NEW, HOST = "a" * 40, "b" * 40, "c" * 32


class RestartHandoff(unittest.TestCase):
    def setUp(self):
        # The host resolves its root. Use the same directory spelling for the recovery tool on macOS.
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve(strict=True)
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), MCS_ROOT=str(self.root)))
        self.tool = _load()
        core = self.tool.mcs_recovery_core
        self.path = core.STATE_PATH
        self.marker = Path(core.MARKER_PATH)
        self.report = Path(core.REPORT_PATH)
        self.data = Path(core.DATA)
        self.data.mkdir(exist_ok=True)
        self.head = NEW
        self.cfg = {"runtime_mode": "standalone"}
        (self.root / "config.json").write_text(json.dumps(self.cfg))
        self.manual = service.restart_request_path(self.root)
        self.automatic = service.restart_request_path(self.root, HOST)
        self.heartbeat()
        self.enterContext(patch.multiple(core, _head=lambda: self.head, _clean_stale_git_locks=lambda: []))
        self.enterContext(patch.multiple(self.tool.mcs_recovery_services, _notify=lambda *a: None,
                                         _start_care_board=lambda: None))
        self.enterContext(patch.multiple(update_lifecycle_context, DATA=core.DATA, HOME=core.HOME, STATE_PATH=self.path,
                                         UPDATE_LOCK=core.UPDATE_LOCK, RUN_LOCK=core.RUN_LOCK,
                                         MARKER_PATH=core.MARKER_PATH, REPORT_PATH=core.REPORT_PATH))
        self.enterContext(patch.multiple(update_services, DATA=core.DATA, MARKER_PATH=core.MARKER_PATH,
                                         _enqueue_notice=lambda *a, **kw: True))
        self.enterContext(patch.object(update_execution, "STATE_PATH", self.path))
        self.enterContext(patch.object(update_apply, "STATE_PATH", self.path))
        self.enterContext(patch.object(update_apply.mcs_util, "load_config", lambda: self.cfg))
        self.enterContext(patch.object(update_apply.local_backup, "prune_preupdate_backups", lambda: None))
        self.enterContext(patch.multiple(update_recovery, STATE_PATH=self.path, REPO=str(self.root),
                                        MARKER_PATH=core.MARKER_PATH, _provider_rollback_preflight=lambda ref: None,
                                        _migrate_log_tail=lambda: None, _head_sha=lambda: self.head,
                                        _clean_stale_git_locks=lambda: [],
                                        start_care_board=lambda: [], _remove_marker=lambda: None,
                                        _last_report=lambda: {}, _report=lambda *a, **kw: None,
                                        _enqueue_notice=lambda *a, **kw: True, _rotate_homecare_copies=lambda: None))
        entry = {"sha": NEW, "prev_sha": OLD, "tag": "v1.5.2", "command_id": "C1", "at": time.time() - 60}
        self.save({**update_journal.default_state(), "applied": [entry], "stages": [{"stage": "done"}]})

    def heartbeat(self, **changes):
        path = self.data / service.STATUS_FILE
        status = {"pid": os.getpid(), "generation": HOST, "children": {}, "updated_at": time.time(),
                  "restarting": False, "update_in_progress": False, "update_marker": None, "restart_reservation": None}
        path.write_text(json.dumps({**status, **changes}))
        path.chmod(0o600)

    def save(self, state):
        update_journal.save_state(self.path, state)

    def load(self):
        return update_journal.load_state(self.path)

    def apply(self):
        run = update_apply._ApplyRun("v1.5.2", NEW, "C1", OLD, False, (),
                                     candidate_sha=None, confirm_human=False, reason=None)
        run.cfg = self.cfg
        return run._record_success()

    def interrupt_apply(self):
        with patch.object(update_apply, "restart_services", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.apply()
        state = self.load()
        self.assertEqual(state["executed"]["C1"]["result"], "applied")
        self.assertEqual(state["standalone_restart"]["generation"], HOST)
        self.assertEqual(state["stages"], [])  # older tools must see no unfinished apply
        self.assertIsNone(state["applying"])
        return state

    def assert_resumed(self, pending):
        self.assertIn("standalone_restart", pending)
        self.assertEqual(self.load(), {k: v for k, v in pending.items() if k != "standalone_restart"})

    @staticmethod
    def interrupt_terminal_save():
        save = update_journal.save_state

        def save_then_interrupt(path, state):
            save(path, state)
            if "standalone_restart" in state:
                raise KeyboardInterrupt

        return patch.object(update_journal, "save_state", save_then_interrupt)

    def begin_completion(self, done):
        started = {**update_journal.default_state(), "applying": done["applied"][-1]}
        upd = self.enterContext((self.data / "update.lock").open("a+b"))
        run = self.enterContext((self.data / "run.lock").open("a+b"))
        hold = receipts.CompletionReceipt(
            self.data, update_journal.completion_digest(started), upd.fileno(), run.fileno())
        self.addCleanup(hold.close)
        hold.begin()
        return hold

    def test_notice_handoff_requires_a_matching_parent_and_child(self):
        # Simulate a separate Python interpreter with the launcher's environment only.
        done = self.load()
        hold = self.begin_completion(done)
        hold.accept_notice()
        self.assertFalse(hold.notice_due)  # old child
        with patch.dict(os.environ):
            os.environ.pop(receipts.NOTICE_ENV, None)
            self.assertFalse(receipts.defer_applied_notice(self.data, done, 0))  # old parent
        with patch.object(update_execution.subprocess, "Popen") as launch, patch.object(
                update_execution, "_migrate_log_tail"):
            launch.return_value.communicate.return_value = ("", "")
            launch.return_value.returncode = 0
            token = receipts.NOTICE_OPERATION.set(hold.operation)
            try:
                update_execution._run_post_merge(NEW, run_lock_fd=None)
            finally:
                receipts.NOTICE_OPERATION.reset(token)
        env = launch.call_args.kwargs["env"]
        self.assertEqual(env[receipts.NOTICE_ENV], hold.operation)
        with patch.dict(os.environ, env, clear=True):
            foreign = {**done, "applied": [{**done["applied"][-1], "command_id": "other"}]}
            with self.assertRaises(ValueError):
                Context().run(receipts.defer_applied_notice, self.data, foreign, 0)
            hold.check()
            self.assertTrue(Context().run(receipts.defer_applied_notice, self.data, done, 0))
        hold.accept_notice()
        self.assertTrue(hold.notice_due)
        hold.finish()

    def test_interrupted_notice_handoff_cannot_clear_the_hold(self):
        done = self.load()
        hold = self.begin_completion(done)
        write = os.pwrite
        with patch.dict(os.environ, {receipts.NOTICE_ENV: hold.operation}), patch.object(
                os, "pwrite", lambda fd, value, pos: write(fd, value[:3], pos)), self.assertRaises(OSError):
            receipts.defer_applied_notice(self.data, done, 0)
        with self.assertRaises(ValueError):
            hold.accept_notice()
        self.assertFalse(hold.notice_due)
        self.assertTrue(receipts.completion_pending(self.data))

    def check_final_publication(self, fault):
        run = update_apply._ApplyRun("v1.5.2", NEW, "C1", OLD, False, (),
                                     candidate_sha=None, confirm_human=False, reason=None)
        run.cfg = self.cfg
        done = self.load()
        run.state = {**update_journal.default_state(), "applying": done["applied"][-1]}

        def complete():
            run.upd_fd = update_lifecycle_context.acquire_update_lock()
            run.run_fd = update_lifecycle_context._acquire_run_lock_wait(tries=1)
            run.completion = receipts.CompletionReceipt(
                self.data, update_journal.completion_digest(run.state), run.upd_fd, run.run_fd)
            run.completion.begin()
            run.completion.notice_due = fault != "legacy"
            run.attempt.post_merge_started = run.attempt.child_completed = True
            return run._record_success()

        save = update_journal.save_state

        def publish(path, state):
            if "standalone_restart" in state:
                return save(path, state)
            if fault == "published":
                save(path, state)
            else:
                Path(path).unlink()
            if fault != "silent":
                raise OSError("synthetic final publication failure")

        run._lock_update = complete
        if fault in ("retry", "legacy"):
            with (patch.object(service, "request_restart", side_effect=OSError),
                  patch.object(update_apply, "_announce_applied") as announce,
                  patch.object(update_services, "_enqueue_notice") as problem):
                self.assertEqual(run._run_steps(), 1)
                self.assertFalse(receipts.completion_pending(self.data))
                self.assertEqual(problem.call_args.kwargs["notice_code"], "standalone_restart_failed")
                self.assertIn("standalone_restart", self.load())
                self.assertEqual(announce.call_count, int(fault == "retry"))
                self.assertEqual(self.tool.recover(), 0)
                self.assertEqual(update_recovery.recover_interrupted(), 0)
                self.assertNotIn("standalone_restart", self.load())
                self.assertEqual(announce.call_count, int(fault == "retry"))
                problem.assert_called_once()
            return
        with patch.object(update_journal, "save_state", publish), patch.object(
                update_apply, "restart_services", return_value=True) as dispatch, patch.object(
                update_apply, "_announce_applied") as announce:
            self.assertEqual(run._run_steps(), 1)
            dispatch.assert_called_once()
            announce.assert_not_called()
        self.assertTrue(receipts.completion_pending(self.data))
        self.assertEqual(update_recovery.recover_interrupted(), 2)
        self.assertEqual(self.tool.recover(), 2)
        self.assertEqual(Path(self.path).exists(), fault == "published")
        self.assertFalse(self.automatic.exists())

    def test_only_parent_with_deferred_notice_announces_apply_on_saved_retry(self):
        self.check_final_publication("retry")

    def test_restart_retry_never_guesses_an_older_child_owes_a_notice(self):
        self.check_final_publication("legacy")

    def test_final_restart_save_lost_history(self):
        self.check_final_publication("lost")

    def test_final_restart_save_uncertain_after_publication(self):
        self.check_final_publication("published")

    def test_final_restart_save_must_be_read_back(self):
        self.check_final_publication("silent")

    def check_done_save(self, watchdog, failed_save, phase="done"):
        if phase != "done":
            state = self.load()
            if phase == "rollback":
                self.head = OLD
                state["executed"]["C1"] = {"result": "applied", "at": 1}
                active = dict(rollback=True, tag="rollback:v1.5.2", sha=OLD, prev_sha=NEW, command_id="C2",
                              at=time.time() - 30, schema_bump=False)
            else:
                active = dict(state["applied"].pop(), homecare_backup=None)
            state.update(applying=active, stages=[{"stage": "rollback" if phase == "rollback" else "merge"}])
            if phase == "apply" and failed_save in ("same", "settings", "invalid", "legacy"):
                config = self.root / "config.json"
                legacy = self.data / "install_options.json"
                self.enterContext(patch.object(update_preflight, "DATA", str(self.data)))
                self.enterContext(patch.object(update_preflight.mcs_util, "CONF_PATH", str(config)))
                self.cfg["install_args"] = ["--no-llm"]
                config.write_text(json.dumps(self.cfg))
                legacy.write_text(json.dumps({"v": 1, "install_args": ["--no-llm"]}))
                active["install_options_base"] = install_options.inspect(config, legacy)
                if failed_save == "invalid":
                    active["install_options_base"] = None
                if failed_save == "legacy":
                    legacy.write_text(legacy.read_text() + " ")
            if failed_save == "spent":
                state["executed"][active["command_id"]] = {"result": "cancelled", "at": 1}
            self.save(state)
        self.marker.write_text("synthetic")
        self.marker.chmod(0o600)
        events = []
        save = update_journal.save_state

        def publish(*args):
            self.assertTrue(receipts.completion_pending(self.data))
            events.append("save")
            if events.count("save") == failed_save:
                Path(self.path).unlink()
            else:
                save(self.path, args[-1])

        def notice(*args, **kwargs):
            self.assertFalse(receipts.completion_pending(self.data))
            events.append("notice")

        def drain(*args, **kwargs):
            if failed_save == "settings":
                config.write_text(json.dumps({**self.cfg, "install_args": ["--no-brew"]}))
            if failed_save == "changed":
                current = self.load()
                current["executed"][active["command_id"]] = {"result": "cancelled", "at": 1}
                save(self.path, current)
            return []

        if watchdog:
            module, name, recover = self.tool.mcs_recovery_core, "_save_state", self.tool.recover
            self.enterContext(patch.object(module, "_clean", lambda: True))
            self.enterContext(patch.object(self.tool, "_notices_cancelled", lambda: True))
            self.enterContext(patch.multiple(self.tool.mcs_recovery_services, _notify=notice,
                              _reconcile_membership=lambda *a: [], _restart_drainers=drain,
                              _restart_services=lambda *a, **k: events.append("restart") or 0))
        else:
            module, name, recover = update_journal, "save_state", update_recovery.recover_interrupted
            self.enterContext(patch.object(update_recovery.update_migrations, "migrate_cloud_budget_defaults", lambda *a: None))
            self.enterContext(patch.object(update_recovery.service_management, "retire_to_snapshot", lambda *a, **k: []))
            self.enterContext(patch.multiple(update_recovery, _enqueue_notice=notice,
                              _tree_clean=lambda: True, _check_runtime_restore=lambda *_: None, _restore_runtime=lambda *_: None,
                              _services_reconcile=lambda: None, restart_agents=drain, _postcheck=lambda *a: [],
                              _enable_log_rotation=lambda: None, _cancel_unsent_notices=lambda: True,
                              restart_services=lambda *a, **k: events.append("restart") or True,
                              _remove_marker=self.tool.mcs_recovery_core._remove_marker,
                              _gateway_restart_if_needed=lambda state: events.append("restart") or True))
        if failed_save == "request":
            def failed(*args, **kwargs):
                events.append("restart")
                return 1 if watchdog else False

            if watchdog:
                self.enterContext(patch.object(self.tool.mcs_recovery_services, "_restart_services", failed))
            else:
                self.enterContext(patch.object(update_recovery, "restart_services", failed))
        with patch.object(module, name, publish):
            code = recover()
        if failed_save == "request":
            self.assertEqual(code, 1)
            self.assertEqual(events, ["save", "restart", "notice"])
            pending = self.load()
            self.assertEqual(pending["executed"]["C1"]["result"], "applied")
            self.assertEqual(recover(), 0)
            self.assert_resumed(pending)
            self.assertEqual(events, ["save", "restart", "notice"])
            return
        self.assertEqual(code, 0 if failed_save in (None, "same") else 2)
        if failed_save in ("settings", "invalid", "legacy"):
            self.assertEqual(events, [])
            self.assertEqual(self.load(), state)
            self.assertTrue(self.marker.exists())
        elif failed_save in ("spent", "changed"):
            self.assertEqual(events, [])
            self.assertEqual(self.load()["executed"][active["command_id"]]["result"], "cancelled")
            self.assertTrue(self.marker.exists())
        elif failed_save and failed_save != "same":
            self.assertTrue(receipts.completion_pending(self.data))
            self.assertEqual(self.marker.exists(), failed_save == 1)
            self.assertEqual(self.tool.recover(), 2)
            self.assertEqual(update_recovery.recover_interrupted(), 2)
            self.assertFalse(Path(self.path).exists())
            self.assertEqual(events, ["save"] if failed_save == 1 else ["save", "restart", "save"])
        else:
            self.assertEqual(events, ["save", "restart", "save", "notice"])
            self.assertNotIn("standalone_restart", self.load())
            self.assertEqual(self.load()["executed"]["C1"]["result"], "applied")
            if phase == "rollback":
                self.assertEqual(self.load()["executed"]["C2"]["result"], "rolled_back")

    def test_applying_requires_matching_approval_and_both_verified_saves(self):
        for watchdog in (True, False):
            for phase in ("apply", "rollback"):
                options = ("same", "settings", "invalid", "legacy", "request") if phase == "apply" else ()
                for failure in (None, 1, 2, "spent", "changed", *options):
                    with self.subTest(watchdog=watchdog, phase=phase, failure=failure):
                        case = RestartHandoff()
                        try:
                            case.setUp()
                            case.check_done_save(watchdog, failure, phase)
                        finally:
                            case.doCleanups()

    def test_consolidation_must_prove_the_old_record_and_preserve_the_selection(self):
        config = self.root / "config.json"
        legacy = self.data / "install_options.json"
        self.cfg["install_args"] = ["--no-llm"]
        config.write_text(json.dumps(self.cfg))
        legacy.write_text(json.dumps({"v": 1, "install_args": ["--no-llm"]}))
        original = install_options.inspect(config, legacy)
        expected = install_options.consolidated_base(config, legacy, original)
        config.write_text(json.dumps({**self.cfg, "provider_settings": {}}))
        self.assertEqual(install_options.consolidated_base(config, legacy, original), expected)
        legacy.unlink()
        with self.assertRaises(ValueError):
            install_options.consolidated_base(config, legacy, original)
        config.write_text(json.dumps(self.cfg))
        self.assertNotEqual(original, expected)
        self.assertEqual(install_options.inspect(config, legacy), expected)
        config.write_text(json.dumps({**self.cfg, "install_args": []}))
        self.assertNotEqual(install_options.inspect(config, legacy), expected)

    def test_crash_after_retiring_install_options_requires_the_exact_private_archive(self):
        config = self.root / "config.json"
        legacy = self.data / "install_options.json"
        self.data.chmod(0o700)
        self.cfg.update(install_args=["--no-llm"], mcs_login_id="synthetic", notify_target="local",
                        cloud_llm={"mode": "off", "provider": "openai", "model": "gpt-6-luna",
                                   "daily_cost_limit_usd": 80, "monthly_cost_limit_usd": 350,
                                   "provider_budgets": {name: {"daily_cost_limit_usd": 40, "monthly_cost_limit_usd": 175}
                                                        for name in ("openai", "anthropic")}},
                        semantic={"mode": "off", "daily_request_budget": 2})
        config.write_text(json.dumps(self.cfg))
        config.chmod(0o600)
        legacy.write_text(json.dumps({"v": 1, "install_args": ["--no-llm"], "other": True}))
        legacy.chmod(0o600)
        original = legacy.read_bytes()
        self.enterContext(patch.object(cloud_policy, "provider_key", lambda *a, **k: None))
        self.enterContext(patch.multiple(update_preflight, DATA=str(self.data), HOME=str(self.root), STATE_PATH=self.path))
        self.enterContext(patch.object(update_preflight.mcs_util, "CONF_PATH", str(config)))
        state = self.load()
        active = dict(state["applied"].pop(), homecare_backup=None, provider_settings_migration_required=True,
                      install_options_base=install_options.inspect(config, legacy))
        state.update(applying=active, stages=[{"stage": "merge"}])
        self.save(state)
        self.marker.write_text("synthetic")
        self.marker.chmod(0o600)
        retire = install_options.retire_legacy

        def interrupted(*args):
            retire(*args)
            raise KeyboardInterrupt

        with patch.object(install_options, "retire_legacy", interrupted), self.assertRaises(KeyboardInterrupt):
            update_recovery.update_migrations.migrate_provider_settings(self.root)
        archive, = self.data.glob(".install-options-pre-v3-*/install_options.json")
        self.assertFalse(legacy.exists())
        self.assertFalse(update_preflight._provider_migration_needed())
        migrations = update_recovery.update_migrations
        budget = self.enterContext(patch.object(migrations, "migrate_cloud_budget_defaults",
                                                wraps=migrations.migrate_cloud_budget_defaults))
        authority = self.data / ".provider-settings-authority.json"

        def snapshot():
            return [(path.read_bytes(), path.stat().st_ino) for path in (config, authority, Path(self.path), self.marker)]

        with patch.multiple(update_recovery, HOME=str(self.root), DATA=str(self.data), _tree_clean=lambda: True,
                            _provider_migration_recovery_hold=lambda **kw: "standalone" if kw.get("allow_resume") else 1,
                            _legacy_provider_migration_guard=lambda *a, **kw: self.fail("unexpected repeated migration"),
                            _services_reconcile=lambda: None, restart_agents=lambda *a, **k: [], _postcheck=lambda *a: [],
                            _enable_log_rotation=lambda: None, _remove_marker=self.tool.mcs_recovery_core._remove_marker), patch.object(
                update_recovery, "restart_services", return_value=True) as restart, patch.object(
                update_recovery, "_enqueue_notice") as notice:
            for fault in ("bytes", "private", "link", "choice", "missing", "reappeared"):
                with self.subTest(fault=fault):
                    if fault == "bytes":
                        archive.write_bytes(original + b" ")
                    elif fault == "private":
                        archive.chmod(0o644)
                    elif fault == "link":
                        os.link(archive, self.root / "other")
                    elif fault == "missing":
                        archive.unlink()
                    elif fault == "reappeared":
                        legacy.write_bytes(original)
                        legacy.chmod(0o600)
                        self.assertTrue(update_preflight._provider_migration_needed())
                    else:
                        saved = config.read_bytes()
                        config.write_text(json.dumps({**json.loads(saved), "install_args": []}))
                    before = snapshot()
                    self.assertEqual(update_recovery.recover_interrupted(_resume_provider_migration=True),
                                     1 if fault == "reappeared" else 2)
                    self.assertEqual(snapshot(), before)
                    budget.assert_not_called()
                    self.assertTrue(self.marker.exists())
                    self.assertEqual(self.load(), state)
                    notice.assert_not_called()
                    restart.assert_not_called()
                    if fault == "choice":
                        config.write_bytes(saved)
                    if fault == "link":
                        (self.root / "other").unlink()
                    if fault == "reappeared":
                        self.assertEqual(legacy.read_bytes(), original)
                        self.assertEqual(list(self.data.glob(".install-options-pre-v3-*")), [archive.parent])
                        legacy.unlink()
                    archive.write_bytes(original)
                    archive.chmod(0o600)
            self.assertEqual(update_recovery.recover_interrupted(), 0)
            budget.assert_called_once_with(str(self.root))
            cloud = json.loads(config.read_text())["cloud_llm"]
            self.assertEqual((cloud["daily_cost_limit_usd"], cloud["monthly_cost_limit_usd"]), (40, 360))
            notice.assert_called_once()
            restart.assert_called_once()
            self.assertEqual(self.load()["executed"]["C1"]["result"], "applied")
            self.assertEqual(archive.read_bytes(), original)
            self.assertFalse(legacy.exists() or self.marker.exists())

    def test_failed_command_can_only_resume_its_preexisting_schema_restore(self):
        self.enterContext(patch.object(update_preflight, "STATE_PATH", self.path))
        self.marker.write_text("synthetic")
        self.marker.chmod(0o600)
        core = self.tool.mcs_recovery_core
        services = self.tool.mcs_recovery_services
        calls = []
        board = self.enterContext(patch.object(services, "_start_care_board"))

        def unexpected(*args, **kwargs):
            self.fail("must not restart, reset, deliver a notice or complete a failed command")

        self.enterContext(patch.multiple(update_recovery, _check_runtime_restore=lambda *_: None,
                          _restore_runtime=unexpected, _services_reconcile=unexpected,
                          _cancel_unsent_notices=unexpected, _enqueue_notice=unexpected,
                          restart_agents=unexpected, restart_services=unexpected, _git_out=unexpected))
        self.enterContext(patch.multiple(services, _notify=unexpected, _restart_drainers=unexpected,
                          _restart_services=unexpected, _reconcile_membership=unexpected))
        self.enterContext(patch.object(core, "_git", unexpected))
        backup = str(self.data / "synthetic.db")
        base = dict(rollback=True, schema_bump=True, restore_incomplete=True, tag="rollback:v1.5.2",
                    command_id="C1", sha=NEW, prev_sha=OLD, backup_path=backup)
        for watchdog in (False, True):
            module = self.tool.mcs_recovery_database if watchdog else update_recovery
            recover = self.tool.recover if watchdog else update_recovery.recover_interrupted
            for case in ("missing", "false", "other", "no-schema", "canceled", "applied", "failed", "verified",
                         "missing-prev", "same-version", "bad-prev", "mixed-width", "bad-target", "dirty"):
                with self.subTest(watchdog=watchdog, case=case):
                    board.reset_mock()
                    self.head = NEW
                    active = dict(base)
                    if case == "missing":
                        active.pop("restore_incomplete")
                    elif case == "false":
                        active["restore_incomplete"] = False
                    elif case == "no-schema":
                        active["schema_bump"] = False
                    elif case == "other":
                        active["command_id"] = " "
                    elif case == "missing-prev":
                        active.pop("prev_sha")
                    elif case == "same-version":
                        active["prev_sha"] = NEW
                    elif case == "bad-prev":
                        active["prev_sha"] = "z" * 40
                    elif case == "mixed-width":
                        active["prev_sha"] = "a" * 64
                    elif case == "bad-target":
                        active["sha"] = self.head = "z" * 40
                    result = case if case in ("canceled", "applied") else "failed"
                    receipt = {"result": result, "detail": "original failure", "at": 1}
                    state = dict(update_journal.default_state(), applying=active, stages=[{"stage": "rollback"}],
                                 executed={active["command_id"]: receipt})
                    self.save(state)
                    calls.clear()

                    def restore(path, on_hold):
                        calls.append(path)
                        if case == "verified":
                            return None
                        if watchdog:
                            return "backup_unreadable"
                        raise update_recovery.UpdateError("backup_invalid")

                    with (patch.object(module, "_restore_db", restore),
                          patch.object(core, "_clean", lambda: case != "dirty"),
                          patch.object(update_recovery, "_tree_clean", lambda: case != "dirty")):
                        self.assertEqual(recover(), 1 if case == "failed" else 2)
                        if case in ("missing", "false"):
                            self.assertEqual(recover(), 2)
                    self.assertEqual(calls, [backup] if case in ("failed", "verified") else [])
                    if watchdog:
                        self.assertEqual(board.call_count, int(case in ("failed", "verified")))
                    self.assertEqual(self.load(), state)
                    self.assertTrue(self.marker.exists())
                    self.assertFalse(self.manual.exists() or self.automatic.exists())

    def test_legacy_done_waits_for_both_verified_saves(self):
        for watchdog in (True, False):
            for failed_save in (1, 2, None):
                with self.subTest(watchdog=watchdog, failed_save=failed_save):
                    case = RestartHandoff()
                    try:
                        case.setUp()
                        case.check_done_save(watchdog, failed_save)
                    finally:
                        case.doCleanups()

    def test_legacy_done_requires_an_applied_version_matching_head(self):
        state = self.load()
        self.marker.write_text("synthetic")
        self.marker.chmod(0o600)
        entry = state["applied"][-1]
        for applied in ([], [{"command_id": "C1"}], [{**entry, "sha": OLD}]):
            with self.subTest(applied=applied), patch.object(update_recovery, "_enqueue_notice") as notice, patch.object(
                    self.tool.mcs_recovery_services, "_notify") as alert:
                self.save({**state, "applied": applied})
                before = Path(self.path).read_bytes()
                self.assertEqual(update_recovery.recover_interrupted(), 2)
                self.assertEqual(self.tool.recover(), 2)
                self.assertEqual(Path(self.path).read_bytes(), before)
                self.assertEqual(self.marker.read_text(), "synthetic")
                self.assertFalse(self.manual.exists() or self.automatic.exists())
                notice.assert_not_called()
                alert.assert_not_called()
        self.save(state)
        with patch.object(update_recovery, "_head_sha", side_effect=update_apply.UpdateError("synthetic")):
            self.assertEqual(update_recovery.recover_interrupted(), 2)
        self.assertEqual(self.load(), state)
        self.assertEqual(self.marker.read_text(), "synthetic")

    def check_retry_save(self, watchdog, fault):
        with patch.object(service, "request_restart", side_effect=OSError):
            self.assertEqual(self.apply(), 1)
        saved = self.load()
        self.assertIn("standalone_restart", saved)
        self.assertFalse(receipts.completion_pending(self.data))
        save = update_journal.save_state

        def publication(*args):
            self.assertTrue(receipts.completion_pending(self.data))
            state = args[-1]
            if fault == "missing":
                Path(self.path).unlink()
            elif fault == "changed":
                save(self.path, {**state, "executed": {}})
            elif fault == "eio":
                save(self.path, state)
                raise OSError("synthetic final sync")
            elif fault == "receipt":
                save(self.path, state)
                (self.root / receipts.COMPLETION_NAME).write_bytes(b"foreign")
            elif fault == "lock":
                save(self.path, state)
                lock = self.data / "run.lock"
                lock.unlink()
                lock.touch(mode=0o600)
            else:
                self.assertEqual(fault, "unchanged")

        if watchdog:
            module, name, recover = self.tool.mcs_recovery_core, "_save_state", self.tool.recover
        else:
            module, name, recover = update_journal, "save_state", update_recovery.recover_interrupted
        with patch.object(module, name, publication):
            self.assertEqual(recover(), 1)
        self.assertTrue(receipts.completion_pending(self.data))
        issued = self.automatic.read_bytes()
        self.assertEqual(update_recovery.recover_interrupted(), 2)
        self.assertEqual(self.tool.recover(), 2)
        self.assertEqual(self.automatic.read_bytes(), issued)
        self.assertFalse(self.manual.exists())
        self.assertEqual(Path(self.path).exists(), fault != "missing")
        if fault == "receipt":
            self.assertEqual((self.root / receipts.COMPLETION_NAME).read_bytes(), b"foreign")

    def test_mixed_restart_helpers_wait_for_a_compatible_recovery(self):
        pending = self.interrupt_apply()
        self.assertFalse(self.tool.StandaloneRestart.resume(
            pending, self.marker, NEW, self.fail, self.fail))
        with patch.object(update_services, "_standalone_restart", object()):
            self.assertEqual(update_recovery.recover_interrupted(), 1)
        self.assertEqual(self.load(), pending)
        self.assertFalse(self.automatic.exists() or self.manual.exists())
        self.assertEqual(self.tool.recover(), 0)
        self.assert_resumed(pending)

    def test_both_retry_paths_keep_a_hold_on_uncertain_cleanup(self):
        for watchdog in (True, False):
            for fault in ("missing", "unchanged", "changed", "eio", "lock", "receipt"):
                with self.subTest(watchdog=watchdog, fault=fault):
                    case = RestartHandoff()
                    try:
                        case.setUp()
                        case.check_retry_save(watchdog, fault)
                    finally:
                        case.doCleanups()

    def test_legacy_done_cannot_replace_a_spent_receipt(self):
        state = self.load()
        self.marker.write_text("synthetic")
        self.marker.chmod(0o600)
        for prior in (None, {"result": "cancelled"}, {"result": "failed"},
                      {"result": "applied", "postcheck": "rolled_back"}):
            with self.subTest(prior=prior):
                state["executed"]["C1"] = prior
                self.save(state)
                before = Path(self.path).read_bytes()
                self.assertEqual(update_recovery.recover_interrupted(), 2)
                self.assertEqual(self.tool.recover(), 2)
                self.assertEqual(Path(self.path).read_bytes(), before)
                self.assertEqual(self.marker.read_text(), "synthetic")
                self.assertFalse(self.automatic.exists())

    def test_interrupt_as_the_terminal_save_returns_does_not_recreate_marker(self):
        run = update_apply._ApplyRun("v1.5.2", NEW, "C1", OLD, False, (),
                                     candidate_sha=None, confirm_human=False, reason=None)
        run.cfg, run.quiesced = self.cfg, True
        run._lock_update = run._record_success  # enter the real interrupt handler at the last step
        with self.interrupt_terminal_save(), self.assertRaises(KeyboardInterrupt):
            run._run_steps()
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.tool.recover(), 0)
        self.assertTrue(self.automatic.exists())

    def test_uncommitted_apply_still_reinstates_the_marker(self):
        update_lifecycle_context._hold_after_interrupt(KeyboardInterrupt())
        self.assertTrue(self.marker.is_file())

    def test_update_resumes_only_missing_request(self):
        state = self.interrupt_apply()
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assert_resumed(state)
        request = service.read_restart_request(self.automatic)
        self.assertEqual(request["generation"], HOST)
        self.assertEqual(self.tool.recover(), 0)
        self.assertEqual(service.read_restart_request(self.automatic), request)
        self.assertFalse(self.manual.exists())

    def test_rollback_resumes_without_replaying_the_apply_receipt(self):
        state = self.load()
        self.head = OLD
        state["executed"] = {"C1": {"result": "applied", "at": 1000.0}}
        undo = {"rollback": True, "sha": OLD, "prev_sha": NEW, "command_id": "C2"}
        state.update(applying=undo, stages=[{"stage": "rollback"}])
        self.save(state)
        with (patch.object(update_recovery, "restart_services", side_effect=KeyboardInterrupt),
              (self.data / "update.lock").open("a+b") as upd, (self.data / "run.lock").open("a+b") as run,
              self.assertRaises(KeyboardInterrupt)):
            update_recovery._finish_resumed(state, undo, (upd.fileno(), run.fileno()))
        saved = self.load()
        self.assertEqual(saved["applied"], [])
        self.assertEqual(saved["executed"]["C2"]["result"], "rolled_back")
        self.save({**saved, "attempts": {}})
        self.assertEqual(self.tool.recover(), 1)
        self.assertFalse(self.automatic.exists())
        self.save(saved)
        self.assertEqual(self.tool.recover(), 0)
        self.assert_resumed(saved)
        self.assertEqual(service.read_restart_request(self.automatic)["generation"], HOST)

    def test_manual_rollback_interrupted_before_completion_notice(self):
        saved = self.load()
        saved["stages"] = []
        self.save(saved)

        def lock():
            return os.open(os.devnull, os.O_RDONLY)

        def restore(*args, **kwargs):
            self.head = OLD
            return ""

        with (
            patch.object(update_apply.llm_operation, "hold_for_update", lock),
            patch.multiple(update_apply.update_homecare, plan_restore=lambda entry: {"needed": False, "error": None},
                           audio_rollback_error=lambda prev: None),
            patch.multiple(update_apply, acquire_update_lock=lock, _acquire_run_lock_wait=lock,
                           _restore_hold_active=lambda: False, _head_sha=lambda: self.head, _tree_clean=lambda: True,
                           _provider_rollback_preflight=lambda ref: None, approval_refused=lambda cid: None,
                           _rollback_refusal=lambda entry: None, _check_runtime_restore=lambda entry: None,
                           _local_changes_outside=lambda *args: [], _retire_auto_mode=lambda: None, quiesce=lambda: [],
                           _rollback_tree=restore, restart_agents=lambda: [], _remove_marker=lambda: None,
                           start_care_board=lambda: []),
            self.interrupt_terminal_save(),
            self.assertRaises(KeyboardInterrupt),
        ):
            update_apply.rollback()
        self.assertFalse(self.marker.exists())
        saved = self.load()
        self.assertEqual(saved["standalone_restart"]["sha"], OLD)
        self.assertEqual(saved["attempts"]["v1.5.2"]["result"], "rolled_back")
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assert_resumed(saved)
        self.assertEqual(service.read_restart_request(self.automatic)["generation"], HOST)

    def test_watchdog_interrupted_after_done_does_not_repeat_bookkeeping(self):
        with patch.object(self.tool.mcs_recovery_services, "_restart_services", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.tool.recover()
        saved = self.load()
        self.assertEqual(saved["executed"]["C1"]["postcheck"], "pending")
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assert_resumed(saved)
        self.assertTrue(self.automatic.exists())

    def test_uninterrupted_update_keeps_legacy_request(self):
        self.assertEqual(self.apply(), 0)
        self.assertNotIn("standalone_restart", self.load())
        self.assertEqual(service.read_restart_request(self.manual)["generation"], HOST)
        self.assertFalse(self.automatic.exists())

    def test_existing_manual_request_is_not_replaced_or_duplicated(self):
        with patch.object(update_apply, "acknowledge_restart", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.apply()
        prior = self.manual.read_bytes()
        self.assertEqual(self.tool.recover(), 0)
        self.assertEqual(self.manual.read_bytes(), prior)
        self.assertFalse(self.automatic.exists())
        self.assertNotIn("standalone_restart", self.load())

    def test_second_crash_after_publication_does_not_issue_twice(self):
        self.interrupt_apply()
        with patch.object(self.tool.mcs_recovery_core, "_save_state", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.tool.recover()
        prior = self.automatic.read_bytes()
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assertEqual(self.automatic.read_bytes(), prior)
        self.assertNotIn("standalone_restart", self.load())

    def test_unverified_host_or_different_checkout_never_restarts(self):
        pending = self.interrupt_apply()
        with patch.object(update_recovery, "_head_sha", side_effect=update_apply.UpdateError("synthetic")):
            self.assertEqual(update_recovery.recover_interrupted(), 1)
        self.assertEqual(self.load(), pending)
        self.assertFalse(self.automatic.exists())
        self.head = OLD
        self.assertEqual(self.tool.recover(), 1)
        self.head = NEW
        self.heartbeat(updated_at=time.time() - 100)
        self.assertEqual(update_recovery.recover_interrupted(), 1)
        self.assertEqual(self.load(), pending)
        self.heartbeat(generation="d" * 32)
        self.assertEqual(self.tool.recover(), 0)
        self.assert_resumed(pending)
        self.assertFalse(list(self.data.glob("standalone-restart.request*")))

    def test_busy_unknown_or_ambiguous_requests_are_untouched(self):
        pending = self.interrupt_apply()
        self.heartbeat(restart_reservation="active")
        self.assertEqual(self.tool.recover(), 1)
        self.assertFalse(self.automatic.exists())
        self.heartbeat()
        self.manual.write_bytes(b'{"generation":"invalid"}')
        self.manual.chmod(0o600)
        self.assertEqual(update_recovery.recover_interrupted(), 1)
        self.assertEqual(self.load(), pending)
        self.assertEqual(self.manual.read_bytes(), b'{"generation":"invalid"}')
        self.assertFalse(self.automatic.exists())
        self.heartbeat(restarting=True)
        self.assertEqual(self.tool.recover(), 0)
        self.assert_resumed(pending)

    def test_old_manual_request_survives_recovery(self):
        self.heartbeat(generation="d" * 32)
        service.request_restart(self.root)
        prior = self.manual.read_bytes()
        self.heartbeat()
        self.interrupt_apply()
        self.assertEqual(self.tool.recover(), 0)
        self.assertEqual(self.manual.read_bytes(), prior)
        self.assertEqual(service.read_restart_request(self.automatic)["generation"], HOST)

    def test_expired_requests_are_held_without_replacement(self):
        pending = self.interrupt_apply()
        for path, recover in ((self.manual, self.tool.recover), (self.automatic, update_recovery.recover_interrupted)):
            raw = json.dumps({"generation": HOST, "request_id": "e" * 32, "requested_at": time.time() - 20})
            path.write_text(raw)
            path.chmod(0o600)
            original = path.stat()
            self.assertEqual(recover(), 1)
            self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_request_failed")
            self.assertEqual(self.load(), pending)
            self.assertEqual(path.read_text(), raw)
            self.assertTrue(os.path.samestat(original, path.stat()))
            self.assertEqual(list(self.data.glob("standalone-restart.request*")), [path])
            path.unlink()

    def test_failed_request_remains_pending_and_report_clears_only_for_this_attempt(self):
        with patch.object(service, "request_restart", side_effect=OSError):
            self.assertEqual(self.apply(), 1)
        state = self.load()
        self.assertEqual(state["executed"]["C1"]["result"], "applied")
        self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_request_failed")
        self.assertEqual(self.tool.recover(), 0)
        self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_handoff_completed")
        self.assert_resumed(state)
        self.assertTrue(self.automatic.exists())

    def test_status_expires_before_terminal_save_and_does_not_authorize_a_later_host(self):
        self.heartbeat(update_in_progress=True, update_marker={"state": "present"})
        self.assertTrue(update_services._drain_standalone())
        self.heartbeat(updated_at=time.time() - 100)
        self.assertEqual(self.apply(), 1)
        state = self.load()
        self.assertEqual(state["executed"]["C1"]["result"], "applied")
        self.assertNotIn("standalone_restart", state)
        self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_request_failed")
        self.heartbeat(generation="d" * 32)
        self.assertEqual(self.tool.recover(), 0)
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assertFalse(list(self.data.glob("standalone-restart.request*")))
        self.assertEqual(self.load(), state)

    def test_same_restart_preserves_completed_phase_across_retries_only(self):
        pending = self.interrupt_apply()
        restart = self.tool.StandaloneRestart
        report = self.tool.mcs_recovery_core._report
        previous = {"result": "restart_request_failed", "completed": "resumed", "restart_key": restart.key(pending)}
        for success in (False, True):
            restart.report(pending, success, report, previous)
            previous = json.loads(self.report.read_bytes())
            self.assertEqual(previous["completed"], "resumed")
            self.assertEqual(previous["result"], "restart_handoff_completed" if success else "restart_request_failed")
        unrelated = dict(previous, result="restart_request_failed", restart_key="0" * 32)
        restart.report(pending, False, report, unrelated)
        self.assertNotIn("completed", json.loads(self.report.read_bytes()))

    def test_unrelated_report_is_not_replaced_on_success(self):
        self.interrupt_apply()
        self.tool.mcs_recovery_core._report("restart_request_failed", "another failure", restart_key="a" * 32)
        report = self.report.read_bytes()
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assertEqual(self.report.read_bytes(), report)

    def test_restart_waits_for_reservation_and_clears_matching_failure(self):
        pending = self.interrupt_apply()
        self.heartbeat(restart_reservation="active")
        self.assertEqual(self.tool.recover(), 1)
        self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_request_failed")
        self.assertEqual(self.load(), pending)
        self.assertFalse(self.automatic.exists())
        self.heartbeat()
        self.assertEqual(update_recovery.recover_interrupted(), 0)
        self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_handoff_completed")
        self.assert_resumed(pending)
        self.assertTrue(self.automatic.exists())

    def test_only_a_matching_completed_update_can_restart(self):
        state = self.interrupt_apply()
        entry = state["standalone_restart"]
        for bad in ({"applied": []}, {"executed": {}}, {"restore_consent": {"report_id": "held"}},
                    {"standalone_restart": {**entry, "at": time.time() + 7200}},
                    {"standalone_restart": {**entry, "rollback_tag": "v1.5.2"}}):
            self.save({**state, **bad})
            self.assertEqual(self.tool.recover(), 1)
            self.assertEqual(update_recovery.recover_interrupted(), 1)
            self.assertFalse(list(self.data.glob("standalone-restart.request*")))

    def test_marker_after_terminal_save_cannot_be_removed_by_the_handoff(self):
        pending = self.interrupt_apply()
        update_lifecycle_context._write_marker()
        original = self.marker.read_bytes()
        self.assertEqual(self.tool.recover(), 1)
        self.assertEqual(update_recovery.recover_interrupted(), 1)
        self.assertEqual(self.load(), pending)
        self.assertFalse(self.automatic.exists())
        self.assertEqual(self.marker.read_bytes(), original)

    def test_recovery_marker_is_released_before_waiting_for_host_heartbeat(self):
        update_lifecycle_context._write_marker()
        self.heartbeat(update_in_progress=True, update_marker={"state": "present"})
        with patch.object(self.tool.mcs_recovery_core, "_remove_marker", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.tool.recover()
        self.assertTrue(self.marker.exists())
        pending = self.load()
        self.assertEqual(update_recovery.recover_interrupted(), 1)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.automatic.exists())
        self.assertEqual(self.load(), pending)
        self.heartbeat()
        self.assertEqual(self.tool.recover(), 0)
        self.assertTrue(self.automatic.exists())
        self.assert_resumed(pending)
        self.assertEqual(json.loads(self.report.read_bytes())["result"], "restart_handoff_completed")
