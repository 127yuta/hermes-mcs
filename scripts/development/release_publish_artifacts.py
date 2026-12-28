"""Recover a publisher's own pre-PATCH binding or prove that no earlier publish step ran."""
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from adapters.sdc.protocol import strict_json  # noqa: E402

WORKFLOW = ".github/workflows/release-publish.yml"
PUBLISH_STEP = "github release draft/upload/publish"
SAVE_STEP = "save failed publish binding"
FILENAME = "publish-observation.binding.json"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def same_number(value, expected):
    return type(value) is int and value == expected


def unpack(raw, item):
    """Check the original GitHub ZIP, then read one regular file without extracting paths."""
    require(len(raw) == item["size_in_bytes"] and item["digest"] == "sha256:" + sha256(raw).hexdigest(),
            "artifact digest mismatch")
    with ZipFile(BytesIO(raw)) as archive:
        require(len(archive.infolist()) == 1, "unexpected archive contents")
        entry = archive.infolist()[0]
        require(entry.filename == entry.orig_filename == FILENAME and 0 < entry.file_size <= 16384
                and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                and not (entry.external_attr & 16 or entry.flag_bits & 1), "unexpected archive entry")
        return archive.read(entry)


class Publisher:
    """The workflow's own run and commit, distinct from the release candidate and the upstream CI run."""

    def __init__(self, env):
        self.repo = env["GITHUB_REPOSITORY"]
        self.repo_id = int(env["GITHUB_REPOSITORY_ID"])
        self.owner_id = int(env["GITHUB_REPOSITORY_OWNER_ID"])
        self.run = int(env["GITHUB_RUN_ID"])
        self.attempt = int(env["GITHUB_RUN_ATTEMPT"])
        self.commit = env["GITHUB_SHA"]
        self.event = env["GITHUB_EVENT_NAME"]
        require(min(self.repo_id, self.owner_id, self.run, self.attempt) > 0
                and re.fullmatch("[0-9a-f]{40}", self.commit)
                and self.event in ("workflow_run", "workflow_dispatch")
                and env["GITHUB_WORKFLOW_REF"] == f"{self.repo}/{WORKFLOW}@refs/heads/main", "unexpected publisher")

    def _get(self, path):
        return subprocess.check_output(
            ["gh", "api", "--hostname", "github.com", f"repos/{self.repo}/actions/{path}"],
            stdin=subprocess.DEVNULL, timeout=60)

    def _job(self, attempt):
        listing = strict_json(self._get(f"runs/{self.run}/attempts/{attempt}/jobs?per_page=100"))
        jobs = listing["jobs"]
        require(type(jobs) is list and same_number(listing["total_count"], len(jobs)) and len(jobs) <= 100,
                "incomplete job list")
        publishers = [j for j in jobs if j["name"] == "publish"]
        require(len(publishers) == 1, "ambiguous publishing job")
        job = publishers[0]
        require(same_number(job["run_id"], self.run) and same_number(job["run_attempt"], attempt)
                and job["head_sha"] == self.commit and job["status"] == "completed"
                and type(job["steps"]) is list, "unexpected publishing job")
        return job

    def _check_attempt(self, number, workflow_id):
        run = strict_json(self._get(f"runs/{self.run}/attempts/{number}"))
        require(same_number(run["id"], self.run) and same_number(run["run_attempt"], number)
                and run["path"] == WORKFLOW and same_number(run["workflow_id"], workflow_id)
                and run["event"] == self.event and run["head_branch"] == "main" and run["head_sha"] == self.commit
                and run["status"] == "completed" and run["conclusion"] == "failure", "unconfirmed run attempt")
        for repo in (run["repository"], run["head_repository"]):
            require(same_number(repo["id"], self.repo_id) and same_number(repo["owner"]["id"], self.owner_id)
                    and repo["full_name"] == self.repo, "unexpected publisher repository")

    def _workflow_id(self):
        workflow = strict_json(self._get("workflows/release-publish.yml"))
        require(workflow["path"] == WORKFLOW and workflow["state"] == "active"
                and type(workflow["id"]) is int and workflow["id"] > 0, "unexpected workflow")
        return workflow["id"]

    def _unstarted(self, number, workflow_id):
        # A skipped job has no steps. A failed job must explicitly show the publish step as skipped.
        self._check_attempt(number, workflow_id)
        job = self._job(number)
        steps = job["steps"]
        if job["conclusion"] == "skipped" and not steps:
            return True
        release = [step for step in steps if step["name"] == PUBLISH_STEP]
        return (job["conclusion"] == "failure" and len(release) == 1 and release[0]["conclusion"] == "skipped"
                and all(s["name"] != SAVE_STEP or s["conclusion"] == "skipped" for s in steps)
                and all(s["status"] == "completed" and s["conclusion"] in ("success", "failure", "skipped")
                        for s in steps))

    def _restore(self, item, name, folder, previous):
        source = item["workflow_run"]
        require(item["name"] == name and type(item["id"]) is int and item["id"] > 0
                and item["expired"] is False and type(item["size_in_bytes"]) is int
                and 0 < item["size_in_bytes"] <= 65536 and same_number(source["id"], self.run)
                and source["head_sha"] == self.commit and source["head_branch"] == "main"
                and same_number(source["repository_id"], self.repo_id)
                and same_number(source["head_repository_id"], self.repo_id), "unexpected artifact source")
        job = self._job(previous)
        saved = [s for s in job["steps"] if s["name"] == SAVE_STEP]
        created = datetime.fromisoformat(item["created_at"])
        require(job["conclusion"] == "failure" and len(saved) == 1 and saved[0]["conclusion"] == "success"
                and datetime.fromisoformat(job["started_at"]) <= created <= datetime.fromisoformat(job["completed_at"])
                and created <= datetime.now(UTC) < datetime.fromisoformat(item["expires_at"]),
                "unconfirmed publishing attempt")
        data = unpack(self._get(f"artifacts/{item['id']}/zip"), item)
        binding = strict_json(data)
        require(binding["schema_version"] == "mcs.release-publish-binding.local.v1"
                and same_number(binding["publisher_run_id"], self.run)
                and type(binding["publisher_run_attempt"]) is int and 1 <= binding["publisher_run_attempt"] <= previous,
                "mismatched binding")
        # Keep the original attempt. The publish command checks the signed plan and all assets before any write.
        with os.fdopen(os.open(folder / FILENAME, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as output:
            output.write(data)

    def recover(self, folder):
        """Never infer a missing binding from a broken artifact lookup or replace an existing record."""
        folder.mkdir(mode=0o700)
        if self.attempt == 1:
            return None
        workflow_id = None
        for number in range(self.attempt - 1, 0, -1):
            name = f"publish-binding-{self.run}-{number}"
            listing = strict_json(self._get(f"runs/{self.run}/artifacts?name={name}&per_page=100"))
            items = listing["artifacts"]
            require(type(items) is list and same_number(listing["total_count"], len(items)) and len(items) <= 1,
                    "ambiguous artifact")
            if items:
                self._restore(items[0], name, folder, number)
                return None
            # Only cross a gap if the publisher verifiably never ran in this attempt.
            # Missing evidence still allows reading a signed ID, never another PATCH.
            try:
                workflow_id = workflow_id or self._workflow_id()
                if not self._unstarted(number, workflow_id):
                    return None
            except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
                print("::notice::公開処理を開始していないことを確認できません。再送は行いません。")
                return None
        return f"{self.run}:{self.attempt}:{self.commit}"


def main():
    marker = Publisher(os.environ).recover(Path("obs"))
    if marker:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print("proven_unstarted=" + marker, file=output)


if __name__ == "__main__":
    main()
