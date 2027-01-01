"""Exercise first registration after the resident patient-context worker scans an empty ledger."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import cloud_policy
import config_edit
import external_transfer
import extract_llm
import ledger
import mcs_setup
import mcs_tenant
import mcs_util
import patient_context_refresh as refresh
import patient_context_refresh_state as state
import provider_settings
import setup_config_snapshot
import tenant_database
import tenant_enrollment
import tenant_record


class StartupContextTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "data").mkdir(mode=0o700)
        self.config = self.root / "config.json"
        for module, name, value in (
                (mcs_util, "HOME", str(self.root)),
                (mcs_util, "CONF_PATH", str(self.config)),
                (cloud_policy, "provider_key", lambda *a, **kw: None),
                (tenant_record, "device_directory", lambda root: self.root / "device"),
                (extract_llm, "_writer_current", lambda **kwargs: True)):
            stub = patch.object(module, name, value)
            stub.start()
            self.addCleanup(stub.stop)
        self.log = ledger.Ledger(str(self.root / "data/ledger.db"))
        self.addCleanup(self.log.close)
        self.db = self.log.db

    def install(self, mode):
        # install.sh publishes a single bootstrap configuration before the first login.
        common = {"runtime_mode": mode, "install_args": ["--no-llm"]}
        self.config.write_text(json.dumps(common))
        self.config.chmod(0o600)
        owners = {model: name for name, model in cloud_policy.PROVIDERS.items()}
        with config_edit._edit_lock(self.config) as fd:
            before = provider_settings.read(self.root, model_owners=owners)
            external_transfer.require(self.root)
            provider_settings.bootstrap_single_locked(self.root, before["snapshot"], common,
                                                       model_owners=owners, lock_fd=fd)

    def scan(self, role="any"):
        result = refresh.run_due(self.log, {}, deadline=time.monotonic() + 120, admit=lambda: True, role=role)
        self.assertEqual((result["status"], result["scanned"], result["done"]), ("complete", 0, 0))
        self.assertTrue(state._latest(self.db, state.PROGRESS, 0)[0])

    def count(self):
        # A Mac left at the setup prompt also receives the worker's half-hourly status report.
        with patch.object(refresh, "STATUS_RECORD_INTERVAL_S", 0):
            self.assertEqual(refresh.record_status(self.log, {}, deadline=time.monotonic() + 120), "recorded")

    def setup_login(self, mode):
        args = ["init", "--yes", "--login-id", "synthetic-user"]
        if mode == "hermes":
            args += ["--runtime-mode", mode, "--notify-target", "discord:1000000000000000001",
                     "--set", 'notify.interactive="discord"',
                     "--set", 'notify.discord={"profile":"default","application_id":"1000000000000000002",'
                     '"guild_id":"1000000000000000003","channel_id":"1000000000000000001"}',
                     "--plugin-user-ids", "1000000000000000004", "--plugin-chat-ids", "1000000000000000001",
                     "--plugin-project-ids", "1"]
        with (patch.object(mcs_setup, "HOME", str(self.root)),
              patch.object(mcs_setup, "CONF_PATH", str(self.config)),
              patch.object(setup_config_snapshot, "CONF_PATH", str(self.config)),
              patch.object(mcs_setup, "_init_store_secrets", return_value=None) as secrets,
              patch.object(mcs_setup, "_init_store_api_keys", return_value=0),
              patch.object(mcs_setup, "_connect_notifications", return_value=(True, 0)),
              patch.object(mcs_setup, "cmd_check", return_value=0),
              redirect_stdout(io.StringIO()) as output):
            result = mcs_setup.main(args)
        return result, secrets.call_count, output.getvalue()

    def test_hermes_first_setup_after_one_real_scan(self):
        self.install("hermes")
        self.scan()
        result, stored, output = self.setup_login("hermes")
        self.assertEqual((result, stored), (0, 1), output)
        ident = mcs_tenant.tenant_id(self.root)
        self.assertTrue(tenant_database.verify(self.db, "ledger", ident))
        self.assertEqual((self.root / "device/installation").read_text(), ident)
        self.assertIsNone(tenant_record.read(self.root / tenant_record.NAME)["account_id"])
        self.assertEqual(external_transfer.status(self.root), external_transfer.PENDING)
        self.assertEqual(json.loads(self.config.read_text())["mcs_login_id"], "synthetic-user")
        with self.assertRaises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(self.root, {"mcs_login_id": "different-user"})

    def test_standalone_after_repeated_scans_and_zero_counts(self):
        self.install("standalone")
        self.log.artifact_add("semantic_policy", "a" * 64)
        for role in ("local", "any", "any", "any", "any"):
            self.scan(role)
            self.assertFalse(tenant_database.has_collection(self.db, None))
        self.count()
        self.assertFalse(tenant_database.check_legacy(self.db, "ledger", 123, require_profile=True))
        result, stored, output = self.setup_login("standalone")
        self.assertEqual((result, stored), (0, 1), output)
        self.assertEqual(json.loads(self.config.read_text())["notify_target"], "off")
        self.assertTrue(tenant_database.verify(self.db, "ledger", mcs_tenant.tenant_id(self.root)))

    def test_no_registration_or_credentials_for_other_ledger(self):
        self.install("hermes")
        self.scan()
        tenant_database.bind(self.db, "ledger", "a" * 32, "pharmacy")
        result, stored, output = self.setup_login("hermes")
        self.assertEqual((result, stored), (1, 0), output)
        self.assertNotIn("mcs_login_id", json.loads(self.config.read_text()))
        self.assertFalse(mcs_tenant.registration_started(self.root))
        self.assertFalse((self.root / "device").exists())
        self.assertTrue(tenant_database.verify(self.db, "ledger", "a" * 32))

    def test_scan_does_not_replace_legacy_account_evidence(self):
        self.scan()
        self.log.ensure_patient(1)
        cfg = {"mcs_login_id": "synthetic-user", "mcs_account_user_id": 123}
        self.assertFalse(mcs_tenant.should_enroll(self.root, {}, cfg))
        with self.assertRaises(mcs_tenant.TenantError):
            mcs_tenant.preflight(self.root, {}, cfg)
        self.assertFalse(mcs_tenant.registration_started(self.root))

    def test_unproven_artifacts_are_never_startup_records(self):
        self.scan()
        self.scan("local")
        self.count()
        self.assertTrue(tenant_database.check_legacy(self.db, "ledger", None))
        for kind, edits in (
            (state.PROGRESS, (
                "project_id=1", "project_id=NULL", "model='other'", "created_at=0",
                "meta='{}'", "meta=json_set(meta,'$.extra',0)", "content='{}'", "content='[]'",
                "meta=json_set(meta,'$.inference_engine_version','0.1')",
                "content=CAST(content AS BLOB)", "content=json_remove(content,'$.patient_scan.turn')",
                "content=json_set(content,'$.units',0)", "content=json_set(content,'$.patient_scan',NULL)",
                "content=json_set(content,'$.patient_scan.turn',4)",
                "content=json_set(content,'$.patient_scan.turn',json('true'))",
                "content=json_set(content,'$.patient_scan.version',json('true'))",
                "content=json_set(content,'$.patient_scan_local.fair_after',0.0)",
                "content=json_set(content,'$.patient_scan.activity_after',json('[0,1,1]'))",
                "content=json_set(content,'$.patient_scan_local.fair_upper',1)",
                "content=json_set(content,'$.patient_scan.extra',0)",
                """content='{"patient_scan":null,' || substr(content,2)""",
            )),
            (state.WORK_COUNTS, (
                "project_id=1", "content=json_set(content,'$.patients',1)",
                "content=json_set(content,'$.computed_at',json('true'))",
                "content=json_set(content,'$.computed_at',created_at+3600)",
                "content=json_set(content,'$.counts.failed',json('false'))",
                "content=json_set(content,'$.archived.patients',1)",
                "content=json_set(content,'$.counts.extra',0)",
                "content=json_remove(content,'$.archived.invalid')",
            )),
        ):
            for edit in edits:
                with self.subTest(kind=kind, edit=edit):
                    self.db.execute("SAVEPOINT changed")
                    try:
                        self.assertEqual(self.db.execute(f"UPDATE artifacts SET {edit} WHERE kind=?", (kind,)).rowcount, 1)
                        self.assertFalse(tenant_database.check_legacy(self.db, "ledger", None))
                    finally:
                        self.db.execute("ROLLBACK TO changed")
                        self.db.execute("RELEASE changed")
        with self.db:
            self.db.execute("INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) "
                            "SELECT kind,project_id,content,model,meta,created_at FROM artifacts WHERE kind=?",
                            (state.PROGRESS,))
        self.assertFalse(tenant_database.check_legacy(self.db, "ledger", None))
        cfg = {"mcs_login_id": "synthetic-user"}
        with self.assertRaises(mcs_tenant.TenantError):
            mcs_tenant.should_enroll(self.root, {}, cfg)
        with self.assertRaises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(self.root, cfg)
        self.assertFalse(mcs_tenant.registration_started(self.root))
        self.assertFalse((self.root / "device").exists())
