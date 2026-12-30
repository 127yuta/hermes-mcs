from pathlib import Path

from ci.auto_merge import POST_MERGE_WORKFLOWS


ROOT = Path(__file__).resolve().parents[2]


def test_status_consumers_fetch_creator_and_all_pages_at_each_head():
    for name, count in (("agent-control", 1), ("agent-review", 2), ("issue-status", 1)):
        workflow = (ROOT / f".github/workflows/{name}.yml").read_text()
        reads = [line for line in workflow.splitlines() if "gh api" in line and '/status.json"' in line]
        assert len(reads) == count, name
        for line in reads:
            assert "/commits/" in line and "/statuses?per_page=100" in line
            assert "--paginate" in line and "--slurp" in line


def test_controller_events_are_trusted_serialized_and_non_targeted():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    assert 'workflows: [ci, "PR review signal"]' in control
    assert "pull_request_target:" in control
    assert "group: agent-control-" in control
    assert "cancel-in-progress: false" in control
    assert "Reconcile current PR heads" in control
    assert "python3 ci/auto_merge.py --withdraw-inherited" in control
    assert "--cancel-obsolete-ci-only" in control
    assert control.index("run: python3 ci/auto_merge.py --withdraw-inherited-only") < control.index("name: Decide and publish merge-gate")
    assert "AUTO_MERGE_ENABLED" in control and "AUTOMATION_ENABLED" in control
    assert "Reserve or withdraw auto-merge" not in control
    assert "\n  auto-merge:\n" not in control and "withdraw-on-push:" not in control
    assert "agent-claude-repair.yml" not in control
    assert "last_pr" not in control and "outputs:" not in control
    assert "gh pr merge" not in control


def test_review_signal_is_read_only_and_cannot_run_pr_code():
    signal = (ROOT / ".github/workflows/pr-review-signal.yml").read_text()
    assert "pull_request_review:" in signal
    assert "types: [submitted, edited, dismissed]" in signal
    assert "permissions: {}" in signal
    assert "uses:" not in signal and "checkout" not in signal
    assert "pull_request_target" not in signal and "schedule:" not in signal
    assert "run: echo" in signal


def test_ci_completion_is_head_bound_and_retry_is_not_review_triggered():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    controller = (ROOT / "ci/auto_merge.py").read_text()
    # ci.yml sets run-name, which replaces workflow_run.name; matching that against "ci" never holds.
    assert "\nrun-name:" in ci and "github.event.workflow_run.name" not in control
    assert "github.event.workflow.name == 'ci'" in control
    assert "RUN_WORKFLOW: ${{ github.event.workflow.name }}" in control
    assert "ALLOW_INFRA_RETRY:" in control
    assert "source_run_id" in control and "SOURCE_HEAD:" in control
    assert "github.event.pull_request.head.sha || github.sha" in ci
    assert '"source_run_id=$SOURCE_RUN_ID"' in ci
    assert "github.ref_type" in ci and "inputs.pr_number" in ci
    assert "github.event_name == 'pull_request' && github.run_attempt > 1" in ci
    # A dispatch needs the trigger in the workflow itself, on the default branch.
    for name in POST_MERGE_WORKFLOWS:
        assert "\n  workflow_dispatch:" in (ROOT / f".github/workflows/{name}.yml").read_text(), name
    assert "for listed in pulls:" in controller


def test_only_a_cancelled_ci_of_a_superseded_head_skips_the_controller():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    condition = " ".join(control.split("\n  gate:\n", 1)[1].split("if: >-", 1)[1].split("runs-on:", 1)[0].split())
    # The retry reads failed runs, so only cancelled ones may be skipped; an empty PR list or a current head is judged.
    assert ("!(github.event.workflow_run.conclusion == 'cancelled' && github.event.workflow_run.pull_requests[0] &&"
            " !contains(github.event.workflow_run.pull_requests.*.head.sha, github.event.workflow_run.head_sha)) &&"
            ) in condition
    assert condition.count("workflow_run.conclusion") == 1


def test_a_completed_run_of_only_stacked_pull_requests_skips_the_gate():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    condition = " ".join(control.split("\n  gate:\n", 1)[1].split("if: >-", 1)[1].split("runs-on:", 1)[0].split())
    # An empty list is judged, and so is a head that any pull request takes into the default branch.
    assert ("(!github.event.workflow_run.pull_requests[0] ||"
            " contains(github.event.workflow_run.pull_requests.*.base.ref,"
            " github.event.repository.default_branch)) &&") in condition
    # Pull request events keep judging whatever the base: a push or a label re-reads every open pull request.
    assert "github.event.pull_request" not in condition


def test_gate_errors_are_reported_only_after_controller_reconciliation():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    plan = control.split("      - name: Decide and publish merge-gate\n", 1)[1].split(
        "      - name: Reconcile current PR heads\n", 1)[0]
    assert "continue-on-error: true" in plan
    assert "\n        if:" not in plan
    assert "run: python3 ci/merge_gate.py" in plan
    assert control.index("name: Reconcile current PR heads") < control.index("name: Report gate publication and cleanup errors")
    assert "steps.plan.outcome == 'failure'" in control
    assert control.split("name: Report gate publication and cleanup errors", 1)[1].split("\n  full-ci:", 1)[0].endswith("run: exit 1\n")
    assert "toJSON(github.event.workflow_run.pull_requests)" in plan


def test_a_failed_ci_cleanup_neither_stops_the_gate_decision_nor_passes_unreported():
    gate = (ROOT / ".github/workflows/agent-control.yml").read_text().split("\n  full-ci:\n", 1)[0]
    steps = dict(step.split("\n", 1) for step in gate.split("      - name: ")[1:])
    cleanup = steps["Cancel obsolete branch-dispatched CI"]
    assert "id: cleanup\n" in cleanup and "continue-on-error: true" in cleanup
    assert "steps.cleanup.outcome == 'failure'" in steps["Report gate publication and cleanup errors"]
    # Reservations that should not merge are withdrawn first; without that the gate must still stop.
    assert "continue-on-error" not in steps["Withdraw inherited auto-merge reservations"]
    names = list(steps)
    assert names.index("Cancel obsolete branch-dispatched CI") < names.index("Decide and publish merge-gate")


def test_api_usage_is_logged_at_both_ends_without_deciding_a_job():
    for name, jobs in (("agent-control", 2), ("agent-review", 1), ("issue-status", 1)):
        text = (ROOT / f".github/workflows/{name}.yml").read_text()
        for when in ("start", "end"):
            steps = text.split(f"      - name: GitHub API usage at the {when}\n")[1:]
            assert len(steps) == jobs, (name, when)
            for step in steps:
                body = step.split("gh api rate_limit", 1)[0]
                assert "continue-on-error: true" in body and ("if: always()" in body) == (when == "end")


def test_coderabbit_reviews_bot_prs_without_autofix_and_never_runs_pr_code():
    text = (ROOT / ".github/workflows/coderabbit-autofix.yml").read_text()
    head = text.split("jobs:")[0]
    assert "pull_request_target:" in head and "types: [opened, ready_for_review]" in head
    assert "permissions: {}" in head and "pull-requests: write" in text
    assert "contents:" not in text and "uses:" not in text and "actions/checkout" not in text
    condition = text.split("if: >-", 1)[1].split("runs-on:", 1)[0]
    assert "vars.AUTOMATION_ENABLED == 'true'" in condition and "!github.event.pull_request.draft" in condition
    assert "head.repo.full_name == github.repository" in condition and "dependabot[bot]" in condition
    assert "user.type == 'Bot'" in condition
    # PR text never reaches the script; the only command is a fixed review request
    assert "github.event.pull_request.title" not in text and "github.event.pull_request.body" not in text
    assert text.count("gh pr comment") == 1 and '--body "@coderabbitai review"' in text
    assert "@coderabbitai autofix" not in text
    config = (ROOT / ".coderabbit.yaml").read_text()
    touches = config.split("  finishing_touches:\n", 1)[1].split("\n\n", 1)[0]
    assert touches.count("enabled: false") == 5 and "enabled: true" not in touches


def test_agent_review_skips_new_head_opened_and_synchronize_control_runs():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    run_name = control.split("run-name: ", 1)[1].splitlines()[0]
    assert "github.event_name == 'pull_request_target'" in run_name
    assert "github.event.action == 'opened' || github.event.action == 'synchronize'" in run_name
    assert "|| inputs.sha ||" in run_name
    review = (ROOT / ".github/workflows/agent-review.yml").read_text()
    plan_if = review.split("\n  plan:\n", 1)[1].split("if: >-", 1)[1].split("runs-on:", 1)[0]
    workflow_branch = plan_if.split("github.event_name == 'issue_comment'", 1)[0]
    assert "!endsWith(github.event.workflow_run.display_title, ' opened')" in workflow_branch
    assert "!endsWith(github.event.workflow_run.display_title, ' synchronize')" in workflow_branch


def test_gate_runs_scheduled_full_sweeps_and_narrows_head_events():
    control = (ROOT / ".github/workflows/agent-control.yml").read_text()
    gate = control.split("\n  gate:\n", 1)[1].split("\n  full-ci:\n", 1)[0]
    condition = " ".join(gate.split("if: >-", 1)[1].split("runs-on:", 1)[0].split())
    assert "github.event_name != 'schedule'" not in condition
    assert "github.event_name != 'issues'" in condition
    assert gate.count("DEFAULT_BRANCH: ${{ github.event.repository.default_branch || github.ref_name }}") == 4
    steps = dict(step.split("\n", 1) for step in gate.split("      - name: ")[1:])
    cleanup = steps["Cancel obsolete branch-dispatched CI"]
    assert "RUN_SHA: ${{ github.event.workflow_run.head_sha || inputs.sha }}" in cleanup
    assert '--cancel-obsolete-ci-only --head "$RUN_SHA"' in cleanup
    reconcile = steps["Reconcile current PR heads"]
    assert "TARGET_HEAD: ${{ github.event.workflow_run.head_sha || inputs.sha }}" in reconcile


def test_controllers_share_rate_limit_deferral_without_changing_gate_rules():
    for module in ("ci/merge_gate.py", "ci/pr_branch_sync.py", "ci/auto_merge.py"):
        text = (ROOT / module).read_text()
        assert "is_rate_limit_error" in text, module
        assert "log_deferred" in text, module
    assert "RATE_LIMIT_DEFERRED" in (ROOT / "ci/rate_limit.py").read_text()
