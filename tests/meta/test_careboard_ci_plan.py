"""Check the integration candidate, cumulative main baseline and prior coverage with synthetic events."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/ci_plan.py"
spec = importlib.util.spec_from_file_location("ci_plan", SCRIPT)
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)
REPO = "example/board"
BASE, HEAD, MERGE, OLD = (c * 40 for c in "abcd")


def env(trigger="pull_request", sha=MERGE, ref="refs/pull/42/merge", attempt=1):
    return dict(GITHUB_EVENT_NAME=trigger, GITHUB_REPOSITORY=REPO, CANDIDATE=sha,
                GITHUB_SHA=sha, GITHUB_REF=ref, GITHUB_RUN_ID="23", GITHUB_RUN_ATTEMPT=str(attempt))


def request(action="synchronize", *, full=False, fork=False):
    return dict(number=42, action=action, pull_request=dict(
        base=dict(repo=dict(full_name=REPO), sha=BASE, ref="group/integration"),
        head=dict(repo=dict(full_name="other/board" if fork else REPO), sha=HEAD, ref="feature"),
        number=42, merge_commit_sha=MERGE, state="open", draft=False, labels=[dict(name="full-ci")] if full else []))


def successful(sha, trigger="push", run_id=13):
    return dict(id=run_id, event=trigger, head_repository=dict(full_name=REPO), head_branch="main",
                head_sha=sha, conclusion="success", path=".github/workflows/careboard-check.yml",
                display_title=f"careboard-main-{sha}" if trigger == "push" else f"careboard-pr-42-{HEAD}")


def history(*proofs, event="pull_request", release="v1.5.1", tag_oid=OLD, checked=None):
    def api(path, **options):
        if path == f"repos/{REPO}/tags?per_page=100&page=1":
            return [{"name": release, "commit": {"sha": BASE}}]
        if path == f"repos/{REPO}/releases/tags/{release}":
            return dict(id=7, tag_name=release, draft=False, prerelease=False)
        if path == f"repos/{REPO}/git/ref/tags/{release}":
            return dict(ref=f"refs/tags/{release}", object=dict(type="tag", sha=tag_oid))
        if path == f"repos/{REPO}/git/tags/{tag_oid}":
            return dict(tag=release, sha=tag_oid, object=dict(type="commit", sha=BASE))
        if path.endswith("/jobs"):
            steps = [dict(name="Verified PR 42 " + proof, conclusion="success") for proof in proofs]
            if checked:
                steps.append(dict(name="Check generator compatibility with " + checked, conclusion="success"))
            return dict(jobs=[dict(steps=steps, conclusion="success")])
        return dict(workflow_runs=[successful(HEAD, event)])
    return api


class CheckPlanTest(unittest.TestCase):
    def setUp(self):
        self.diff = Mock(return_value=["mcs/views/local_chat/ledger.js"])
        self.empty = Mock(return_value=dict(workflow_runs=[]))

    def test_pr_uses_verified_merge_and_keeps_fork_and_group_coverage(self):
        for fork in (False, True):
            with self.subTest(fork=fork):
                for path, level in (("docs/development/DEVELOPMENT.md", "skip"), ("README.md", "smoke"),
                                    ("mcs/core/update.sql", "smoke"),
                                    ("mcs/views/local_chat/visit_route.js", "map"),
                                    ("scripts/development/careboard_demo/build.py", "generator")):
                    self.diff.return_value = [path]
                    result = checks.plan(request(fork=fork), env(), api=self.empty, diff=self.diff)
                    self.assertEqual(result["level"], level)
                    self.diff.assert_called_with(checks.REPO, MERGE, base=BASE, head=HEAD)

    def test_changed_or_missing_pr_identity_never_falls_back_to_main(self):
        for key in ("head", "base"):
            event = request()
            event["pull_request"][key]["sha"] = None
            with self.assertRaises(ValueError):
                checks.plan(event, env(), api=self.empty, diff=self.diff)
        with self.assertRaises(ValueError):
            checks.plan(request(), dict(env(), GITHUB_SHA=HEAD), api=self.empty, diff=self.diff)
        self.diff.assert_not_called()

    def test_ready_and_labeled_require_success_of_same_merge_and_sufficient_coverage(self):
        def level(proof, *, full=False, attempt=1, trigger="pull_request"):
            event = request("labeled" if full else "ready_for_review", full=full)
            api = history(proof, event=trigger, checked="v1.5.1 " + OLD)
            return checks.plan(event, env(attempt=attempt), api=api, diff=self.diff)["level"]
        self.assertEqual(level(MERGE + " smoke"), "skip")
        self.assertEqual(level(MERGE + " map", trigger="workflow_dispatch"), "skip")
        self.assertEqual(level(OLD + " generator"), "smoke")
        self.assertEqual(level(MERGE + " map", full=True), "generator")
        self.assertEqual(level(MERGE + " generator", full=True), "skip")
        self.assertEqual(level(MERGE + " generator", attempt=2), "smoke")
        self.assertEqual(level(MERGE + " skip"), "smoke")

    def test_generator_coverage_is_bound_to_the_fetched_release_and_tag_object(self):
        proof = MERGE + " generator"
        event = request("labeled", full=True)
        for overrides, wanted in (({}, "skip"), ({"release": "v1.5.2"}, "generator"),
                                  ({"tag_oid": HEAD}, "generator"), ({"checked": None}, "generator"),
                                  ({"release": ""}, "generator"), ({"tag_oid": None}, "generator")):
            with self.subTest(overrides=overrides):
                api = history(proof, **{"checked": "v1.5.1 " + OLD, **overrides})
                self.assertEqual(checks.plan(event, env(), api=api, diff=self.diff)["level"], wanted)

        def offline(path, **options):
            if "/git/ref/" in path:
                raise OSError("tag unavailable")
            return history(proof, checked="v1.5.1 " + OLD)(path, **options)
        self.assertEqual(checks.plan(event, env(), api=offline, diff=self.diff)["level"], "generator")

    def test_compatibility_and_candidate_must_both_have_passed_in_the_same_run(self):
        event = request("ready_for_review", full=True)
        previous = history(MERGE + " generator", checked="v1.5.1 " + OLD)
        for mode, wanted in (("parallel", "skip"), ("skipped", "generator"), ("failed", "generator"), ("missing", "generator")):
            def api(path, **options):
                result = previous(path, **options)
                if path.endswith("/jobs"):
                    release = result["jobs"][0]["steps"].pop()
                    if mode == "skipped":
                        release["conclusion"] = "skipped"
                    if mode != "missing":
                        result["jobs"].append(dict(steps=[release], conclusion="failure" if mode == "failed" else "success"))
                return result
            self.assertEqual(checks.plan(event, env(), api=api, diff=self.diff)["level"], wanted, mode)

    def test_a_skip_is_not_proof_and_does_not_hide_an_earlier_success(self):
        def api(path):
            if path.endswith("/14/jobs"):
                return dict(jobs=[dict(steps=[], conclusion="success")])
            if path.endswith("/13/jobs"):
                return history(MERGE + " generator")(path)
            return dict(workflow_runs=[successful(HEAD, "pull_request", n) for n in (23, 14, 13)])
        result = checks.plan(request(), env(), api=api, diff=self.diff)
        self.assertEqual(result["level"], "skip")
        self.assertIn("already passed", result["reason"])

    def test_main_push_is_cumulative_even_when_middle_push_was_superseded(self):
        # The event says B..C. The last successful checkout was A, so B's generator edit is in scope.
        api = Mock(return_value=dict(workflow_runs=[
            successful(MERGE, run_id=23), dict(successful(HEAD), conclusion="cancelled"),
            dict(successful(HEAD), head_branch="feature"), dict(successful(HEAD), head_repository=dict(full_name="fork/x")),
            successful(BASE)]))
        event = dict(before=HEAD, after=MERGE)
        self.diff.return_value = ["scripts/development/careboard_demo/worker.js", "docs/manual.md"]
        result = checks.plan(event, env("push", MERGE, "refs/heads/main"), api=api, diff=self.diff)
        self.diff.assert_called_once_with(checks.REPO, MERGE, base=BASE, head=None)
        self.assertEqual(result["level"], "generator")
        self.assertEqual(result["base"], BASE)

    def test_missing_main_history_runs_both_variants_and_unrelated_triggers_fail(self):
        self.diff.return_value = None
        api = Mock(side_effect=checks.GitHubError("not available"))
        result = checks.plan({}, env("push", MERGE, "refs/heads/main"), api=api, diff=self.diff)
        self.assertEqual((result["base"], result["level"]), (None, "generator"))
        for trigger in ("push", "pull_request_target", "release"):
            with self.assertRaises(ValueError):
                checks.plan({}, env(trigger), api=self.empty, diff=self.diff)

    def test_bot_merge_dispatch_and_push_share_only_successful_main_checkpoints(self):
        earlier = successful(BASE)
        manual = successful(OLD, "workflow_dispatch", run_id=21)
        merged = dict(successful(HEAD, "workflow_dispatch", run_id=17), display_title=f"careboard-main-{HEAD}")
        runs = Mock(return_value=dict(workflow_runs=[manual, merged, earlier]))
        event = dict(inputs=dict(merged_main="true"))
        context = env("workflow_dispatch", MERGE, "refs/heads/main")
        for trigger, payload in (("workflow_dispatch", event), ("push", {})):
            result = checks.plan(payload, dict(context, GITHUB_EVENT_NAME=trigger), api=runs, diff=self.diff)
            self.assertEqual((result["candidate"], result["base"], result["level"]), (MERGE, HEAD, "smoke"))
        for change in (dict(GITHUB_REF="refs/heads/feature"), dict(GITHUB_SHA=OLD)):
            with self.assertRaises(ValueError):
                checks.plan(event, dict(context, **change), api=runs, diff=self.diff)
        with self.assertRaises(ValueError):
            checks.plan(dict(inputs=dict(merged_main="true", pr_number="42")), context, api=runs, diff=self.diff)

    def test_scheduled_and_manual_runs_are_full_without_history(self):
        self.diff.return_value = []
        for trigger in ("schedule", "workflow_dispatch"):
            result = checks.plan({}, env(trigger, attempt=2), api=self.empty, diff=self.diff)
            self.assertEqual((result["level"], result["reruns"]), ("generator", 1))
        self.empty.assert_not_called()

    def test_sync_dispatch_checks_the_head_of_the_exact_source_branch(self):
        event, context = dict(inputs=dict(pr_number="42")), env("workflow_dispatch", HEAD, "refs/heads/feature")
        pr = request()["pull_request"]

        def run(data=pr, event=event, **overrides):
            def api(path):
                if path == "repos/example/board/pulls/42":
                    return data
                return dict(workflow_runs=[])
            return checks.plan(event, dict(context, **overrides), api=api, diff=self.diff)

        result = run()
        self.assertEqual((result["candidate"], result["base"], result["pr"], result["level"]),
                         (HEAD, BASE, 42, "smoke"))
        self.diff.assert_called_once_with(checks.REPO, HEAD, base=BASE, head=None)
        self.diff.return_value = None  # The base has moved on since the branch was synchronized.
        self.assertEqual(run()["level"], "generator")
        self.diff.reset_mock()
        for row in (dict(pr, state="closed"), dict(pr, number=12),
                    request(fork=True)["pull_request"], dict(pr, head=dict(pr["head"], sha=OLD)),
                    dict(pr, head=dict(pr["head"], ref="another")),
                    dict(pr, base=dict(pr["base"], repo=dict(full_name="other/board")))):
            with self.assertRaises(ValueError):
                run(row)
        # Neither the default branch, a tag nor another checked-out commit can stand in for the PR.
        for overrides in (dict(GITHUB_REF="refs/heads/main"), dict(GITHUB_REF="refs/tags/feature"),
                          dict(CANDIDATE=MERGE)):
            with self.assertRaises(ValueError):
                run(**overrides)
        with self.assertRaises(ValueError):
            run(dict(pr, head=dict(pr["head"], ref="main")), GITHUB_REF="refs/heads/main")
        for inputs in (dict(pr_number="42/commits"), dict(pr_number="42", merged_main="true")):
            with self.assertRaises(ValueError):
                run(event=dict(inputs=inputs))
        self.diff.assert_not_called()

    def test_a_repeated_sync_dispatch_reuses_the_result_for_the_same_head(self):
        event, context = dict(inputs=dict(pr_number="42")), env("workflow_dispatch", HEAD, "refs/heads/feature")
        for proof, wanted in ((HEAD + " smoke", "skip"), (MERGE + " smoke", "smoke")):
            previous = history(proof, event="workflow_dispatch")

            def api(path):
                return request()["pull_request"] if path.endswith("/pulls/42") else previous(path)
            self.assertEqual(checks.plan(event, context, api=api, diff=self.diff)["level"], wanted)


if __name__ == "__main__":
    unittest.main()
