"""Resolve one merge base for the three PR hygiene checks, including full-ci dispatches."""
import os
import re
import subprocess

from agent_control import same_repository
from ci_scope import merge_problem
from pr_branch_sync import GitHubError, gh_api


def merged_base(env, cwd=None):
    """The base commit GitHub merged the PR into. The event's base.sha can be older."""
    parents = subprocess.check_output(["git", "rev-list", "--parents", "-n", "1", "HEAD"], cwd=cwd, text=True).split()
    problem = merge_problem(parents, env["PR_HEAD_SHA"])
    if problem:
        raise ValueError(problem)
    return parents[1]


def comparison_target(env, api=gh_api, *, cwd=None):
    """Use the merged base, or the current base of the exact PR being tested."""
    if env["GITHUB_EVENT_NAME"] == "pull_request":
        target = merged_base(env, cwd)
    elif env["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        number = env.get("PR_NUMBER")
        if not number:
            return "refs/remotes/origin/" + env["DEFAULT_BRANCH"]
        if not re.fullmatch(r"[1-9][0-9]*", number):
            raise ValueError("invalid PR number")
        repo = env["GITHUB_REPOSITORY"]
        pr = api(f"repos/{repo}/pulls/{number}")
        if (pr["number"] != int(number) or pr["state"] != "open" or not same_repository(pr)
                or pr["base"]["repo"]["full_name"] != repo
                or "refs/heads/" + pr["head"]["ref"] != env["GITHUB_REF"]
                or pr["head"]["sha"] != env["GITHUB_SHA"]):
            raise ValueError("the dispatched ref and commit must match the open PR head")
        target = pr["base"]["sha"]
    else:
        raise ValueError("unexpected event for the hygiene checks")
    if not re.fullmatch(r"[0-9a-f]{40}", target):
        raise ValueError("missing or invalid PR base SHA")
    return target


def merge_base(env, api=gh_api, *, cwd=None):
    target = comparison_target(env, api, cwd=cwd)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=cwd, text=True).strip()
    if head != env["GITHUB_SHA"]:
        raise ValueError("the checkout does not match the workflow commit")
    return subprocess.check_output(["git", "merge-base", head, target], cwd=cwd, text=True).strip()


if __name__ == "__main__":
    try:
        print("base=" + merge_base(os.environ))
    except (GitHubError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"cannot determine the hygiene merge base: {error}") from error
