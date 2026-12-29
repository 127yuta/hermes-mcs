"""Pin GitHub tag checks to one trusted repository, workflow, commit and attempt."""
import json
from pathlib import Path

from scripts.development.release_notes import REPOSITORY_PATH


ROOT = Path(__file__).resolve().parents[2]
REPO = REPOSITORY_PATH.lstrip("/")
POLICY = json.loads((ROOT / "deployment/release-publisher/policy.json").read_bytes())
LANES = ("lint-test", "hygiene", "standalone-sdk", "incident-gates", "macos", "hermes-integration")
INSTALL = ("install (standalone)", "install (hermes)")


def positive(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def tag_run(snapshot, name, tag, commit, required):
    """The collector reads one attempt. A latest-jobs list can silently mix several attempts."""
    run, workflow, listing = snapshot["run"], snapshot["workflow"], snapshot["jobs"]
    path = f".github/workflows/{name}.yml"
    if not (run["path"] == workflow["path"] == path and run["workflow_id"] == workflow["id"]
            and all(positive(run[k]) for k in ("id", "workflow_id", "run_attempt"))
            and positive(workflow["id"]) and (name != "ci" or workflow["id"] == POLICY["ci_workflow_id"])
            and run["event"] == "push" and run["head_branch"] == tag and run["head_sha"] == commit
            and run["status"] == "completed" and run["conclusion"] == "success"):
        return None
    for repo in (run["repository"], run["head_repository"]):
        if (not positive(repo["id"]) or not positive(repo["owner"]["id"])
                or repo["id"] != POLICY["repository_id"] or repo["owner"]["id"] != POLICY["repository_owner_id"]
                or repo["full_name"] != REPO):
            return None
    jobs = listing["jobs"]
    if not (isinstance(jobs, list) and positive(listing["total_count"])
            and listing["total_count"] == len(jobs) <= 100):
        return None
    ids = {}
    for job in jobs:
        lane = job["name"]
        if lane not in required:
            continue
        if not (lane not in ids and positive(job["id"]) and job["id"] not in ids.values()
                and positive(job["run_id"]) and job["run_id"] == run["id"]
                and positive(job["run_attempt"]) and job["run_attempt"] == run["run_attempt"]
                and job["head_sha"] == commit and job["status"] == "completed" and job["conclusion"] == "success"):
            return None
        ids[lane] = job["id"]
    if len(ids) == len(required):
        return {"workflow": path, "workflow_id": workflow["id"], "run_id": run["id"],
                "attempt": run["run_attempt"], "jobs": ids}
