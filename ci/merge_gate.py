"""Publish current-head merge gates without letting one PR block reconciliation."""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import quote

if __package__:
    from .agent_control import decide_gate, is_agent_branch, linked_issues, next_attempt, same_repository
    from .auto_merge import BOT_LOGIN, GitHubAPI, GitHubAPIError, _repo_path, default_branch_pr
    from .rate_limit import RATE_LIMIT_DEFERRED, RateLimitDeferred, check_api_quota, is_rate_limit_error, log_deferred
else:
    from agent_control import decide_gate, is_agent_branch, linked_issues, next_attempt, same_repository
    from auto_merge import BOT_LOGIN, GitHubAPI, GitHubAPIError, _repo_path, default_branch_pr
    from rate_limit import RATE_LIMIT_DEFERRED, RateLimitDeferred, check_api_quota, is_rate_limit_error, log_deferred


def _apply_attempts(api, repo, number, attempts, errors=None):
    for attempt in attempts:
        issue = attempt["issue"]
        labels = api.get(_repo_path(repo, f"issues/{issue}"))["labels"]
        remove, add, exhausted = next_attempt([label["name"] for label in labels])
        failed_remove = []
        for label in remove:
            try:
                api.request("DELETE", _repo_path(repo, f"issues/{issue}/labels/{quote(label, safe='')}"))
            except GitHubAPIError as exc:
                if getattr(exc, "status", None) != 404 and "HTTP 404" not in str(exc):
                    failed_remove.append(label)
                    if errors is not None:
                        errors.append({"pr": number, "issue": issue, "source": "label delete", "reason": str(exc)})
        api.post(_repo_path(repo, f"issues/{issue}/labels"), {"labels": add})
        if exhausted:
            body = (f"AIによる試行が上限に達したため、担当を外して要オーナー対応にしました（PR #{number} の CI 失敗）。"
                    if not failed_remove else
                    f"AIによる試行が上限に達し要オーナー対応にしましたが、ラベル（{', '.join(failed_remove)}）の削除に失敗しました（PR #{number} の CI 失敗）。")
            api.post(_repo_path(repo, f"issues/{issue}/comments"), {"body": body})


def _gate_unchanged(api, repo, sha, plan):
    statuses = api.list(_repo_path(repo, f"commits/{sha}/statuses"))
    latest = next((status for status in statuses if status.get("context") == "merge-gate"), None)
    return (latest is not None
            and (latest.get("creator") or {}).get("login") == BOT_LOGIN
            and (latest.get("creator") or {}).get("type") == "Bot"
            and all(latest.get(key) == plan[key] for key in ("state", "description")))


def _defer(result, exc):
    result["state"] = RATE_LIMIT_DEFERRED
    result["deferred"] = True
    result["reason"] = str(exc)
    for field in ("remaining", "reset_at", "retry_after"):
        value = getattr(exc, field, None)
        if value is not None:
            result[field] = value
    return result


def publish_gates(api, repo, default_branch, *, automation_enabled, event="",
                  run_workflow="", run_sha="", run_conclusion="", control_attempt=1, source_prs=()):
    """Judge the pull requests of the head that the event names; an event without one judges them all.

    A finished run or a dispatch changes the evidence of one head only. Pull request events (a push, a
    label, ...) carry no ``run_sha`` and stay the full pass that repairs a head whose own event was lost.
    """
    result = {"published": [], "errors": []}
    try:
        check_api_quota(api)
    except RateLimitDeferred as exc:
        return _defer(result, exc)
    try:
        pulls = api.list(_repo_path(repo, f"pulls?state=open&base={quote(default_branch, safe='')}"))
    except Exception as exc:
        if is_rate_limit_error(exc):
            return _defer(result, exc)
        result["errors"].append({"source": "PR discovery", "reason": str(exc)})
        pulls = []
    candidates = {}
    for listed in pulls:
        number = listed.get("number")
        try:
            check_api_quota(api)
            if run_sha and listed["head"]["sha"] != run_sha:
                continue
            pr = api.get(_repo_path(repo, f"pulls/{number}"))
            if not default_branch_pr(pr, repo, default_branch):
                continue
            sha = pr["head"]["sha"]
            candidates.setdefault(sha, []).append(pr)
        except Exception as exc:
            if is_rate_limit_error(exc):
                return _defer(result, exc)
            result["errors"].append({"pr": number, "reason": str(exc)})
    for sha, prs in candidates.items():
        preferred = [pr for pr in prs if not pr.get("draft")] or prs
        plans = []
        for pr in preferred:
            number = pr["number"]
            try:
                check_api_quota(api)
                checks = api.list(_repo_path(repo, f"commits/{sha}/check-runs"), key="check_runs")
                files = api.list(_repo_path(repo, f"pulls/{number}/files"))
                # behind_by only decides auto-merge eligibility, which this status does not carry.
                plans.append((number, decide_gate(pr, checks, files, None, automation_enabled)))
            except Exception as exc:
                if is_rate_limit_error(exc):
                    return _defer(result, exc)
                result["errors"].append({"pr": number, "reason": str(exc)})
        if not plans:
            continue
        number, plan = max(plans, key=lambda item: {"failure": 0, "pending": 1, "success": 2}[item[1]["state"]])
        try:
            check_api_quota(api)
            if _gate_unchanged(api, repo, sha, plan):
                continue
            api.post(_repo_path(repo, f"statuses/{sha}"), {
                "context": "merge-gate", "state": plan["state"], "description": plan["description"],
            })
            result["published"].append(number)
        except Exception as exc:
            if is_rate_limit_error(exc):
                return _defer(result, exc)
            result["errors"].append({"pr": number, "reason": str(exc)})
    if (automation_enabled and event == "workflow_run" and run_workflow == "ci"
            and run_conclusion == "failure" and control_attempt == 1):
        for number in sorted({source["number"] for source in source_prs}):
            try:
                check_api_quota(api)
                pr = api.get(_repo_path(repo, f"pulls/{number}"))
                if (not default_branch_pr(pr, repo, default_branch) or pr["head"]["sha"] != run_sha
                        or not same_repository(pr) or not is_agent_branch(pr["head"]["ref"])):
                    continue
                attempts = [{"issue": issue} for issue in linked_issues(pr.get("body"))]
                _apply_attempts(api, repo, number, attempts, result["errors"])
            except Exception as exc:
                if is_rate_limit_error(exc):
                    return _defer(result, exc)
                result["errors"].append({"pr": number, "source": "CI attempts", "reason": str(exc)})
    return result


def main() -> int:
    repo = os.environ["GH_REPO"]
    result = publish_gates(
        GitHubAPI(os.environ["GH_TOKEN"], repo), repo, os.environ["DEFAULT_BRANCH"],
        automation_enabled=os.environ.get("AUTOMATION") == "true",
        event=os.environ.get("EVENT", ""), run_workflow=os.environ.get("RUN_WORKFLOW", ""),
        run_sha=os.environ.get("RUN_SHA", ""), run_conclusion=os.environ.get("RUN_CONCLUSION", ""),
        control_attempt=int(os.environ.get("CONTROL_ATTEMPT", "1")),
        source_prs=json.loads(os.environ.get("RUN_PRS", "null")) or [],
    )
    print(json.dumps(result, ensure_ascii=False))
    if result.get("state") == RATE_LIMIT_DEFERRED:
        log_deferred(
            "merge_gate", result.get("reason", ""),
            remaining=result.get("remaining"),
            reset_at=result.get("reset_at"),
            retry_after=result.get("retry_after"),
        )
    for error in result["errors"]:
        print(f"merge-gate error: {error}", file=sys.stderr)
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
