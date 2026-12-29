"""Drive the delivery of the demo against synthetic GitHub, Cloudflare and HTTP answers. Nothing leaves this machine."""
import contextlib
import dataclasses
from datetime import UTC, datetime, timedelta
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve()
spec = importlib.util.spec_from_file_location("careboard_fixture", HERE.with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
SCRIPT = HERE.parents[2] / "scripts/development/careboard_demo/cloudflare/deploy.py"
spec = importlib.util.spec_from_file_location("careboard_deploy", SCRIPT)
delivery = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = delivery  # dataclasses look their module up while it loads
spec.loader.exec_module(delivery)
layout = delivery.site_layout

REPO, WORKER = "example/board", "machisoi-demo"
URL = f"https://{WORKER}.example.workers.dev/"
OLD_COMMIT, COMMIT, OLD_GENERATOR, GENERATOR = (letter * 40 for letter in "abcd")
OLD_INPUTS, INPUTS = "1" * 64, "2" * 64
EDITION = "2026-12-23"
PRIVATE = ("synthetic-token", "0123456789abcdef0123456789abcdef", "owner@example.invalid")
CI = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": REPO, "GITHUB_SHA": GENERATOR,
      "GITHUB_RUN_ID": "9", "GITHUB_SERVER_URL": "https://github.com", "CAREBOARD_PUBLIC": "on"}
LOCAL = {"GH_REPO": REPO}


def version_file(tag="v1.5.2", commit=COMMIT, generator=GENERATOR, inputs=INPUTS, page="new", **extra):
    version = {"format": layout.FORMAT, "tag": tag, "commit": commit, "generator": {"commit": generator, "inputs": inputs},
               "manifest": f"assets/manifest/{'a' * 64}.json", "files": {"index.html": layout.digest(page.encode())},
               "map": {"edition": EDITION}, **extra}
    return layout.canonical(version) + b"\n"


OLD = version_file("v1.5.1", OLD_COMMIT, OLD_GENERATOR, OLD_INPUTS, "old")
NEW = version_file()


def digest(body):
    return layout.site_digest(json.loads(body))


class World:
    """One GitHub repository, one Worker and its visitors. Every answer of a service also carries private details."""
    def __init__(self, *live):
        self.versions, self.history, self.commands = {}, [], []
        self.release, self.commit, self.tag_object, self.order = "v1.5.2", COMMIT, "commit", "ahead"
        self.issues, self.runs, self.now = [], [], 0
        self.checkout = GENERATOR, INPUTS
        self.github = self.network = True
        self.artifact = None
        self.refused, self.ignored = set(), set()
        self.checks = {}     # (script, live tag) -> exit code, or a list of them in order
        self.before = lambda arguments: None
        for body in live:
            self.history.append(self.upload(body))

    def upload(self, body, tag=None):
        version = f"{len(self.versions) + 1:08x}-0000-4000-8000-000000000000"
        self.versions[version] = (body, tag or f"cb-{digest(body)[:16]}")
        return version

    @property
    def live(self):
        return self.versions[self.history[-1]][0] if self.history else None

    @property
    def changes(self):
        """Commands that change what is stored or shown."""
        return [cmd[0] for cmd in self.commands if cmd[0] in ("deploy", "upload", "switch")]

    def api(self, *arguments, allow_missing=False):
        path = arguments[-1]
        if not self.github:
            raise delivery.GitHubError("rate limit for " + " ".join(PRIVATE))
        if path.endswith("/tags?per_page=100&page=1"):
            return [{"name": self.release, "commit": {"sha": self.commit or COMMIT}}]
        if path.endswith("/releases/tags/" + self.release) and allow_missing:
            return {"tag_name": self.release, "id": 7, "draft": False, "prerelease": False}
        if "/git/ref/tags/" in path:
            if self.commit is None:
                raise delivery.GitHubError("Not Found")
            return {"ref": f"refs/tags/{self.release}", "object": {"type": "commit", "sha": self.commit}}
        if "/issues?" in path:
            return [self.issues]
        if "/compare/" in path:
            return {"status": self.order}
        if "/runs?" in path:
            return {"workflow_runs": self.runs}
        raise AssertionError(path)

    def fetch(self, url):
        if not self.network:
            raise OSError("no route for " + " ".join(PRIVATE))
        if url == URL + "version.json" and self.live:
            return 200, {}, self.live
        return 404, {}, b""

    def cf(self, folder, action, *args, dry_run=False):
        reply = delivery.cf_cli.Reply
        request = ("rehearse" if dry_run else action, *args)
        self.commands.append(request)
        self.before(request)
        if action in self.refused:
            return reply(1, error=9106)
        if action in self.ignored:
            return reply(None)
        if dry_run:
            if action != "deploy":
                raise AssertionError(request)
            return reply(0)
        if action == "status":
            return reply(0, self.deployment(self.history[-1])) if self.history else reply(1, error=10007)
        if action == "history":
            return reply(0, [self.deployment(version) for version in reversed(self.history)])
        if action == "worker":
            return reply(0, {"name": WORKER, "subdomain": {"url": URL.rstrip("/"), "enabled": True, "previews_enabled": False}})
        if action == "version":
            return reply(0, {"id": args[0], "metadata": {"author_email": PRIVATE[2]},
                             "annotations": {"workers/tag": self.versions[args[0]][1]}})
        if action in ("upload", "deploy"):
            version = self.upload((folder / "site/version.json").read_bytes())
            if action == "upload":
                return reply(0, version)
            self.history.append(version)
            return reply(0, {"id": version, "url": URL})
        if action == "switch":
            self.history.append(args[0])
            return reply(0, self.deployment(args[0]))
        raise AssertionError(request)

    @staticmethod
    def deployment(version):
        return {"versions": [{"version_id": version, "percentage": 100}], "author_email": PRIVATE[2]}

    def node(self, script, *arguments):
        self.now += 20
        answer = self.checks.get((script, json.loads(self.live)["tag"]), 0)
        return answer.pop(0) if isinstance(answer, list) else answer

    def sleep(self, seconds):
        self.now += seconds

    def tools(self, **changes):
        tools = delivery.Tools(self.api, self.fetch, self.cf, self.node, lambda site: True, lambda: self.checkout,
                               clock=lambda: self.now, sleep=self.sleep, artifact=self.artifact)
        return dataclasses.replace(tools, **changes)


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.settings(URL)
        self.pin = self.root / "map_input.json"
        self.pin.write_text(json.dumps({"region": "kyushu", "edition": EDITION, "bytes": 10, "sha256": "a" * 64}))
        self.enterContext(patch.object(delivery.map_input, "PIN_PATH", self.pin))

    def new_folder(self):
        return Path(tempfile.mkdtemp(dir=self.root))

    def settings(self, url, **changes):
        folder = self.new_folder()
        cli = delivery.cf_cli
        raw = cli.config(WORKER)
        self.assertEqual((SCRIPT.parent / cli.CONFIG).read_bytes(), raw)
        config = json.loads(raw.removeprefix(b"export default ").removesuffix(b";\n"))
        config["worker"].update(changes)
        (folder / cli.CONFIG).write_text("export default " + json.dumps(config, indent=2) + ";\n")
        (folder / "site.json").write_text(json.dumps({"worker": WORKER, "url": url}))
        return folder

    def run_command(self, world, name, *arguments, env=CI, folder=None, **tools):
        output = self.new_folder()
        report, printed = output / "report.json", io.StringIO()
        notice_file, fallback_file = output / "notice.json", output / "fallback.json"
        env = {**env, "GITHUB_OUTPUT": str(output / "outputs")} if env.get("GITHUB_ACTIONS") else env
        extra = ["--notice", str(notice_file)]
        if env.get("GITHUB_ACTIONS") and name == "plan":
            extra += ["--fallback-notice", str(fallback_file)]
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = delivery.main([name, *map(str, arguments), "--output" if name == "plan" else "--evidence",
                                  str(report), *extra],
                                 tools=world.tools(**tools), env=env, folder=folder or self.folder)
        outputs = (output / "outputs").read_text() if "GITHUB_OUTPUT" in env else ""
        notice_text = notice_file.read_text() if notice_file.is_file() else ""
        fallback_text = fallback_file.read_text() if fallback_file.is_file() else ""
        for private in PRIVATE:
            self.assertNotIn(private, printed.getvalue() + report.read_text() + outputs + notice_text + fallback_text)
        result = json.loads(report.read_text())
        self.assertNotIn("error", result)
        self.assertEqual(code, delivery.EXIT[result["state"]])
        result["outputs"] = dict(line.split("=", 1) for line in outputs.splitlines())
        result["notice"] = json.loads(result["outputs"].get("notice", "null"))
        if notice_text:
            # A run by hand cannot write issues: its notice must always be the silence record.
            expectation = result["notice"] if env.get("GITHUB_ACTIONS") else {"action": "none"}
            self.assertEqual(json.loads(notice_text), expectation)
            result["notice_file"] = json.loads(notice_text)
        if fallback_text:
            self.assertEqual(json.loads(fallback_text), json.loads(result["outputs"]["fallback"]))
            result["fallback_file"] = json.loads(fallback_text)
        return result

    def plan(self, world, **options):
        return self.run_command(world, "plan", **options)

    def deliver(self, world, plan, body=NEW, *, route="ci", extra=(), site=None, expected=None, **options):
        if site is None:
            site = self.new_folder()
            (site / "version.json").write_bytes(body)
        path = self.new_folder() / "plan.json"
        path.write_text(json.dumps(plan))
        return self.run_command(world, "deploy", "--site", site, "--plan", path, "--digest", expected or digest(body),
                                "--route", route, *extra, **options)

    def assertEnd(self, result, state, reason):
        self.assertEqual((result["state"], result["reason"]), (state, reason))


class ConvergenceTest(DeliveryTest):
    def mac_release(self, live=OLD):
        world = World(live)
        world.release = "v1.5.3"
        self.official = {**CI, "GITHUB_REPOSITORY": "127yuta/machisoi"}
        self.site = version_file(world.release)
        self.public = {"tag_name": world.release, "id": 7, "draft": False, "prerelease": False,
                       "target_commitish": COMMIT, "immutable": True}
        self.pin = {"tag": world.release, "commit": COMMIT, "tag_object": COMMIT, "release_id": 7}
        self.proof = {"distribution": "mac-reinstall", "release": self.pin, "receipt_sha256": "a" * 64,
                      "asset_ids": {"manual-start.png": 81, "machisoi-v1.5.3-mac-ci-75-install-76.json": 82}}
        original = world.api

        def github(*arguments, allow_missing=False):
            if arguments == ("repos/127yuta/machisoi/releases/tags/v1.5.3",):
                return self.public
            if arguments == ("repos/127yuta/machisoi/git/ref/heads/v1.5.3",) and allow_missing:
                return None
            return original(*arguments, allow_missing=allow_missing)

        world.api = github
        self.verify = self.enterContext(patch.object(delivery.release_install_only, "verify_public",
                                                    return_value=self.proof))
        return world

    def test_official_mac_release_rechecks_the_same_public_receipt_and_switches_once(self):
        world = self.mac_release(version_file("v1.5.2", OLD_COMMIT, OLD_GENERATOR, OLD_INPUTS, "old"))
        plan = self.plan(world, env=self.official)
        self.assertEnd(plan, "needed", "outdated")
        # The workflow passes the serialized plan, not the in-process receipt.
        expected = json.loads(plan["outputs"]["plan"])
        self.assertEqual(expected["install_receipt"], self.proof)
        self.assertEnd(self.deliver(world, expected, self.site, env=self.official), "deployed", "verified")
        self.assertEqual(self.verify.call_count, 3)
        for read, pin, document in (entry.args for entry in self.verify.call_args_list):
            self.assertEqual((pin, document), (self.pin, self.public))
            self.assertIsNone(read("git/ref/heads/v1.5.3", allow_missing=True))
        self.assertEnd(self.plan(world, env=self.official), "noop", "current")
        self.assertEqual(world.changes, ["upload", "switch"])
        self.assertEqual(world.live, self.site)

    def test_release_notification_never_rebuilds_the_previous_release_while_publication_is_pending(self):
        live = version_file("v1.5.2", COMMIT, OLD_GENERATOR, OLD_INPUTS, "old")
        world = World(live)
        env = dict(CI, GITHUB_REPOSITORY="127yuta/machisoi", GITHUB_EVENT_NAME="workflow_dispatch", REQUESTED_RELEASE_ID="8")
        release = {"tag_name": "v1.5.3", "id": 8, "draft": False, "prerelease": False}

        def github(*args, **options):
            if args[-1].endswith("/tags?per_page=100&page=1"):
                return [{"name": "v1.5.3", "commit": {"sha": "e" * 40}}, *world.api(*args, **options)]
            if args[-1].endswith("/releases/tags/v1.5.3"):
                self.assertTrue(options["allow_missing"])
                return pending
            return world.api(*args, **options)

        # The newer tag exists, but its release is still 404, a draft or a prerelease.
        for pending in (None, dict(release, draft=True), dict(release, prerelease=True)):
            with self.subTest(pending=pending):
                plan = self.plan(world, env=env, api=github)
                self.assertEnd(plan, "refused", "unconfirmed_release")
                self.assertEqual(plan["outputs"]["needed"], "false")
                self.assertNotIn("candidate", plan)
        self.assertEqual(world.commands, [])
        self.assertEqual(world.live, live)

    def test_only_an_unambiguous_dispatch_for_the_latest_release_can_request_delivery(self):
        world = World(NEW)
        env = dict(CI, GITHUB_EVENT_NAME="workflow_dispatch", REQUESTED_RELEASE_ID="7")
        self.assertEnd(self.plan(world, env=env), "refused", "unconfirmed_release")  # v1.5.2 is build-only
        world.release = "v1.5.4"
        for number in ("6", "8", "07", "7\n", "0", "9007199254740992"):
            with self.subTest(number=number):
                self.assertEnd(self.plan(world, env=dict(env, REQUESTED_RELEASE_ID=number)), "refused", "unconfirmed_release")
        for change in ({"GITHUB_EVENT_NAME": "schedule"}, {"GITHUB_EVENT_NAME": "workflow_run"},
                       {"PUBLISHER_RUN_ID": "71"}, {"PUBLISHER_RUN_ATTEMPT": "2"}):
            with self.subTest(change=change):
                self.assertEnd(self.plan(world, env={**env, **change}), "refused", "ambiguous_release_request")
        self.assertEqual(world.commands, [])
        plan = self.plan(world, env=env)
        self.assertEnd(plan, "needed", "outdated")
        self.assertEnd(self.deliver(world, plan, version_file(world.release), env=env), "deployed", "verified")
        self.assertEqual(world.changes, ["upload", "switch"])

    def test_forwarded_id_is_checked_before_upload_and_again_before_switching(self):
        world = self.mac_release(NEW)
        env = dict(self.official, GITHUB_EVENT_NAME="workflow_dispatch", REQUESTED_RELEASE_ID="7")
        plan = json.loads(self.plan(world, env=env)["outputs"]["plan"])
        self.assertEqual(plan["release"], self.pin)
        self.assertEqual(plan["install_receipt"], self.proof)
        changed = dict(env, REQUESTED_RELEASE_ID="8")
        self.assertEnd(self.deliver(world, plan, self.site, env=changed), "refused", "unconfirmed_release")
        self.assertEqual(world.commands, [])

        def replace_release(arguments):
            if arguments[0] == "upload":
                self.public["id"] = 8
        world.before = replace_release
        self.assertEnd(self.deliver(world, plan, self.site, env=env), "refused", "unconfirmed_release")
        self.assertEqual(world.changes, ["upload"])
        self.assertEqual(world.live, NEW)

    def test_unverified_mac_release_cannot_be_planned_or_delivered(self):
        world = self.mac_release()
        plan = self.plan(world, env=self.official)
        self.verify.side_effect = ValueError(PRIVATE[0])
        rejected = self.plan(world, env=self.official)
        self.assertEnd(rejected, "refused", "github_answer")
        self.assertEqual(rejected["outputs"]["needed"], "false")
        self.assertEnd(self.deliver(world, plan, self.site, env=self.official), "refused", "github_answer")
        self.assertEqual(world.commands, [])
        self.assertEqual(world.live, OLD)

    def test_only_official_names_resolve_to_the_same_mac_release_and_require_its_receipt(self):
        world = self.mac_release()
        plan = self.plan(world, env=self.official)
        self.verify.side_effect = ValueError(PRIVATE[0])
        for name in ("127Yuta/MachiSoi", "127yuta/hermes-mcs", "YusukeTakuma/HERMES-MCS"):
            for env, route in (({"GH_REPO": name}, "local"), ({**CI, "GITHUB_REPOSITORY": name}, "ci")):
                with self.subTest(name=name, route=route):
                    self.verify.reset_mock()
                    self.assertEqual(delivery._repository(env), self.official["GITHUB_REPOSITORY"])
                    self.assertEnd(self.plan(world, env=env), "refused", "github_answer")
                    self.assertEnd(self.deliver(world, plan, self.site, env=env, route=route), "refused", "github_answer")
                    self.assertEqual(self.verify.call_count, 2)
        self.assertEqual(world.commands, [])
        for name in ("other/MachiSoi", "example/hermes-mcs", "127yuta/machisoi-test", "yusuketakuma/machisoi"):
            self.assertEqual(delivery._repository({"GH_REPO": name}), name)

    def test_changed_mac_receipt_blocks_upload_and_is_checked_again_before_switch(self):
        world = self.mac_release()
        plan = self.plan(world, env=self.official)
        missing = {key: value for key, value in plan.items() if key != "install_receipt"}
        self.assertEnd(self.deliver(world, missing, self.site, env=self.official), "held", "release_changed")
        self.verify.return_value = dict(self.proof, receipt_sha256="b" * 64)
        self.assertEnd(self.deliver(world, plan, self.site, env=self.official), "held", "release_changed")
        self.assertEqual(world.commands, [])
        self.verify.return_value = self.proof

        def replace_attachment(arguments):
            if arguments[0] == "upload":
                self.verify.return_value = dict(self.proof, asset_ids={**self.proof["asset_ids"], "manual-start.png": 83})
        world.before = replace_attachment
        self.assertEnd(self.deliver(world, plan, self.site, env=self.official), "held", "release_changed")
        self.assertEqual(world.changes, ["upload"])
        self.assertEqual(world.live, OLD)

    def test_other_versions_and_repositories_keep_their_existing_delivery_path(self):
        official = {**CI, "GITHUB_REPOSITORY": "127yuta/machisoi"}
        with patch.object(delivery.release_install_only, "verify_public") as verify:
            for tag, env in (("v1.5.2", official), ("v1.5.4", official), ("v1.5.3", CI)):
                with self.subTest(tag=tag, repo=env["GITHUB_REPOSITORY"]):
                    world = World(OLD)
                    world.release = tag
                    plan = self.plan(world, env=env)
                    self.assertNotIn("install_receipt", plan)
                    self.assertEnd(self.deliver(world, plan, version_file(tag), env=env), "deployed", "verified")
                    self.assertEqual(world.changes, ["upload", "switch"])
            verify.assert_not_called()

    def test_an_older_release_never_goes_to_the_new_worker(self):
        world = World()
        world.release, world.commit, world.network = "v1.5.1", OLD_COMMIT, False
        plan = self.plan(world)
        self.assertEnd(plan, "disabled", "before_launch")
        self.assertEqual((plan["outputs"]["needed"], plan["notice"]), ("false", {"action": "none"}))
        self.assertEqual(world.commands, [])

    def test_the_first_release_waits_for_the_two_site_delivery_but_monitoring_still_reports_a_missing_site(self):
        world = World()
        plan = self.plan(world)
        self.assertEnd(plan, "disabled", "awaiting_first_delivery")
        self.assertEqual((plan["outputs"]["needed"], plan["notice"]), ("false", {"action": "none"}))
        for check in ({"FULL": "true"}, {"GITHUB_EVENT_NAME": "schedule"}):
            self.assertEnd(self.plan(world, env={**CI, **check}), "held", "worker_missing")
        world.release = "v1.5.3"
        self.assertEnd(self.plan(world), "held", "worker_missing")
        self.assertEqual(world.changes, [])

    def test_a_missed_event_is_made_up_once_by_the_next_comparison(self):
        world = World(OLD)
        plan = self.plan(world)
        self.assertEnd(plan, "needed", "outdated")
        self.assertEqual((plan["outputs"]["needed"], plan["outputs"]["tag"]), ("true", "v1.5.2"))
        result = self.deliver(world, plan)
        self.assertEnd(result, "deployed", "verified")
        self.assertEqual(world.live, NEW)
        self.assertEqual(world.changes, ["upload", "switch"])
        self.assertEqual((result["version"], result["previous_version"]), (world.history[1], world.history[0]))
        self.assertEqual(result["candidate"]["map_edition"], EDITION)
        again = self.plan(world)
        self.assertEnd(again, "noop", "current")
        self.assertEqual(again["outputs"]["needed"], "false")

    def test_two_requests_for_one_release_deliver_it_once(self):
        world = World(OLD)
        first, second = self.plan(world), self.plan(world)
        self.assertEnd(self.deliver(world, first), "deployed", "verified")
        self.assertEnd(self.deliver(world, second), "noop", "current")
        self.assertEqual(world.changes.count("switch"), 1)

    def test_a_map_edition_change_alone_is_reconciled_once(self):
        world = World(version_file(map={"edition": "2026-12-22"}))
        env = {**CI, "GITHUB_EVENT_NAME": "schedule"}
        plan = self.plan(world, env=env)
        self.assertEnd(plan, "needed", "outdated")
        self.assertEqual((plan["public"]["map_edition"], plan["candidate"]["map_edition"]),
                         ("2026-12-22", EDITION))
        self.assertEnd(self.deliver(world, plan, world.live, env=env), "refused", "candidate_mismatch")
        self.assertEnd(self.deliver(world, plan, env=env), "deployed", "verified")
        self.assertEnd(self.plan(world, env=env), "noop", "current")
        self.assertEqual(world.changes, ["upload", "switch"])

    def test_a_map_edition_change_respects_freeze_and_existing_rollback_holds(self):
        world = World(version_file(map={"edition": "2026-12-22"}))
        self.assertEnd(self.plan(world, env={**CI, "CAREBOARD_PUBLIC": "frozen"}), "frozen", "frozen")
        key = layout.digest(layout.canonical([world.release, COMMIT, INPUTS]))
        notice = delivery.notice("restored", "smoke", CI, world.api, hold=[digest(NEW)[:16], key])
        world.issues = [{"number": 5, "body": notice["body"], "user": {"login": "github-actions[bot]"}}]
        self.assertEnd(self.plan(world), "held", "hold")
        self.assertEqual(world.commands, [])

    def test_unverified_editions_do_not_enter_the_plan(self):
        for edition in (PRIVATE[0], "2026-02-29", "20261223", None):
            with self.subTest(edition=edition):
                self.assertEnd(self.plan(World(version_file(map={"edition": edition}))), "broken", "public_version")
        self.pin.write_text("{}")
        self.assertEnd(self.plan(World(NEW)), "refused", "map_input")

    def test_a_changed_generator_that_makes_the_same_site_is_recorded_once(self):
        world = World(NEW)
        world.checkout = "e" * 40, "3" * 64
        body = version_file(generator="e" * 40, inputs="3" * 64)
        self.assertEqual(digest(body), digest(NEW))
        plan = self.plan(world)
        self.assertEnd(plan, "needed", "outdated")
        self.assertEnd(self.deliver(world, plan, body, env={**CI, "GITHUB_SHA": "e" * 40}), "deployed", "verified")
        self.assertEnd(self.plan(world), "noop", "current")

    def test_an_unrelated_commit_on_main_needs_no_delivery(self):
        world = World(NEW)
        world.checkout = "e" * 40, INPUTS
        self.assertEnd(self.plan(world), "noop", "current")

    def test_an_old_run_never_replaces_a_newer_release_or_generator(self):
        world = World(OLD)
        plan = self.plan(world)
        world.release, world.commit = "v1.5.3", "e" * 40
        self.assertEnd(self.deliver(world, plan), "superseded", "newer_release")
        world = World(OLD)
        plan = self.plan(world)
        world.history.append(world.upload(version_file(generator="e" * 40, inputs="3" * 64)))
        self.assertEnd(self.deliver(world, plan), "superseded", "public_changed")
        world.order = "behind"
        self.assertEnd(self.plan(world), "superseded", "newer_generator")
        self.assertEqual(world.changes, [])

    def test_branches_that_split_do_not_block_the_generator_on_main(self):
        world = World(OLD)
        world.order = "diverged"
        self.assertEnd(self.plan(world), "needed", "outdated")

    def test_a_release_during_the_upload_stops_before_visitors_are_moved(self):
        world = World(OLD)
        plan = self.plan(world)

        def publish(arguments):
            if arguments[0] == "upload":
                world.release, world.commit = "v1.5.3", "e" * 40
        world.before = publish
        self.assertEnd(self.deliver(world, plan), "superseded", "newer_release")
        self.assertEqual(world.live, OLD)


class PublisherTest(DeliveryTest):
    def setUp(self):
        super().setUp()
        repo = {"id": 23, "full_name": "127yuta/machisoi", "owner": {"id": 15}}
        self.env = dict(CI, GITHUB_EVENT_NAME="workflow_run", GITHUB_REPOSITORY=repo["full_name"],
                        GITHUB_REPOSITORY_ID="23", GITHUB_REPOSITORY_OWNER_ID="15",
                        PUBLISHER_RUN_ID="71", PUBLISHER_RUN_ATTEMPT="2")
        path = ".github/workflows/release-publish.yml"
        self.run_info = {"id": 71, "run_attempt": 2, "event": "workflow_run", "status": "completed",
                         "conclusion": "success", "head_branch": "main", "head_sha": GENERATOR, "path": path,
                         "workflow_id": 89, "repository": repo, "head_repository": dict(repo)}
        names = ("route", "identify", "package", "authorize-publish", "publish", "verify-register")
        self.jobs = [{"id": 100 + i, "name": name, "run_id": 71, "run_attempt": 2, "head_sha": GENERATOR,
                      "status": "completed", "conclusion": "success" if name == "route" else "skipped"}
                     for i, name in enumerate(names)]
        self.responses = {"actions/workflows/release-publish.yml": {"id": 89, "path": path, "state": "active"},
                          "actions/runs/71": self.run_info,
                          "actions/runs/71/attempts/2/jobs?per_page=100": {"total_count": 6, "jobs": self.jobs}}
        # v1.5.3 is not public yet. A comparison now would update the generator of v1.5.2.
        self.world = World(version_file("v1.5.2", COMMIT, OLD_GENERATOR, OLD_INPUTS, "old"))
        self.requests = []
        original = self.world.api

        def github(*args, **options):
            path = args[-1].removeprefix("repos/127yuta/machisoi/")
            self.requests.append(path)
            return self.responses[path] if path in self.responses else original(*args, **options)

        self.world.api = github

    def registered(self, tag="v1.5.4"):
        with patch.object(sys, "path", [str(HERE.parent), *sys.path]):
            from test_manual_publish import registration

        for job in self.jobs:
            job["conclusion"] = "success"
        self.world.release = tag
        self.record = registration()
        for key in ("record", "verification"):
            self.record[key]["source"].update(tag=tag, commit=COMMIT, tag_oid=COMMIT)
        self.record["record"]["release"]["source_commit"] = COMMIT
        self.public = {"tag_name": tag, "id": 42, "draft": False, "prerelease": False, "immutable": True}
        now = datetime.now(UTC)
        self.item = {"id": 162, "name": "publication-record", "expired": False,
                     "created_at": (now - timedelta(hours=1)).isoformat(),
                     "expires_at": (now + timedelta(days=1)).isoformat(),
                     "workflow_run": {"id": 71, "head_branch": "main", "head_sha": GENERATOR,
                                      "repository_id": 23, "head_repository_id": 23}}
        self.responses.update({
            "actions/runs/71/artifacts?name=publication-record&per_page=100": {"total_count": 1, "artifacts": [self.item]},
            "actions/artifacts/162": self.item,
            "releases/tags/" + tag: self.public,
        })
        self.pack_record()
        self.world.artifact = self.download

    def pack_record(self, **extra):
        self.archive = fixture.zipped({"publication-record.json": json.dumps(self.record).encode(), **extra})
        self.item.update(size_in_bytes=len(self.archive), digest="sha256:" + layout.digest(self.archive))

    def download(self, repo, number):
        self.assertEqual((repo, number), ("127yuta/machisoi", 162))
        return self.archive

    def test_routing_only_does_not_compare_or_redeploy_the_previous_release(self):
        plan = self.plan(self.world, env=self.env)
        self.assertEnd(plan, "disabled", "registration_skipped")
        self.assertEqual((plan["outputs"]["needed"], plan["notice"]), ("false", {"action": "none"}))
        self.assertEqual(self.requests, list(self.responses))
        self.assertEqual(self.world.commands, [])
        for event in ("workflow_dispatch", "schedule"):
            self.requests.clear()
            self.assertEnd(self.plan(self.world, env=dict(self.env, GITHUB_EVENT_NAME=event)), "needed", "outdated")
            self.assertTrue(self.responses.keys().isdisjoint(self.requests))

    def test_ambiguous_publisher_attempt_cannot_request_a_comparison(self):
        for target, change in ((self.env, {"PUBLISHER_RUN_ATTEMPT": "1"}),
                               (self.run_info["head_repository"], {"id": 24}),
                               (self.run_info, {"path": ".github/workflows/other.yml"}),
                               (self.jobs[0], {"conclusion": "skipped"}), (self.jobs[1], {"id": 100}),
                               (self.jobs[2], {"conclusion": "success"}), (self.jobs[-1], {"head_sha": COMMIT})):
            with self.subTest(change=change), patch.dict(target, change):
                plan = self.plan(self.world, env=self.env)
                self.assertEnd(plan, "refused", "github_answer")
                self.assertEqual(plan["outputs"]["needed"], "false")
        self.assertFalse(any(path.startswith("tags?") for path in self.requests))
        self.assertEqual(self.world.commands, [])

    def test_registered_attempt_is_checked_again_before_switching(self):
        self.registered("v1.5.2")
        plan = self.plan(self.world, env=self.env)
        self.assertEnd(plan, "needed", "outdated")
        self.assertEqual(plan["release"]["release_id"], 42)
        self.assertEnd(self.deliver(self.world, plan, env=self.env), "deployed", "verified")
        self.assertEqual(self.requests.count("actions/runs/71"), 3)
        self.assertEqual(self.requests.count("actions/artifacts/162"), 3)
        self.assertEqual(self.world.changes, ["upload", "switch"])

    def test_publisher_rerun_during_upload_leaves_the_old_worker_in_place(self):
        self.registered()
        plan = self.plan(self.world, env=self.env)
        before = self.world.live

        def rerun(arguments):
            if arguments[0] == "upload":
                self.run_info["run_attempt"] = 3
        self.world.before = rerun
        self.assertEnd(self.deliver(self.world, plan, version_file("v1.5.4"), env=self.env), "refused", "github_answer")
        self.assertEqual(self.world.changes, ["upload"])
        self.assertEqual(self.world.live, before)

    def test_pending_registered_release_never_selects_the_older_install_only_release(self):
        self.registered()
        self.responses["tags?per_page=100&page=1"] = [
            {"name": "v1.5.4", "commit": {"sha": COMMIT}}, {"name": "v1.5.3", "commit": {"sha": OLD_COMMIT}},
        ]
        self.responses["releases/tags/v1.5.3"] = dict(self.public, tag_name="v1.5.3", id=41)
        self.responses["git/ref/tags/v1.5.3"] = {"ref": "refs/tags/v1.5.3", "object": {"type": "commit", "sha": OLD_COMMIT}}
        for answer in (None, dict(self.public, draft=True), dict(self.public, prerelease=True),
                       dict(self.public, id=41), dict(self.public, immutable=False)):
            with self.subTest(answer=answer):
                self.responses["releases/tags/v1.5.4"] = answer
                plan = self.plan(self.world, env=self.env)
                self.assertEnd(plan, "refused", "unconfirmed_release")
                self.assertEqual(plan["outputs"]["needed"], "false")
                self.assertNotIn("candidate", plan)
        self.assertNotIn("releases/tags/v1.5.3", self.requests)
        self.assertEqual(self.world.commands, [])
        self.responses["releases/tags/v1.5.4"] = self.public
        plan = self.plan(self.world, env=self.env)
        self.assertEnd(plan, "needed", "outdated")
        self.assertEnd(self.deliver(self.world, plan, version_file("v1.5.4"), env=self.env), "deployed", "verified")
        self.assertEqual(self.world.changes, ["upload", "switch"])

    def test_registration_must_be_the_same_attempt_and_cannot_authorize_install_only(self):
        self.registered()
        for target, change in ((self.record["verification"], {"publisher_run_attempt": 1}),
                               (self.record["record"], {"github_release_id": 43}),
                               (self.record, {"dry_run": True})):
            with self.subTest(change=change), patch.dict(target, change):
                self.pack_record()
                self.assertEnd(self.plan(self.world, env=self.env), "refused", "unconfirmed_release")
        self.pack_record(**{"other.json": b"{}"})
        self.assertEnd(self.plan(self.world, env=self.env), "refused", "unconfirmed_release")
        self.pack_record()
        self.item["digest"] = "sha256:" + "0" * 64
        self.assertEnd(self.plan(self.world, env=self.env), "refused", "unconfirmed_release")
        self.registered("v1.5.3")
        self.assertEnd(self.plan(self.world, env=self.env), "refused", "unconfirmed_release")
        self.assertEqual(self.world.commands, [])

    def test_release_id_is_checked_again_before_upload_and_before_switch(self):
        self.registered()
        plan = self.plan(self.world, env=self.env)
        site = version_file("v1.5.4")
        before = self.world.live
        with patch.dict(self.public, id=43):
            self.assertEnd(self.deliver(self.world, plan, site, env=self.env), "refused", "unconfirmed_release")
        self.assertEqual(self.world.commands, [])

        def replace_release(arguments):
            if arguments[0] == "upload":
                self.public["id"] = 43

        self.world.before = replace_release
        self.assertEnd(self.deliver(self.world, plan, site, env=self.env), "refused", "unconfirmed_release")
        self.assertEqual(self.world.changes, ["upload"])
        self.assertEqual(self.world.live, before)


class RefusalTest(DeliveryTest):
    def test_nothing_happens_until_the_owner_switches_delivery_on(self):
        for value, state, reason in (("", "disabled", "not_enabled"), ("yes", "disabled", "not_enabled"), ("frozen", "frozen", "frozen")):
            world = World(OLD)
            plan = self.plan(world, env={**CI, "CAREBOARD_PUBLIC": value})
            self.assertEnd(plan, state, reason)
            self.assertEqual((plan["outputs"]["needed"], plan["notice"]), ("false", {"action": "none"}))
            result = self.deliver(world, self.plan(world), env={**CI, "CAREBOARD_PUBLIC": value})
            self.assertEnd(result, state, "not_enabled")
            if value != "frozen":
                self.assertEnd(self.run_command(world, "rollback", env={**CI, "CAREBOARD_PUBLIC": value}), "refused", "not_enabled")
            self.assertEqual(world.commands, [])

    def test_playwright_must_be_installed_before_cf_runs(self):
        world = World(OLD)
        plan = self.plan(world)
        empty_demo = self.new_folder()
        with patch.object(delivery, "DEMO", empty_demo):
            for extra in ((), ("--dry-run",)):
                with self.subTest(extra=extra):
                    result = self.deliver(world, plan, extra=extra, node=delivery._node)
                    self.assertEnd(result, "refused", "playwright_not_installed")
        self.assertEqual(world.commands, [])

    def test_moved_deleted_and_older_tags_wait_for_a_person(self):
        same_tag = version_file("v1.5.2", OLD_COMMIT, OLD_GENERATOR, OLD_INPUTS)
        for live, reason in ((same_tag, "tag_moved"), (version_file("v1.10.0", OLD_COMMIT), "older_release")):
            result = self.plan(World(live))
            self.assertEnd(result, "held", reason)
            self.assertEqual(result["notice"]["action"], "create")
        world = World(OLD)
        plan = self.plan(world)
        world.commit = "e" * 40
        self.assertEnd(self.deliver(world, plan), "held", "tag_moved")
        world.commit = None
        self.assertEnd(self.deliver(world, plan), "refused", "github_unavailable")
        self.assertEqual(world.changes, [])

    def test_an_unanswered_question_changes_nothing(self):
        world = World(OLD)
        plan = self.plan(world)
        world.github = False
        self.assertEnd(self.plan(world), "refused", "github_unavailable")
        self.assertEnd(self.deliver(world, plan), "refused", "github_unavailable")
        world.github, world.network = True, False
        self.assertEnd(self.plan(world), "unknown", "public_unreachable")
        self.assertEnd(self.deliver(world, plan), "unknown", "public_unreachable")
        world.network, world.refused = True, {"status"}
        result = self.deliver(world, plan)
        self.assertEnd(result, "refused", "cloudflare_unavailable")
        self.assertEqual(result["cloudflare_codes"], [9106])
        self.assertEqual(world.changes, [])

    def test_only_the_planned_candidate_from_this_run_is_delivered(self):
        world = World(OLD)
        plan = self.plan(world)
        other = version_file(inputs="3" * 64)
        self.assertEnd(self.deliver(world, plan, other), "refused", "candidate_mismatch")
        self.assertEnd(self.deliver(world, plan, version_file(map={"edition": "2026-12-22"})), "refused", "candidate_mismatch")
        self.assertEnd(self.deliver(world, plan, env={**CI, "GITHUB_SHA": "e" * 40}), "refused", "candidate_mismatch")
        self.assertEnd(self.deliver(world, plan, expected="0" * 64), "refused", "digest_mismatch")
        self.assertEnd(self.deliver(world, plan, version_file(ci_only="synthetic_roads")), "refused", "artifact_invalid")
        self.assertEnd(self.deliver(world, plan, version_file(tag="HEAD")), "refused", "artifact_invalid")
        self.assertEnd(self.deliver(world, {**plan, "state": "held"}), "refused", "plan_not_needed")
        for env in ({**CI, "GITHUB_REF": "refs/heads/feature"}, LOCAL):
            self.assertEnd(self.deliver(world, plan, env=env), "refused", "wrong_route")
        self.assertEqual(world.commands, [])

    def test_a_changed_missing_or_extra_file_is_found_before_cf_starts(self):
        parts = dataclasses.replace(fixture.site_parts(), release={
            "tag": "v1.5.2", "commit": COMMIT, "generator": {"commit": GENERATOR, "inputs": INPUTS}})
        parts.region["edition"] = EDITION
        world = World(OLD)
        plan = self.plan(world)

        def damage(site, change):
            asset = next(site.glob("assets/worker/*/worker.js"))
            if change == "changed":
                asset.write_bytes(b"synthetic change")
            elif change == "missing":
                asset.unlink()
            elif change == "extra":
                (site / "extra.js").write_bytes(b"synthetic")
        for change in ("changed", "missing", "extra", "none"):
            with self.subTest(change):
                site = self.new_folder() / "site"
                layout.assemble(parts, site)
                body = (site / "version.json").read_bytes()
                damage(site, change)
                result = self.deliver(world, plan, body, site=site, inspect=delivery._inspect)
                if change == "none":
                    self.assertEnd(result, "deployed", "verified")
                else:
                    self.assertEnd(result, "refused", "artifact_invalid")
                    self.assertEqual(world.commands, [])

    def test_settings_that_could_cost_money_or_run_code_are_refused(self):
        for change in ({"entrypoint": "worker.js"}, {"cache": {"enabled": True}}, {"previewUrls": True}, {"routes": ["example.invalid/*"]},
                       {"observability": {"enabled": True}}, {"assets": {"directory": "."}}, {"name": "another"}):
            with self.subTest(change):
                self.assertEnd(self.plan(World(OLD), folder=self.settings(URL, **change)), "refused", "cf_settings")
        for url in ("http://example.invalid/", "https://example.invalid", "https://example.invalid/demo/", ""):
            with self.subTest(url):
                self.assertEnd(self.plan(World(OLD), folder=self.settings(url)), "refused", "site_settings")

    def test_a_worker_somebody_else_manages_is_left_alone(self):
        world = World()
        world.history = [world.upload(OLD, "made-by-hand")]
        self.assertEnd(self.deliver(world, self.plan(world)), "refused", "unmanaged_worker")
        shared = World(OLD)
        plan = self.plan(shared)
        shared.deployment = lambda version: {"versions": [{"version_id": version, "percentage": 50},
                                                          {"version_id": shared.upload(NEW), "percentage": 50}]}
        self.assertEnd(self.deliver(shared, plan), "refused", "shared_traffic")
        self.assertEqual(world.changes + shared.changes, [])


class FirstDeliveryTest(DeliveryTest):
    def setUp(self):
        super().setUp()
        self.folder = self.settings(None)

    def test_the_first_delivery_is_made_by_hand_and_reports_the_address(self):
        world = World()
        self.assertEnd(self.deliver(world, self.plan(world)), "refused", "first_delivery_is_manual")
        plan = self.plan(world, env=LOCAL)
        self.assertEnd(plan, "needed", "absent")
        result = self.deliver(world, plan, route="local", env=LOCAL)
        self.assertEnd(result, "deployed", "verified")
        self.assertEqual((result["url"], result["route"], result["previous_version"]), (URL, "local", None))
        self.assertEqual(world.changes, ["deploy"])

    def test_a_rehearsal_stops_before_the_account_is_asked(self):
        world = World()
        result = self.deliver(world, self.plan(world, env=LOCAL), route="local", env=LOCAL, extra=("--dry-run",))
        self.assertEnd(result, "checked", "dry_run")
        self.assertEqual([command[0] for command in world.commands], ["rehearse"])

    def test_a_broken_first_delivery_has_nothing_to_return_to(self):
        world = World()
        world.checks = {("smoke.mjs", "v1.5.2"): 1}
        result = self.deliver(world, self.plan(world, env=LOCAL), route="local", env=LOCAL)
        self.assertEnd(result, "restore_failed", "no_previous_version")
        self.assertEqual(result["hold"][0], digest(NEW)[:16])


class RecoveryTest(DeliveryTest):
    def attempt(self, world, **options):
        return self.deliver(world, self.plan(world), **options)

    def test_a_failure_before_the_switch_leaves_the_live_version(self):
        for refused, reason in (("upload", "upload"), ("switch", "switch")):
            world = World(OLD)
            world.refused = {refused}
            result = self.attempt(world)
            self.assertEnd(result, "failed", reason)
            self.assertNotIn("hold", result)
            self.assertEqual(world.live, OLD)

    def test_a_command_that_timed_out_is_judged_by_what_is_live(self):
        world = World(OLD)
        world.ignored = {"switch"}
        self.assertEnd(self.attempt(world), "failed", "switch")

        def finish(arguments):
            if arguments[0] == "switch":
                world.history.append(arguments[1])
        world.before = finish
        self.assertEnd(self.attempt(world), "deployed", "verified")

    def test_a_slow_change_over_is_given_time(self):
        world = World(OLD)
        world.checks = {("http_check.mjs", "v1.5.2"): [1, 75, 1, 0]}
        self.assertEnd(self.attempt(world), "deployed", "verified")

    def test_a_broken_version_is_replaced_once_and_not_delivered_again(self):
        for script, reason in (("http_check.mjs", "http_check"), ("smoke.mjs", "smoke")):
            world = World(OLD)
            world.checks = {(script, "v1.5.2"): 1}
            result = self.attempt(world)
            self.assertEnd(result, "restored", reason)
            self.assertEqual(world.live, OLD)
            self.assertEqual(result["restored_version"], world.history[0])
            self.assertEqual(world.changes.count("switch"), 2)

            notice = result["notice"]
            self.assertEqual(notice["action"], "create")
            world.issues = [{"number": 5, "body": notice["body"], "user": {"login": "github-actions[bot]"}}]
            waiting = self.plan(world)
            self.assertEnd(waiting, "held", "hold")
            self.assertEqual(waiting["notice"], {"action": "none"})
            # Another generator may proceed, but not with the very site that failed.
            world.checkout = "e" * 40, "3" * 64
            plan = self.plan(world)
            self.assertEnd(plan, "needed", "outdated")
            env = {**CI, "GITHUB_SHA": "e" * 40}
            same = version_file(generator="e" * 40, inputs="3" * 64)
            self.assertEnd(self.deliver(world, plan, same, env=env), "held", "hold")
            world.checks = {}
            fixed = self.deliver(world, plan, version_file(generator="e" * 40, inputs="3" * 64, page="fixed"), env=env)
            self.assertEnd(fixed, "deployed", "verified")
            self.assertEqual((fixed["notice"]["action"], fixed["notice"]["number"]), ("close", 5))
            # Closing the issue is the owner's permission to try the same version again.
            world.issues, world.checkout, world.order = [], (GENERATOR, INPUTS), "ahead"
            self.assertEnd(self.plan(world), "needed", "outdated")

    def test_an_undecided_check_never_moves_visitors_back(self):
        world = World(OLD)
        world.checks = {("smoke.mjs", "v1.5.2"): delivery.UNDECIDED}
        self.assertEnd(self.attempt(world), "unknown", "check_undecided")
        self.assertEqual(world.live, NEW)

    def test_a_failed_return_is_reported_as_such(self):
        world = World(OLD)
        world.checks = {("smoke.mjs", "v1.5.2"): 1, ("smoke.mjs", "v1.5.1"): 1}
        result = self.attempt(world)
        self.assertEnd(result, "restore_failed", "smoke")
        self.assertEqual(result["notice"]["action"], "create")

    def test_a_newer_delivery_during_the_check_is_not_undone(self):
        world = World(OLD)
        world.checks = {("smoke.mjs", "v1.5.2"): 1}
        newer = world.upload(version_file("v1.5.3", "e" * 40, page="newer"))
        plan = self.plan(world)

        def smoke(script, *arguments):
            code = World.node(world, script, *arguments)
            if code and world.now > delivery.SETTLE_SECONDS:
                world.history.append(newer)
            return code
        self.assertEnd(self.deliver(world, plan, node=smoke), "unknown", "live_changed")
        self.assertEqual(world.history[-1], newer)

    def test_failed_commands_still_write_notice_files_with_holds(self):
        world = World(OLD)
        world.checks = {("smoke.mjs", "v1.5.2"): 1}
        plan = self.plan(world)
        self.assertEqual(plan["fallback_file"]["action"], "create")
        site = self.new_folder()
        (site / "version.json").write_bytes(NEW)
        plan_path = self.new_folder() / "plan.json"
        plan_path.write_text(json.dumps(plan))
        evidence_path = self.new_folder() / "evidence.json"
        notice_path = self.new_folder() / "notices/deploy.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = delivery.main(
                ["deploy", "--site", str(site), "--plan", str(plan_path), "--digest", digest(NEW),
                 "--route", "ci", "--evidence", str(evidence_path), "--notice", str(notice_path)],
                tools=world.tools(), env=CI, folder=self.folder,
            )
        self.assertEqual(code, delivery.EXIT["restored"])
        written = json.loads(notice_path.read_text())
        self.assertEqual(written["action"], "create")
        self.assertIn(digest(NEW)[:16], written["body"])


class RollbackTest(DeliveryTest):
    def test_the_last_good_version_returns_and_the_left_one_is_held(self):
        world = World(OLD, NEW)
        result = self.run_command(world, "rollback")
        self.assertEnd(result, "rolled_back", "requested")
        self.assertEqual(world.live, OLD)
        world.issues = [{"number": 5, "body": result["notice"]["body"], "user": {"login": "github-actions[bot]"}}]
        self.assertEnd(self.plan(world), "held", "hold")
        # The version that was just left is not a good one to return to.
        self.assertEnd(self.run_command(world, "rollback"), "refused", "no_previous_version")

    def test_a_named_version_works_without_github_but_only_if_it_is_ours(self):
        world = World(OLD, NEW)
        world.github = False
        result = self.run_command(world, "rollback", "--version", world.history[0])
        self.assertEnd(result, "rolled_back", "requested")
        foreign = world.upload(NEW, "made-by-hand")
        self.assertEnd(self.run_command(world, "rollback", "--version", foreign), "refused", "no_previous_version")
        self.assertEnd(self.run_command(world, "rollback", "--version", "latest"), "refused", "version_id")

    def test_a_return_that_does_not_happen_or_help_is_not_a_success(self):
        world = World(OLD, NEW)
        world.refused = {"switch"}
        result = self.run_command(world, "rollback")
        self.assertEnd(result, "failed", "switch")
        self.assertIsNone(result["hold"])
        world.refused, world.checks = set(), {("smoke.mjs", "v1.5.1"): 1}
        self.assertEnd(self.run_command(world, "rollback"), "restore_failed", "smoke")

    def test_manual_rollback_is_allowed_while_frozen(self):
        world = World(OLD, NEW)
        frozen = {**CI, "CAREBOARD_PUBLIC": "frozen"}
        self.assertEnd(self.deliver(world, self.plan(World(OLD)), env=frozen), "frozen", "not_enabled")
        result = self.run_command(world, "rollback", env=frozen)
        self.assertEnd(result, "rolled_back", "requested")
        self.assertEqual(world.live, OLD)
        self.assertEqual(result["notice_file"]["action"], "create")


class WatchTest(DeliveryTest):
    def setUp(self):
        super().setUp()
        self.site = layout.render(fixture.site_parts())
        self.version = json.loads(self.site["version.json"])
        self.answers = {name.replace("index.html", ""): (200, self.headers(name), body) for name, body in self.site.items()}

    @staticmethod
    def headers(name):
        return {"content-security-policy": "frame-ancestors 'none'", "x-content-type-options": "nosniff",
                "cache-control": "public, max-age=31536000, immutable" if name.startswith("assets/")
                else "public, max-age=0, must-revalidate, no-transform"}

    def check(self, world=None, *arguments, answers=None, **options):
        world = world or World(OLD)
        answers = {**self.answers, **(answers or {})}
        world.checked = []

        def fetch(url):
            world.checked.append(url)
            return answers.get(url.removeprefix(URL), (404, {}, b""))
        return self.run_command(world, "check", *arguments, fetch=fetch, **options)

    def test_a_healthy_demo_is_recognized_without_credentials_or_the_large_files(self):
        world = World(OLD)
        self.assertEnd(self.check(world), "healthy", "verified")
        self.assertEqual(world.commands, [])
        self.assertFalse([url for url in world.checked if "/map/" in url or "/seed/" in url])

    def test_every_mixture_of_versions_is_a_fault(self):
        page, manifest = self.answers[""], self.version["manifest"]
        mixed = layout.canonical({**self.version, "map": {**self.version["map"], "edition": "2026-12-22"}}) + b"\n"
        assets = json.loads(self.site[manifest])["assets"]
        smallest = min(assets, key=lambda name: assets[name]["bytes"])
        long_lived = {"cache-control": "public, max-age=31536000, immutable"}
        for change, reason in (
                ({"version.json": (404, {}, b"")}, "public_version"), ({"version.json": (200, {}, b"<html>")}, "public_version"),
                ({"version.json": (200, {}, mixed)}, "manifest"),
                ({"": (200, page[1], page[2] + b"<script>")}, "page"),
                ({"": (200, {**page[1], "content-security-policy": ""}, page[2])}, "headers"),
                ({manifest: (404, {}, b"")}, "manifest"), ({manifest: (200, {}, self.site[manifest])}, "headers"),
                ({smallest: (200, {}, b"synthetic change")}, "asset"),
                ({"api/x": (200, {}, page[2])}, "missing_page"), ({"api/x": (404, long_lived, b"")}, "missing_page")):
            with self.subTest(reason=reason, change=list(change)):
                result = self.check(answers=change)
                self.assertEnd(result, "broken", reason)
                self.assertEqual(result["notice"]["action"], "create")

    def test_a_refusal_by_the_platform_is_not_a_fault_and_is_reported_the_second_time(self):
        for status in (403, 429, 503):
            world = World(OLD)
            result = self.check(world, answers={"": (status, {}, b"")})
            self.assertEnd(result, "unknown", "public_unreachable")
            self.assertEqual(result["notice"], {"action": "none"})
            for conclusion, action in (("success", "none"), ("failure", "create")):
                world.runs = [{"id": 9, "conclusion": "failure"}, {"id": 8, "conclusion": "cancelled"},
                              {"id": 7, "conclusion": conclusion}]
                self.assertEqual(self.check(world, answers={"": (status, {}, b"")})["notice"]["action"], action)
            self.assertEqual(world.commands, [])

    def test_the_full_check_also_works_through_the_screens(self):
        for code, state, reason in ((0, "healthy", "verified"), (1, "broken", "smoke"), (75, "unknown", "check_undecided")):
            world = World(OLD)
            world.checks = {("smoke.mjs", "v1.5.1"): code}
            self.assertEnd(self.check(world, "--full"), state, reason)

    def test_one_problem_is_one_issue_until_the_latest_release_is_healthy(self):
        world = World(OLD)
        broken = {"": (200, {}, b"synthetic")}
        first = self.check(world, answers=broken)["notice"]
        self.assertEqual(first["action"], "create")
        world.issues = [{"number": 5, "body": first["body"].replace("\n", "\r\n"), "user": {"login": "github-actions[bot]"}}]
        self.assertEqual(self.check(world, answers=broken)["notice"], {"action": "none"})
        other = self.check(world, answers={self.version["manifest"]: (404, {}, b"")})["notice"]
        self.assertEqual((other["action"], other["number"]), ("edit", 5))
        plan = self.new_folder() / "plan.json"
        for state, action in (("held", "none"), ("frozen", "none"), ("noop", "close")):
            plan.write_text(json.dumps({"state": state}))
            self.assertEqual(self.check(world, "--plan", plan)["notice"]["action"], action, state)

    def test_only_the_bots_own_issue_counts_and_a_damaged_one_stops_delivery(self):
        world = World(OLD)
        body = delivery.MARKER + "\nedited by hand"
        world.issues = [{"number": 4, "body": body, "user": {"login": "someone"}},
                        {"number": 5, "body": body, "user": {"login": "github-actions[bot]"}, "pull_request": {}}]
        self.assertEnd(self.plan(world), "needed", "outdated")
        world.issues.append({"number": 6, "body": body, "user": {"login": "github-actions[bot]"}})
        self.assertEnd(self.plan(world), "held", "issue_unreadable")

    def test_a_build_without_a_result_still_has_a_report(self):
        fallback = json.loads(self.plan(World(OLD))["outputs"]["fallback"])
        self.assertEqual(fallback["action"], "create")
        self.assertIn("`failed`", fallback["body"])

    def test_rollback_hold_is_persisted_even_when_confirmation_is_undecided(self):
        world = World(OLD, NEW)
        world.checks = {("smoke.mjs", "v1.5.1"): delivery.UNDECIDED}
        result = self.run_command(world, "rollback")
        self.assertEnd(result, "unknown", "check_undecided")
        self.assertEqual(result["notice"]["action"], "create")
        world.issues = [{"number": 5, "body": result["notice"]["body"], "user": {"login": "github-actions[bot]"}}]
        self.assertEnd(self.plan(world), "held", "hold")


class SettingsTest(unittest.TestCase):
    def test_repository_settings_match_the_demo_link(self):
        site = delivery.settings()
        self.assertEqual(site, {"worker": WORKER, "url": "https://machisoi-demo.phcs.workers.dev/"})
        readme = (delivery.REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"[ブラウザでまちそいを試す]({site['url']})", readme)


class CredentialTest(unittest.TestCase):
    def test_publication_record_download_uses_only_the_github_credential_and_verified_id(self):
        settings = {"GH_TOKEN": PRIVATE[0], "CLOUDFLARE_API_TOKEN": PRIVATE[1], "CLOUDFLARE_ACCOUNT_ID": PRIVATE[2]}
        with patch.dict(delivery.os.environ, settings), patch.object(delivery, "_run", return_value=(0, b"zip")) as run:
            self.assertEqual(delivery.real_tools().artifact(REPO, 162), b"zip")
            self.assertEqual(run.call_args.args[0], ("gh", "api", "--hostname", "github.com",
                                                     f"repos/{REPO}/actions/artifacts/162/zip"))
            self.assertEqual(run.call_args.kwargs["env"].keys() & settings.keys(), {"GH_TOKEN"})
            run.return_value = (1, b"")
            with self.assertRaises(delivery.GitHubError):
                delivery.real_tools().artifact(REPO, 162)

    def test_watchdog_timeout_in_public_check_is_undecided(self):
        with patch.object(delivery, "_run", lambda *args, **kwargs: (None, b"")):
            self.assertEqual(delivery._node("smoke.mjs", "--url", URL), delivery.UNDECIDED)

    def test_only_a_real_cf_command_receives_the_credentials(self):
        secret = {"CLOUDFLARE_API_TOKEN": PRIVATE[0], "CLOUDFLARE_ACCOUNT_ID": PRIVATE[1], "GH_TOKEN": PRIVATE[0],
                  "CLOUDFLARE_API_BASE_URL": "https://unused.invalid"}
        seen = []

        def run(command, *, env, **options):
            seen.append(env)
            return 0, b"{}"

        def cli_run(command, timeout, env, **options):
            seen.append(env)
            return subprocess.CompletedProcess(command, 0, '{"deployments":[{}]}', "")

        cf = delivery.cf_cli
        with patch.dict(delivery.os.environ, secret), patch.object(delivery, "_run", run), \
                patch.object(cf, "_script", return_value="test-cf"), patch.object(cf.owned_process, "run_owned", cli_run):
            cf.run(delivery.HERE, "status")
            cf.run(delivery.HERE, "deploy", "example", "synthetic", dry_run=True)
            delivery._node("smoke.mjs")
            delivery._inspect(Path("site"))
        self.assertEqual(seen[0].keys() & secret.keys(), {"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"})
        for env in seen[1:]:
            self.assertEqual(env.keys() & secret.keys(), set())
        self.assertNotEqual(seen[1]["HOME"], delivery.os.environ["HOME"])

    def test_a_command_that_hangs_is_stopped_with_its_children(self):
        with tempfile.TemporaryDirectory() as folder:
            child = "import time; time.sleep(60)"
            parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
            # The child holds the pipe open. Returning at all shows that it was stopped too.
            code, output = delivery._run((sys.executable, "-c", parent), cwd=folder, env=delivery._environment(), timeout=1)
        self.assertEqual((code, output), (None, b""))

    def test_cf_rehearsal_checks_the_emitted_config_and_exact_asset_bytes(self):
        cf = delivery.cf_cli
        stage = Path(self.enterContext(tempfile.TemporaryDirectory()))
        built = stage / ".cloudflare/output/v1/workers/default"
        (stage / cf.CONFIG).write_bytes(cf.config(WORKER))
        settings = built / "worker.config.json"
        for tree in (stage / "site", built / "assets"):
            (tree / "guide").mkdir(parents=True)
            (tree / "guide/index.html").write_bytes(b"read")
            (tree / "_headers").write_bytes(b"policy")
        settings.write_text(json.dumps(cf._worker(stage)))
        with patch.object(cf, "_script", return_value="test-cf"), patch.object(
                cf.owned_process, "run_owned", return_value=subprocess.CompletedProcess([], 0)):
            def rehearse():
                return cf.run(stage, "deploy", "example", "synthetic", dry_run=True).code

            self.assertEqual(rehearse(), 0)
            for path, value in ((settings, b"{}"), (built / "assets/guide/index.html", b"edit"),
                                (built / "assets/_headers", None), (built / "assets/extra", b"unreviewed"),
                                (built / "worker.mjs", b"export default {}")):
                with self.subTest(path=path):
                    original = path.read_bytes() if path.is_file() else None
                    path.unlink() if value is None else path.write_bytes(value)
                    self.assertIsNone(rehearse())
                    path.unlink() if original is None else path.write_bytes(original)

    def test_truncated_cf_result_is_unknown(self):
        cf = delivery.cf_cli
        result = subprocess.CompletedProcess([], 0, '{"deployments": [', "")
        with patch.dict(delivery.os.environ, GITHUB_ACTIONS="false"), patch.object(cf, "_script", return_value="test-cf"), \
                patch.object(cf.owned_process, "run_owned", return_value=result):
            self.assertEqual(cf.run(delivery.HERE, "status"), cf.Reply(None))

    def test_only_one_unambiguous_cloudflare_404_allows_initial_delivery(self):
        cf = delivery.cf_cli
        missing = {"code": 10007, "message": "synthetic"}
        error = {"kind": "api", "status": 404, "errors": [missing], "messages": []}
        record = json.dumps({"error": error})
        self.assertEqual(cf._failure(record), 10007)
        self.assertEqual(cf._failure("warning\nprogress\n" + record + "\r\n \t\n"), 10007)
        for invalid in ("", " \n", "partial", '{"error": {}, "error":' + json.dumps(error) + '}'):
            with self.subTest(invalid=invalid):
                self.assertIsNone(cf._failure(invalid))
                self.assertIsNone(cf._failure("warning\n" + invalid))
        self.assertIsNone(cf._failure(record + "\npartial"))
        for changed in ({"kind": "network"}, {"status": 403}, {"status": 429}, {"errors": [missing, missing]},
                        {"errors": [{**missing, "error_chain": [{}]}]}, {"messages": ["unknown"]}, {"errors": []}):
            final = json.dumps({"error": {**error, **changed}})
            self.assertIsNone(cf._failure(final))
            self.assertIsNone(cf._failure(record + "\n" + final))

    def test_cf_worker_receipt_rejects_ambiguous_versions_and_other_targets(self):
        version = "91000000-0000-4000-8000-000000000001"
        receipt = f"│  Uploaded {WORKER} (3.2 sec)\n│  {URL.rstrip('/')}\n│  Current Version ID: {version}\n"
        result = delivery.cf_cli._receipt
        self.assertEqual(result(receipt, WORKER, "deploy"), {"id": version, "url": URL})
        for changed in (receipt + receipt, receipt.replace(WORKER, "foreign", 1), receipt.replace("Current", "Worker"),
                        receipt + "https://another.example.workers.dev", receipt.replace(version, "none")):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                result(changed, WORKER, "deploy")


if __name__ == "__main__":
    unittest.main()
