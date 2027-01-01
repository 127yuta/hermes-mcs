"""Synthetic publisher, release, asset, Worker and workflow boundaries for the manual. No live services."""
import base64
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
try:
    from scripts.development.manual_site import publish as manual
finally:
    sys.path.remove(str(ROOT))

REPO = {"id": 23, "full_name": "example/manual", "owner": {"id": 15}}
TAG, COMMIT, OID, HEAD, TREE = "v2.10.0", "a" * 40, "b" * 40, "c" * 40, "d" * 40
CANDIDATE = {"tag": TAG, "commit": COMMIT}
RELEASE = {**CANDIDATE, "tag_object": OID, "release_id": 42}
OLDER = {"tag": "v2.9.10", "commit": "1" * 40}
BEFORE = "10000000-0000-4000-8000-000000000001"
AFTER = "20000000-0000-4000-8000-000000000002"
# Worker tags for the two fixture versions, fixed independently with shasum -a 256 over tag@commit.
BEFORE_TAG, AFTER_TAG = "manual-a2d6bf15d686eb24", "manual-a9f21252b2604716"
WORKERS = "/client/v4/accounts/" + "3" * 32 + "/workers"
SCRIPT = WORKERS + "/scripts/machisoi-manual"
DOMAIN = {"enabled": True, "previews_enabled": False}
WORKER = {"success": True, "errors": [], "result": DOMAIN}
MISSING = {"success": False, "result": None, "messages": [], "errors": [{"code": 100146, "message": "synthetic"}]}
ENV = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_run",
       "GITHUB_WORKFLOW_REF": "example/manual/.github/workflows/machisoi-manual.yml@refs/heads/main",
       "GITHUB_REPOSITORY": "example/manual", "GITHUB_REPOSITORY_OWNER_ID": "15", "GITHUB_REPOSITORY_ID": "23",
       "GITHUB_SHA": HEAD, "PUBLISHER_RUN_ID": "71", "PUBLISHER_RUN_ATTEMPT": "2", "MACHISOI_MANUAL_PUBLIC": "on"}
# The accepted output of build.mjs, independent of the publisher's allowlists.
HISTORY = {"v" + v for v in re.findall(r"^## \[(\d+\.\d+\.\d+)\]", (ROOT / "CHANGELOG.md").read_text(), re.M)[1:]}
INITIAL = {f"v1.{minor}.{patch}" for minor, count in enumerate((30, 3, 2, 7, 4, 2)) for patch in range(count)}
PLATES = {f"archive/images/{p.name}" for p in (ROOT / "scripts/development/manual_site/artwork").iterdir()}
SITE = frozenset("""
    index.html 404.html version.json _headers main.js styles.css index-data.js mark.svg
    digest/index.html errors/index.html
    practice/index.html prepare/index.html install/index.html access/index.html
    today/index.html chat/index.html patients/index.html handoff/index.html
    visits/index.html map/index.html prescriptions/index.html reports/index.html
    settings/index.html maintenance/index.html help/index.html
    screens/index.html updates/index.html archive/index.html references/index.html setup/index.html prompt.js
    images/backup-status.png images/chat.png images/checks.png images/demo-memo.png
    images/demo-patient.png images/demo-reset.png images/demo-result.png images/demo-start.png
    images/device-help.png images/drug-search.png images/facilities.png images/handoff-target.png
    images/history.png images/login-code.png images/login-passkey.png images/login-personal.png
    images/login-shared.png images/map-directory.png images/map-setup.png images/map-visits.png
    images/message.png images/mobile-create.png images/mobile-help.png
    images/notification-settings.png images/operator-menu.png images/patient.png
    images/patients.png images/prescription.png images/report-delivery.png
    images/report-missing.png images/report-review.png images/report-selected.png
    images/report-status.png images/route-day.png images/route-proposal.png
    images/route-stops.png images/search.png images/setup-request.png images/source.png
    images/staff-check.png images/staff-list.png images/system-overview.png
    images/task-progress.png images/timeline.png images/today.png images/today-phone.png
    images/update-time.png images/visit-confirmed.png images/visit-record.png images/visits.png
""".split()) | PLATES | {f"{folder}/{tag}/index.html" for tag in HISTORY for folder in ("archive", "updates")}


def registration():
    assets = [{"name": name, "asset_id": index, "size": index * 100, "sha256": str(index) * 64}
              for index, name in enumerate(("hermes-mcs.bundle", "release-core.json", "release-attestation.initial.json",
                                            "release-acceptance.json", "compatibility.json"), 1)]
    common = {"source": {"repository_id": 23, "repository_owner_id": 15, "tag": TAG, "commit": COMMIT,
                         "tag_oid": OID, "main_snapshot_sha": "e" * 40},
              "github_release_id": 42, "publication_id": BEFORE, "immutable": True}
    record = {**common, "schema_version": "mcs.publication-record.v3", "assets": assets, "suspended": False,
              "release": {"release_id": "f" * 64, "code_seq": 1, "source_commit": COMMIT,
                          "artifact_size": 100, "artifact_sha256": "1" * 64},
              "github_release_proof_sha256": "4" * 64, "acceptance_sha256": "5" * 64, "asset_set_sha256": "6" * 64,
              "registered_at": 20, "last_github_observed_at": 21}
    proof = {**deepcopy(common), "schema_version": "mcs.github-verification.v3", "publisher_run_id": 71,
             "publisher_run_attempt": 2, "observed_at": 19, "release_verified": True,
             "verifier_closure_sha256": "2" * 64, "toolchain_sha256": "3" * 64,
             "release_attestation_evidence_sha256": "4" * 64,
             "assets": [dict(asset, verified=True) for asset in reversed(assets)]}
    return {"schema_version": "mcs.release-publication-record.local.v1", "dry_run": False,
            "record": record, "verification": proof}


def release(tag, **values):
    return {"tag_name": tag, "id": 42, "draft": False, "prerelease": False, "immutable": True, **values}


def row(tag):
    return {"name": tag, "commit": {"sha": COMMIT}}


def response(status, body, retry_after=None):
    reply = Mock(status=status)
    reply.read.return_value = body if isinstance(body, bytes) else json.dumps(body).encode()
    reply.getheader.side_effect = {"Retry-After": retry_after}.get
    return nullcontext(reply)


class ManualTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(manual, "ROOT", self.work))
        self.enterContext(patch.dict(os.environ, {**ENV, "RUNNER_TEMP": str(self.work), "HOME": str(self.work),
                                                   "MCS_ROOT": str(self.work / "root"), "TMPDIR": str(self.work),
                                                   "GITHUB_OUTPUT": str(self.work / "output")}, clear=True))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.https = self.enterContext(patch.object(manual, "HTTPSConnection"))
        self.https.return_value.getresponse.side_effect = self.new_version
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("real process")))
        self.enterContext(patch.object(manual.time, "sleep", side_effect=AssertionError("real wait")))
        self.get = self.enterContext(patch.object(manual, "get", side_effect=self.fetch))
        self.cli = self.enterContext(patch.object(manual, "cf", side_effect=self.cf))
        policy = self.work / "deployment/release-publisher/policy.json"
        policy.parent.mkdir(parents=True)
        policy.write_text('{"repository_id":23,"repository_owner_id":15}')
        self.now = datetime.now(UTC)
        self.upstream: dict[str, Any] = {
            "id": 71, "run_attempt": 2, "event": "workflow_run", "status": "completed", "conclusion": "success",
            "head_branch": "main", "head_sha": HEAD, "path": manual.PUBLISHER, "workflow_id": 89,
            "repository": deepcopy(REPO), "head_repository": deepcopy(REPO),
        }
        self.job = {"id": 92, "name": "verify-register", "run_id": 71, "run_attempt": 2,
                    "head_sha": HEAD, "status": "completed", "conclusion": "success"}
        self.artifact = {"id": 162, "name": "publication-record", "size_in_bytes": 1234, "expired": False,
                         "created_at": (self.now - timedelta(days=1)).isoformat(),
                         "expires_at": (self.now + timedelta(days=5)).isoformat(),
                         "workflow_run": {"id": 71, "head_branch": "main", "head_sha": HEAD,
                                          "repository_id": 23, "head_repository_id": 23}}
        self.rows = [row(TAG), row(OLDER["tag"])]
        self.results = {"total_count": 1, "artifacts": [self.artifact]}
        # Simulated JSON from several endpoints. Each test changes individual fields in those responses.
        self.entries: list[dict[str, Any]] = []
        self.answers: dict[str, Any] = {
            "actions/workflows/release-publish.yml": {"path": manual.PUBLISHER, "id": 89, "state": "active"},
            "actions/runs/71": self.upstream,
            "actions/runs/71/attempts/2/jobs?per_page=100": {"total_count": 1, "jobs": [self.job]},
            "actions/runs/71/artifacts?name=publication-record&per_page=100": self.results,
            f"releases/tags/{TAG}": release(TAG),
            f"git/ref/tags/{TAG}": {"ref": f"refs/tags/{TAG}", "object": {"sha": OID, "type": "tag"}},
            f"git/tags/{OID}": {"tag": TAG, "sha": OID, "object": {"type": "commit", "sha": COMMIT}},
            f"git/commits/{COMMIT}": {"sha": COMMIT, "tree": {"sha": TREE}},
            f"git/trees/{TREE}?recursive=1": {"sha": TREE, "truncated": False, "tree": self.entries},
        }
        for path in sorted(manual.SOURCES | {"scripts/development/manual_site/build.mjs", "other.md"}):
            content = (b'{"worker":"machisoi-demo","url":"https://machisoi-demo.phcs.workers.dev/"}'
                       if path == manual.DEMO else b"synthetic")
            # Fixed by git hash-object --stdin over the two synthetic fixtures.
            oid = "90388c6f9ffdbdea11ff359b9383370fbf453186" if path == manual.DEMO else "d12d6872dd2449f8248034b980ace97996cc6067"
            self.entries.append({"path": path, "sha": oid, "size": len(content), "mode": "100644", "type": "blob"})
            if path in manual.SOURCES:
                self.answers[f"git/blobs/{oid}"] = {"encoding": "base64", "size": len(content), "sha": oid,
                                                  "content": base64.b64encode(content).decode()}
        self.record = self.work / "manual-record/publication-record.json"
        self.record.parent.mkdir()
        self.record.write_text(json.dumps(registration()))
        self.stage = self.work / "manual-stage"
        self.site = self.stage / "site"
        self.current, self.active, self.label = OLDER, BEFORE, BEFORE_TAG
        self.candidate, self.after_tag = CANDIDATE, AFTER_TAG
        self.uploaded, self.upload_label = AFTER, AFTER_TAG
        self.domain, self.share = "phcs", 100
        self.worker: Any = WORKER
        self.pending = 0
        self.requests, self.writes, self.events = [], [], []
        self.after_upload = lambda: None
        os.environ["GH_TOKEN"] = "synthetic-github"

    def api(self, path, *, allow_missing=False):
        self.requests.append(path)
        if path.startswith("tags?per_page=100&page="):
            start = (int(path.rsplit("=", 1)[1]) - 1) * 100
            return self.rows[start:start + 100]
        self.assertIn(path, self.answers)
        value = self.answers[path]
        if value is None:
            self.assertTrue(allow_missing)
        if isinstance(value, Exception):
            raise value
        return value

    def fetch(self, host, path, **kwargs):
        if host == "api.github.com":
            self.assertEqual(kwargs["token"], "synthetic-github")
            prefix = f"/repos/{os.environ['GITHUB_REPOSITORY']}/"
            self.assertTrue(path.startswith(prefix))
            return self.api(path.removeprefix(prefix), allow_missing=kwargs["allow_missing"])
        if host == "api.cloudflare.com":
            self.assertEqual(kwargs["token"], "synthetic-cloudflare")
            if path == SCRIPT + "/subdomain":
                self.events.append("worker")
                if isinstance(self.worker, Exception):
                    raise self.worker
                return self.worker
            self.assertEqual(path, WORKERS + "/subdomain")
            self.events.append("account")
            return {"success": True, "result": {"subdomain": self.domain}}
        self.assertEqual((host, path, kwargs), ("machisoi-manual.phcs.workers.dev", "/version.json", {}))
        if isinstance(self.current, Exception):
            raise self.current
        return self.current

    def new_version(self):
        self.assertEqual(self.https.call_args.args, ("api.cloudflare.com",))
        self.assertTrue(0 < self.https.call_args.kwargs["timeout"] <= 12)
        query = self.https.return_value.request.call_args
        self.assertEqual(query.args, ("GET", SCRIPT + "/versions/" + AFTER))
        self.assertEqual(query.kwargs["headers"]["Authorization"], "Bearer synthetic-cloudflare")
        self.events.append("new")
        if self.pending:
            self.pending -= 1
            return response(404, MISSING)
        return response(200, {"success": True, "errors": [],
                              "result": {"id": AFTER, "annotations": {"workers/tag": self.upload_label}}})

    def cf(self, stage, *args):
        self.assertEqual(stage, self.stage)
        self.assertEqual((stage / manual.cf_cli.CONFIG).read_bytes(), manual.config())
        if args == ("status",):
            return {"versions": [{"percentage": self.share, "version_id": self.active}]}
        if args == ("version", self.active):
            self.events.append("live")
            return {"id": self.active, "annotations": {"workers/tag": self.label}}
        self.events.append(args[0])
        self.writes.append(args)
        if args[0] == "upload":
            self.assertEqual(args[1:], (self.after_tag, self.candidate["tag"]))
            self.after_upload()
            return self.uploaded
        self.assertEqual(args, ("switch", AFTER))
        self.current, self.active, self.label = self.candidate, AFTER, self.after_tag

    def step(self, name):
        path = Path(os.environ["GITHUB_OUTPUT"])
        path.write_text("")
        manual.main(name)
        return dict(line.split("=", 1) for line in path.read_text().splitlines())

    def identify(self):
        result = self.step("identify")
        self.assertEqual((result["run_id"], result["artifact_id"]), ("71", "162"))
        os.environ["PUBLISHER"] = result["publisher"]

    def build(self):
        self.identify()
        self.stage_manual()

    def stage_manual(self):
        prepared = self.step("prepare")
        self.assertEqual((prepared["tag"], prepared["commit"]), (self.candidate["tag"], COMMIT))
        os.environ["PLAN"] = prepared["plan"]
        self.site.mkdir()
        for name in SITE:
            path = self.site / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("synthetic")
        (self.site / "version.json").write_text(json.dumps(self.candidate))
        os.environ["DIGEST"] = self.step("verify")["digest"]
        self.cli.assert_not_called()
        os.environ.update(CLOUDFLARE_ACCOUNT_ID="3" * 32, CLOUDFLARE_API_TOKEN="synthetic-cloudflare")

    def test_only_a_registered_newer_release_is_delivered_once(self):
        self.build()
        source = self.work / "manual-source"
        self.assertEqual({p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}, manual.SOURCES)
        self.assertEqual(len(manual.SOURCES), 74)
        self.assertEqual(len(SITE), 81 + 2 * len(HISTORY) + len(PLATES))
        self.assertTrue(INITIAL <= HISTORY)
        artwork = json.loads((ROOT / "scripts/development/manual_site/artwork.json").read_bytes())
        self.assertEqual(len({row["file"] for row in artwork if INITIAL.intersection(row["tags"])}), 89)
        self.assertEqual(set(manual.PAST), HISTORY)
        self.assertEqual(manual.SITE_FILES, SITE)
        self.step("deploy")
        self.assertEqual(self.active, AFTER)
        self.assertEqual(self.step("prepare"), {})
        self.assertEqual([args[0] for args in self.writes], ["upload", "switch"])
        self.assertEqual(self.events, ["account", "live", "worker", "upload", "new",
                                       "account", "live", "worker", "switch", "live"])
        self.assertNotIn("releases/latest", self.requests)

    def test_manual_retry_uses_the_same_run_and_its_latest_successful_attempt(self):
        os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch", PUBLISHER_RUN_ATTEMPT="")
        self.upstream["event"] = "workflow_dispatch"
        self.build()
        self.step("deploy")
        self.assertEqual(self.active, AFTER)
        self.assertEqual(self.events.count("worker"), 2)

    def official(self):
        repo = "127yuta/machisoi"
        os.environ.update(GITHUB_REPOSITORY=repo,
                          GITHUB_WORKFLOW_REF=f"{repo}/.github/workflows/machisoi-manual.yml@refs/heads/main")
        for field in ("repository", "head_repository"):
            self.upstream[field]["full_name"] = repo

    def install_only(self):
        self.official()
        os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch", PUBLISHER_RUN_ID="", PUBLISHER_RUN_ATTEMPT="",
                          REQUESTED_RELEASE_ID="42")
        tag = "v1.5.3"
        self.rows = [row(tag)]
        self.candidate = dict(CANDIDATE, tag=tag)
        self.current = {"tag": "v1.5.2", "commit": "1" * 40}
        self.label = manual.marker(self.current)
        self.after_tag = self.upload_label = manual.marker(self.candidate)
        self.public = release(tag)
        self.answers[f"releases/tags/{tag}"] = self.public
        self.answers[f"git/ref/tags/{tag}"] = {"ref": f"refs/tags/{tag}", "object": {"sha": OID, "type": "tag"}}
        self.answers[f"git/tags/{OID}"]["tag"] = tag
        self.record.unlink()
        self.record.parent.rmdir()
        self.proof = {"distribution": "mac-reinstall", "release": dict(RELEASE, tag=tag),
                      "receipt_sha256": "a" * 64, "asset_ids": {"image.png": 14, "receipt.json": 15}}
        self.verify_public = self.enterContext(patch.object(manual.install, "verify_public", return_value=self.proof))

    def identify_install(self):
        result = self.step("identify")
        self.assertEqual(result, {"publisher": manual.encode(self.proof)})
        os.environ.update(PUBLISHER=result["publisher"])

    def test_install_only_dispatch_rechecks_public_evidence_without_a_registration_artifact(self):
        self.install_only()
        self.identify_install()
        self.stage_manual()
        self.step("deploy")
        self.assertEqual(self.verify_public.call_args_list, [call(manual.github, self.proof["release"], self.public)] * 4)
        self.assertEqual(self.current, self.candidate)
        self.assertEqual([action for action, *_ in self.writes], ["upload", "switch"])
        self.assertEqual(self.step("prepare"), {})
        self.assertFalse(any(path.startswith("actions/") for path in self.requests))
        self.assertFalse(self.record.parent.exists())

    def test_install_only_rejects_other_repositories_triggers_ids_and_unconfirmed_publication(self):
        self.install_only()
        for override in ({"GITHUB_EVENT_NAME": "workflow_run"}, {"PUBLISHER_RUN_ID": "71"}, {"PUBLISHER_RUN_ATTEMPT": "2"},
                         {"REQUESTED_RELEASE_ID": "43"}, {"REQUESTED_RELEASE_ID": "042"},
                         {"GITHUB_REPOSITORY": ENV["GITHUB_REPOSITORY"], "GITHUB_WORKFLOW_REF": ENV["GITHUB_WORKFLOW_REF"]}):
            with self.subTest(override=override), patch.dict(os.environ, override), self.assertRaises(manual.Refused):
                self.step("identify")
        for values in ({"immutable": False}, {"draft": True}, {"prerelease": True}, {"id": 41}):
            with self.subTest(values=values), patch.dict(self.public, values), self.assertRaises(manual.Refused):
                self.step("identify")
        self.rows.append(row(TAG))
        with self.assertRaises(manual.Refused):
            self.step("identify")
        self.rows.pop()
        self.verify_public.assert_not_called()
        self.verify_public.side_effect = ValueError("unverified receipt")
        with self.assertRaisesRegex(ValueError, "unverified receipt"):
            self.step("identify")
        self.assertFalse(any("artifacts" in path for path in self.requests))
        self.cli.assert_not_called()

    def test_install_only_never_accepts_a_v3_record_or_an_altered_plan(self):
        publisher = manual.identify(ENV, self.api, self.now)
        record = registration()
        for key in ("record", "verification"):
            record[key]["source"]["tag"] = "v1.5.3"
        with self.assertRaisesRegex(manual.Refused, "cannot use registration"):
            manual.verify_record(manual.encode(record).encode(), publisher)
        self.install_only()
        self.identify_install()
        with patch.dict(self.proof["asset_ids"], {"image.png": 42}), self.assertRaises(manual.Refused):
            self.step("prepare")
        self.assertFalse((self.work / "manual-source").exists())
        self.stage_manual()
        plan = json.loads(os.environ["PLAN"])
        plan["release"]["tag_object"] = HEAD
        with patch.dict(os.environ, PLAN=manual.encode(plan)):
            os.environ["DIGEST"] = self.step("verify")["digest"]
            with self.assertRaisesRegex(manual.Refused, "release changed"):
                self.step("deploy")
        self.cli.assert_not_called()

    def test_install_only_evidence_cannot_change_during_upload(self):
        self.install_only()
        self.identify_install()
        self.stage_manual()
        self.after_upload = lambda: self.proof.update(receipt_sha256="c" * 64)
        with self.assertRaisesRegex(manual.Refused, "publisher changed"):
            self.step("deploy")
        self.assertEqual(self.active, BEFORE)
        self.assertEqual([action for action, *_ in self.writes], ["upload"])

    def test_only_an_official_routing_only_notification_is_a_noop_before_release(self):
        self.official()
        names = ("route", "identify", "package", "authorize-publish", "publish", "verify-register")
        jobs = [dict(self.job, id=100 + i, name=name, conclusion="success" if name == "route" else "skipped")
                for i, name in enumerate(names)]
        listing = self.answers["actions/runs/71/attempts/2/jobs?per_page=100"]
        listing.update(total_count=len(jobs), jobs=jobs)
        self.assertEqual(self.step("identify"), {})
        self.assertEqual(self.requests, ["actions/workflows/release-publish.yml", "actions/runs/71",
                                         "actions/runs/71/attempts/2/jobs?per_page=100"])
        for target, change in ((os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}),
                               (self.upstream, {"event": "workflow_dispatch"}), (jobs[0], {"conclusion": "skipped"}),
                               (listing, {"total_count": 7}), (jobs[2], {"id": jobs[1]["id"]}),
                               (jobs[3], {"run_attempt": 2.0}), (jobs[-1], {"run_id": 71.0}),
                               (jobs[0], {"run_attempt": 1}), (jobs[1], {"conclusion": "success"}),
                               (jobs[-1], {"head_sha": COMMIT}), (jobs[2], {"name": "unexpected"})):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(manual.Refused):
                self.step("identify")
        self.cli.assert_not_called()

    def released(self):
        os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch", PUBLISHER_RUN_ID="",
                          PUBLISHER_RUN_ATTEMPT="", REQUESTED_RELEASE_ID="42")
        self.answers[f"releases/tags/{TAG}"]["published_at"] = (self.now - timedelta(days=2)).isoformat()
        records = deepcopy(self.results)
        self.answers["actions/artifacts?name=publication-record&per_page=100"] = records
        return records

    def test_release_notification_routes_only_the_current_registered_release_to_both_checks(self):
        records = self.released()
        old = dict(self.artifact, created_at=(self.now - timedelta(days=3)).isoformat())
        fork = dict(self.artifact, workflow_run=dict(self.artifact["workflow_run"], head_repository_id=33))
        records.update(total_count=4, artifacts=[old, fork, self.artifact, dict(self.artifact, expired=True)])
        self.build()
        self.assertEqual(json.loads(os.environ["PUBLISHER"])["requested_release_id"], 42)
        self.step("deploy")
        self.assertEqual(self.active, AFTER)
        self.assertEqual([op[0] for op in self.writes], ["upload", "switch"])
        self.assertEqual(self.step("prepare"), {})
        self.assertEqual(self.requests.count("actions/artifacts?name=publication-record&per_page=100"), 3)

    def test_release_lookup_cannot_replace_a_successful_register_job_or_pin_a_different_record(self):
        records = self.released()
        for bad in ({"PUBLISHER_RUN_ID": "71"}, {"GITHUB_EVENT_NAME": "workflow_run"},
                    {"REQUESTED_RELEASE_ID": "0042"}, {"REQUESTED_RELEASE_ID": "42\n"}):
            with self.subTest(bad=bad), patch.dict(os.environ, bad), self.assertRaises(manual.Refused):
                self.step("identify")
        self.get.assert_not_called()
        for target, values in (
            (self.answers[f"releases/tags/{TAG}"], {"id": 43, "immutable": False,
                                                  "published_at": (self.now - timedelta(days=91)).isoformat()}),
            (self.job, {"conclusion": "skipped"}),
            (self.upstream, {"conclusion": "failure"}),
            (records, {"total_count": 2}),
            (records["artifacts"][0], {"expired": True, "id": 163,
                                      "created_at": (self.now - timedelta(days=3)).isoformat(),
                                      "expires_at": self.now.isoformat()}),
            (records["artifacts"][0]["workflow_run"], {"head_sha": "a" * 40, "repository_id": 999,
                                                      "head_branch": "topic"}),
        ):
            for field, value in values.items():
                with self.subTest(field=field), patch.dict(target, {field: value}), self.assertRaises(manual.Refused):
                    self.step("identify")
        for rows in ([], [self.artifact, dict(self.artifact, id=163)]):
            with patch.dict(records, total_count=len(rows), artifacts=rows), self.assertRaises(manual.Refused):
                self.step("identify")
        self.identify()
        other = registration()
        for key in ("record", "verification"):
            other[key]["github_release_id"] = 43
        self.record.write_text(json.dumps(other))
        with self.assertRaisesRegex(manual.Refused, "registration mismatch"):
            self.step("prepare")
        self.cli.assert_not_called()

    def test_duplicate_delivery_after_build_checks_the_live_worker_before_skipping(self):
        self.released()
        self.build()
        self.current, self.active, self.label = CANDIDATE, AFTER, AFTER_TAG
        self.step("deploy")
        self.assertEqual(self.events, ["account", "live", "worker"])
        self.assertEqual(self.writes, [])

    def test_delivery_never_accepts_an_unverified_competing_worker(self):
        self.released()
        self.build()
        self.current = CANDIDATE
        with self.assertRaisesRegex(manual.Refused, "Worker does not match"):
            self.step("deploy")
        self.assertEqual(self.writes, [])

    def test_release_becomes_stale_after_build(self):
        self.released()
        self.build()
        self.answers[f"releases/tags/{TAG}"]["id"] = 43
        with self.assertRaises(manual.Refused):
            self.step("deploy")
        self.cli.assert_not_called()

    def test_disabled_non_main_local_or_invalid_input_never_connects(self):
        for key, value in (("MACHISOI_MANUAL_PUBLIC", ""), ("MACHISOI_MANUAL_PUBLIC", "ON"),
                           ("GITHUB_REF", "refs/tags/v2.10.0"), ("GITHUB_EVENT_NAME", "pull_request"),
                           ("GITHUB_ACTIONS", "false"), ("GITHUB_WORKFLOW_REF", "other"),
                           ("GITHUB_REPOSITORY_ID", "999"), ("GITHUB_REPOSITORY_OWNER_ID", "999"),
                           *(("PUBLISHER_RUN_ID", bad) for bad in ("0", "-1", "01", "1\n", "2/../3", "3+1"))):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}), self.assertRaises(manual.Refused):
                self.step("identify")
        self.get.assert_not_called()
        self.https.assert_not_called()
        self.cli.assert_not_called()

    def test_success_alone_is_not_a_publisher_record(self):
        for target, changes in (
            (self.upstream, {"id": 77, "workflow_id": 22, "path": ".github/workflows/other.yml", "event": "push",
                        "head_branch": "release", "conclusion": "failure", "status": "queued", "run_attempt": 3}),
            (self.upstream["head_repository"], {"id": 99, "full_name": "fork/manual"}),
            (self.upstream["repository"]["owner"], {"id": 99}),
            (self.job, {"name": "publish", "run_id": 70, "run_attempt": 1, "head_sha": COMMIT,
                        "status": "in_progress", "conclusion": "skipped"}),
            (self.answers["actions/workflows/release-publish.yml"], {"state": "disabled_manually", "path": "another"}),
            (self.artifact, {"expired": True, "name": "publish-observation", "id": -1, "size_in_bytes": 0,
                             "created_at": (self.now - timedelta(days=91)).isoformat(), "expires_at": self.now.isoformat()}),
            (self.artifact["workflow_run"], {"id": 70, "head_sha": COMMIT, "head_repository_id": 99}),
            (self.results, {"total_count": 2, "artifacts": [self.artifact, self.artifact]}),
        ):
            for key, value in changes.items():
                with self.subTest(field=key), patch.dict(target, {key: value}), self.assertRaises(manual.Refused):
                    self.step("identify")
        self.cli.assert_not_called()

    def test_registration_requires_both_complete_v3_documents_and_cross_checks(self):
        publisher = manual.identify(ENV, self.api, self.now)
        self.assertEqual(manual.verify_record(self.record.read_bytes(), publisher), RELEASE)
        for path, value in (
            ("dry_run", True), ("schema_version", "other"), ("record.immutable", False), ("record.suspended", True),
            ("verification.release_verified", False), ("verification.immutable", False), ("verification.publication_id", AFTER),
            ("verification.publisher_run_id", 72), ("verification.publisher_run_attempt", 1),
            ("verification.github_release_id", 43), ("verification.source.main_snapshot_sha", COMMIT),
            ("record.release.source_commit", HEAD), ("record.release.artifact_size", 90),
            ("record.assets.0.asset_id", 2), ("record.assets.0.name", "unrelated.zip"),
            ("verification.assets.0.size", 5), ("verification.assets.2.sha256", "e" * 64),
            ("verification.assets.3.verified", False), ("record.assets.0.extra", 1),
            ("both.source.tag", "v3.0.0"), ("both.source.commit", HEAD), ("both.source.tag_oid", COMMIT),
            ("both.source.repository_id", 30), ("both.source.repository_owner_id", 19), ("both.github_release_id", 99),
        ):
            doc = registration()
            for prefix in ("record", "verification") if path.startswith("both.") else ("",):
                target, keys = doc, path.replace("both", prefix).split(".")
                for key in keys[:-1]:
                    target = target[int(key) if key.isdigit() else key]
                target[keys[-1]] = value
            with self.subTest(field=path), self.assertRaises(ValueError):
                manual.confirm_release(self.api, manual.verify_record(json.dumps(doc).encode(), publisher))
        with self.assertRaisesRegex(ValueError, "duplicate_json_key"):
            manual.verify_record(b'{"dry_run":true,"dry_run":false}', publisher)
        self.cli.assert_not_called()

    def test_sort_all_pages_and_skip_only_confirmed_unpublished_or_prerelease_tags(self):
        self.rows = ([row(f"not-a-release-{i}") for i in range(98)] + [row("v2.9.11"), row("v19.0.0-rc1")]
                     + [row(TAG), row("v3.0.0"), row("v5.0.0"), row("v4.0.0")])
        self.answers.update({"releases/tags/v5.0.0": None, "releases/tags/v4.0.0": release("v4.0.0", draft=True),
                             "releases/tags/v3.0.0": release("v3.0.0", prerelease=True)})
        manual.confirm_release(self.api, RELEASE)
        self.assertEqual([p for p in self.requests if p.startswith("releases/")],
                         [f"releases/tags/{tag}" for tag in ("v5.0.0", "v4.0.0", "v3.0.0", TAG)])
        self.answers[f"git/ref/tags/{TAG}"]["object"] = {"type": "commit", "sha": COMMIT}
        manual.confirm_release(self.api, dict(RELEASE, tag_object=COMMIT))

    def test_never_skip_a_higher_unconfirmed_or_noncanonical_public_release(self):
        for high, answer in (("v9.0.0", OSError("unavailable")), ("v9.0.0", release("v9.0.0", prerelease=None)),
                             ("v9.0.0", release("v9.0.0", immutable=False)), ("v09.0.0", release("v09.0.0")),
                             ("9.0.0", release("9.0.0")), ("v2147483648.0.0", release("v2147483648.0.0"))):
            self.rows = [row(TAG), row(high)]
            self.answers[f"releases/tags/{high}"] = answer
            with self.subTest(tag=high), self.assertRaises((manual.Refused, OSError)):
                manual.confirm_release(self.api, RELEASE)
        self.assertNotIn(f"releases/tags/{TAG}", self.requests)

    def test_absent_candidate_never_queries_lower_tags_and_more_than_ten_never_queries_any(self):
        self.answers[f"releases/tags/{TAG}"] = None
        with self.assertRaisesRegex(manual.Refused, "not publicly released"):
            manual.confirm_release(self.api, RELEASE)
        self.assertEqual(self.requests, ["tags?per_page=100&page=1", f"releases/tags/{TAG}"])
        self.requests.clear()
        self.rows.extend(row(f"v{i}.0.0") for i in range(3, 13))
        with self.assertRaisesRegex(manual.Refused, "first ten"):
            manual.confirm_release(self.api, RELEASE)
        self.assertEqual(self.requests, ["tags?per_page=100&page=1"])

    def test_duplicate_names_during_pagination_are_not_a_complete_tag_list(self):
        self.rows = [row(TAG), *(row(f"other-{i}") for i in range(99)), row(TAG)]
        with self.assertRaisesRegex(manual.Refused, "unstable tag list"):
            manual.confirm_release(self.api, RELEASE)
        self.assertEqual(self.requests, ["tags?per_page=100&page=1", "tags?per_page=100&page=2"])

    def test_a_registered_run_for_a_lower_public_release_cannot_win(self):
        self.identify()
        self.rows.append(row("v2.11.0"))
        self.answers["releases/tags/v2.11.0"] = release("v2.11.0", id=43)
        self.answers["git/ref/tags/v2.11.0"] = {"ref": "refs/tags/v2.11.0", "object": {"sha": COMMIT, "type": "commit"}}
        with self.assertRaisesRegex(manual.Refused, "different or unverified"):
            self.step("prepare")
        self.assertNotIn(f"releases/tags/{TAG}", self.requests)
        self.cli.assert_not_called()

    def test_other_release_id_tag_object_or_commit_stops_before_material_is_read(self):
        self.identify()
        for target, change in ((self.answers[f"releases/tags/{TAG}"], {"id": 44}),
                               (self.answers[f"git/ref/tags/{TAG}"], {"ref": "refs/tags/v2.11.0"}),
                               (self.answers[f"git/tags/{OID}"], {"sha": COMMIT}),
                               (self.answers[f"git/tags/{OID}"], {"tag": "v2.11.0"}),
                               (self.answers[f"git/tags/{OID}"]["object"], {"sha": HEAD}),
                               (self.answers[f"git/tags/{OID}"]["object"], {"type": "tag"})):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(manual.Refused):
                self.step("prepare")
        self.assertFalse((self.work / "manual-source").exists())
        self.cli.assert_not_called()

    def test_first_publication_unknown_moved_or_older_versions_are_never_selected(self):
        self.identify()
        for value in (manual.Refused("404"), {}, {"tag": TAG}, dict(OLDER, commit="invalid"),
                      dict(OLDER, extra="unexpected"), dict(OLDER, tag="v2.01.0"), dict(OLDER, tag="v2.11.0"),
                      dict(OLDER, tag=TAG), dict(OLDER, tag="v2.9.11-test")):
            self.current = value
            with self.subTest(value=value), self.assertRaises(manual.Refused):
                self.step("prepare")
        self.assertFalse((self.work / "manual-source").exists())
        self.cli.assert_not_called()

    def test_no_fallback_for_missing_symlinked_or_executable_material_or_another_demo(self):
        demo = next(item for item in self.entries if item["path"] == manual.DEMO)
        blob = self.answers["git/blobs/" + demo["sha"]]
        wrong = base64.b64decode(blob["content"]).replace(b"phcs", b"test")
        for index, (target, change) in enumerate((
            (self.answers[f"git/trees/{TREE}?recursive=1"], {"truncated": True}),
            (demo, {"path": "other-file"}), (demo, {"mode": "120000"}), (demo, {"mode": "100755"}),
            (demo, {"type": "tree"}), (blob, {"sha": "e" * 40}),
            (blob, {"content": base64.b64encode(wrong).decode()}),
        )):
            with self.subTest(case=index), patch.dict(target, change), self.assertRaises(manual.Refused):
                manual.select_sources(self.api, COMMIT, self.work / f"source-{index}")
        demo["sha"] = "b03e64bf049de39386e58966f31fe566d8c6a647"
        self.answers["git/blobs/" + demo["sha"]] = dict(blob, sha=demo["sha"], content=base64.b64encode(wrong).decode())
        with self.assertRaisesRegex(manual.Refused, "demo URL"):
            manual.select_sources(self.api, COMMIT, self.work / "wrong-demo")

    def test_changed_input_or_worker_prevents_upload(self):
        self.build()
        for field, value in (("domain", "other"), ("label", "another-worker"), ("share", 50),
                             ("current", CANDIDATE), ("current", manual.Refused("missing"))):
            with self.subTest(field=field), patch.object(self, field, value), self.assertRaises(manual.Refused):
                self.step("deploy")
            (self.stage / manual.cf_cli.CONFIG).unlink()
        with patch.dict(self.upstream, run_attempt=3), self.assertRaises(manual.Refused):
            self.step("deploy")
        (self.stage / manual.cf_cli.CONFIG).unlink()
        (self.site / "index.html").write_text("changed")
        with self.assertRaisesRegex(manual.Refused, "changed candidate"):
            self.step("deploy")
        self.assertEqual(self.writes, [])

    def test_only_the_enabled_manual_without_previews_can_be_uploaded_or_switched(self):
        self.build()
        invalid = [
            {}, OSError("offline"), dict(WORKER, success=False), dict(WORKER, success=1),
            dict(WORKER, errors=[{"code": 10000}]), dict(WORKER, result=None),
            dict(WORKER, result={**DOMAIN, "name": "machisoi-demo"}),
            dict(WORKER, result={"subdomain": DOMAIN}), dict(WORKER, result={"enabled": True}),
            dict(WORKER, result={"previews_enabled": False}),
        ]
        for key, expected in DOMAIN.items():
            for bad in (not expected, int(expected), str(expected).lower(), None):
                invalid.append(dict(WORKER, result={**DOMAIN, key: bad}))
        for after in (False, True):
            for reply in invalid:
                with self.subTest(after_upload=after, reply=reply):
                    self.worker = WORKER if after else reply
                    self.after_upload = lambda: setattr(self, "worker", reply)
                    with self.assertRaises((manual.Refused, OSError)):
                        self.step("deploy")
                    self.assertEqual([args[0] for args in self.writes], ["upload"] if after else [])
                    self.writes.clear()
                    (self.stage / manual.cf_cli.CONFIG).unlink()

    def test_the_candidate_must_be_static_and_belong_to_the_release(self):
        self.build()
        for name in ("_worker.js", "_redirects", ".env", "guide.md", "other.html", "other.png", "search.json",
                     "images/actual.png", "images/not-allowed.svg"):
            path = self.site / name
            path.write_text("not a manual asset")
            with self.subTest(name=name), self.assertRaises(manual.Refused):
                self.step("verify")
            path.unlink()
        for name in ("practice/index.html", "screens/index.html", "references/index.html", "updates/index.html",
                     "images/today-phone.png", "mark.svg", "index-data.js", "setup/index.html", "prompt.js"):
            path = self.site / name
            path.unlink()
            with self.subTest(name=name), self.assertRaisesRegex(manual.Refused, "incomplete site"):
                self.step("verify")
            path.write_text("synthetic")
        link = self.site / "foreign.html"
        link.symlink_to(self.record)
        with self.assertRaises(manual.Refused):
            self.step("verify")
        link.unlink()
        (self.site / "version.json").write_text(json.dumps(OLDER))
        with self.assertRaises(manual.Refused):
            self.step("verify")
        self.cli.assert_not_called()

    def test_race_during_upload_never_switches_traffic(self):
        self.build()
        for change in (lambda: self.answers[f"releases/tags/{TAG}"].update(id=43),
                       lambda: setattr(self, "upload_label", "foreign"),
                       lambda: setattr(self, "active", "30000000-0000-4000-8000-000000000003"),
                       lambda: setattr(self, "current", CANDIDATE), lambda: self.upstream.update(run_attempt=3),
                       lambda: (self.site / "index.html").write_text("changed")):
            for pending in (0, 1):
                self.after_upload = change
                self.pending = pending
                with self.subTest(case=change, pending=pending), patch.object(manual.time, "sleep") as sleep:
                    with self.assertRaises(manual.Refused):
                        self.step("deploy")
                    self.assertEqual(sleep.call_args_list, [call(0.5)] * pending)
                    self.assertEqual([args[0] for args in self.writes], ["upload"])
                self.writes.clear()
                (self.stage / manual.cf_cli.CONFIG).unlink()
                (self.site / "index.html").write_text("synthetic")
                self.active, self.current = BEFORE, OLDER
                self.upload_label = AFTER_TAG
                self.upstream["run_attempt"] = 2
                self.answers[f"releases/tags/{TAG}"]["id"] = 42

    def test_an_upload_returning_the_live_id_is_not_a_new_version(self):
        self.build()
        self.uploaded = BEFORE
        with self.assertRaises(manual.Refused):
            self.step("deploy")
        self.https.assert_not_called()
        self.assertEqual([args[0] for args in self.writes], ["upload"])

    def test_only_the_new_version_is_reread_before_a_full_recheck(self):
        self.build()
        self.pending = 3
        with patch.object(manual.time, "sleep") as sleep:
            self.step("deploy")
        self.assertEqual(sleep.call_args_list, [call(0.5), call(1.5), call(2.5)])
        self.assertEqual(self.events, ["account", "live", "worker", "upload", "new", "new", "new", "new",
                                       "account", "live", "worker", "switch", "live"])
        self.assertEqual(self.active, AFTER)

    def test_a_persistent_missing_version_cannot_trigger_another_upload_or_switch(self):
        self.build()
        self.pending = 4
        with patch.object(manual.time, "sleep") as sleep, self.assertRaises(manual.Refused):
            self.step("deploy")
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(self.https.call_count, 4)
        self.assertEqual([args[0] for args in self.writes], ["upload"])

    def test_a_different_version_or_an_ambiguous_read_stops_before_switching(self):
        self.build()
        for answer in (response(200, {"success": True, "result": {"id": BEFORE, "annotations": {"workers/tag": AFTER_TAG}}}),
                       response(404, dict(MISSING, errors=[{"code": 100146}, {"code": 10000}])),
                       TimeoutError("synthetic")):
            with self.subTest(answer=answer):
                self.https.return_value.getresponse.side_effect = [answer]
                with self.assertRaises((manual.Refused, TimeoutError)):
                    self.step("deploy")
                self.assertEqual([args[0] for args in self.writes], ["upload"])
                self.writes.clear()
                (self.stage / manual.cf_cli.CONFIG).unlink()

    def test_unknown_upload_outcome_is_not_retried(self):
        self.build()
        self.after_upload = Mock(side_effect=subprocess.TimeoutExpired("synthetic", 300))
        with self.assertRaises(subprocess.TimeoutExpired):
            self.step("deploy")
        self.https.assert_not_called()
        self.assertEqual([args[0] for args in self.writes], ["upload"])

    def test_uncertain_switch_is_never_repeated_or_rolled_back(self):
        self.build()

        def lost_answer(stage, *args):
            if args == ("history",):
                return [{"versions": [{"version_id": version, "percentage": 100}]}
                        for version in (AFTER, BEFORE)]
            answer = self.cf(stage, *args)
            if args[0] == "switch":
                raise subprocess.TimeoutExpired("synthetic", 1)
            return answer

        self.cli.side_effect = lost_answer
        self.step("deploy")
        self.assertEqual(self.events[-1], "live")
        self.assertEqual(self.step("prepare"), {})
        self.assertEqual([args[0] for args in self.writes], ["upload", "switch"])

    def test_uncertain_switch_requires_matching_history_live_worker_and_public_version(self):
        self.build()
        other = "30000000-0000-4000-8000-000000000003"

        def lost_answer(stage, *args):
            if args == ("history",):
                if case == "unavailable":
                    raise manual.Refused("unavailable")
                previous = other if case == "intervening" else BEFORE
                return [{"versions": [{"version_id": AFTER, "percentage": 100}]},
                        {"versions": [{"version_id": previous, "percentage": 100}]}]
            answer = self.cf(stage, *args)
            if args[0] == "switch":
                if case == "old":
                    self.active, self.label = BEFORE, BEFORE_TAG
                if case == "other":
                    self.active = other
                if case == "split":
                    self.share = 50
                if case == "public":
                    self.current = OLDER
                raise manual.UnconfirmedSwitch("missing switch receipt")
            return answer

        self.cli.side_effect = lost_answer
        for case in ("old", "other", "split", "unavailable", "intervening", "public"):
            with self.subTest(case=case), patch.object(manual.time, "sleep"):
                self.current, self.active, self.label, self.share = OLDER, BEFORE, BEFORE_TAG, 100
                self.writes.clear()
                with self.assertRaises(manual.Refused):
                    self.step("deploy")
                self.assertEqual([args[0] for args in self.writes], ["upload", "switch"])
                (self.stage / manual.cf_cli.CONFIG).unlink()

    def test_public_verification_failure_repeats_only_reads(self):
        self.build()
        with patch.object(manual, "public_version", return_value=OLDER), patch.object(manual.time, "sleep"):
            with self.assertRaisesRegex(manual.Refused, "not confirmed after switching"):
                self.step("deploy")
        self.assertEqual([args[0] for args in self.writes], ["upload", "switch"])

    def test_target_is_assets_only_and_never_the_demo(self):
        raw = manual.config()
        config = json.loads(raw.removeprefix(b"export default ").removesuffix(b";\n"))["worker"]
        self.assertEqual(config["name"], "machisoi-manual")
        self.assertEqual(config["assets"], {"htmlHandling": "auto-trailing-slash", "notFoundHandling": "404-page"})
        for change in ({"name": "machisoi-demo"}, {"entrypoint": "worker.js"}, {"workersDev": 1}, {"previewUrls": True},
                       {"observability": {"enabled": True}}, {"sendMetrics": True}, {"assets": {"directory": "../"}}):
            with self.subTest(change=change), patch.object(manual, "HERE", self.work), self.assertRaises(manual.Refused):
                settings = json.dumps({"worker": {**config, **change}}, indent=2)
                (self.work / manual.cf_cli.CONFIG).write_text("export default " + settings + ";\n")
                manual.config()


class TransportTest(unittest.TestCase):
    def test_only_a_tag_lookup_can_interpret_a_404_as_absent(self):
        with patch.object(manual, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value.__enter__.return_value
            response.status = 404
            self.assertIsNone(manual.get("example.invalid", "/tag", allow_missing=True))
            with self.assertRaises(manual.Refused):
                manual.public_version()
            for status in (301, 403, 429, 500):
                response.status = status
                with self.subTest(status=status), self.assertRaises(manual.Refused):
                    manual.get("example.invalid", "/tag", allow_missing=True)
            response.status = 200
            for body in (b"null", b"not JSON", b'{"tag":"a","tag":"b"}', b'{"n":NaN}', b'{"n":1e999}', b"{}" + b" " * 4095):
                response.read.return_value = body
                with self.assertRaises(ValueError):
                    manual.get("example.invalid", "/tag", allow_missing=True)
            with patch.dict(os.environ, GH_TOKEN="synthetic", GITHUB_REPOSITORY="example/manual"):
                response.read.return_value = b"{}" + b" " * (1024 * 1024)
                with self.assertRaisesRegex(manual.Refused, "oversized"):
                    manual.github("releases/tags/v2.10.0")
                response.read.assert_called_with(1024 * 1024 + 1)
            response.read.return_value = json.dumps(OLDER).encode()
            self.assertEqual(manual.public_version(), OLDER)
            https.assert_called_with("machisoi-manual.phcs.workers.dev", timeout=30)
            request = https.return_value.request.call_args
            self.assertEqual(request.args, ("GET", "/version.json"))
            self.assertNotIn("Authorization", request.kwargs["headers"])

    def test_only_a_single_raw_version_not_found_error_allows_a_reread(self):
        bad = [
            {}, [], dict(MISSING, success=0), dict(MISSING, success=True), dict(MISSING, result={"id": AFTER}),
            dict(MISSING, messages=[{"code": 10000}]), dict(MISSING, errors=[]), dict(MISSING, errors="100146"),
            dict(MISSING, errors=[None]), dict(MISSING, errors=[{}]), dict(MISSING, errors=[{"code": 100146}] * 2),
            dict(MISSING, errors=[{"code": 100146}, {"code": 10000}]),
            dict(MISSING, errors=[{"code": 10000}, {"code": 100146}]),
            dict(MISSING, errors=[{"code": 100146, "error_chain": [{"code": 10000}]}]),
            dict(MISSING, errors=[{"code": 100146, "message": None}]), dict(MISSING, retry_after_ms=50),
            dict(MISSING, errors=[{"code": 100146, "other_error": 10000}]),
            *(dict(MISSING, errors=[{"code": code}]) for code in (10000, 100146.0, "100146", None)),
            b'not-json', b'{"success":false,"errors":[{"code":10000,"code":100146}]}',
            b'{"success":false,"errors":[{"code":NaN}]}', json.dumps(MISSING).encode() + b" " * manual.MIB,
        ]
        cases = [(404, body, None) for body in bad]
        cases.extend((status, MISSING, None) for status in (200, 301, 400, 401, 403, 429, 502))
        cases.append((404, MISSING, "30"))
        with patch.dict(os.environ, CLOUDFLARE_API_TOKEN="synthetic"), patch.object(manual, "HTTPSConnection") as https, \
                patch.object(manual.time, "sleep", side_effect=AssertionError("unexpected retry")):
            for index, (status, body, retry_after) in enumerate(cases):
                with self.subTest(case=index, status=status):
                    https.reset_mock()
                    https.return_value.getresponse.return_value = response(status, body, retry_after)
                    with self.assertRaises(ValueError):
                        manual.uploaded_version(SCRIPT, AFTER)
                    https.assert_called_once()

    def test_the_visibility_deadline_stops_further_reads(self):
        with patch.dict(os.environ, CLOUDFLARE_API_TOKEN="synthetic"), patch.object(manual, "HTTPSConnection") as https, \
                patch.object(manual.time, "monotonic", side_effect=[100, 100.25, 111.75]), \
                patch.object(manual.time, "sleep") as sleep, self.assertRaises(manual.Refused):
            https.return_value.getresponse.return_value = response(404, MISSING)
            manual.uploaded_version(SCRIPT, AFTER)
        https.assert_called_once_with("api.cloudflare.com", timeout=11.75)
        sleep.assert_not_called()

    def fake_cli(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("real process")))
        self.enterContext(patch.dict(os.environ, GH_TOKEN="other", HTTPS_PROXY="unused",
                                     CLOUDFLARE_API_TOKEN="synthetic", CLOUDFLARE_ACCOUNT_ID="3" * 32))
        stage = work / "manual-stage"
        stage.mkdir()
        cli = work / "scripts/development/careboard_demo/cloudflare"
        self.enterContext(patch.object(manual.cf_cli, "HERE", cli))
        (stage / manual.cf_cli.CONFIG).write_bytes(manual.config())
        self.package = cli / "node_modules/cf"
        self.package.mkdir(parents=True)
        (cli / "package-lock.json").write_text('{"packages":{"node_modules/cf":{"version":"1.4.0"}}}')
        (self.package / "package.json").write_text('{"version":"1.4.0"}')
        self.output = f"│  Uploaded machisoi-manual (2 sec)\n│  Worker Version ID: {AFTER}\n"
        self.returncode = 0

        def run(command, timeout, env, *, cwd, stdin):
            self.assertEqual((timeout, cwd, stdin), (300, stage, subprocess.DEVNULL))
            self.assertEqual(set(env), {"PATH", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "HOME",
                                        "CF_SEND_TELEMETRY", "CI", "NO_COLOR"})
            self.assertEqual(env["CF_SEND_TELEMETRY"], "false")
            self.assertEqual(env["CLOUDFLARE_API_TOKEN"], "synthetic")
            self.assertNotEqual(env["HOME"], os.environ.get("HOME"))
            self.assertEqual(list(Path(env["HOME"]).iterdir()), [])
            if "./site" in command:
                return subprocess.CompletedProcess(command, self.returncode, "", self.output)
            return subprocess.CompletedProcess(command, self.returncode, self.output, "synthetic")

        self.process = self.enterContext(patch.object(manual.cf_cli.owned_process, "run_owned", side_effect=run))
        return stage

    def test_cli_is_pinned_and_runs_only_with_the_manual_config_and_its_own_environment(self):
        stage = self.fake_cli()
        self.assertEqual(manual.cf(stage, "upload", AFTER_TAG, TAG), AFTER)
        self.assertEqual(self.process.call_args.args[0], ["node", str(self.package / "bin/cf"), "workers", "versions",
                                                         "create", "./site", "--tag", AFTER_TAG, "--message", TAG])
        self.assertFalse(Path(self.process.call_args.args[2]["HOME"]).exists())
        (self.package / "package.json").write_text('{"version":"1.4.1"}')
        with self.assertRaises(ValueError):
            manual.cf(stage, "upload", AFTER_TAG, TAG)
        self.process.assert_called_once()

    def test_only_one_write_record_for_this_worker_without_previews_is_accepted(self):
        stage = self.fake_cli()
        record = self.output
        for invalid in ("", "[]", "{}", record + record, record + "https://preview.example.workers.dev/",
                        record.replace("Worker Version", "Current Version"), record.replace(AFTER, "invalid"),
                        record.replace(AFTER, ""), record.replace(AFTER, AFTER + "x"),
                        record.replace("machisoi-manual", "another"), record + "Worker Version ID: invalid"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.output = invalid
                manual.cf(stage, "upload", AFTER_TAG, TAG)
        (stage / manual.cf_cli.CONFIG).write_bytes(manual.cf_cli.config("machisoi-demo"))
        self.output = record
        with self.assertRaises(ValueError):
            manual.cf(stage, "upload", AFTER_TAG, TAG)

    def test_traffic_switch_is_limited_to_one_exact_version(self):
        stage = self.fake_cli()
        expected = {"version_id": AFTER, "percentage": 100}
        receipt = {"id": "40000000-0000-4000-8000-000000000004", "versions": [expected]}
        self.output = json.dumps(receipt)
        self.assertEqual(manual.cf(stage, "switch", AFTER), receipt)
        command = self.process.call_args.args[0]
        self.assertEqual(command[2:-1], ["workers", "deployments", "create", "--worker", "machisoi-manual",
                                        "--strategy", "percentage", "--versions"])
        self.assertEqual(json.loads(command[-1]), [expected])
        for changed in ({"id": None}, {"id": "other"}, {"versions": []}, {"versions": [expected] * 2},
                        {"versions": [{**expected, "percentage": 50}]}, {"versions": [{**expected, "version_id": BEFORE}]}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.output = json.dumps({**receipt, **changed})
                manual.cf(stage, "switch", AFTER)
        for other in ("", "{", '{"id":"other","id":"' + receipt["id"] + '","versions":' + json.dumps([expected]) + '}'):
            with self.subTest(other=other), self.assertRaises(ValueError):
                self.output = other
                manual.cf(stage, "switch", AFTER)

    def test_a_nonzero_exit_stops_even_with_a_success_record_or_json(self):
        stage = self.fake_cli()
        self.returncode = 7
        for args in (("upload", AFTER_TAG, TAG), ("switch", AFTER), ("version", AFTER)):
            with self.subTest(args=args), self.assertRaises(manual.Refused):
                manual.cf(stage, *args)
        self.assertEqual(self.process.call_count, 3)


class WorkflowTest(unittest.TestCase):
    def test_only_main_and_the_dedicated_approved_step_can_publish(self):
        workflow = (ROOT / ".github/workflows/machisoi-manual.yml").read_text()
        build, deploy = workflow.split("\n  deploy:\n")
        self.assertIn("workflows: [release-publish]", build)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", build)
        self.assertIn("workflow_dispatch:", build)
        self.assertIn("REQUESTED_RELEASE_ID: ${{ inputs.release_id }}", build)
        self.assertIn("PUBLISHER_RUN_ID: ${{ github.event.workflow_run.id || inputs.run_id }}", build)
        self.assertIn("permissions: {}", build)
        self.assertNotRegex(workflow, r": write|pull_request|schedule:|\n  release:|actions/cache|id-token:")
        self.assertNotIn("secrets.", build)
        self.assertNotIn("environment:", build)
        self.assertIn("environment: machisoi-manual-public", deploy)
        self.assertNotIn("concurrency:", build)
        self.assertIn("    concurrency:\n      group: machisoi-manual-public\n"
                      "      cancel-in-progress: false\n      queue: max\n", deploy)
        self.assertIn("needs.build.result == 'success' && needs.build.outputs.artifact && needs.build.outputs.digest", deploy)
        self.assertIn("artifact-ids: ${{ steps.identify.outputs.artifact_id }}", build)
        download, = (part for part in build.split("\n      - ") if "actions/download-artifact@" in part)
        self.assertIn("if: steps.identify.outputs.artifact_id\n", download)
        self.assertIn("id: prepare\n        if: steps.identify.outputs.publisher\n", build)
        self.assertIn("artifact-ids: ${{ needs.build.outputs.artifact }}", deploy)
        for job in (build, deploy):
            self.assertIn("vars.MACHISOI_MANUAL_PUBLIC == 'on' && github.ref == 'refs/heads/main'", job)
            self.assertIn("persist-credentials: false", job)
            self.assertIn("npm ci --ignore-scripts", job)
            self.assertIn("package-manager-cache: false", job)
        self.assertIn("working-directory: scripts/development/manual_site", build)
        self.assertIn("working-directory: scripts/development/careboard_demo/cloudflare", deploy)
        self.assertNotIn("continue-on-error", workflow)
        self.assertIn('          npm ci --ignore-scripts --no-audit --no-fund\n          npm test\n'
                      '          node build.mjs --source "$RUNNER_TEMP/manual-source"', build)
        self.assertLess(build.index("npm test"), build.index("manual_site/publish.py verify"))
        self.assertLess(build.index("manual_site/publish.py verify"), build.index("actions/upload-artifact@"))
        holders = [step for step in deploy.split("\n      - ") if "secrets." in step]
        self.assertEqual(len(holders), 1)
        self.assertIn("manual_site/publish.py deploy", holders[0])
        self.assertEqual(workflow.count("secrets.MACHISOI_MANUAL_CLOUDFLARE_"), 2)
        self.assertNotRegex(workflow, r"(?m)^ +(?:repository|ref):|^ +run: .*\$\{\{")
        for action in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(action, r"^actions/[a-z-]+@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
