"""The local manual operator uses only synthetic GitHub, build, cf and public responses in these tests."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]):
    from scripts.development.manual_site import install_operator as operator

manual, cli = operator.manual, operator.cf_cli
COMMIT, ID = "a" * 40, 42
PREVIOUS = {"tag": "v1.5.2", "commit": "b" * 40}
CANDIDATE = {"tag": "v1.5.3", "commit": COMMIT}
PIN = {**CANDIDATE, "release_id": ID, "tag_object": COMMIT}
BEFORE = "10000000-0000-4000-8000-000000000001"
AFTER = "20000000-0000-4000-8000-000000000002"
HOST = "machisoi-manual.phcs.workers.dev"
REASON = "合成の配備確認"


def variable_reply(value):
    return 0, "HTTP/2 200 OK\n\n" + json.dumps({"name": "MACHISOI_MANUAL_PUBLIC", "value": value})


class OperatorTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home, self.work = self.root / "home", self.root / "private"
        self.home.mkdir()
        self.receipts = self.home / ".machisoi-manual"
        self.plan = self.work / "plan.json"
        checkout = self.root / "repo"
        here = checkout / "manual_site"
        package = here / "node_modules/marked"
        package.mkdir(parents=True)
        (here / cli.CONFIG).write_bytes(manual.config())
        (here / "package-lock.json").write_text('{"packages":{"node_modules/marked":{"version":"1.2.3"}}}')
        (package / "package.json").write_text('{"version":"1.2.3"}')
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "TMPDIR": str(self.root), "PATH": "synthetic",
                                                   "GH_TOKEN": "synthetic-do-not-log"}, clear=True))
        self.enterContext(patch.object(manual, "ROOT", checkout))
        self.enterContext(patch.object(manual, "HERE", here))
        self.enterContext(patch.object(operator, "PREVIOUS", PREVIOUS))
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.err = self.enterContext(redirect_stderr(StringIO()))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("real command")))
        self.enterContext(patch.object(manual, "HTTPSConnection", side_effect=AssertionError("real connection")))
        self.enterContext(patch.object(manual.time, "sleep", side_effect=AssertionError("unexpected retry")))
        self.head, self.dirty = COMMIT, b""
        self.variable_access = {"total_count": 1, "variables": [{"name": "CAREBOARD_PUBLIC"}]}
        self.ref = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": COMMIT}}
        self.release = {"id": ID, "tag_name": CANDIDATE["tag"], "draft": False, "prerelease": False, "immutable": True}
        self.publisher = {"distribution": "mac-reinstall", "release": PIN, "receipt_sha256": "b" * 64,
                          "asset_ids": {"receipt.json": 31, "image.png": 32}}
        self.current, self.active = PREVIOUS, BEFORE
        self.domain = {"enabled": True, "previews_enabled": False, "url": "https://" + HOST}
        self.markers = {BEFORE: manual.marker(PREVIOUS), AFTER: manual.marker(CANDIDATE)}
        self.site = {"index.html": b"synthetic", "install/index.html": b"setup", "404.html": b"absent",
                     "_headers": b"/*\n  Cache-Control: no-cache\n", "version.json": manual.encode(CANDIDATE).encode()}
        self.enterContext(patch.object(manual, "SITE_FILES", set(self.site)))
        self.failure = None
        self.after_upload = lambda: None
        self.writes, self.reads, self.commands = [], [], []
        self.variable = (1, 'HTTP/2 404 Not Found\n\n{"message":"Not Found"}')
        self.variable_reads = []
        self.gh_api = operator.demo.gh_api
        self.enterContext(patch.object(subprocess, "check_output", side_effect=self.git))
        self.enterContext(patch.object(subprocess, "run", side_effect=self.build))
        self.gh = self.enterContext(patch.object(operator.demo, "gh_api", side_effect=self.github))
        self.verifier = self.enterContext(patch.object(operator.install, "verify_public", return_value=self.publisher))
        self.sources = self.enterContext(patch.object(manual, "select_sources", side_effect=self.material))
        self.enterContext(patch.object(manual, "public_version", side_effect=lambda: self.current))
        self.enterContext(patch.object(operator.demo, "_fetch", side_effect=self.fetch))
        self.cf = self.enterContext(patch.object(cli, "run", side_effect=self.cloudflare))

    def git(self, command, **options):
        self.assertEqual(options["cwd"], manual.ROOT)
        if command == ["git", "rev-parse", "--verify", "HEAD^{commit}"]:
            return self.head + "\n"
        self.assertEqual(command, ["git", "status", "--porcelain"])
        return self.dirty

    def github(self, *args, allow_missing=False):
        self.assertEqual(args[:2], ("--hostname", "github.com"))
        prefix = "repos/127yuta/machisoi/"
        self.assertTrue(args[-1].startswith(prefix))
        path = args[-1][len(prefix):]
        if path == "actions/variables?per_page=1":
            self.assertFalse(allow_missing)
            return self.variable_access
        if path == "actions/variables/MACHISOI_MANUAL_PUBLIC":
            self.assertTrue(allow_missing)
            self.variable_reads.append(tuple(self.writes))
            # Exercise the shared 404 handling without running gh.
            reply = subprocess.CompletedProcess([], *self.variable, stderr="")
            with patch.object(subprocess, "run", return_value=reply):
                return self.gh_api(*args, allow_missing=allow_missing)
        self.assertEqual(allow_missing, path == "releases/tags/v1.5.3")
        return {
            "git/ref/heads/main": self.ref,
            "tags?per_page=100&page=1": [{"name": "v1.5.3", "commit": {"sha": COMMIT}}],
            "releases/tags/v1.5.3": self.release,
            "git/ref/tags/v1.5.3": {"ref": "refs/tags/v1.5.3", "object": {"type": "commit", "sha": COMMIT}},
        }[path]

    def material(self, api, commit, path):
        self.assertEqual((api, commit), (operator.github, COMMIT))
        self.assertTrue(path.is_relative_to(self.root))
        path.mkdir()

    def build(self, command, **options):
        self.assertEqual(options["cwd"], manual.HERE)
        self.assertEqual(set(options["env"]), {"HOME", "PATH", "TMPDIR"})
        self.assertNotEqual(options["env"]["HOME"], str(self.home))
        self.assertTrue(options["check"])
        self.commands.append(command[:2])
        if command == ["npm", "test"]:
            if self.failure == "test":
                raise subprocess.CalledProcessError(1, command)
            return
        self.assertEqual(command[:3], ["node", "build.mjs", "--source"])
        self.assertEqual(command[3].name, "manual-source")
        self.assertEqual(command[4], "--out")
        self.assertEqual(command[6:], ["--tag", "v1.5.3", "--commit", COMMIT])
        for name, content in self.site.items():
            path = command[5] / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(content)

    def cloudflare(self, stage, action, *values, dry_run=False):
        self.assertEqual((stage / cli.CONFIG).read_bytes(), cli.config("machisoi-manual", "404-page"))
        if dry_run:
            self.assertEqual((action, values), ("deploy", (self.markers[AFTER], "v1.5.3")))
            return cli.Reply(None if self.failure == "rehearsal" else 0)
        if action == "worker":
            return cli.Reply(0, {"name": "machisoi-manual", "subdomain": self.domain})
        if action == "status":
            return cli.Reply(0, {"versions": [{"percentage": 100, "version_id": self.active}]})
        if action == "history":
            return cli.Reply(0, [{"versions": [{"percentage": 100, "version_id": version}]}
                                 for version in (self.active, BEFORE)])
        if action == "version":
            if self.failure == "not-visible" and values[0] == AFTER:
                return cli.Reply(1, error=100146)
            return cli.Reply(0, {"id": values[0], "annotations": {"workers/tag": self.markers[values[0]]}})
        self.assertIn(action, ("upload", "switch"))
        intent = self.receipts / f"v1.5.3-{action}.json"
        self.assertEqual(intent.stat().st_mode & 0o777, 0o600)
        receipt = json.loads(intent.read_bytes())
        self.assertEqual(receipt["reason"], REASON)
        self.assertIs(receipt["confirm_human"], True)
        self.assertEqual(receipt["plan"]["url"], "https://" + HOST)
        self.assertEqual(receipt["plan"]["release"], PIN)
        self.writes.append(action)
        if action == "upload":
            self.assertEqual(values, (manual.marker(CANDIDATE), "v1.5.3"))
            self.after_upload()
            return cli.Reply(None) if self.failure == action else cli.Reply(0, AFTER)
        self.assertEqual(values, (AFTER,))
        self.active, self.current = AFTER, CANDIDATE
        return cli.Reply(None) if self.failure == action else cli.Reply(0, {})

    def fetch(self, url):
        self.assertTrue(url.startswith(f"https://{HOST}/"))
        self.reads.append(url)
        path = url.removeprefix(f"https://{HOST}/")
        if path == "not-a-manual-page/":
            return 404, {}, self.site["404.html"]
        if not path or path.endswith("/"):
            path += "index.html"
        return 200, {"cache-control": "no-cache"}, b"wrong" if self.failure == "body" else self.site[path]

    def step(self, action, *, work=None, reason=REASON):
        argv = [action, "--work", str(work or self.work)]
        if action == "prepare":
            argv.extend(("--commit", COMMIT, "--release-id", str(ID)))
        elif action == "publish":
            argv.extend(("--confirm-human", "--reason", reason))
        result = operator.main(argv)
        self.assertNotIn("AssertionError", self.err.getvalue())
        return result

    def test_prepare_rebuild_publish_check_and_reopen_use_the_same_site_and_target(self):
        self.assertEqual(self.step("prepare"), 0)
        self.assertFalse(self.receipts.exists())
        self.assertEqual(self.work.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.plan.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.commands, [["npm", "test"], ["node", "build.mjs"]])
        self.assertEqual(self.writes, [])
        self.assertEqual(self.step("check"), 1)
        self.assertEqual(self.variable_reads, [])
        self.assertEqual(self.step("publish"), 0)
        self.assertEqual(self.verifier.call_count, 5)
        self.assertEqual(self.active, AFTER)
        self.assertEqual(len(self.reads), len(self.site) - 1)
        self.variable = variable_reply("off")
        self.assertEqual(self.step("check"), 0)
        self.assertEqual(self.step("publish"), 0)
        self.assertEqual(self.writes, ["upload", "switch"])
        self.assertEqual(self.variable_reads, [(), ("upload",)])
        self.assertEqual(self.receipts.stat().st_mode & 0o777, 0o700)
        confirmed = json.loads((self.receipts / "v1.5.3-confirmed.json").read_bytes())
        self.assertEqual(confirmed["version"], AFTER)
        self.assertEqual(confirmed["digest"], json.loads(self.plan.read_bytes())["digest"])
        self.assertEqual(list(self.work.iterdir()), [self.plan])
        for path in (*self.receipts.iterdir(), self.plan):
            self.assertNotIn("synthetic-do-not-log", path.read_text())
        self.assertNotIn("synthetic-do-not-log", self.out.getvalue() + self.err.getvalue())

    def test_publish_requires_explicit_human_confirmation_and_private_plan(self):
        with self.assertRaises(SystemExit):
            operator.main(["publish", "--work", str(self.work), "--reason", REASON])
        with self.assertRaises(SystemExit):
            operator.main(["publish", "--work", str(self.work), "--confirm-human"])
        for reason in (" ", "a\nb", "x" * 201):
            self.assertEqual(self.step("publish", reason=reason), 1)
        for env in ({"GITHUB_ACTIONS": "true"}, {"CLOUDFLARE_API_TOKEN": "synthetic"}):
            with patch.dict(os.environ, env):
                self.assertEqual(self.step("prepare"), 1)
        self.assertEqual(self.step("prepare", work=manual.ROOT / "bad"), 1)
        self.gh.assert_not_called()
        self.assertEqual(self.step("prepare"), 0)
        self.plan.chmod(0o644)
        self.assertEqual(self.step("publish"), 1)
        self.plan.chmod(0o600)
        other = self.work / "other"
        self.plan.rename(other)
        self.plan.symlink_to(other)
        self.assertEqual(self.step("publish"), 1)
        self.assertFalse(self.receipts.exists())
        self.assertEqual(self.writes, [])

    def test_checkout_main_receipt_dependency_and_build_are_required_before_any_write(self):
        for i, (obj, key, value) in enumerate(((self, "head", "b" * 40), (self, "dirty", b" M other"),
                                             (self, "failure", "test"), (self, "failure", "rehearsal"))):
            with self.subTest(value=value), patch.object(obj, key, value):
                self.assertEqual(self.step("prepare", work=self.root / str(i)), 1)
        with patch.dict(self.ref["object"], sha="b" * 40):
            self.assertEqual(self.step("prepare", work=self.root / "main"), 1)
        with patch.dict(self.release, immutable=False):
            self.assertEqual(self.step("prepare", work=self.root / "mutable"), 1)
        with patch.object(operator.install, "verify_public", side_effect=ValueError("synthetic-do-not-log")):
            self.assertEqual(self.step("prepare", work=self.root / "unverified"), 1)
            self.assertNotIn("synthetic-do-not-log", self.err.getvalue())
        self.assertEqual(self.step("prepare"), 0)
        with patch.dict(self.publisher, receipt_sha256="e" * 64):
            self.assertEqual(self.step("publish"), 1)
        with patch.dict(self.site, {"index.html": b"modified"}):
            self.assertEqual(self.step("publish"), 1)
        (manual.HERE / "node_modules/marked/package.json").write_text('{"version":"2.3.4"}')
        self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.writes, [])

    def test_unknown_previous_version_account_or_previews_are_never_eligible(self):
        self.assertEqual(self.step("prepare"), 0)
        for change in ({"url": "https://machisoi-manual.other.workers.dev"}, {"enabled": False},
                       {"previews_enabled": True}, {"previews_enabled": 0}, {"url": "https://machisoi-demo.phcs.workers.dev"}):
            with self.subTest(change=change), patch.dict(self.domain, change):
                self.assertEqual(self.step("publish"), 1)
        with patch.object(self, "current", dict(PREVIOUS, commit="c" * 40)):
            self.assertEqual(self.step("publish"), 1)
        with patch.dict(self.markers, {BEFORE: "wrong"}):
            self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.writes, [])

    def test_only_confirmed_missing_variable_allows_a_manual_upload(self):
        self.assertEqual(self.step("prepare"), 0)
        invalid = (True, 1, [], {}, None, "", " ", "ABC\n", "受付", "1ST", "a b", "A/B",
                   "MACHISOI_MANUAL_PUBLIC", "machisoi_manual_public")
        for unknown in (None, {}, {"total_count": 1, "variables": []},
                        *({"total_count": 1, "variables": [{"name": name}]} for name in invalid)):
            with self.subTest(unknown=unknown), patch.object(self, "variable_access", unknown):
                self.assertEqual(self.step("publish"), 1)
                self.assertEqual(self.writes, [])
                self.assertFalse(any(self.receipts.glob("*.json")))
        for reply in (variable_reply("off"), variable_reply("on"), variable_reply("unknown"), variable_reply(False),
                      (0, "HTTP/2 200 OK\n\n{}"), (0, "HTTP/2 200 OK\n\nnull"), (0, "HTTP/2 200 OK\n\ninvalid"),
                      (1, "HTTP/2 403 Forbidden\n\nsynthetic-do-not-log"), (1, "Not Found"), (0, "HTTP/2 404\n\n{}")):
            with self.subTest(reply=reply), patch.object(self, "variable", reply):
                self.assertEqual(self.step("publish"), 1)
                self.assertEqual(self.writes, [])
                self.assertFalse(any(self.receipts.glob("*.json")))
        self.assertNotIn("synthetic-do-not-log", self.out.getvalue() + self.err.getvalue())

    def test_malformed_listing_after_upload_prevents_switch(self):
        self.assertEqual(self.step("prepare"), 0)
        self.after_upload = lambda: setattr(self, "variable_access", {"total_count": 1, "variables": [{"name": True}]})
        self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.writes, ["upload"])
        self.assertEqual(self.variable_reads, [()])

    def test_hold_after_upload_prevents_switch_and_keeps_the_upload_receipt(self):
        self.assertEqual(self.step("prepare"), 0)
        self.after_upload = lambda: setattr(self, "variable", variable_reply("off"))
        self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.variable_reads, [(), ("upload",)])
        self.assertEqual(self.writes, ["upload"])
        self.assertEqual(self.active, BEFORE)
        self.assertEqual(sorted(p.name for p in self.receipts.iterdir()), ["v1.5.3-upload.json", "v1.5.3-uploaded.json"])

    def test_changed_main_after_upload_stops_before_switch(self):
        self.assertEqual(self.step("prepare"), 0)
        self.after_upload = lambda: self.ref["object"].update(sha="c" * 40)
        self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.writes, ["upload"])
        self.assertEqual(self.active, BEFORE)

    def test_preview_change_after_upload_stops_before_switch_and_no_success_is_recorded(self):
        self.assertEqual(self.step("prepare"), 0)
        self.after_upload = lambda: self.domain.update(previews_enabled=True)
        self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.writes, ["upload"])
        self.assertFalse((self.receipts / "v1.5.3-confirmed.json").exists())

    def test_uncertain_upload_cannot_be_replayed_from_a_fresh_plan(self):
        self.assertEqual(self.step("prepare"), 0)
        self.failure = "upload"
        self.assertEqual(self.step("publish"), 1)
        self.failure = None
        self.assertEqual(self.step("publish"), 1)
        other = self.root / "different"
        self.assertEqual(self.step("prepare", work=other), 0)
        self.assertEqual(self.step("publish", work=other), 1)
        self.assertEqual(self.writes, ["upload"])

    def test_missing_version_without_http_headers_is_not_retried_or_switched(self):
        self.assertEqual(self.step("prepare"), 0)
        self.failure = "not-visible"
        self.assertEqual(self.step("publish"), 1)
        self.assertEqual(self.writes, ["upload"])
        self.assertEqual(sum(item.args[1:] == ("version", AFTER) for item in self.cf.call_args_list), 1)

    def test_uncertain_switch_is_reconciled_only_by_reads_and_every_public_file_must_match(self):
        self.assertEqual(self.step("prepare"), 0)
        self.failure = "switch"
        self.assertEqual(self.step("publish"), 0)
        self.assertEqual(json.loads((self.receipts / "v1.5.3-confirmed.json").read_bytes())["version"], AFTER)
        intent = self.receipts / "v1.5.3-switch.json"
        original = intent.read_bytes()
        self.failure = "body"
        self.assertEqual(self.step("check"), 1)
        self.assertEqual(self.step("publish"), 1)
        self.failure = None
        self.assertEqual(self.step("check"), 0)
        self.assertEqual(intent.read_bytes(), original)
        self.assertEqual(self.writes, ["upload", "switch"])


if __name__ == "__main__":
    unittest.main()
