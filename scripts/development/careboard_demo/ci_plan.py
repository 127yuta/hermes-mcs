"""Select the independent care-board check for this exact checkout. Never publish from this workflow."""
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO), str(REPO / "ci")]
try:
    from pr_branch_sync import GitHubError, gh_api
    from published_release import published_release_tag
    from scripts.development.careboard_demo import ci_diff, ci_selection
finally:
    del sys.path[:2]

WORKFLOW = "careboard-check.yml"
LEVELS = ("skip", "smoke", "map", "generator")


def _successes(api, repo, run_id, head=None, event="push"):
    """Missing, malformed, or inaccessible history cannot narrow a check."""
    query = "head_sha=" + head if head else "branch=main"
    path = f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?event={event}&status=success&{query}&per_page=20"
    try:
        runs = api(path)["workflow_runs"]
        for run in runs:
            if (type(run["id"]) is int and str(run["id"]) != run_id and run["event"] == event
                    and run["path"] == ".github/workflows/" + WORKFLOW and run["conclusion"] == "success"
                    and re.fullmatch("[a-f0-9]{40}", run["head_sha"])
                    and (run["head_sha"] == head if head else run["head_branch"] == "main"
                         and run["head_repository"]["full_name"] == repo)):
                yield run
    except (GitHubError, OSError, ValueError, TypeError, KeyError):
        return


def _release_step(api, repo):
    """Match the fetched ref itself, for both lightweight and annotated release tags."""
    tag = published_release_tag({"GITHUB_REPOSITORY": repo}, api)
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        return None
    ref = api(f"repos/{repo}/git/ref/tags/{tag}")
    oid = ref["object"]["sha"]
    if ref["ref"] != f"refs/tags/{tag}" or not re.fullmatch("[0-9a-f]{40}", oid):
        return None
    return f"Check generator compatibility with {tag} {oid}"


def _already_verified(api, repo, run_id, number, head, candidate, level):
    # A workflow run's head_sha can refer to the PR head, not the merge. Require the explicit
    # final step of an equivalent or wider successful run for the very same two-parent commit.
    proofs = {f"Verified PR {number} {candidate} {item}" for item in LEVELS[LEVELS.index(level):]}
    release_step = None
    for event in ("pull_request", "workflow_dispatch"):
        for run in _successes(api, repo, run_id, head, event):
            if run.get("display_title") != f"careboard-pr-{number}-{head}":
                continue
            try:
                jobs = api(f"repos/{repo}/actions/runs/{run['id']}/jobs")["jobs"]
                for job in jobs:
                    if job["conclusion"] != "success":
                        continue
                    passed = {step["name"] for step in job["steps"] if step["conclusion"] == "success"}
                    if not proofs.intersection(passed):
                        continue
                    if level != "generator":
                        return True
                    # A release may have shipped since this exact merge candidate passed.
                    # Only look it up when we have a result we could actually reuse.
                    if release_step is None:
                        release_step = _release_step(api, repo)
                        if not release_step:
                            return False
                    if release_step in passed:
                        return True
            except (GitHubError, OSError, ValueError, TypeError, KeyError):
                return False
    return False


def _synced_pull(api, repo, number, env):
    """Accept only an open PR whose exact source branch and commit triggered this run."""
    if not re.fullmatch(r"[1-9][0-9]{0,9}", str(number)):
        raise ValueError("invalid PR number")
    pr = api(f"repos/{repo}/pulls/{number}")
    if (pr["number"] != int(number) or pr["state"] != "open" or pr["head"]["repo"]["full_name"] != repo
            or pr["base"]["repo"]["full_name"] != repo
            or pr["head"]["sha"] != env["GITHUB_SHA"] or env["GITHUB_REF"] != "refs/heads/" + pr["head"]["ref"]
            or pr["head"]["ref"] == "main" or not re.fullmatch("[a-f0-9]{40}", pr["merge_commit_sha"] or "")):
        raise ValueError("unexpected synchronized PR")
    return pr


def sync_candidate(event, env, *, api=gh_api):
    """Resolve a merge SHA before switching away from a bot-synchronized source commit."""
    inputs = event.get("inputs") or {}
    default = event.get("repository", {}).get("default_branch")
    ref = env["GITHUB_REF"]
    if (env["GITHUB_EVENT_NAME"] != "workflow_dispatch" or not default or not ref.startswith("refs/heads/")
            or ref in ("refs/heads/main", f"refs/heads/{default}") or inputs.get("merged_main") in ("true", True)):
        raise ValueError("synchronized checks require a non-default source branch")
    pr = _synced_pull(api, env["GITHUB_REPOSITORY"], inputs.get("pr_number"), env)
    return pr["merge_commit_sha"]


def _previous_main(api, repo, run_id):
    # The merge controller dispatches on main; PR sync dispatches on its own ref. Both possible
    # main triggers must participate or a series of bot merges will keep rebuilding the same diff.
    candidates = []
    for trigger in ("push", "workflow_dispatch"):
        for run in _successes(api, repo, run_id, event=trigger):
            if run.get("display_title") == f"careboard-main-{run['head_sha']}":
                candidates.append((run["id"], run["head_sha"]))
                break
    return max(candidates)[1] if candidates else None


def plan(event, env, *, root=REPO, api=gh_api, diff=ci_diff.changed_paths):
    """Plan from event identities, never the first page of files or only a push's immediate parent."""
    trigger = env["GITHUB_EVENT_NAME"]
    repo, candidate = env["GITHUB_REPOSITORY"], env["CANDIDATE"]
    run_id, attempt = env["GITHUB_RUN_ID"], int(env["GITHUB_RUN_ATTEMPT"])
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repo) or not re.fullmatch("[0-9a-f]{40}", candidate):
        raise ValueError("unexpected repository or commit")
    head = base = None
    full = trigger in ("schedule", "workflow_dispatch")
    number = 0
    inputs = (event.get("inputs") or {}) if trigger == "workflow_dispatch" else {}
    dispatch = inputs.get("pr_number")
    merged_main = inputs.get("merged_main") in ("true", True)
    if dispatch and merged_main:
        raise ValueError("ambiguous check target")
    if trigger == "pull_request" or dispatch:
        if dispatch:
            pr = _synced_pull(api, repo, dispatch, env)
            number, candidate = pr["number"], pr["merge_commit_sha"]
        else:
            pr, number = event["pull_request"], event["number"]
            if candidate != env["GITHUB_SHA"]:
                raise ValueError("unexpected PR checkout")
        head, base = pr["head"]["sha"], pr["base"]["sha"]
        if (type(number) is not int or number <= 0 or pr["base"]["repo"]["full_name"] != repo
                or not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) for s in (head, base))):
            raise ValueError("unexpected pull request candidate")
        full = any(label["name"] == "full-ci" for label in pr["labels"])
    elif trigger == "push" or merged_main:
        if env["GITHUB_REF"] != "refs/heads/main" or env["GITHUB_SHA"] != candidate:
            raise ValueError("unexpected main push")
        full = False
        base = _previous_main(api, repo, run_id)
    elif not full or candidate != env["GITHUB_SHA"]:
        raise ValueError("unexpected check trigger")
    paths = diff(root, candidate, base=base, head=head)
    level, reason = ci_selection.select_with_reason(paths, full=full)
    if (head and not pr.get("draft") and attempt == 1 and level != "skip"
            and event.get("action") != "opened" and _already_verified(api, repo, run_id, number, head, candidate, level)):
        level, reason = "skip", "the same merge candidate already passed this coverage"
    return {"level": level, "reason": reason, "candidate": candidate, "base": base,
            "pr": number, "reruns": attempt - 1, "changed": None if paths is None else len(paths)}


def main():
    start = perf_counter()
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    if sys.argv[1:] == ["--resolve-sync"]:
        merge_sha = sync_candidate(event, os.environ)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            print(f"merge_sha={merge_sha}", file=output)
        return
    result = plan(event, os.environ)
    result.update(job=os.environ["GITHUB_JOB"], plan_seconds=round(perf_counter() - start, 3))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        for field in ("level", "candidate", "pr"):
            print(f"{field}={result[field]}", file=output)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print("### Care board · check\n", file=summary)
        print(f"Selection {result['plan_seconds']} s · {result['changed']} changed paths  ", file=summary)
        print(f"Candidate `{result['candidate']}` · base `{result['base'] or 'unavailable'}` · "
              f"{result['level']} · {result['reason']} · reruns {result['reruns']}", file=summary)
    reports = Path(os.environ["RUNNER_TEMP"]) / "careboard-reports"
    reports.mkdir(exist_ok=True)
    (reports / "plan.json").write_text(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
