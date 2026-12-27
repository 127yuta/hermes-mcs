"""ci/pr_branch_sync.py: main is merged into behind PRs without force, CI is
restarted on the new head, and a refused merge leaves one edited comment."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ci"))
_spec = importlib.util.spec_from_file_location("pr_branch_sync", ROOT / "ci/pr_branch_sync.py")
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

REPO = "127yuta/hermes-mcs"
MAIN = "m" * 40
OLD = "a" * 40
NEW = "n" * 40
CAREBOARD = f"repos/{REPO}/actions/workflows/careboard-check.yml"


def _pr(number=7, head_repo=REPO, auto_merge=None, *, priority=True, draft=False):
    return {"number": number, "node_id": f"PR_{number}", "auto_merge": auto_merge,
            "labels": [{"name": sync.SYNC_PRIORITY_LABEL}] if priority else [], "draft": draft,
            "head": {"sha": OLD, "ref": f"feature-{number}", "repo": {"full_name": head_repo}},
            "base": {"repo": {"full_name": REPO}}}


class FakeGitHub:
    """Answers the calls Sync makes and records every write."""

    def __init__(self, prs, behind=3, refuse=None, comments=(), head_after=NEW,
                 head_author="someone", ci_runs=1, workflow_runs=()):
        self.prs, self.behind, self.refuse = prs, behind, refuse
        self.head_author, self.ci_runs = head_author, ci_runs
        self.comments = [dict(c) for c in comments]
        self.head_after = head_after
        self.workflow_runs = workflow_runs
        self.reads = []
        self.writes = []

    def __call__(self, *args):
        method = args[1] if args[0] == "-X" else ("POST" if args[0] == "graphql" else "GET")
        path = args[2] if args[0] == "-X" else args[0]
        if method != "GET":
            self.writes.append((method, path, args[3:] if args[0] == "-X" else args[1:]))
        else:
            self.reads.append(path)
        if path == f"repos/{REPO}/branches/main":
            return {"commit": {"sha": MAIN}}
        if path.startswith(f"repos/{REPO}/pulls?state=open"):
            return [self.prs]
        if "/compare/" in path:
            return {"behind_by": self.behind}
        if path.endswith("/update-branch"):
            if self.refuse:
                raise sync.GitHubError(self.refuse)
            return {"message": "Updating pull request branch."}
        if "/actions/workflows/ci.yml/runs?branch=" in path:
            return [{"workflow_runs": self.workflow_runs}]
        if path.endswith("/cancel"):
            return {}
        if path.startswith(f"repos/{REPO}/pulls/"):
            number = int(path.rsplit("/", 1)[1])
            pr = dict(next(item for item in self.prs if item["number"] == number))
            pr["head"] = dict(pr["head"], sha=self.head_after)
            return pr
        if path.startswith(f"repos/{REPO}/commits/"):
            return {"author": {"login": self.head_author}}
        if "/runs?head_sha=" in path:
            runs = self.ci_runs if isinstance(self.ci_runs, dict) else {}
            name = path.split("/workflows/", 1)[1].split("/", 1)[0]
            return {"total_count": runs.get(name, self.ci_runs if not runs else 0)}
        if "/comments?" in path:
            return [self.comments]
        return {}


def _run(fake, *, cancel_only=False):
    return sync.Sync(REPO, "main", api=fake, sleep=lambda s: None).run(cancel_only=cancel_only)


def test_main_sync_uses_at_most_two_ready_opted_in_prs():
    fake = FakeGitHub([_pr(12), _pr(11), _pr(2, priority=False), _pr(3, draft=True),
                       _pr(4, head_repo="someone/fork"), _pr(10)])
    assert _run(fake) == 0
    assert [path for method, path, _ in fake.writes if method == "PUT"] == [
        f"repos/{REPO}/pulls/10/update-branch", f"repos/{REPO}/pulls/11/update-branch"]
    assert len([path for _, path, _ in fake.writes if "/dispatches" in path and not path.startswith(CAREBOARD)]) == 4
    assert [args for _, path, args in fake.writes if path == f"{CAREBOARD}/dispatches"] == [
        ("-f", f"ref=feature-{number}", "-f", f"inputs[pr_number]={number}") for number in (10, 11)]


def test_main_sync_without_priority_does_not_write_or_start_ci():
    fake = FakeGitHub([_pr(priority=False), _pr(8, draft=True)])
    assert _run(fake) == 0
    assert fake.writes == []


def _release(number, *labels):
    pr = _pr(number, priority=False)
    pr["labels"] = [{"name": name} for name in ("release", "full-ci", *labels)]
    return pr


def test_auto_priority_uses_numeric_oldest_unique_stable_version():
    fake = FakeGitHub([_release(1, "v1.10.0"), _release(2, "v1.9.0-rc.1"),
                       _release(3, "v1.6.0", "v1.5.0"), _release(4, "v1.9.0")])
    assert _run(fake) == 0
    assert fake.writes[0] == ("POST", f"repos/{REPO}/issues/4/labels",
                              ("-f", "labels[]=main-sync:priority"))
    assert [p for m, p, _ in fake.writes if m == "PUT"] == [f"repos/{REPO}/pulls/4/update-branch"]


def test_auto_priority_excludes_ordinary_pr_even_when_its_version_is_older():
    ordinary = _release(1, "v1.5.0")
    ordinary["labels"] = [label for label in ordinary["labels"] if label["name"] != "release"]
    fake = FakeGitHub([ordinary, _release(2, "v1.6.0")])
    assert _run(fake) == 0
    assert [p for _, p, _ in fake.writes if p.endswith("/labels")] == [f"repos/{REPO}/issues/2/labels"]
    assert [p for m, p, _ in fake.writes if m == "PUT"] == [f"repos/{REPO}/pulls/2/update-branch"]
    no_release = FakeGitHub([ordinary])
    assert _run(no_release) == 0
    assert not no_release.writes


def test_explicit_priority_prevents_auto_labeling():
    fake = FakeGitHub([_pr(1), _release(2, "v1.5.0")])
    assert _run(fake) == 0
    assert not any(p.endswith("/labels") for _, p, _ in fake.writes)
    assert [p for m, p, _ in fake.writes if m == "PUT"] == [f"repos/{REPO}/pulls/1/update-branch"]


@pytest.mark.parametrize("extra", [("v1.5.0",), ("v1.6.0",)])
def test_ambiguous_or_blocked_oldest_is_not_bypassed(extra):
    labels = ("v1.5.0",) if extra == ("v1.5.0",) else ("v1.5.0", "要オーナー対応")
    fake = FakeGitHub([_release(1, *labels), _release(2, *extra), _release(3, "v1.7.0")])
    assert _run(fake) == 0
    assert not fake.writes


def test_auto_hold_does_not_advance_to_a_later_version():
    fake = FakeGitHub([_release(2, "v1.5.0", "main-sync:hold"), _release(1, "v1.6.0")])
    assert _run(fake) == 0
    assert not fake.writes


def test_manual_priority_added_between_reads_wins():
    class OwnerSelected(FakeGitHub):
        def __call__(self, *args):
            if args[0].startswith(f"repos/{REPO}/pulls?state=open"):
                self.lists = getattr(self, "lists", 0) + 1
                if self.lists == 2:
                    self.prs = [_pr(9), *self.prs]
            return super().__call__(*args)
    fake = OwnerSelected([_release(1, "v1.5.0")])
    assert _run(fake) == 0
    assert not any(p.endswith("/labels") for _, p, _ in fake.writes)
    assert [p for m, p, _ in fake.writes if m == "PUT"] == [f"repos/{REPO}/pulls/9/update-branch"]


def test_cancel_only_does_not_assign_priority_to_release_candidates():
    fake = FakeGitHub([_release(1, "v1.5.0")])
    assert _run(fake, cancel_only=True) == 0
    assert not fake.writes


def test_label_rejection_does_not_update_branch_or_dispatch():
    class Denied(FakeGitHub):
        def __call__(self, *args):
            result = super().__call__(*args)
            if args[0] == "-X" and args[2].endswith("/labels"):
                raise sync.GitHubError("forbidden")
            return result
    fake = Denied([_release(1, "v1.5.0")])
    assert _run(fake) == 1
    assert [p for _, p, _ in fake.writes] == [f"repos/{REPO}/issues/1/labels"]


def test_behind_pr_is_merged_with_its_head_pinned_and_ci_dispatched():
    fake = FakeGitHub([_pr()])
    assert _run(fake) == 0
    methods = [(m, p) for m, p, _ in fake.writes]
    assert methods == [("PUT", f"repos/{REPO}/pulls/7/update-branch"),
                       ("POST", f"repos/{REPO}/actions/workflows/ci.yml/dispatches"),
                       ("POST", f"repos/{REPO}/actions/workflows/release-notes.yml/dispatches"),
                       ("POST", f"{CAREBOARD}/dispatches")]
    assert fake.writes[0][2] == ("-f", f"expected_head_sha={OLD}")
    assert fake.writes[1][2] == ("-f", "ref=feature-7", "-f", "inputs[pr_number]=7")
    # only the read-only PR check of release-notes.yml, never its default sync
    assert fake.writes[2][2] == ("-f", "ref=feature-7", "-f", "inputs[action]=pr_check")
    assert fake.writes[3][2] == ("-f", "ref=feature-7", "-f", "inputs[pr_number]=7")
    assert not any(path.startswith(CAREBOARD) for path in fake.reads)


@pytest.mark.parametrize("pr, behind", [(_pr(head_repo="someone/fork"), 3), (_pr(), 0)])
def test_fork_and_up_to_date_prs_are_left_alone(pr, behind):  # head by a person, CI ran
    fake = FakeGitHub([pr], behind=behind)
    assert _run(fake) == 0
    assert fake.writes == []


def test_refused_merge_comments_once_then_edits_in_place():
    fake = FakeGitHub([_pr()], refuse="merge conflict between base and head")
    assert _run(fake) == 0
    (method, path, args), = fake.writes[1:]
    assert (method, path) == ("POST", f"repos/{REPO}/issues/7/comments")
    body = args[1]
    assert sync.MARKER in body and "merge conflict" in body and MAIN[:7] in body
    assert "force" not in body.replace("force-push は不要", "")
    # the next run finds its own comment and edits it rather than posting again
    again = FakeGitHub([_pr()], refuse="merge conflict", comments=[{"id": 99, "body": body}])
    assert _run(again) == 0
    assert [(m, p) for m, p, _ in again.writes[1:]] == [("PATCH", f"repos/{REPO}/issues/comments/99")]


def test_success_after_a_failure_edits_the_comment_but_never_posts_new():
    old = {"id": 5, "body": sync.failure_body("main", MAIN, "conflict")}
    fake = FakeGitHub([_pr()], comments=[old])
    assert _run(fake) == 0
    assert fake.writes[-1][:2] == ("PATCH", f"repos/{REPO}/issues/comments/5")
    quiet = FakeGitHub([_pr()])
    _run(quiet)
    assert not any(p.endswith("/comments") for _, p, _ in quiet.writes)


def test_auto_merge_reservation_is_withdrawn_before_the_head_moves():
    fake = FakeGitHub([_pr(auto_merge={"merge_method": "squash"})])
    assert _run(fake) == 0
    first, second = fake.writes[:2]
    assert first[1] == "graphql" and "disablePullRequestAutoMerge" in first[2][1]
    assert first[2][-1] == "id=PR_7"
    assert second[1].endswith("/update-branch")


def test_ci_is_not_dispatched_while_the_new_head_has_not_appeared():
    fake = FakeGitHub([_pr()], head_after=OLD)
    assert _run(fake) == 0
    assert not any("dispatches" in p for _, p, _ in fake.writes)


def test_new_head_cancels_only_obsolete_same_branch_workflow_dispatch_ci():
    runs = [
        {"id": 101, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{OLD}",
         "head_sha": OLD, "status": "in_progress", "repository": {"full_name": REPO}},
        {"id": 102, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{NEW}",
         "head_sha": NEW, "status": "in_progress", "repository": {"full_name": REPO}},
        {"id": 103, "event": "workflow_dispatch", "head_branch": "other-branch",
         "display_title": f"ci-pr-8-branch-{OLD}",
         "head_sha": OLD, "status": "in_progress", "repository": {"full_name": REPO}},
        {"id": 104, "event": "pull_request", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{OLD}",
         "head_sha": OLD, "status": "in_progress", "repository": {"full_name": REPO}},
        {"id": 105, "event": "schedule", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{OLD}",
         "head_sha": OLD, "status": "in_progress", "repository": {"full_name": REPO}},
        {"id": 106, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-tag-{OLD}",
         "head_sha": OLD, "status": "in_progress", "repository": {"full_name": REPO}},
        {"id": 107, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{OLD}",
         "head_sha": OLD, "status": "completed", "repository": {"full_name": REPO}},
    ]
    fake = FakeGitHub([_pr()], workflow_runs=runs)
    assert _run(fake) == 0
    cancelled = [path for method, path, _ in fake.writes if method == "POST" and path.endswith("/cancel")]
    assert cancelled == [f"repos/{REPO}/actions/runs/101/cancel"]
    assert fake.writes[-3][1].endswith("/actions/workflows/ci.yml/dispatches")
    assert fake.writes[-3][2] == ("-f", "ref=feature-7", "-f", "inputs[pr_number]=7")
    assert fake.writes[-2][1].endswith("/actions/workflows/release-notes.yml/dispatches")
    assert fake.writes[-1] == ("POST", f"{CAREBOARD}/dispatches", ("-f", "ref=feature-7", "-f", "inputs[pr_number]=7"))


def test_one_failing_pr_does_not_stop_the_others():
    class Flaky(FakeGitHub):
        def __call__(self, *args):
            if args[0] == f"repos/{REPO}/compare/{MAIN}...{OLD}" and not getattr(self, "hit", False):
                self.hit = True
                raise sync.GitHubError("server error")
            return super().__call__(*args)
    fake = Flaky([_pr(1), _pr(2)])
    assert _run(fake) == 1
    assert any(p == f"repos/{REPO}/pulls/2/update-branch" for _, p, _ in fake.writes)


def test_cancel_only_mode_handles_human_push_without_sync_or_dispatch():
    pr = _pr(priority=False)
    pr["head"]["sha"] = NEW
    fake = FakeGitHub([pr], workflow_runs=[
        {"id": 101, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{OLD}", "head_sha": OLD, "status": "queued",
         "repository": {"full_name": REPO}},
    ])
    assert _run(fake, cancel_only=True) == 0
    assert fake.writes == [("POST", f"repos/{REPO}/actions/runs/101/cancel", ())]


def test_cancel_only_mode_isolates_pr_errors():
    class Unavailable(FakeGitHub):
        def __call__(self, *args):
            if "runs?branch=feature-1&" in args[0]:
                raise sync.GitHubError("server error")
            return super().__call__(*args)
    fake = Unavailable([_pr(1), _pr(2)])
    assert _run(fake, cancel_only=True) == 1
    assert not fake.writes


def test_cancel_only_mode_rechecks_head_before_canceling_a_newer_run():
    fake = FakeGitHub([_pr()], head_after=NEW, workflow_runs=[
        {"id": 101, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{NEW}", "head_sha": NEW, "status": "queued",
         "repository": {"full_name": REPO}},
    ])
    assert _run(fake, cancel_only=True) == 0
    assert not fake.writes


@pytest.mark.parametrize("cancel_only", [False, True])
@pytest.mark.parametrize("status", ["completed", "in_progress", "unavailable"])
def test_cancel_failure_is_best_effort_and_does_not_block_dispatch(cancel_only, status, capsys):
    class CancelFailure(FakeGitHub):
        def __call__(self, *args):
            path = args[2] if args[0] == "-X" else args[0]
            if path.endswith("/cancel"):
                super().__call__(*args)
                raise sync.GitHubError("HTTP 409: run changed before cancellation")
            if path == f"repos/{REPO}/actions/runs/101":
                if status == "unavailable":
                    raise sync.GitHubError("HTTP 503: unavailable")
                return {"status": status}
            return super().__call__(*args)
    pr = _pr()
    if cancel_only:
        pr["head"]["sha"] = NEW
    fake = CancelFailure([pr], workflow_runs=[
        {"id": 101, "event": "workflow_dispatch", "head_branch": "feature-7",
         "display_title": f"ci-pr-7-branch-{OLD}", "head_sha": OLD, "status": "in_progress",
         "repository": {"full_name": REPO}},
    ])
    assert _run(fake, cancel_only=cancel_only) == 0
    assert any(path.endswith("/cancel") for _, path, _ in fake.writes)
    dispatches = [path for _, path, _ in fake.writes if path.endswith("/dispatches")]
    assert bool(dispatches) is not cancel_only
    if not cancel_only:
        assert f"repos/{REPO}/actions/workflows/ci.yml/dispatches" in dispatches
    assert ("warning:" in capsys.readouterr().err) == (status != "completed")


@pytest.mark.parametrize("author, runs, dispatched", [
    ("github-actions[bot]", 0, True),    # our merge whose dispatch was lost
    ("github-actions[bot]", 1, False),   # CI already ran on it
    ("someone", 0, False),               # a person's push starts CI itself
])
def test_up_to_date_sync_merge_without_ci_is_dispatched_again(author, runs, dispatched):
    fake = FakeGitHub([_pr()], behind=0, head_author=author, ci_runs=runs)
    assert _run(fake) == 0
    assert [p for _, p, _ in fake.writes] == ([
        f"repos/{REPO}/actions/workflows/ci.yml/dispatches",
        f"repos/{REPO}/actions/workflows/release-notes.yml/dispatches",
        f"{CAREBOARD}/dispatches"] if dispatched else [])
    assert len([p for p in fake.reads if p.startswith(CAREBOARD)]) == int(dispatched)


def test_only_the_workflow_whose_dispatch_was_lost_is_started_again():
    fake = FakeGitHub([_pr()], behind=0, head_author="github-actions[bot]",
                      ci_runs={"ci.yml": 1, "release-notes.yml": 0})
    assert _run(fake) == 0
    assert fake.writes == [("POST", f"repos/{REPO}/actions/workflows/release-notes.yml/dispatches",
                            ("-f", "ref=feature-7", "-f", "inputs[action]=pr_check"))]
    assert not any(path.startswith(CAREBOARD) for path in fake.reads)


@pytest.mark.parametrize("already_started", [0, 1])
def test_recover_missing_ci_starts_at_most_one_companion_check_on_same_branch_and_sha(already_started):
    pr = _pr()
    pr["head"]["ref"] = "group/feature"
    fake = FakeGitHub([pr], behind=0, head_author=sync.SYNC_AUTHOR,
                      ci_runs={"ci.yml": 0, "release-notes.yml": 1, "careboard-check.yml": already_started})
    assert _run(fake) == 0
    assert [p for p in fake.reads if p.startswith(CAREBOARD)] == [
        f"{CAREBOARD}/runs?head_sha={OLD}&branch=group%2Ffeature&event=workflow_dispatch&per_page=1"]
    args = ("-f", "ref=group/feature", "-f", "inputs[pr_number]=7")
    expected = [("POST", f"repos/{REPO}/actions/workflows/ci.yml/dispatches", args)]
    if not already_started:
        expected.append(("POST", f"{CAREBOARD}/dispatches", args))
    assert fake.writes == expected


@pytest.mark.parametrize("recovery", [False, True])
def test_careboard_dispatch_or_lookup_failure_does_not_change_required_ci_or_log_response(recovery, capsys):
    class Unavailable(FakeGitHub):
        def __call__(self, *args):
            result = super().__call__(*args)
            path = args[2] if args[0] == "-X" else args[0]
            if path.startswith(CAREBOARD):
                raise sync.GitHubError("opaque response")
            return result

    fake = Unavailable([_pr()], behind=0 if recovery else 1, head_author=sync.SYNC_AUTHOR, ci_runs=0)
    assert _run(fake) == 0
    out = capsys.readouterr()
    assert out.err == "warning: could not start the care-board check\n"
    assert "opaque response" not in out.out
    required = [path for _, path, _ in fake.writes if path.endswith("/dispatches") and not path.startswith(CAREBOARD)]
    assert required == [f"repos/{REPO}/actions/workflows/{name}/dispatches" for name in ("ci.yml", "release-notes.yml")]
    assert len([p for _, p, _ in fake.writes if p.startswith(CAREBOARD)]) == int(not recovery)


@pytest.mark.parametrize("workflow", ["ci.yml", "release-notes.yml"])
def test_required_dispatch_failure_still_fails_main_sync(workflow):
    class RequiredFailure(FakeGitHub):
        def __call__(self, *args):
            result = super().__call__(*args)
            if args[0] == "-X" and args[2].endswith(f"/{workflow}/dispatches"):
                raise sync.GitHubError("required workflow unavailable")
            return result

    fake = RequiredFailure([_pr()])
    assert _run(fake) == 1
    assert len([p for _, p, _ in fake.writes if p.startswith(CAREBOARD)]) == int(workflow == "release-notes.yml")


def test_careboard_never_dispatches_to_the_default_branch():
    pr = _pr()
    pr["head"]["ref"] = "main"
    fake = FakeGitHub([pr])
    assert _run(fake) == 0
    assert not any(p.startswith(CAREBOARD) for _, p, _ in fake.writes)


def test_maintainer_token_makes_only_the_merge_and_lets_pull_request_ci_run():
    fake, pushes = FakeGitHub([_pr()]), []

    def push_api(*args):
        pushes.append(args)
        return fake(*args)

    outcome = sync.Sync(REPO, "main", api=fake, sleep=lambda s: None, push_api=push_api).sync_one(_pr(), MAIN)
    assert outcome == f"merged {MAIN[:7]} -> {NEW[:7]} (token push; pull_request CI runs)"
    assert [a[2] for a in pushes] == [f"repos/{REPO}/pulls/7/update-branch"]
    assert ("-f", f"expected_head_sha={OLD}") == pushes[0][3:]
    assert not any("/dispatches" in p or p.endswith("/cancel") for _, p, _ in fake.writes)


@pytest.mark.parametrize("value", [None, ""])
def test_no_maintainer_token_keeps_the_github_token_path(value):
    assert sync.token_api(value) is None


def test_maintainer_token_is_passed_only_to_that_gh_call(monkeypatch):
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append((cmd, kwargs.get("env")))
        return sync.subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(sync.subprocess, "run", fake_run)
    monkeypatch.setenv("GH_TOKEN", "workflow")
    sync.token_api("maintainer")("repos/x")
    sync.gh_api("repos/y")
    assert seen[0][1]["GH_TOKEN"] == "maintainer"
    assert seen[1][1] is None  # inherits the workflow token


def test_cancel_obsolete_ci_only_narrows_to_named_head(monkeypatch):
    other_sha = "b" * 40
    pr_a = _pr(7)
    pr_b = _pr(8)
    pr_b["head"]["sha"] = other_sha
    obsolete = {"id": 91, "event": "workflow_dispatch", "head_branch": "feature-7",
                "display_title": "ci-pr-7-branch-old", "head_sha": "c" * 40,
                "status": "in_progress", "repository": {"full_name": REPO}}
    fake = FakeGitHub([pr_a, pr_b], workflow_runs=[obsolete], head_after=OLD)
    assert sync.Sync(REPO, "main", api=fake, sleep=lambda s: None).run(cancel_only=True, head=OLD) == 0
    assert [p for p in fake.reads if "/actions/workflows/ci.yml/runs" in p] == [
        f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=feature-7&event=workflow_dispatch&per_page=100"]
    assert fake.writes == [("POST", f"repos/{REPO}/actions/runs/91/cancel", ())]

    # Empty head keeps the full sweep across all same-repo open PRs.
    sweep = FakeGitHub([pr_a, pr_b], workflow_runs=[], head_after=OLD)
    assert sync.Sync(REPO, "main", api=sweep, sleep=lambda s: None).run(cancel_only=True, head="") == 0
    assert [p for p in sweep.reads if "/actions/workflows/ci.yml/runs" in p] == [
        f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=feature-7&event=workflow_dispatch&per_page=100",
        f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=feature-8&event=workflow_dispatch&per_page=100",
    ]

    # CLI passes --head through to Sync.run.
    captured = {}

    class StubSync:
        def __init__(self, repo, base, push_api=None):
            captured["init"] = (repo, base)

        def run(self, *, cancel_only=False, head=""):
            captured["run"] = (cancel_only, head)
            return 0

    monkeypatch.setattr(sync, "Sync", StubSync)
    assert sync.main(["--repo", REPO, "--base", "main", "--cancel-obsolete-ci-only", "--head", OLD]) == 0
    assert captured == {"init": (REPO, "main"), "run": (True, OLD)}
