"""Verify the release-publish attempt that requested a public site update."""
import re

from scripts.development.release_tag_checks import REPO, positive


PUBLISHER = ".github/workflows/release-publish.yml"


class Refused(ValueError):
    """Only fixed, non-sensitive reasons may appear in the workflow log."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def _completed(job, run, conclusion):
    return (job["status"] == "completed" and job["conclusion"] == conclusion and positive(job["id"])
            and positive(job["run_id"]) and job["run_id"] == run["id"]
            and positive(job["run_attempt"]) and job["run_attempt"] == run["run_attempt"]
            and job["head_sha"] == run["head_sha"])


def _skipped_registration(env, run, jobs):
    """Only the trusted publisher's successful routing-only attempt is a no-op, even before publication."""
    if (env["GITHUB_EVENT_NAME"] != "workflow_run" or run["event"] != "workflow_run"
            or env["GITHUB_REPOSITORY"] != REPO):
        return False
    skipped = {"identify", "package", "authorize-publish", "publish", "verify-register"}
    return (len(jobs) == len(skipped) + 1 == len({job["id"] for job in jobs})
            and {job["name"] for job in jobs} == skipped | {"route"}
            and all(_completed(job, run, "success" if job["name"] == "route" else "skipped") for job in jobs))


def registration(env, api, run_id):
    """Return the successful register job's identity, or None for a verified routing-only notification."""
    require(re.fullmatch(r"[1-9][0-9]{0,15}", run_id) and positive(int(run_id)), "invalid run ID")
    workflow = api("actions/workflows/release-publish.yml")
    run = api(f"actions/runs/{run_id}")
    require(workflow["path"] == run["path"] == PUBLISHER and workflow["state"] == "active"
            and positive(workflow["id"]) and positive(run["workflow_id"]) and workflow["id"] == run["workflow_id"]
            and run["event"] in ("workflow_run", "workflow_dispatch") and run["head_branch"] == "main"
            and run["status"] == "completed" and run["conclusion"] == "success"
            and re.fullmatch("[a-f0-9]{40}", run["head_sha"]) and positive(run["id"]) and run["id"] == int(run_id)
            and positive(run["run_attempt"]), "unconfirmed publisher run")
    if env["GITHUB_EVENT_NAME"] == "workflow_run":
        require(env["PUBLISHER_RUN_ATTEMPT"] == str(run["run_attempt"]), "stale publisher attempt")
    for repo in (run["repository"], run["head_repository"]):
        require(positive(repo["id"]) and str(repo["id"]) == env["GITHUB_REPOSITORY_ID"]
                and positive(repo["owner"]["id"]) and str(repo["owner"]["id"]) == env["GITHUB_REPOSITORY_OWNER_ID"]
                and repo["full_name"] == env["GITHUB_REPOSITORY"], "foreign publisher run")

    listing = api(f"actions/runs/{run_id}/attempts/{run['run_attempt']}/jobs?per_page=100")
    jobs = listing["jobs"]
    require(isinstance(jobs, list) and positive(listing["total_count"])
            and listing["total_count"] == len(jobs) <= 100, "incomplete publisher jobs")
    registered = [job for job in jobs if job["name"] == "verify-register"]
    require(len(registered) == 1, "registration job missing")
    job = registered[0]
    if job["conclusion"] == "skipped" and _skipped_registration(env, run, jobs):
        return None
    require(_completed(job, run, "success"), "registration did not succeed in this attempt")
    return {"run_id": run["id"], "attempt": run["run_attempt"], "workflow_id": workflow["id"], "job_id": job["id"],
            "head_sha": run["head_sha"], "repo_id": run["repository"]["id"], "owner_id": run["repository"]["owner"]["id"]}
