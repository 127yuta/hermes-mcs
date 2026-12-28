"""Exercise the local installer with synthetic accounts and an isolated, migrated home-care ledger."""
import argparse
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import account_setup
import homecare_catalog
import homecare_devices as devices
import homecare_passkeys as passkeys
import homecare_sessions as sessions
import homecare_store as store
import mcs_setup
import mcs_util
import notify_digest
import notify_sender
import remote_access_setup as remote
import remote_registration
import settings_cli
import setup_wizard
import slack_channel_setup


HOST = "workspace.example-tailnet.ts.net"
LOGIN = "owner@example.invalid"
DIRECT = {"tailnet_host": HOST, "viewer": "personal", "https_identity": "a" * 64}
OWNER = SimpleNamespace(login=LOGIN, personal_owner=True, key="b" * 64, owner="c" * 64, label="test")
FRESH = {"runtime_mode": "standalone", "install_args": ["--with-tailscale"]}


class WorkspaceWizardTests(unittest.TestCase):
    def wizard(self, cfg, answers=None):
        prompts = []
        def respond(prompt):
            output.write(prompt + "\n")
            key = prompt.split("設定項目: ", 1)[1].split()[0].rstrip(":")
            prompts.append(key)
            self.assertLess(len(prompts), 80, prompts)
            value = (answers or {}).get(key, "")
            return value.pop(0) if isinstance(value, list) else value

        output = io.StringIO()
        with redirect_stdout(output), patch("builtins.input", respond):
            setup_wizard.wizard(cfg)
        return prompts, output.getvalue()

    def test_new_setup_and_reentry_need_no_external_credentials(self):
        cfg = deepcopy(FRESH)
        for _ in range(2):
            prompts, text = self.wizard(cfg, {"mcs_login_id": "synthetic-login"})
            self.assertNotIn("notify_target", prompts)
            self.assertNotIn("notify_system_target", prompts)
            self.assertFalse(any(p.startswith(("notify.slack.", "notify.discord.", "notify.lineworks.")) for p in prompts))
            self.assertIn("まちそいだけで使う", text)
            self.assertEqual(cfg["notify_target"], "off")
            self.assertEqual(cfg["notify"], {"interactive": "off"})
            self.assertNotIn("notify_system_target", cfg)
            self.assertFalse(mcs_setup.validate_config(cfg)[0])

    def test_first_setup_explains_the_recommendations_and_keeps_saved_choices(self):
        cfg = deepcopy(FRESH)
        _, text = self.wizard(cfg, {"mcs_login_id": "synthetic-login"})
        self.assertIn("初めての方は 1 をおすすめします", text)
        self.assertIn("1. 必要な項目だけ設定する（推奨・Enter で選択）", text)
        self.assertIn("パスワードはここに入力しません", text)
        self.assertIn("1. まちそいだけで使う — 外部チャットへの通知なし（推奨・Enter で選択）", text)
        self.assertIn("患者通知を有効にすると", text)
        _, reopened = self.wizard(cfg)
        self.assertNotIn("投稿をどこで確認しますか", reopened)
        self.assertIn("Enter で保持", reopened)

    def test_local_choice_preserves_private_previsit_and_respects_both_approval_flags(self):
        for enabled, approved, active in ((True, True, True), (False, True, False),
                                          (True, False, False), (True, 1, False)):
            with self.subTest(enabled=enabled, approved=approved):
                existing = {"enabled": enabled, "owner_gate_approved": approved}
                cfg = {**deepcopy(FRESH), "mcs_login_id": "synthetic", "notify_target": "off",
                       "notify": {"interactive": "off"}, "private_previsit": deepcopy(existing)}
                prompts, text = self.wizard(cfg)
                self.assertEqual("訪問前の個別通知は継続" in text, active)
                self.assertEqual("承認済みの担当職員にLINE WORKSで患者情報" in text, active)
                self.assertEqual("まちそいだけで使う" in text, not active)
                self.assertEqual("外部チャットへの通知なし" in text, not active)
                self.assertNotIn("notify_target", prompts)
                self.assertNotIn("notify_system_target", prompts)
                self.assertEqual(cfg["notify_target"], "off")
                self.assertEqual(cfg["private_previsit"], existing)

    def test_back_then_optional_slack_never_treats_off_as_a_channel(self):
        cfg = {**deepcopy(FRESH), "mcs_login_id": "synthetic-login", "notify_target": "off",
               "notify": {"interactive": "off"}}
        fields = {"notify.interactive": ["", "2"], "self_posts": ["b", ""],
                  "notify_target": "slack:C1234567890", "notify_system_target": "slack:C1234567891",
                  "notify.slack.profile": "default", "notify.slack.application_id": "A1234567890",
                  "notify.slack.team_id": "T1234567890", "notify.slack.allowed_user_ids": "U1234567890",
                  "notify.slack.project_ids": "101"}
        prompts, _ = self.wizard(cfg, fields)
        self.assertEqual(prompts.count("notify.interactive"), 2)
        self.assertEqual(cfg["notify_target"], "slack:C1234567890")
        self.assertEqual(cfg["notify"]["interactive"], "slack")
        # The channel is copied into the card binding only after the installer verifies both routes.
        self.assertFalse(slack_channel_setup.preflight_errors(cfg)[0])
        plan = slack_channel_setup.plan(cfg)
        self.assertEqual(plan["roles"]["patient"]["id"], "C1234567890")
        self.assertEqual(plan["roles"]["system"]["id"], "C1234567891")
        verified = {"state": "verified", "plan": plan, "roles": plan["roles"]}
        with tempfile.TemporaryDirectory() as root, patch.object(slack_channel_setup, "read", return_value=verified):
            cfg = slack_channel_setup.candidate(root, cfg)
        self.assertEqual(cfg["notify"]["slack"]["channel_id"], "C1234567890")
        self.assertFalse(mcs_setup.validate_config(cfg)[0])
        prior = deepcopy(cfg)
        self.wizard(cfg)
        self.assertEqual(cfg, prior)

    def test_text_only_can_send_system_alerts_without_patient_messages(self):
        for target, fields in (
            ("slack:C1234567891", {"notify.slack.profile": "test", "notify.slack.application_id": "A1234567890",
                                   "notify.slack.team_id": "T1234567890", "notify.slack.allowed_user_ids": "U1234567890",
                                   "notify.slack.project_ids": "101"}),
            ("discord:1234567890", {"notify.discord.profile": "test", "notify.discord.application_id": "1234567891",
                                    "notify.discord.guild_id": "1234567892", "notify.discord.allowed_user_ids": "1234567893",
                                    "notify.discord.project_ids": "101"}),
        ):
            with self.subTest(target=target):
                cfg = {**deepcopy(FRESH), "mcs_login_id": "synthetic-login"}
                prompts, text = self.wizard(cfg, {**fields, "notify.interactive": "off", "notify_target": ["off", "off"],
                                                  "notify_system_target": ["b", target]})
                self.assertEqual(prompts.count("notify_system_target"), 2)
                self.assertNotIn("daily_digest.enabled", prompts)
                self.assertIn("エラーや動作状況を送るチャンネルID", text)
                self.assertFalse(slack_channel_setup.preflight_errors(cfg)[0])
                self.assertFalse(slack_channel_setup.required(cfg))
                self.assertEqual(cfg["notify_target"], "off")
                self.assertEqual(cfg["notify"]["interactive"], "off")
                transport, channel = target.split(":")
                self.assertEqual(cfg["notify"][transport]["channel_id"], channel)
                self.assertFalse(setup_wizard.workspace_only(cfg))
                self.assertEqual(notify_sender.target(cfg, "run_failed"), target)
                self.assertIsNone(notify_sender.target(cfg, "message"))
                prior = deepcopy(cfg)
                self.wizard(cfg)
                self.assertEqual(cfg, prior)

    def test_saved_digest_waits_for_patient_delivery_in_both_setup_modes(self):
        saved = {"enabled": True, "include_names": True, "hour_jst": 7, "scope": "all",
                 "compact_with_periodic": False, "skip_when_quiet": False}
        for detail in ("recommended", "detailed"):
            with self.subTest(detail=detail):
                cfg = {"runtime_mode": "hermes", "mcs_login_id": "synthetic", "notify_target": "off",
                       "notify": {"interactive": "off"}, "notify_system_target": "discord:1234567890",
                       "daily_digest": deepcopy(saved)}
                prompts, _ = self.wizard(cfg, {"setup_detail": detail})
                self.assertFalse(any(p.startswith("daily_digest.") for p in prompts))
                self.assertEqual(cfg["daily_digest"], saved)
                self.assertEqual(settings_cli.morning_delivery(cfg), "なし")
                self.assertEqual(notify_digest.maybe_enqueue(None, cfg, now=172800), 0)
                prompts, _ = self.wizard(cfg, {"setup_detail": detail, "notify_target": "discord:1234567891"})
                self.assertIn("daily_digest.enabled", prompts)
                self.assertEqual(cfg["daily_digest"], saved)
                self.assertEqual(settings_cli.morning_delivery(cfg), "日次サマリーを単独で送信")

    def test_back_from_system_route_can_reselect_board_only(self):
        cfg = {**deepcopy(FRESH), "mcs_login_id": "synthetic-login", "notify_target": "off",
               "notify": {"interactive": "off"}}
        prompts, _ = self.wizard(cfg, {"notify.interactive": ["off", "local"], "notify_target": ["off", "b"],
                                      "notify_system_target": ["b"]})
        self.assertEqual(prompts.count("notify.interactive"), 2)
        self.assertEqual(prompts.count("notify_system_target"), 1)
        self.assertTrue(setup_wizard.workspace_only(cfg))
        self.assertNotIn("notify_system_target", cfg)

    def test_explicit_system_or_summary_routes_are_preserved(self):
        for settings in ({"notify_system_target": "discord:123456789"},
                         {"periodic_summary": {"enabled": True, "target": "slack:C1234567890"}},
                         {"notify": {"interactive": "slack"}}, {"notify_target": "local"}):
            self.assertFalse(setup_wizard.workspace_default(settings))


class LocalSetupCommandTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        root = stack.enter_context(tempfile.TemporaryDirectory())
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        self.output.isatty = lambda: True
        stack.enter_context(patch.object(sys, "stdin", Mock(isatty=lambda: True)))
        stack.enter_context(patch.object(mcs_util, "HOME", root))
        stack.enter_context(patch.object(mcs_setup, "HOME", root))
        stack.enter_context(patch.object(mcs_setup, "CONF_PATH", str(Path(root) / "config.json")))
        stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected subprocess")))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected connection")))

    def configure(self, *, interactive, account_result):
        self.stack.enter_context(patch.object(mcs_setup, "_init_config_snapshot",
                                              return_value=(deepcopy(FRESH), ("existing", None))))
        for method in ("_init_store_secrets", "_init_store_api_keys", "_init_reselect_provider", "cmd_check"):
            self.stack.enter_context(patch.object(mcs_setup, method, return_value=0))
        for method in ("wizard_optional_features", "wizard_drug_map", "offer_sdc_enrollment"):
            self.stack.enter_context(patch.object(setup_wizard, method))
        key_setup = self.stack.enter_context(patch("api_key_setup.run", return_value=0))
        self.stack.enter_context(patch("cloud_cli.pending_key_presence", return_value={}))
        def respond(prompt):
            self.assertTrue(interactive, "non-interactive setup should not ask for consent")
            return "はい" if "設定項目: setup.save" in prompt else ""
        self.stack.enter_context(patch("builtins.input", side_effect=respond))
        def hidden(prompt):
            self.assertTrue(interactive)
            self.assertNotIn("synthetic", prompt)
            return "synthetic" if "setup.confirm_login_id" in prompt else ""
        self.stack.enter_context(patch("getpass.getpass", side_effect=hidden))
        self.stack.enter_context(patch.object(slack_channel_setup, "run_setup",
                                              side_effect=AssertionError("unexpected Slack setup")))
        save = self.stack.enter_context(patch.object(mcs_setup, "_init_save_config"))
        def accounts(args):
            self.assertEqual(save.call_count, 1)
            self.assertFalse(args.skip_mcs)
            self.assertEqual(args.account_mode, "local-staff")
            return account_result
        call = self.stack.enter_context(patch.object(mcs_setup, "cmd_accounts", side_effect=accounts))
        result = mcs_setup.main(["init", "--login-id", "synthetic", *([] if interactive else ["--yes"])])
        cfg = save.call_args.args[0]
        self.assertEqual(cfg["notify_target"], "off")
        self.assertNotIn("notify_system_target", cfg)
        self.assertEqual(cfg["install_args"], ["--with-tailscale"])
        self.assertEqual(call.call_count, int(interactive))
        # The optional key dialog is independent of the notification surface:
        # interactive init opens it for board-only use as well, --yes never does.
        self.assertEqual(key_setup.call_count, int(interactive))
        return result

    def test_interactive_setup_enters_staff_registration_after_saving(self):
        self.assertEqual(self.configure(interactive=True, account_result=0), 0)
        self.assertIn("公開の証明書台帳", self.output.getvalue())
        self.assertNotIn("独立接続: Slack", self.output.getvalue())
        self.assertIn("初期設定が完了しました", self.output.getvalue())

    def test_incomplete_interactive_setup_keeps_a_resume_command(self):
        self.assertEqual(self.configure(interactive=True, account_result=1), 1)
        self.assertIn("mcs setup accounts", self.output.getvalue())
        self.assertNotIn("初期設定が完了しました", self.output.getvalue())

    def test_yes_is_not_consent_to_issue_a_certificate_or_enroll(self):
        self.assertEqual(self.configure(interactive=False, account_result=1), 0)
        self.assertIn("mcs setup accounts", self.output.getvalue())
        self.assertNotIn("初期設定が完了しました", self.output.getvalue())

    def stub_diagnostics(self, cfg):
        self.stack.enter_context(patch.object(mcs_setup, "_diagnostic_config", return_value=cfg))
        for target in ("service_runtime_gate.check_runtime", "mcs_setup.check_environment", "service_management.script_drift"):
            self.stack.enter_context(patch(target, return_value=([], [])))
        for target in ("mcs_setup._root_permission_errors", "setup_check_warnings._queue_warnings",
                       "setup_check_warnings._journal_warnings", "setup_check_warnings._slack_channel_warnings"):
            self.stack.enter_context(patch(target, return_value=[]))
        for target in ("setup_check_warnings._install_progress_warning", "jev_model_updates.cached_notice",
                       "environment_diagnostics.jev_notice"):
            self.stack.enter_context(patch(target, return_value=None))

    def test_postinstall_requires_the_administrator_even_when_all_other_probes_succeed(self):
        cfg = {**deepcopy(FRESH), "notify_target": "off", "mcs_login_id": "synthetic", "mcs_account_user_id": 77}
        self.stub_diagnostics(cfg)
        self.assertEqual(mcs_setup.main(["check", "--offline"]), 0)
        self.assertIn("初期設定が残っ", self.output.getvalue())
        self.assertIn("mcs setup accounts", self.output.getvalue())
        self.assertEqual(mcs_setup.main(["check", "--offline", "--require-accounts"]), 1)
        cfg["install_args"] = []
        self.assertEqual(mcs_setup.main(["check", "--offline", "--require-accounts"]), 0)

    def test_postinstall_accepts_an_explicit_stop_without_forgetting_tailscale(self):
        cfg = {**deepcopy(FRESH), "notify_target": "off", "mcs_login_id": "synthetic", "mcs_account_user_id": 77}
        self.stub_diagnostics(cfg)
        path = Path(mcs_setup.CONF_PATH)
        self.stack.enter_context(patch.object(mcs_util, "CONF_PATH", str(path)))
        self.stack.enter_context(patch.object(mcs_util, "load_config_checked", return_value=cfg))
        self.stack.enter_context(patch.object(remote, "tailscale_cli", return_value="/stub/tailscale"))
        self.stack.enter_context(patch.object(remote, "workspace_socket", return_value=path.with_suffix(".sock")))
        self.stack.enter_context(patch.object(remote, "has_publication", return_value=False))
        for access in (DIRECT, {"tailnet_host": HOST, "viewer": "staff"}):
            with self.subTest(viewer=access["viewer"]):
                cfg["remote_access"] = deepcopy(access)
                path.write_text(json.dumps(cfg))
                path.chmod(0o600)
                service = Mock(return_value=0)
                args = SimpleNamespace(off=True, port=None, route_settings=None)
                self.assertEqual(remote.command(args, services=service), 0)
                service.assert_called_once_with(args)
                cfg.clear()
                cfg.update(json.loads(path.read_bytes()))
                self.assertEqual(cfg["remote_access"], {})
                self.assertEqual(cfg["install_args"], ["--with-tailscale"])
                self.assertEqual(account_setup.branch(cfg), "mcs-only")
                self.assertEqual(account_setup.branch(cfg, "local-staff"), "local-staff")
                self.assertEqual(mcs_setup.main(["check", "--offline", "--require-accounts"]), 0)

    def test_settings_list_guides_first_install_and_restart_to_staff_setup(self):
        path = Path(mcs_setup.CONF_PATH)
        self.stack.enter_context(patch.object(mcs_util, "CONF_PATH", str(path)))
        self.stack.enter_context(patch.object(settings_cli, "_credential_state", return_value={
            "slack": False, "discord": False, "lineworks": False}))
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                cfg = {**deepcopy(FRESH), "mcs_login_id": "synthetic", "notify_target": "off"}
                if stopped:
                    cfg["remote_access"] = {}
                path.write_text(json.dumps(cfg))
                path.chmod(0o600)
                before = path.read_bytes()
                with redirect_stdout(io.StringIO()) as out, patch("cli_args._columns", return_value=40):
                    out.isatty = lambda: True
                    self.assertEqual(settings_cli.main(["list"]), 0)
                self.assertEqual(path.read_bytes(), before)
                screen = out.getvalue()
                self.assertEqual("固定URLとテナント管理者の初回設定" in screen, not stopped)
                self.assertEqual("固定URLの再開" in screen, stopped)
                commands = [line.strip() for line in screen.splitlines() if line.strip().startswith("mcs setup accounts")]
                self.assertEqual(commands, ["mcs setup accounts --local-staff" if stopped else "mcs setup accounts"])
                with patch.object(mcs_setup, "cmd_accounts", return_value=0) as accounts:
                    self.assertEqual(mcs_setup.main(commands[0].split()[2:]), 0)
                self.assertEqual(account_setup.branch(cfg, accounts.call_args.args[0].account_mode), "local-staff")

    def test_previsit_disclosure_is_independent_of_regular_destinations(self):
        self.stack.enter_context(patch.object(settings_cli, "_credential_state", return_value={}))
        for target in ("off", "discord:1234567890"):
            with self.subTest(target=target):
                cfg = {**deepcopy(FRESH), "notify_target": "off", "notify_system_target": target,
                       "private_previsit": {"enabled": True, "owner_gate_approved": True}}
                before = deepcopy(cfg)
                with redirect_stdout(io.StringIO()) as preview, patch("builtins.input", return_value=""):
                    self.assertFalse(setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={}))
                with redirect_stdout(io.StringIO()) as listing:
                    settings_cli._print_list(cfg, as_json=False)
                for screen in (preview.getvalue(), listing.getvalue()):
                    self.assertIn("訪問前の個別通知は有効", screen)
                    self.assertIn("承認済みの担当職員にLINE WORKSで患者情報", screen)
                    self.assertNotIn("外部チャットへ通知しません", screen)
                self.assertEqual(cfg, before)

    def test_save_distinguishes_system_alerts_from_an_independent_summary(self):
        cfg = {**deepcopy(FRESH), "notify_target": "off", "notify_system_target": "discord:1234567890",
               "notify": {"interactive": "off"},
               "daily_digest": {"enabled": True, "include_names": True},
               "periodic_summary": {"enabled": True, "target": "discord:1234567891"}}
        with patch("builtins.input", return_value=""):
            self.assertFalse(setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={}))
        preview = " ".join(self.output.getvalue().split())
        self.assertIn("動作状況・エラー通知先: discord:1234567890", preview)
        self.assertIn("患者ごとの通知はオフ", preview)
        self.assertNotIn("通知する情報: 患者名", preview)
        self.assertIn("朝のまとめ通知: 患者通知の送り先がないため配信しません", preview)
        self.assertNotIn("朝のまとめ通知: 有効", preview)
        self.assertNotIn("朝のまとめ通知: オン", preview)
        self.assertIn("まとめ配信: 有効（患者名と要約を含みます） / 専用の送り先: discord:1234567891", preview)
        self.assertEqual(settings_cli.morning_delivery(cfg), "まとめ配信")


class AdministratorTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.path = store.default_path(self.home)
        self.registry = homecare_catalog.registry(["pharmacy"])
        self.db = store.connect(self.path, self.registry.modules)
        self.addCleanup(self.db.close)
        self.cfg = {**deepcopy(FRESH), "mcs_account_user_id": 77, "mcs_login_id": "synthetic",
                    "notify_target": "off"}
        self.calls = []

    def enroll_browser(self, address, *, qr):
        """Represent the on-device user after the real registration window takes the private link."""
        self.assertTrue(address.startswith("https://" + HOST + ":8443/enroll#t="))
        self.calls.append("qr" if qr else "open")
        self.token = address.split("#t=", 1)[1]
        cookie, staff = sessions.redeem(self.db, self.token, LOGIN, registry=self.registry,
                                        peer=OWNER, name="合成管理者")
        self.assertTrue(staff["admin"])
        self.assertEqual(staff["staff_id"], 1)
        if self.register_key:
            policy = devices.policy(self.db, OWNER)
            key = SimpleNamespace(digest="e" * 64, point=b"\x04" + bytes(64), count=0,
                                  backup_eligible=True, credential_id="AQ")
            passkeys.register(self.db, OWNER, policy, cookie, None, 1, HOST, passkeys.for_member(self.db, 1, HOST), key)
        return True

    def setup_accounts(self, *answers, register_key=True, login=LOGIN, on_present=None):
        self.register_key = register_key
        def run_remote(args, *, services):
            self.calls.append("show" if args.url else "publish")
            self.assertEqual(args.tailnet_https, not args.url)
            if not args.url:
                self.assertNotIn("remote_access", self.cfg)
                self.cfg["remote_access"] = deepcopy(DIRECT)
            return 0
        output = io.StringIO()
        with (redirect_stdout(output), patch("builtins.input", side_effect=answers),
              patch.object(mcs_setup, "HOME", str(self.home)), patch.object(mcs_util, "HOME", str(self.home)),
              patch.object(mcs_util, "load_config_checked", side_effect=lambda **kw: deepcopy(self.cfg)),
              patch.object(remote, "command", run_remote),
              patch.object(remote, "device_login", return_value=login),
              patch.object(remote, "tailscale_cli", return_value="stub"),
              patch.object(remote, "workspace_socket", return_value=self.home / "stub.sock"),
              patch.object(remote, "_direct_ready", return_value=OWNER),
              patch.object(remote.tailnet_https, "answers", return_value=True),
              patch.object(remote_registration, "available", return_value=True),
              patch.object(remote_registration, "present", on_present or self.enroll_browser),
              patch.object(mcs_setup, "cmd_browser", side_effect=AssertionError("unexpected MCS login"))):
            result = mcs_setup.cmd_accounts(argparse.Namespace(account_mode=None, skip_mcs=False, staff_id=None))
        text = output.getvalue()
        for private in (LOGIN, "合成管理者", "#t=", "トークン:", getattr(self, "token", "never-a-real-token")):
            self.assertNotIn(private, text)
        return result, text

    def test_blank_or_missing_mcs_login_never_turns_on_the_url(self):
        code, text = self.setup_accounts("")
        self.assertEqual(code, 1)
        self.assertIn("公開の証明書台帳", text)
        self.assertIn("Enter だけでは固定URLは有効になりません", text)
        del self.cfg["mcs_account_user_id"]
        self.assertEqual(self.setup_accounts("n")[0], 1)
        self.assertEqual(self.calls, [])
        self.assertNotIn("remote_access", self.cfg)

    def test_first_admin_chooses_consent_separately_from_the_installation(self):
        self.assertEqual(self.setup_accounts("2")[0], 1)
        self.assertEqual(self.calls, [])
        self.assertNotIn("remote_access", self.cfg)
        self.assertEqual(self.setup_accounts("1", "1", "")[0], 0)
        self.assertEqual(self.calls, ["publish", "open"])

    def test_qr_admin_and_repeat_use_the_existing_registration(self):
        self.assertIn("固定URL", account_setup.setup_warning(self.cfg, self.home))
        code, text = self.setup_accounts("はい", "2", "")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.calls, ["publish", "qr"])
        self.assertIn("このMacを共用する場合に推奨", text)
        self.assertIn("端末の顔認証や指紋認証", text)
        self.assertIn("ブックマーク", text)
        self.assertIn("remote-device --help", text)
        self.assertIsNone(account_setup.setup_warning(self.cfg, self.home))
        self.assertEqual(self.setup_accounts("")[0], 0)
        self.assertEqual(self.calls, ["publish", "qr", "show"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM staff_enrollments").fetchone()[0], 1)
        self.assertEqual(self.setup_accounts("", login="other@example.invalid")[0], 1)
        self.assertEqual(passkeys.administrator_state(self.db, "other.example-tailnet.ts.net"), "needs_passkey")
        devices.revoke(self.db, OWNER.key)
        self.assertIsNotNone(account_setup.setup_warning(self.cfg, self.home))
        self.assertEqual(self.setup_accounts("", "0")[0], 1)

    def test_paused_registration_and_missing_key_resume_without_another_administrator(self):
        self.assertEqual(self.setup_accounts("y", "0")[0], 1)
        self.assertEqual(self.calls, ["publish"])
        self.assertIn("未登録", account_setup.setup_warning(self.cfg, self.home))
        self.assertEqual(self.setup_accounts("", "1", "", register_key=False)[0], 1)
        self.assertIn("パスキー", account_setup.setup_warning(self.cfg, self.home))
        self.assertEqual(self.setup_accounts("", "3", "")[0], 1)
        self.assertEqual(self.setup_accounts("", "2", "")[0], 0)
        self.assertEqual(self.calls, ["publish", "show", "open", "show", "show", "qr"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM staff").fetchone()[0], 1)
        self.db.execute("UPDATE staff_passkeys SET revoked_at=1")
        self.assertIsNotNone(account_setup.setup_warning(self.cfg, self.home))

    def test_inactive_or_ordinary_staff_are_never_promoted(self):
        self.cfg["remote_access"] = deepcopy(DIRECT)
        self.db.execute("INSERT INTO staff(name,active,admin,tailscale_login,version,created_at,updated_at)"
                        " VALUES('合成職員',1,0,?,1,1,1)", (LOGIN,))
        for active, admin in ((1, 0), (0, 1)):
            self.db.execute("UPDATE staff SET active=?,admin=?", (active, admin))
            self.assertEqual(self.setup_accounts("")[0], 1)
            self.assertEqual(tuple(self.db.execute("SELECT active,admin FROM staff").fetchone()), (active, admin))
        self.assertEqual(self.calls, ["show", "show"])
        self.assertFalse(self.db.execute("SELECT 1 FROM staff_enrollments").fetchone())

    def test_changed_origin_during_registration_never_reports_success(self):
        def change_host(url, *, qr):
            done = self.enroll_browser(url, qr=qr)
            self.cfg["remote_access"]["tailnet_host"] = "other.example-tailnet.ts.net"
            return done
        result, text = self.setup_accounts("はい", "2", "", on_present=change_host)
        self.assertEqual(result, 1)
        self.assertIn("再確認", text)
        self.assertNotIn("ブックマーク", text)

    def test_missing_database_is_not_initialized_by_a_probe(self):
        self.cfg["remote_access"] = deepcopy(DIRECT)
        other = self.home / "missing"
        self.assertIn("台帳", account_setup.setup_warning(self.cfg, other))
        self.assertFalse(other.exists())

    def test_presentation_failure_never_falls_back_to_secrets_in_the_console(self):
        present = Mock(return_value=False)
        # The iPhone QR offered after a failure on this Mac is declined.
        code, text = self.setup_accounts("y", "1", "2", on_present=present)
        self.assertEqual(code, 1)
        self.assertEqual(present.call_count, 1)
        self.assertNotIn(present.call_args.args[0], text)
        self.assertEqual(passkeys.administrator_state(self.db, HOST), "empty")

    def test_failure_on_this_mac_offers_the_qr_dialog_never_the_console(self):
        present = Mock(return_value=False)
        code, text = self.setup_accounts("y", "1", "", on_present=present)
        self.assertEqual(code, 1)
        self.assertEqual([call.kwargs["qr"] for call in present.call_args_list], [False, True])
        for call in present.call_args_list:
            self.assertNotIn(call.args[0], text)
        self.assertEqual(passkeys.administrator_state(self.db, HOST), "empty")
