#!/usr/bin/env python3
"""Merge the base branch into at most two priority PRs and re-run CI on the result.

`.github/workflows/main-sync.yml` runs this after each push to main. It talks
to GitHub only through the `gh` CLI with the workflow's GITHUB_TOKEN and
imports nothing from the application. Standard library only.

- When SYNC_PUSH_TOKEN (a maintainer's token, readable only from main) is set,
  the "Update branch" call alone is made with it. Since 2026-06-11 GitHub
  creates every pull_request run of a GITHUB_TOKEN-made update in an
  approval-required state; a maintainer's update runs every PR workflow by
  itself, so nothing is dispatched. Without it, the GITHUB_TOKEN path below.

- A PR from a fork, or one already up to date, is left alone.
- The merge is GitHub's "Update branch" (a merge commit on the head branch,
  bound to the head we read): never a rebase or force-push.
- A merge GitHub refuses (a conflict, or a change to .github/workflows that
  GITHUB_TOKEN may not write) gets one comment on the PR, edited in place on
  later runs, saying how to merge by hand. A later success edits it again.
- A commit made with GITHUB_TOKEN cannot rely on automatic pull_request
  checks on the new head. CI is started with
  workflow_dispatch on the head branch instead (GITHUB_TOKEN may do that),
  with release-notes.yml's read-only pr_check for the change-record check.
  The separate care-board check follows a successful CI dispatch on that
  same branch. Its availability does not affect the required workflows.
  A run started that way raises no workflow_run either, so ci.yml's last job
  (merge-gate-request) dispatches agent-control.yml, which publishes
  merge-gate for that head.
  If that dispatch failed or the new head appeared too late, the next run
  finds this job's merge commit without any CI run and dispatches again.
- An auto-merge reservation is withdrawn first: it was decided for the old
  head, and agent-control.yml re-reserves after judging the new one.
See docs/development/AUTOMATION.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import quote

if __package__:
    from .agent_control import same_repository
    from .rate_limit import (
        RateLimitDeferred,
        check_api_quota,
        check_remaining_quota,
        deferred_result,
        is_rate_limit_error,
        log_deferred,
        parse_rate_limit_payload,
    )
else:
    from agent_control import same_repository  # ci/ is this script's import root
    from rate_limit import (
        RateLimitDeferred,
        check_api_quota,
        check_remaining_quota,
        deferred_result,
        is_rate_limit_error,
        log_deferred,
        parse_rate_limit_payload,
    )

MARKER = "<!-- main-sync:update-branch -->"
SYNC_PRIORITY_LABEL = "main-sync:priority"
MAX_PRIORITY_PRS = 2
RELEASE_VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
AUTO_PRIORITY_MIN_VERSION = (1, 5, 0)
AUTO_PRIORITY_STOP = frozenset({"main-sync:hold", "要オーナー対応", "失敗:CI基盤", "失敗:利用枠", "失敗:不明"})
# Workflows started on the merged head, with their inputs. release-notes.yml
# checks change records on pull_request only; its pr_check runs that check
# (and nothing that writes) on the branch.
DISPATCHES = {"ci.yml": (), "release-notes.yml": ("-f", "inputs[action]=pr_check")}
SYNC_AUTHOR = "github-actions[bot]"  # author of an update-branch merge made with GITHUB_TOKEN
HEAD_WAIT_SECONDS = 60
HEAD_POLL_SECONDS = 3


class GitHubError(Exception):
    """A `gh api` call that GitHub refused; the message is GitHub's."""


class GitHubRateLimitError(GitHubError, RateLimitDeferred):
    """A `gh api` call failed due to GitHub rate limiting or low quota."""

    def __init__(self, message: str, *, remaining: int | None = None,
                 reset_at: int | None = None, retry_after: int | None = None,
                 status: int | None = None):
        RateLimitDeferred.__init__(
            self, message, remaining=remaining, reset_at=reset_at,
            retry_after=retry_after, status=status,
        )


def gh_api(*args: str, token: str | None = None, allow_missing: bool = False) -> object:
    env = {**os.environ, "GH_TOKEN": token} if token else None
    flags = ["--include"] if allow_missing else []
    result = subprocess.run(["gh", "api", *flags, *args], capture_output=True, text=True, env=env)
    body = result.stdout
    status_code = None
    if allow_missing:
        # Only an explicit 404 can be skipped when testing for a published tag.
        head, separator, body = body.partition("\n\n")
        status = head.partition("\n")[0].split()
        if not separator or len(status) < 2 or not status[0].startswith("HTTP/"):
            raise GitHubError("unconfirmed HTTP status")
        if status[1].isdigit():
            status_code = int(status[1])
        if status[1] == "404" and result.returncode == 1:
            return None
        if status[1] != "200" or result.returncode or not body.strip():
            combined = f"{body} {result.stderr}".strip()
            if is_rate_limit_error(combined, status=status_code):
                raise GitHubRateLimitError(combined or "API rate limit exceeded", status=status_code)
            raise GitHubError("unconfirmed resource")
    if result.returncode:
        try:
            message = json.loads(body).get("message") or ""
        except (ValueError, AttributeError):
            message = ""
        text = message or result.stderr.strip() or "gh api failed"
        combined = f"{text} {result.stderr}".strip()
        if is_rate_limit_error(combined, status=status_code):
            raise GitHubRateLimitError(text, status=status_code)
        raise GitHubError(text)
    data = json.loads(body) if body.strip() else None
    if allow_missing and data is None:
        raise GitHubError("empty response")
    return data


def failure_body(base: str, base_sha: str, message: str) -> str:
    return (f"{MARKER}\n{base} の最新（`{base_sha[:7]}`）をこのブランチへ自動で取り込めませんでした。\n\n"
            f"GitHub の応答: {message}\n\n"
            "手元で取り込んで push してください（rebase や force-push は不要です）。\n\n"
            f"```sh\ngit fetch origin {base}\ngit merge origin/{base}\n"
            "# 衝突を解消して commit したら\ngit push\n```\n\n"
            "DEVELOPMENT.md の生成表で衝突したときは、生成部分を "
            f"origin/{base} 側に合わせてください（PR には含めません）。")


def success_body(base: str, base_sha: str) -> str:
    return f"{MARKER}\n{base}（`{base_sha[:7]}`）を自動で取り込みました。前回の取り込み失敗は解消しています。"


def _label_names(pr: dict) -> set[str]:
    """Return labels on the observed pull request."""
    return {label["name"] for label in pr.get("labels", [])}


def _priority_selection(prs: list[dict]) -> tuple[list[dict], bool]:
    """Keep explicit priorities, or choose one unambiguous oldest full-CI release."""
    ready = [pr for pr in prs if same_repository(pr) and not pr.get("draft")]
    manual = sorted((pr for pr in ready if SYNC_PRIORITY_LABEL in _label_names(pr)),
                    key=lambda pr: pr["number"])
    if manual:
        return manual[:MAX_PRIORITY_PRS], False
    releases = []
    for pr in ready:
        labels = _label_names(pr)
        if not {"release", "full-ci"} <= labels:
            continue
        versions = [tuple(map(int, match.groups())) for label in labels
                    if (match := RELEASE_VERSION.fullmatch(label))]
        if len(versions) == 1 and versions[0] >= AUTO_PRIORITY_MIN_VERSION:
            releases.append((versions[0], pr))
    if not releases:
        return [], False
    oldest = min(version for version, _ in releases)
    first = [pr for version, pr in releases if version == oldest]
    if len(first) != 1 or _label_names(first[0]) & AUTO_PRIORITY_STOP:
        return [], False
    return first, True


class Sync:
    def __init__(self, repo: str, base: str, api=gh_api, sleep=time.sleep, push_api=None):
        self.repo, self.base, self.api, self.sleep = repo, base, api, sleep
        self.push_api = push_api  # update-branch with a maintainer's token, or None

    def open_prs(self) -> list[dict]:
        pages = self.api(f"repos/{self.repo}/pulls?state=open&base={self.base}&per_page=100",
                         "--paginate", "--slurp")
        return [pr for page in pages or [] for pr in page]

    def marker_comment(self, number: int) -> dict | None:
        pages = self.api(f"repos/{self.repo}/issues/{number}/comments?per_page=100",
                         "--paginate", "--slurp")
        for comment in (c for page in pages or [] for c in page):
            if MARKER in (comment.get("body") or ""):
                return comment
        return None

    def comment(self, number: int, body: str, *, only_if_exists: bool = False) -> None:
        existing = self.marker_comment(number)
        if existing:
            if existing.get("body") != body:
                self.api("-X", "PATCH", f"repos/{self.repo}/issues/comments/{existing['id']}",
                         "-f", f"body={body}")
        elif not only_if_exists:
            self.api("-X", "POST", f"repos/{self.repo}/issues/{number}/comments", "-f", f"body={body}")

    def wait_for_new_head(self, number: int, old_sha: str) -> dict | None:
        waited = 0
        while waited < HEAD_WAIT_SECONDS:
            self.sleep(HEAD_POLL_SECONDS)
            waited += HEAD_POLL_SECONDS
            pr = self.api(f"repos/{self.repo}/pulls/{number}")
            if pr["head"]["sha"] != old_sha:
                return pr
        return None

    def dispatch_ci(self, ref: str, workflows=None, pr_number: int | None = None, *, recovery_sha=None) -> None:
        sent_ci = False
        try:
            for workflow in workflows or DISPATCHES:
                inputs = ("-f", f"inputs[pr_number]={pr_number}") if workflow == "ci.yml" and pr_number else ()
                self.api("-X", "POST", f"repos/{self.repo}/actions/workflows/{workflow}/dispatches",
                         "-f", f"ref={ref}", *inputs, *DISPATCHES[workflow])
                if workflow == "ci.yml":
                    sent_ci = True
        finally:
            # A release-notes dispatch failure still propagates. Its retry alone
            # will not run CI or this companion check a second time.
            if sent_ci and pr_number and not self.push_api and ref not in (self.base, f"refs/heads/{self.base}"):
                self.dispatch_careboard(ref, pr_number, recovery_sha)

    def dispatch_careboard(self, ref: str, pr_number: int, recovery_sha: str | None) -> None:
        path = f"repos/{self.repo}/actions/workflows/careboard-check.yml"
        try:
            if recovery_sha:
                runs = self.api(f"{path}/runs?head_sha={recovery_sha}&branch={quote(ref, safe='')}"
                                "&event=workflow_dispatch&per_page=1")
                if not isinstance(runs, dict) or type(runs.get("total_count")) is not int:
                    raise GitHubError("unavailable run count")
                if runs["total_count"]:
                    return
            self.api("-X", "POST", f"{path}/dispatches", "-f", f"ref={ref}", "-f", f"inputs[pr_number]={pr_number}")
        except (GitHubError, OSError, ValueError, subprocess.SubprocessError):
            print("warning: could not start the care-board check", file=sys.stderr)

    def cancel_obsolete_dispatched_ci(self, ref: str, current_sha: str, pr_number: int) -> None:
        path = (f"repos/{self.repo}/actions/workflows/ci.yml/runs"
                f"?branch={quote(ref, safe='')}&event=workflow_dispatch&per_page=100")
        pages = self.api(path, "--paginate", "--slurp")
        runs = []
        for page in pages or []:
            if isinstance(page, dict):
                runs.extend(page.get("workflow_runs") or [])
            elif isinstance(page, list):
                runs.extend(page)
        for run in runs:
            repository = (run.get("repository") or {}).get("full_name") or self.repo
            if (run.get("event") != "workflow_dispatch" or run.get("head_branch") != ref
                    or not (run.get("display_title") or "").startswith(f"ci-pr-{pr_number}-branch-")
                    or not run.get("head_sha")
                    or run.get("head_sha") == current_sha
                    or run.get("status") not in {"queued", "in_progress", "waiting", "pending"}
                    or repository.casefold() != self.repo.casefold()):
                continue
            run_id = run.get("id")
            if isinstance(run_id, int):
                latest = self.api(f"repos/{self.repo}/pulls/{pr_number}")
                if (not same_repository(latest) or latest["head"]["ref"] != ref
                        or latest["head"]["sha"] == run["head_sha"]):
                    continue
                try:
                    self.api("-X", "POST", f"repos/{self.repo}/actions/runs/{run_id}/cancel")
                except GitHubError as exc:
                    try:
                        refreshed = self.api(f"repos/{self.repo}/actions/runs/{run_id}")
                        if refreshed.get("status") == "completed":
                            continue
                    except GitHubError:
                        pass
                    print(f"warning: PR #{pr_number} obsolete CI run {run_id} cancellation failed: {exc}",
                          file=sys.stderr)

    def missing_sync_ci(self, sha: str) -> list[str]:
        """Workflows that never ran on `sha`, when `sha` is this job's merge commit."""
        author = (self.api(f"repos/{self.repo}/commits/{sha}").get("author") or {}).get("login")
        if author != SYNC_AUTHOR:
            return []  # a person's push starts CI by itself
        return [workflow for workflow in DISPATCHES
                if not self.api(f"repos/{self.repo}/actions/workflows/{workflow}/runs"
                                f"?head_sha={sha}&per_page=1").get("total_count")]

    def sync_one(self, pr: dict, base_sha: str) -> str:
        number, head = pr["number"], pr["head"]
        if not same_repository(pr):
            return "skip: fork"
        behind = self.api(f"repos/{self.repo}/compare/{base_sha}...{head['sha']}")["behind_by"]
        if not behind:
            missing = self.missing_sync_ci(head["sha"])
            if missing:
                # an earlier run merged but a dispatch failed or timed out
                if "ci.yml" in missing:
                    self.cancel_obsolete_dispatched_ci(head["ref"], head["sha"], number)
                self.dispatch_ci(head["ref"], missing, pr_number=number, recovery_sha=head["sha"])
                return f"up to date; re-dispatched {', '.join(missing)} for an unchecked sync merge"
            return "skip: up to date"
        if pr.get("auto_merge"):
            self.api("graphql", "-f",
                     "query=mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id}){clientMutationId}}",
                     "-f", f"id={pr['node_id']}")
        try:
            (self.push_api or self.api)("-X", "PUT", f"repos/{self.repo}/pulls/{number}/update-branch",
                                        "-f", f"expected_head_sha={head['sha']}")
        except GitHubError as e:
            if is_rate_limit_error(e):
                raise
            self.comment(number, failure_body(self.base, base_sha, str(e)))
            return f"failed: {e}"
        updated = self.wait_for_new_head(number, head["sha"])
        if updated is None:
            return "merged, but the new head did not appear in time; CI not started"
        if self.push_api:
            self.comment(number, success_body(self.base, base_sha), only_if_exists=True)
            return f"merged {base_sha[:7]} -> {updated['head']['sha'][:7]} (token push; pull_request CI runs)"
        self.cancel_obsolete_dispatched_ci(updated["head"]["ref"], updated["head"]["sha"], number)
        self.dispatch_ci(updated["head"]["ref"], pr_number=number)
        self.comment(number, success_body(self.base, base_sha), only_if_exists=True)
        return f"merged {base_sha[:7]} -> {updated['head']['sha'][:7]}, CI dispatched"

    def _check_quota(self, *, probe_live: bool = False) -> None:
        check_api_quota(self.api)
        if not probe_live:
            return
        try:
            payload = self.api("rate_limit")
        except GitHubError as exc:
            if is_rate_limit_error(exc):
                raise
            return
        remaining, reset_at = parse_rate_limit_payload(payload)
        deferred = check_remaining_quota(remaining, reset_at=reset_at)
        if deferred is not None:
            raise GitHubRateLimitError(
                deferred.reason, remaining=deferred.remaining, reset_at=deferred.reset_at,
            )

    def _emit_deferred(self, exc: Exception, *, cancel_only: bool) -> int:
        source = "pr_branch_sync:cancel_only" if cancel_only else "pr_branch_sync"
        payload = deferred_result(
            source, str(exc),
            remaining=getattr(exc, "remaining", None),
            reset_at=getattr(exc, "reset_at", None),
            retry_after=getattr(exc, "retry_after", None),
        )
        log_deferred(
            source, str(exc),
            remaining=getattr(exc, "remaining", None),
            reset_at=getattr(exc, "reset_at", None),
            retry_after=getattr(exc, "retry_after", None),
        )
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0

    def run(self, *, cancel_only: bool = False, head: str = "") -> int:
        try:
            self._check_quota(probe_live=self.api is gh_api)
            base_sha = None if cancel_only else self.api(f"repos/{self.repo}/branches/{self.base}")["commit"]["sha"]
            candidates = self.open_prs()
        except (GitHubError, RateLimitDeferred) as exc:
            if is_rate_limit_error(exc):
                return self._emit_deferred(exc, cancel_only=cancel_only)
            raise
        errors = 0
        if cancel_only and head:
            candidates = [pr for pr in candidates if (pr.get("head") or {}).get("sha") == head]
        if not cancel_only:
            candidates, needs_label = _priority_selection(candidates)
            if needs_label:
                try:
                    # Re-read before adding the label in case an owner selected a PR
                    # or the original release candidate closed during the first read.
                    candidates, needs_label = _priority_selection(self.open_prs())
                    if needs_label:
                        number = candidates[0]["number"]
                        self.api("-X", "POST", f"repos/{self.repo}/issues/{number}/labels",
                                 "-f", f"labels[]={SYNC_PRIORITY_LABEL}")
                        print(f"main-sync: auto-prioritized PR #{number}")
                except (GitHubError, RateLimitDeferred) as exc:
                    if is_rate_limit_error(exc):
                        return self._emit_deferred(exc, cancel_only=cancel_only)
                    print(f"main-sync: priority label not applied: {exc}", file=sys.stderr)
                    return 1
            print(f"main-sync: selected {len(candidates)} priority PR(s)")
        for pr in candidates:
            try:
                self._check_quota(probe_live=False)
                if cancel_only:
                    if same_repository(pr):
                        self.cancel_obsolete_dispatched_ci(pr["head"]["ref"], pr["head"]["sha"], pr["number"])
                    outcome = "obsolete dispatched CI reconciled"
                else:
                    outcome = self.sync_one(pr, base_sha)
            except (GitHubError, RateLimitDeferred) as e:  # one PR's trouble must not stop the others
                if is_rate_limit_error(e):
                    return self._emit_deferred(e, cancel_only=cancel_only)
                outcome, errors = f"error: {e}", errors + 1
            print(f"#{pr['number']} {pr['head']['ref']}: {outcome}")
        return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--cancel-obsolete-ci-only", action="store_true")
    ap.add_argument("--head", default="")
    args = ap.parse_args(argv)
    return Sync(args.repo, args.base, push_api=token_api(os.environ.get("SYNC_PUSH_TOKEN"))
                ).run(cancel_only=args.cancel_obsolete_ci_only, head=args.head)


def token_api(token: str | None):
    """`gh_api` bound to `token`, or None when no token is configured."""
    return (lambda *args: gh_api(*args, token=token)) if token else None


if __name__ == "__main__":
    sys.exit(main())
