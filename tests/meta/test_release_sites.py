"""Exercise the two-site launch against synthetic GitHub, Cloudflare CLI and public responses only."""
import argparse
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO, StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]):
    from scripts.development import release_sites as launch

bundle, demo, manual = launch.bundle, launch.demo, launch.manual
COMMIT, INPUTS = "a" * 40, "b" * 64
ARGS = {"commit": COMMIT, "ci": 51, "install": 52, "build": 53}
TAG, NEW, BOOK, OLD = "v1.5.2", "machisoi-demo", "machisoi-manual", "careboard-demo"
IDS = {worker: f"{index:08x}-0000-4000-8000-000000000000" for index, worker in enumerate((OLD, NEW, BOOK), 1)}


def data(value):
    return demo.site_layout.canonical(value) + b"\n"


def version(tag):
    return {"format": demo.site_layout.FORMAT, "tag": tag, "commit": COMMIT,
            "generator": {"commit": COMMIT, "inputs": INPUTS},
            "manifest": "assets/manifest/" + "c" * 64 + ".json",
            "map": {"edition": "2026-10-20"}, "files": {"index.html": sha256(tag.encode()).hexdigest()}}


def answers():
    now = datetime.now(UTC)
    repo = {"full_name": bundle.REPO, "id": bundle.POLICY["repository_id"],
            "owner": {"id": bundle.POLICY["repository_owner_id"]}}
    public = {"tag_name": TAG, "id": 35, "draft": False, "prerelease": False, "immutable": False,
              "published_at": (now - timedelta(hours=1)).isoformat()}
    catalog = {
        "releases/tags/" + TAG: public,
        "git/ref/tags/" + TAG: {"ref": "refs/tags/" + TAG, "object": {"type": "commit", "sha": COMMIT}},
        "tags?per_page=100&page=1": [{"name": TAG, "commit": {"sha": COMMIT}}],
        "actions/variables/CAREBOARD_PUBLIC": {"name": "CAREBOARD_PUBLIC", "value": "on"},
    }
    for number, name, jobs in ((51, "ci", bundle.LANES), (52, "fresh-install", ("install (standalone)", "install (hermes)")),
                               (53, "careboard-demo", ("build", "resolve", "deploy"))):
        path = ".github/workflows/" + name + ".yml"
        catalog[f"actions/workflows/{name}.yml"] = {"path": path, "id": number + 100}
        run = f"actions/runs/{number}"
        catalog[run] = {
            "id": number, "path": path, "workflow_id": number + 100, "run_attempt": 2,
            "head_branch": "main" if number == 53 else TAG, "head_sha": COMMIT,
            "event": "workflow_dispatch" if number == 53 else "push",
            "status": "completed", "conclusion": "success", "repository": repo, "head_repository": dict(repo),
        }
        catalog[run + "/jobs?per_page=100&filter=latest"] = {
            "total_count": len(jobs),
            "jobs": [{"name": key, "id": index + 6, "status": "completed", "run_id": number,
                      "conclusion": "skipped" if key in ("resolve", "deploy") else "success",
                      "run_attempt": 1 if number == 51 and index else 2, "head_sha": COMMIT}
                     for index, key in enumerate(jobs)]}
    artifact = {"name": "careboard-site-53-2", "id": 703, "created_at": (now - timedelta(minutes=15)).isoformat(),
                "expires_at": (now + timedelta(days=1)).isoformat(), "expired": False,
                "workflow_run": {"id": 53, "repository_id": repo["id"], "head_repository_id": repo["id"],
                                 "head_branch": "main", "head_sha": COMMIT}}
    catalog["actions/runs/53/artifacts?name=careboard-site-53-2&per_page=100"] = {"total_count": 1, "artifacts": [artifact]}
    return catalog, artifact


class RenamedSiteBundleTest(unittest.TestCase):
    def setUp(self):
        self.catalog, self.artifact = answers()
        self.artifact.update(size_in_bytes=100, digest="sha256:" + "a" * 64)
        self.public = []

    def api(self, path, *, allow_missing=False):
        prefix = "repos/127yuta/machisoi/"
        self.assertTrue(path.startswith(prefix), path)
        if allow_missing:
            self.public.append(path)
        return self.catalog[path[len(prefix):]]

    def test_reviewed_launch_uses_the_new_name_from_public_release_to_download(self):
        self.assertEqual(bundle.POLICY["repository_id"], 1379530125)
        self.assertEqual(bundle.POLICY["repository_owner_id"], 28248041)
        receipt = bundle.verify_runs(self.api, **ARGS)
        self.assertIn("repos/127yuta/machisoi/releases/tags/v1.5.2", self.public)
        self.assertEqual(receipt["release"]["release_id"], 35)
        self.assertEqual(receipt["artifact"]["id"], 703)
        with tempfile.TemporaryDirectory() as tmp, patch.object(bundle.subprocess, "run") as run:
            bundle.download(receipt["artifact"], Path(tmp) / "site.zip")
            self.assertEqual(run.call_args.args[0], [
                "gh", "api", "--hostname", "github.com", "repos/127yuta/machisoi/actions/artifacts/703/zip"])

    def test_reject_mismatched_identity_and_archive_source(self):
        run = self.catalog["actions/runs/53"]
        for field in ("repository", "head_repository"):
            for change in ({"full_name": "127yuta/hermes-mcs"}, {"full_name": "other/machisoi"},
                           {"id": 1}, {"owner": {"id": 1}}):
                with self.subTest(field=field, change=change), patch.dict(run[field], change), self.assertRaisesRegex(
                        bundle.manual.Refused, "foreign workflow run"):
                    bundle.verify_runs(self.api, **ARGS)
        for change in ({"id": 51}, {"repository_id": 1}, {"head_repository_id": 1}, {"head_branch": "release/1.5.3"}):
            with self.subTest(change=change), patch.dict(self.artifact["workflow_run"], change), self.assertRaisesRegex(
                    bundle.manual.Refused, "unverified site archive"):
                bundle.verify_runs(self.api, **ARGS)


class LaunchTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.work = self.root / "release"
        self.catalog, self.artifact = answers()
        self.body = {"site-stable/version.json": data(version(TAG)), "site-stable/index.html": TAG.encode(),
                     "careboard-reports/stable-run.json": data({
                         "schema": 1, "variant": "stable", "level": "pages", "tag": TAG, "commit": COMMIT,
                         "generator_commit": COMMIT, "failure": None, "digest": demo.site_layout.site_digest(version(TAG))}),
                     "careboard-reports/stable-checks.json": data({
                         "checks": {key: {"exit": 0} for key in ("acceptance", "smoke", "http_cf")}})}
        self.body.update({f"manual-site/{name}": b"sample" for name in manual.SITE_FILES})
        self.body["manual-site/_headers"] = (manual.HERE / "_headers").read_bytes()
        self.body["manual-site/version.json"] = data({"tag": TAG, "commit": COMMIT})
        self.pack()
        self.legacy = version("v1.5.1")
        self.markers = {OLD: "cb-" + demo.site_layout.site_digest(self.legacy)[:16]}
        self.files = {OLD: {"version.json": data(self.legacy)}}
        self.clock, self.writes, self.checks, self.rehearsals = 0, [], [], []
        self.failure_target = self.after = self.unavailable = None
        self.tools = demo.Tools(self.api, self.fetch, self.cf, self.node,
                                lambda site: (site / "index.html").read_bytes() == TAG.encode() and not (site / "worker.js").exists(),
                                lambda: (COMMIT, INPUTS), lambda: self.clock, self.sleep)
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}))
        self.enterContext(patch.object(subprocess, "check_output", return_value=b""))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("real process")))
        self.enterContext(patch.object(bundle, "download", side_effect=lambda _, path: path.write_bytes(self.zip)))
        self.enterContext(patch.object(demo, "DEMO", self.root / "driver"))
        package = demo.DEMO / "node_modules/playwright-core/package.json"
        package.parent.mkdir(parents=True)
        package.write_bytes(b"{}")
        self.enterContext(redirect_stdout(StringIO()))

    def pack(self):
        stream = BytesIO()
        with ZipFile(stream, "w") as zip_file:
            for name, content in self.body.items():
                zip_file.writestr(name, content)
        self.zip = stream.getvalue()
        self.artifact.update(size_in_bytes=len(self.zip), digest="sha256:" + sha256(self.zip).hexdigest())

    def api(self, *arguments, allow_missing=False):
        path = arguments[-1].removeprefix("repos/" + bundle.REPO + "/")
        if path.startswith("issues?"):
            return [[]]
        if allow_missing:
            return self.catalog.get(path)
        return self.catalog[path]

    def sleep(self, seconds):
        self.clock += seconds

    def node(self, script, *args):
        self.checks.append(script)
        return int(self.failure_target == "browser" and script == "smoke.mjs")

    def cf(self, folder, action, *args, dry_run=False):
        worker = demo.cf_cli.worker_name(folder)
        self.assertEqual(folder.name, worker)
        reply = demo.cf_cli.Reply
        if action == "worker":
            return reply(0, {"name": worker, "subdomain": {"enabled": True, "previews_enabled": self.failure_target == "preview" and worker == NEW,
                                                            "url": launch._url(worker).rstrip("/")}})
        if action == "status":
            if worker not in self.markers:
                return reply(1, error=self.unavailable or 10007)
            return reply(0, {"versions": [{"version_id": IDS[worker], "percentage": 100}]})
        if action == "version":
            self.assertEqual(args[0], IDS[worker])
            return reply(0, {"id": IDS[worker], "annotations": {"workers/tag": self.markers[worker]}})
        self.assertEqual(action, "deploy")
        self.assertNotEqual(worker, OLD)
        if dry_run:
            self.rehearsals.append(worker)
            return reply(0)
        self.assertTrue((self.work / (worker + ".started")).is_file())
        self.writes.append(worker)
        if self.failure_target == worker:
            return reply(None)
        self.markers[worker] = args[0]
        site = folder / "site"
        self.files[worker] = {p.relative_to(site).as_posix(): p.read_bytes() for p in site.rglob("*") if p.is_file()}
        if self.after:
            self.after(worker)
        return reply(0, {"id": IDS[worker], "url": launch._url(worker)})

    def fetch(self, url):
        for worker, docs in self.files.items():
            prefix = launch._url(worker)
            if not url.startswith(prefix):
                continue
            path = url[len(prefix):]
            if path == "not-a-manual-page/":
                return 404, {}, docs["404.html"]
            if not path or path.endswith("/"):
                path += "index.html"
            headers = {}
            if worker == BOOK:
                for line in docs["_headers"].decode().splitlines()[1:]:
                    name, value = line.strip().split(": ", 1)
                    headers[name.lower()] = value
            return 200, headers, docs[path]
        raise AssertionError("unexpected destination")

    def step(self, action):
        launch.run(argparse.Namespace(action=action, work=self.work, **ARGS), self.tools)

    def test_approval_is_for_the_first_release_only_and_updates_still_require_immutability(self):
        verified = bundle.verify_runs(self.api, **ARGS)
        with self.assertRaisesRegex(manual.Refused, "different or unverified"):
            manual.confirm_release(lambda path, **kw: self.api(path, **kw), verified["release"])
        self.catalog["releases/tags/" + TAG]["immutable"] = True
        manual.confirm_release(lambda path, **kw: self.api(path, **kw), verified["release"])
        self.assertEqual(self.writes, [])

    def test_tag_draft_older_newer_or_moved_release_cannot_start_the_first_delivery(self):
        for change in ({"draft": True}, {"prerelease": True}, {"tag_name": "v1.5.1"}, {"tag_name": "v1.5.3"},
                       {"published_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()}):
            with self.subTest(change=change), patch.dict(self.catalog["releases/tags/" + TAG], change), self.assertRaises(ValueError):
                bundle.verify_runs(self.api, **ARGS)
        del self.catalog["releases/tags/" + TAG]
        with self.assertRaisesRegex(manual.Refused, "not publicly released"):
            bundle.verify_runs(self.api, **ARGS)
        self.catalog, self.artifact = answers()
        self.catalog["git/ref/tags/" + TAG]["object"]["sha"] = "c" * 40
        with self.assertRaises(manual.Refused):
            bundle.verify_runs(self.api, **ARGS)
        self.assertEqual(self.writes, [])

    def test_release_publisher_can_leave_the_latest_badge_on_an_older_release(self):
        old = "1" * 40
        self.catalog["releases/latest"] = dict(self.catalog["releases/tags/" + TAG], tag_name="v1.5.1", id=18)
        self.catalog["releases/tags/v1.5.1"] = self.catalog["releases/latest"]
        self.catalog["git/ref/tags/v1.5.1"] = {"ref": "refs/tags/v1.5.1", "object": {"type": "commit", "sha": old}}
        self.catalog["tags?per_page=100&page=1"].insert(0, {"name": "v1.5.1", "commit": {"sha": old}})
        proof = bundle.verify_runs(self.api, **ARGS)
        self.assertEqual((proof["release"]["tag"], proof["release"]["release_id"]), (TAG, 35))
        self.assertEqual(self.writes, [])

    def test_higher_tag_alone_does_not_count_as_a_release(self):
        self.catalog["tags?per_page=100&page=1"].append({"name": "v1.5.3", "commit": {"sha": "c" * 40}})
        bundle.verify_runs(self.api, **ARGS)
        self.catalog["releases/tags/v1.5.3"] = dict(self.catalog["releases/tags/" + TAG], tag_name="v1.5.3", id=37)
        with self.assertRaises(manual.Refused):
            bundle.verify_runs(self.api, **ARGS)

    def test_reject_foreign_stale_partial_or_non_build_runs(self):
        jobs = "/jobs?per_page=100&filter=latest"
        for target, change in (
            (self.catalog["actions/runs/51"], {"event": "workflow_dispatch"}),
            (self.catalog["actions/runs/51"], {"head_branch": "main"}),
            (self.catalog["actions/runs/51"], {"head_sha": "c" * 40}),
            (self.catalog["actions/runs/51" + jobs]["jobs"][0], {"conclusion": "skipped"}),
            (self.catalog["actions/runs/52" + jobs]["jobs"][1], {"conclusion": "failure"}),
            (self.catalog["actions/runs/52"]["head_repository"], {"id": 1}),
            (self.catalog["actions/runs/53"], {"head_branch": "other"}),
            (self.catalog["actions/runs/53"], {"workflow_id": 1}),
            (self.catalog["actions/runs/53" + jobs]["jobs"][0], {"run_attempt": 1}),
            (self.catalog["actions/runs/53" + jobs]["jobs"][2], {"conclusion": "success"}),
            (self.artifact, {"expired": True}), (self.artifact, {"name": "careboard-site-53-1"}),
            (self.artifact, {"digest": ""}), (self.artifact["workflow_run"], {"head_sha": "c" * 40}),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(manual.Refused):
                bundle.verify_runs(self.api, **ARGS)
        self.assertEqual(self.writes, [])

    def test_the_archive_is_verified_before_either_site_is_staged(self):
        self.zip = b"X" + self.zip[1:]
        with self.assertRaisesRegex(manual.Refused, "archive digest"):
            self.step("prepare")
        self.assertEqual(self.rehearsals + self.writes, [])

    def test_only_full_stable_bundles_with_both_site_contracts_are_accepted(self):
        for key, change, error in (
            ("manual-site/../other.txt", b"extra", "archive entry"),
            ("site-stable/worker.js", b"extra", "artifact_invalid"),
            ("manual-site/worker.js", b"extra", "unexpected site file"),
            ("manual-site/version.json", data({"tag": "v1.5.3", "commit": COMMIT}), "candidate version"),
            ("site-stable/version.json", data(dict(version(TAG), ci_only="synthetic_roads")), "artifact_invalid"),
            ("site-stable/version.json", data(dict(version(TAG), commit="d" * 40)), "wrong demo identity"),
            ("careboard-reports/stable-checks.json", data({"checks": {"acceptance": {"exit": 1}}}), "incomplete"),
        ):
            self.work = self.root / f"check-{len(list(self.root.glob('check-*')))}"
            with self.subTest(key=key), patch.dict(self.body, {key: change}):
                self.pack()
                with self.assertRaises((manual.Refused, demo.Stop)) as raised:
                    self.step("prepare")
                self.assertIn(error, str(raised.exception))
        self.assertEqual(self.rehearsals + self.writes, [])

    def test_preparation_then_publish_then_check_and_resume_use_two_writes_in_total(self):
        self.step("prepare")
        self.assertEqual(self.rehearsals, [NEW, BOOK])
        self.assertEqual(self.writes, [])
        with self.assertRaisesRegex(manual.Refused, "not been delivered"):
            self.step("check")
        self.step("publish")
        self.step("check")
        self.step("publish")
        self.assertEqual(self.writes, [NEW, BOOK])
        self.assertEqual(self.markers[BOOK], manual.marker({"tag": TAG, "commit": COMMIT}))
        self.assertIn("smoke.mjs", self.checks)
        self.assertIn("http_check.mjs", self.checks)
        self.assertEqual(self.files[OLD], {"version.json": data(self.legacy)})
        self.assertIn("both_sites_verified", (self.work / "events.jsonl").read_text())

    def test_a_failed_browser_check_holds_back_the_manual_then_resumes_without_redeploying(self):
        self.step("prepare")
        self.failure_target = "browser"
        with self.assertRaisesRegex(demo.Stop, "smoke"):
            self.step("publish")
        self.assertEqual(self.writes, [NEW])
        self.failure_target = None
        self.step("publish")
        self.assertEqual(self.writes, [NEW, BOOK])

    def test_reopening_an_existing_delivery_requires_the_reviewed_subdomain_without_previews(self):
        self.step("prepare")
        self.failure_target = "browser"
        with self.assertRaises(demo.Stop):
            self.step("publish")
        self.failure_target = "preview"
        with self.assertRaisesRegex(manual.Refused, "destination"):
            self.step("publish")
        self.assertEqual(self.writes, [NEW])

    def test_a_release_change_between_creations_holds_back_the_second_site(self):
        self.step("prepare")
        self.after = lambda _: self.catalog["releases/tags/" + TAG].update({"draft": True})
        with self.assertRaises(ValueError):
            self.step("publish")
        self.assertEqual(self.writes, [NEW])

    def test_dont_overwrite_or_treat_uncertain_absence_as_authority(self):
        self.step("prepare")
        with patch.dict(self.markers, {BOOK: "foreign"}), self.assertRaisesRegex(manual.Refused, "different version"):
            self.step("publish")
        with patch.dict(self.markers, {OLD: "cb-" + "0" * 16}), self.assertRaisesRegex(manual.Refused, "unconfirmed"):
            self.step("publish")
        with patch.dict(self.catalog["actions/variables/CAREBOARD_PUBLIC"], {"value": "frozen"}), self.assertRaises(manual.Refused):
            self.step("publish")
        for code in (10090, 9106):
            self.unavailable = code
            with self.assertRaises(demo.Stop):
                self.step("publish")
        self.assertEqual(self.writes, [])

    def test_a_failed_final_read_before_sending_leaves_the_same_plan_usable(self):
        self.step("prepare")
        reads = 0

        def fail_recheck(folder, action, *args, **kwargs):
            nonlocal reads
            if folder.name == NEW and action == "status":
                reads += 1
                if reads > 1:  # Initial inventory succeeded. The last absence check cannot be completed.
                    return demo.cf_cli.Reply(None)
            return self.cf(folder, action, *args, **kwargs)

        with patch.object(self, "tools", launch.replace(self.tools, cf=fail_recheck)):
            with self.assertRaisesRegex(demo.Stop, "cloudflare_unavailable"):
                self.step("publish")
        self.assertGreater(reads, 1)
        self.assertEqual(self.writes, [])
        self.assertFalse(list(self.work.glob("*.started")))
        self.assertNotIn("starting", (self.work / "events.jsonl").read_text())
        self.step("publish")
        self.assertEqual(self.writes, [NEW, BOOK])

    def test_a_timeout_cannot_be_replayed_just_because_a_check_found_no_version(self):
        self.step("prepare")
        self.failure_target = BOOK
        with self.assertRaisesRegex(demo.Stop, "first_delivery"):
            self.step("publish")
        self.failure_target = None
        with self.assertRaisesRegex(manual.Refused, "unresolved"):
            self.step("publish")
        self.assertEqual(self.writes, [NEW, BOOK])

    def test_a_wrong_domain_in_the_creation_reply_does_not_trigger_the_next_write(self):
        self.step("prepare")

        def wrong_url(*args, **kwargs):
            result = self.cf(*args, **kwargs)
            if args[1] == "deploy":
                result.data["url"] = "https://machisoi-demo.other.workers.dev/"
            return result

        self.tools = launch.replace(self.tools, cf=wrong_url)
        with self.assertRaisesRegex(demo.Stop, "first_delivery"):
            self.step("publish")
        self.assertEqual(self.writes, [NEW])

    def test_a_stale_archive_or_retried_job_invalidates_the_operators_plan(self):
        self.step("prepare")
        with patch.dict(self.catalog["actions/runs/51"], {"run_attempt": 3}), self.assertRaisesRegex(manual.Refused, "stale"):
            self.step("publish")
        archive = self.work / "sites.zip"
        archive.write_bytes(archive.read_bytes()[:-1])
        with self.assertRaisesRegex(manual.Refused, "archive size"):
            self.step("publish")
        self.assertEqual(self.writes, [])

    def test_changed_manual_content_is_detected_without_any_repair_attempt(self):
        self.step("prepare")
        self.step("publish")
        self.files[BOOK]["practice/index.html"] = b"changed"
        with self.assertRaisesRegex(manual.Refused, "manual content"):
            self.step("check")
        self.assertEqual(self.writes, [NEW, BOOK])

    def test_real_fetch_preserves_the_bounded_body_of_the_manual_not_found_page(self):
        url = launch._url(BOOK) + "not-a-manual-page/"
        page = b"<p>404</p>"
        with patch.object(demo.urllib.request, "build_opener") as factory, patch.object(demo.site_layout, "LIMIT_BYTES", len(page)):
            for body in (page, page + b"extra bytes"):
                stream = BytesIO(body)
                factory.return_value.open.side_effect = HTTPError(url, 404, "Not Found", {"Content-Type": "text/html"}, stream)
                status, headers, content = demo.real_tools().fetch(url)
                self.assertEqual((status, headers["content-type"], content), (404, "text/html", body[:len(page) + 1]))
                self.assertTrue(stream.closed)
        self.assertFalse(self.writes)

    def test_first_delivery_also_rechecks_the_archive_and_each_past_change_page(self):
        self.step("prepare")
        self.step("publish")
        for path in ("archive/index.html", "archive/v1.0.0/index.html", "updates/v1.5.1/index.html"):
            with self.subTest(path=path), patch.dict(self.files[BOOK], {path: b"stale guide"}):
                with self.assertRaisesRegex(manual.Refused, "manual content"):
                    self.step("check")
        self.assertEqual(self.writes, [NEW, BOOK])

    def test_cannot_use_the_first_delivery_path_from_actions(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), self.assertRaisesRegex(manual.Refused, "local only"):
            self.step("prepare")
        self.assertFalse(self.work.exists())


if __name__ == "__main__":
    unittest.main()
