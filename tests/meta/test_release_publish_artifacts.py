"""Exercise publisher evidence handoff in the actual workflow with a synthetic, local-only gh."""
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import textwrap
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/release-publish.yml").read_text().split("\n  publish:\n", 1)[1]
FILENAME = "publish-observation.binding.json"
COMMIT = "a" * 40
SAVED = "save failed publish binding"
PUBLISH = "github release draft/upload/publish"
PUBLISHER = ".github/workflows/release-publish.yml"


def script(name):
    step = WORKFLOW.split(f"      - name: {name}\n", 1)[1].split("        run: |\n", 1)[1]
    return textwrap.dedent(re.split(r"\n {0,9}\S", step, maxsplit=1)[0])


class PublisherArtifacts(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "python3").symlink_to(sys.executable)
        gh = self.root / "gh"
        gh.write_text("""#!/bin/sh
set -eu
echo "$*" >> calls
case "$*" in
  "api --hostname github.com repos/synthetic/repo/actions/runs/61/artifacts?name=publish-binding-61-2&per_page=100")
    cat artifacts.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/runs/61/artifacts?name=publish-binding-61-1&per_page=100")
    cat history/artifacts-1.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/workflows/release-publish.yml")
    cat history/workflow.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/runs/61/attempts/1") cat history/run-1.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/runs/61/attempts/2") cat history/run-2.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/runs/61/attempts/1/jobs?per_page=100")
    cat history/jobs-1.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/runs/61/attempts/2/jobs?per_page=100")
    cat jobs.json ;;
  "api --hostname github.com repos/synthetic/repo/actions/artifacts/85/zip") cat archive.zip ;;
  "release verify v1.5.4 -R synthetic/repo") ;;
  "release download v1.5.4 -p "*)
    printf '%s' "$ASSET" > "redownload/$5" ;;
  "release verify-asset v1.5.4 redownload/"*" -R synthetic/repo")
    test -s "$4"
    test "$4" != "$REJECT" ;;
  *) exit 42 ;;
esac
""")
        gh.chmod(0o700)
        now = datetime.now(UTC)
        self.source = {"id": 61, "repository_id": 30, "head_repository_id": 30,
                       "head_branch": "main", "head_sha": COMMIT}
        self.item = {"id": 85, "name": "publish-binding-61-2", "workflow_run": self.source, "expired": False,
                     "created_at": (now - timedelta(minutes=2)).isoformat(),
                     "expires_at": (now + timedelta(days=6)).isoformat()}
        self.job = {"name": "publish", "run_id": 61, "run_attempt": 2, "head_sha": COMMIT,
                    "status": "completed", "conclusion": "failure",
                    "started_at": (now - timedelta(minutes=3)).isoformat(),
                    "completed_at": (now - timedelta(minutes=1)).isoformat(),
                    "steps": [{"name": SAVED, "conclusion": "success"}]}
        self.workflow = {"id": 82, "path": PUBLISHER, "state": "active"}
        repo = {"full_name": "synthetic/repo", "id": 30, "owner": {"id": 10}}
        self.runs = {i: {"id": 61, "run_attempt": i, "path": PUBLISHER, "workflow_id": 82,
                         "event": "workflow_run", "head_branch": "main", "head_sha": COMMIT,
                         "status": "completed", "conclusion": "failure", "repository": repo, "head_repository": repo}
                     for i in (1, 2)}
        self.skipped = dict(self.job, run_attempt=1, conclusion="skipped", steps=[])
        self.earlier = {"total_count": 1, "jobs": [self.skipped]}
        self.not_started = dict(self.job, steps=[
            {"name": "fetch authorize result", "status": "completed", "conclusion": "failure"},
            {"name": PUBLISH, "status": "completed", "conclusion": "skipped"},
        ])
        self.binding = {"schema_version": "mcs.release-publish-binding.local.v1", "publisher_run_id": 61,
                        "publisher_run_attempt": 1, "github_release_id": 901}
        self.archive()

    def archive(self, name=FILENAME, *, extra=False, data=None):
        data = json.dumps(self.binding).encode() if data is None else data
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr(name, data)
            if extra:
                archive.writestr("other", "unrelated")
        body = buf.getvalue()
        (self.root / "archive.zip").write_bytes(body)
        self.item.update(digest="sha256:" + hashlib.sha256(body).hexdigest(), size_in_bytes=len(body))

    def run_step(self, name, **overrides):
        work = Path(mkdtemp(dir=self.root))
        for entry in ("archive.zip", "artifacts.json", "jobs.json", "work", "history"):
            if (self.root / entry).exists():
                (work / entry).symlink_to(self.root / entry)
        env = {"PATH": str(self.root) + os.pathsep + os.defpath, "GITHUB_WORKSPACE": str(ROOT),
               "GITHUB_REPOSITORY": "synthetic/repo", "GITHUB_REPOSITORY_ID": "30", "GITHUB_SHA": COMMIT,
               "GITHUB_REPOSITORY_OWNER_ID": "10", "GITHUB_EVENT_NAME": "workflow_run",
               "GITHUB_OUTPUT": str(work / "outputs"),
               "GITHUB_WORKFLOW_REF": "synthetic/repo/.github/workflows/release-publish.yml@refs/heads/main",
               "GITHUB_RUN_ID": "61", "GITHUB_RUN_ATTEMPT": "3", **overrides}
        result = subprocess.run(["bash", "-c", script(name)], cwd=work, env=env, timeout=10,
                                capture_output=True, text=True)
        calls = (work / "calls").read_text().splitlines() if (work / "calls").exists() else []
        return result, work, calls

    def restore(self, *, items=None, jobs=None, older=(), accepted=False, marker=False, **env):
        items = [self.item] if items is None else items
        jobs = [self.job] if jobs is None else jobs
        for label, rows in (("artifacts", items), ("jobs", jobs)):
            (self.root / (label + ".json")).write_text(json.dumps({"total_count": len(rows), label: rows}))
        history = self.root / "history"
        history.mkdir(exist_ok=True)
        (history / "workflow.json").write_text(json.dumps(self.workflow))
        (history / "jobs-1.json").write_text(json.dumps(self.earlier))
        (history / "artifacts-1.json").write_text(json.dumps({"total_count": len(older), "artifacts": older}))
        for attempt, data in self.runs.items():
            (history / f"run-{attempt}.json").write_text(json.dumps(data))
        result, work, calls = self.run_step("restore previous publish binding", **env)
        self.assertEqual(result.returncode == 0, accepted, result)
        out = work / "outputs"
        self.assertEqual(out.read_text() if out.exists() else "",
                         f"proven_unstarted=61:3:{COMMIT}\n" if marker else "", result)
        target = work / "obs" / FILENAME
        if not accepted:
            self.assertFalse(target.exists())
        return target, calls

    def test_success_and_failure_keep_separate_artifacts(self):
        publish, verify = WORKFLOW.split("\n  verify-register:\n")
        self.assertLess(publish.index("restore previous publish binding"), publish.index("release_publish.py publish"))
        self.assertIn("restore previous publish binding\n        id: restore", publish)
        env = publish.split("      - name: " + PUBLISH + "\n", 1)[1].split("        run: |", 1)[0]
        self.assertIn("MCS_PUBLISH_PROVEN_UNSTARTED: ${{ steps.restore.outputs.proven_unstarted }}", env)
        self.assertEqual(WORKFLOW.count("MCS_PUBLISH_PROVEN_UNSTARTED"), 1)
        self.assertIn("--output obs/publish-observation.json", publish)
        self.assertIn("test -s obs/publish-observation.json", publish)
        normal, failure = publish.split("      - name: " + SAVED)
        self.assertIn("name: publish-observation\n          path: |\n            obs/publish-observation.json\n"
                      "            obs/" + FILENAME, normal)
        self.assertIn("failure() && (steps.release.outcome == 'failure' || steps.observation.outcome == 'failure')", failure)
        self.assertIn("hashFiles('obs/" + FILENAME + "') != ''", failure)
        self.assertIn("name: publish-binding-${{ github.run_id }}-${{ github.run_attempt }}", failure)
        self.assertIn("path: obs/" + FILENAME + "\n", failure)
        self.assertNotIn("continue-on-error", publish)
        self.assertNotIn("overwrite:", publish)
        self.assertIn("-n publish-observation -D obs", verify)
        self.assertIn("--observation obs/publish-observation.json", verify)

    def test_initial_and_missing_binding_leave_the_signed_plan_check_to_publish(self):
        target, calls = self.restore(GITHUB_RUN_ATTEMPT="1", accepted=True)
        self.assertFalse(target.exists())
        self.assertEqual(calls, [])
        target, calls = self.restore(items=[], accepted=True)
        self.assertFalse(target.exists())
        self.assertFalse(any("/zip" in call for call in calls))

    def test_only_an_explicit_skip_in_every_attempt_proves_no_publish(self):
        target, calls = self.restore(items=[], jobs=[self.not_started], accepted=True, marker=True)
        self.assertFalse(target.exists())
        for attempt in (1, 2):
            self.assertTrue(any(call.endswith(f"/attempts/{attempt}") for call in calls))
            self.assertTrue(any(call.endswith(f"/attempts/{attempt}/jobs?per_page=100") for call in calls))
        for run in self.runs.values():
            run["event"] = "workflow_dispatch"
        self.restore(items=[], jobs=[self.not_started], accepted=True, marker=True, GITHUB_EVENT_NAME="workflow_dispatch")

    def test_missing_or_untrusted_attempt_never_proves_no_publish(self):
        earlier = self.runs[1]
        for change in ({"id": 62}, {"run_attempt": True}, {"run_attempt": 2}, {"path": "other.yml"},
                       {"workflow_id": 83}, {"head_sha": "b" * 40}, {"head_branch": "other"},
                       {"status": "queued"}, {"conclusion": "cancelled"}, {"event": "push"},
                       {"repository": dict(earlier["repository"], id=31)},
                       {"head_repository": dict(earlier["head_repository"], owner={"id": 99})}):
            with self.subTest(change=change):
                self.runs[1] = {**earlier, **change}
                self.restore(items=[], jobs=[self.not_started], accepted=True)
        self.runs[1] = earlier
        self.workflow["path"] = "other.yml"
        self.restore(items=[], jobs=[self.not_started], accepted=True)
        self.workflow["path"] = PUBLISHER
        # The API fails for the earlier attempt. A signed ID can still be checked, without authorizing another PATCH.
        del self.runs[1]
        (self.root / "history/run-1.json").unlink()
        self.restore(items=[], jobs=[self.not_started], accepted=True)

    def test_started_cancelled_or_ambiguous_steps_in_an_older_attempt_block_resend(self):
        old = dict(self.not_started, run_attempt=1)
        released = {"name": PUBLISH, "status": "completed", "conclusion": "success"}
        for change in ({"conclusion": "cancelled"}, {"steps": []}, {"steps": [released]},
                       {"steps": [dict(released, conclusion="failure")]},
                       {"steps": [dict(released, conclusion="cancelled")]},
                       {"steps": [dict(released, status="queued", conclusion="skipped")]},
                       {"steps": [*old["steps"], dict(released, name=SAVED)]},
                       {"steps": [*old["steps"], released]}, {"steps": [*old["steps"], *old["steps"]]},
                       {"run_attempt": 2}, {"run_id": 65}, {"head_sha": "b" * 40}):
            with self.subTest(change=change):
                self.earlier["jobs"] = [{**old, **change}]
                self.restore(items=[], jobs=[self.not_started], accepted=True)
        for jobs, total in (([], 0), ([old], 2), ([old, old], 2)):
            self.earlier = {"jobs": jobs, "total_count": total}
            self.restore(items=[], jobs=[self.not_started], accepted=True)

    def test_restore_preserves_the_original_attempt_and_only_the_complete_file(self):
        target, calls = self.restore(accepted=True)
        self.assertEqual(target.read_bytes(), json.dumps(self.binding).encode())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(list(target.parent.iterdir()), [target])
        self.assertEqual(len(calls), 3)

    def test_recover_most_recent_binding_only_across_proven_unstarted_attempts(self):
        self.earlier["jobs"] = [dict(self.job, run_attempt=1)]
        older = [dict(self.item, name="publish-binding-61-1")]
        target, calls = self.restore(items=[], jobs=[self.not_started], older=older, accepted=True)
        self.assertEqual(target.read_bytes(), json.dumps(self.binding).encode())
        self.assertEqual(sum(call.endswith("/zip") for call in calls), 1)
        for job in (self.job, dict(self.not_started, conclusion="cancelled"), dict(self.not_started, steps=[])):
            target, calls = self.restore(items=[], jobs=[job], older=older, accepted=True)
            self.assertFalse(target.exists())
            self.assertFalse(any("publish-binding-61-1" in call for call in calls))
        self.restore(items=[], jobs=[self.not_started], older=[dict(older[0], expired=True)])
        self.restore(items=[], jobs=[self.not_started], older=older * 2)
        self.archive(data=json.dumps(dict(self.binding, publisher_run_attempt=2)).encode())
        self.restore(items=[], jobs=[self.not_started], older=older)

    def test_refuse_other_sources_attempts_and_tampered_artifacts(self):
        self.restore(GITHUB_WORKFLOW_REF="synthetic/repo/.github/workflows/other.yml@refs/heads/main")
        self.restore(items=[self.item, self.item])
        self.restore(jobs=[self.job, self.job])
        for key, value in (("id", 62), ("head_sha", "b" * 40), ("repository_id", 99),
                           ("head_repository_id", 99), ("head_branch", "other")):
            with self.subTest(source=key):
                self.restore(items=[dict(self.item, workflow_run={**self.source, key: value})])
        for key, value in (("id", 99), ("expired", True), ("expires_at", self.job["started_at"]),
                           ("name", "publish-binding-61-1"), ("size_in_bytes", 5), ("digest", "sha256:" + "0" * 64)):
            with self.subTest(item=key):
                self.restore(items=[{**self.item, key: value}])
        for key, value in (("run_id", 20), ("run_attempt", 1), ("head_sha", "b" * 40), ("steps", []),
                           ("steps", [{"name": SAVED, "conclusion": "failure"}]), ("conclusion", "success")):
            with self.subTest(job=key, value=value):
                self.restore(jobs=[{**self.job, key: value}])

    def test_refuse_other_files_bad_archives_and_mismatched_bindings(self):
        link = zipfile.ZipInfo(FILENAME)
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for options in ({"name": link}, {"extra": True}, {"name": "../" + FILENAME}, {"data": b"x" * 16385},
                        {"data": b""}, {"data": b"not json"}):
            self.archive(**options)
            self.restore()
        for change in ({"schema_version": "other"}, {"publisher_run_id": 62}, {"publisher_run_attempt": 3},
                       {"publisher_run_attempt": 0}, {"publisher_run_attempt": True}):
            self.archive(data=json.dumps({**self.binding, **change}).encode())
            self.restore()

    def test_every_download_is_checked_by_size_hash_and_official_attestation(self):
        step = "gh release verify + verify-asset"
        self.assertLess(WORKFLOW.index(step), WORKFLOW.index("      - name: central register"))
        work = self.root / "work"
        work.mkdir()
        names = ["first.json", "second.bundle"]
        assets = [{"name": name, "size": 2, "sha256": hashlib.sha256(b"ok").hexdigest()} for name in names]
        plan = {"request": {"source": {"tag": "v1.5.4"}}, "assets": assets}
        (work / "authorize-result.json").write_text(json.dumps({"publish_plan": plan}))
        for data, reject, expected in (("ok", "", True), ("ok", "redownload/second.bundle", False),
                                       ("no", "", False), ("bad", "", False)):
            with self.subTest(data=data, reject=reject):
                result, _, calls = self.run_step(step, ASSET=data, REJECT=reject)
                self.assertEqual(result.returncode == 0, expected, result)
                verified = [call for call in calls if call.startswith("release verify-asset ")]
                self.assertEqual(verified, [f"release verify-asset v1.5.4 redownload/{n} -R synthetic/repo"
                                           for n in names] if data == "ok" else [])
