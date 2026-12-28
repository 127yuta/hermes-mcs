"""Keep code from pull requests away from delivery, and credentials and write permissions away from everything else.

What the workflows decide is tested where the decisions are made: test_careboard_ci_plan.py and test_careboard_deploy.py.
"""
from pathlib import Path
import re
import unittest


GITHUB = Path(__file__).resolve().parents[2] / ".github"
CHECK = (GITHUB / "workflows/careboard-check.yml").read_text()
DEMO = (GITHUB / "workflows/careboard-demo.yml").read_text()
ACTIONS = [(GITHUB / f"actions/careboard-{name}/action.yml").read_text() for name in ("prepare", "run")]
SOURCES = (CHECK, DEMO, *ACTIONS)


def jobs(source):
    parts = re.split(r"^  ([a-z]+):\n", source.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def steps(job):
    return re.split(r"^      - ", job, flags=re.M)[1:]


class CheckBoundaryTest(unittest.TestCase):
    def test_pull_requests_get_neither_credentials_nor_write_permissions(self):
        for token in ("pull_request_target", "workflow_run:", ": write", "secrets.", "environment:", "id-token:", "repository_dispatch"):
            for source in (CHECK, *ACTIONS):
                self.assertNotIn(token, source)
        self.assertNotIn("pull_request_target", DEMO)
        demo_jobs = jobs(DEMO)
        # Only previewclose reacts to pull_request closed, for same-repo PRs, with no checkout or secrets.
        close_job = demo_jobs["previewclose"]
        self.assertIn("github.event_name == 'pull_request' && github.event.action == 'closed'", close_job)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", close_job)
        self.assertNotIn("uses:", close_job)
        self.assertNotIn("secrets.", close_job)
        self.assertNotIn("environment:", close_job)
        for name in ("resolve", "build", "deploy", "report"):
            self.assertIn("github.event_name != 'pull_request'", demo_jobs[name], name)

    def test_head_builds_the_manual_before_release_without_publishing_it(self):
        job = jobs(CHECK)["check"]
        manual, = (step for step in steps(job) if "working-directory: scripts/development/manual_site" in step)
        self.assertIn("if: matrix.check == 'head'", manual)
        self.assertIn("npm ci --ignore-scripts --no-audit --no-fund", manual)
        self.assertIn("npm test", manual)
        self.assertIn('node build.mjs --source "$GITHUB_WORKSPACE" --out "$RUNNER_TEMP/manual-site"', manual)
        self.assertNotIn("publish", manual)
        self.assertNotIn("manual-site", job.split("uses: actions/upload-artifact@")[-1])

    def test_no_event_input_or_answer_selects_the_code_to_run(self):
        # The checks also run for main, whose cache every branch can read, and delivery holds credentials.
        for source in (CHECK, DEMO):
            self.assertEqual(re.findall(r"^ +(?:ref|repository|run-id|github-token): (.+)$", source, re.M), [])
            self.assertEqual(source.count("actions/checkout@"), source.count("persist-credentials: false"))

    def test_only_successful_default_branch_checks_may_seed_reusable_road_files(self):
        run = ACTIONS[1]
        self.assertEqual(run.count("actions/cache/save@"), 1)
        control = run.split("Save validated roads", 1)[1].split("uses: actions/cache/save", 1)[0]
        self.assertIn("github.ref == 'refs/heads/main'", control)
        self.assertNotIn("always()", control)
        self.assertNotIn("actions/cache", CHECK + DEMO + ACTIONS[0])


class DeliveryBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs(DEMO)
        self.assertEqual(list(self.jobs), ["request", "previewclose", "resolve", "build", "deploy", "report", "preview", "cleanup"])

    def test_every_job_has_only_the_permissions_it_needs(self):
        self.assertIn("\npermissions: {}\n", DEMO)
        expected = {"request": ["actions: write"], "previewclose": ["actions: write"],
                    "build": ["contents: read"], "report": ["issues: write"],
                    "resolve": ["actions: read", "contents: read", "issues: read"],
                    "deploy": ["actions: read", "contents: read", "issues: read"],
                    "preview": ["contents: read", "pull-requests: read"],
                    "cleanup": ["contents: read", "pull-requests: read"]}
        for name, job in self.jobs.items():
            block = re.search(r"^    permissions:\n((?:      .+\n)+)", job, re.M)[1]
            self.assertEqual([line.strip() for line in block.splitlines()], expected[name], name)

    def test_credentials_reach_only_the_two_commands_that_change_the_worker(self):
        for name, job in self.jobs.items():
            self.assertEqual("environment: careboard-public\n" in job, name == "deploy", name)
            self.assertEqual("secrets." in job, name == "deploy", name)
        holders = [step for step in steps(self.jobs["deploy"]) if "secrets." in step]
        self.assertEqual([re.search(r"deploy\.py (\w+)", step)[1] for step in holders], ["deploy", "rollback"])
        self.assertEqual("".join(holders).count("secrets."), self.jobs["deploy"].count("secrets."))

    def test_delivery_needs_main_and_the_owners_switch(self):
        condition = self.jobs["deploy"].split("    runs-on:", 1)[0]
        self.assertIn("!cancelled() && github.ref == 'refs/heads/main' && github.event_name != 'pull_request' &&\n", condition)
        self.assertIn("inputs.action == 'rollback' && needs.resolve.result == 'success' && (vars.CAREBOARD_PUBLIC == 'on' || vars.CAREBOARD_PUBLIC == 'frozen')", condition)
        self.assertIn("vars.CAREBOARD_PUBLIC == 'on' && needs.build.result == 'success' && needs.resolve.outputs.needed == 'true'", condition)
        self.assertIn("inputs.action == 'rollback' && vars.CAREBOARD_PUBLIC != 'on' && vars.CAREBOARD_PUBLIC != 'frozen'", self.jobs["resolve"])

    def test_main_rechecks_the_same_publisher_attempt_for_planning_and_deployment(self):
        common = DEMO.split("\njobs:\n", 1)[0]
        self.assertIn("workflows: [release-publish]", common)
        self.assertIn("PUBLISHER_RUN_ID: ${{ github.event.workflow_run.id }}", common)
        self.assertIn("PUBLISHER_RUN_ATTEMPT: ${{ github.event.workflow_run.run_attempt }}", common)
        resolve = self.jobs["resolve"]
        self.assertIn("github.event.workflow_run.conclusion == 'success'", resolve)
        self.assertIn("github.event.workflow_run.head_repository.id == github.event.repository.id", resolve)
        self.assertIn("github.event.workflow_run.path == '.github/workflows/release-publish.yml'", resolve)
        self.assertIn("steps.plan.outputs.state != 'disabled'", resolve)
        self.assertIn("needs.resolve.outputs.needed == 'true'", self.jobs["build"])

    def test_preview_and_cleanup_jobs_stay_on_main_without_production_secrets(self):
        for name in ("preview", "cleanup"):
            job = self.jobs[name]
            self.assertIn("github.ref == 'refs/heads/main'", job, name)
            self.assertNotIn("environment: careboard-public", job, name)
            self.assertNotIn("secrets.", job, name)
        self.assertIn("preview.py plan", self.jobs["preview"])
        self.assertIn("preview.py cleanup", self.jobs["cleanup"])
        self.assertIn("github.event_name == 'schedule'", self.jobs["cleanup"])

    def test_preview_receives_separate_manual_head_merge_and_approval_inputs(self):
        job = self.jobs["preview"]
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.action == 'preview'", job)
        inputs = DEMO.split("  workflow_dispatch:\n    inputs:\n", 1)[1].split("\npermissions:", 1)[0]
        for field in ("head_sha", "merge_sha", "approved_sha"):
            with self.subTest(field=field):
                # Other dispatch actions must still work without preview inputs.
                self.assertRegex(inputs, rf"(?m)^      {field}:\n        description: .+\n        required: false\n        type: string$")
                self.assertIn(field.upper() + ": ${{ inputs." + field + " }}", job)
                self.assertIn(f'--{field.replace("_", "-")} "${field.upper()}"', job)
        self.assertNotIn("inputs.approved_sha", DEMO.replace(job, ""))
        self.assertNotIn("deploy.py", job)
        self.assertNotIn("actions/download-artifact@", self.jobs["cleanup"])

    def test_jobs_that_may_write_run_no_code_of_the_repository(self):
        self.assertNotIn("uses:", self.jobs["request"])
        self.assertNotIn("uses:", self.jobs["previewclose"])
        report_uses = re.findall(r"uses: (\S+)", self.jobs["report"])
        self.assertEqual(len(report_uses), 1)
        self.assertRegex(report_uses[0], r"^actions/download-artifact@[a-f0-9]{40}$")

    def test_stable_releases_also_ask_main_to_reconcile_the_manual_without_tag_code(self):
        request = self.jobs["request"]
        self.assertIn("types: [released]", DEMO)
        self.assertIn("github.event_name == 'release' && github.event.action == 'released'", request)
        self.assertIn("github.event.release.draft == false && github.event.release.prerelease == false", request)
        delivery, = (step for step in steps(request) if "machisoi-manual.yml" in step)
        self.assertIn("!cancelled() && github.event.release.tag_name != 'v1.5.2'", delivery)
        self.assertIn("RELEASE_ID: ${{ github.event.release.id }}", delivery)
        self.assertIn('gh workflow run machisoi-manual.yml --ref main -f "release_id=$RELEASE_ID"', delivery)
        self.assertNotIn("RELEASE_TAG", delivery)
        self.assertNotIn("environment:", request)
        self.assertIn("::warning::体験版の自動更新が停止", self.jobs["resolve"])
        self.assertIn("::warning::マニュアルの自動更新が停止", self.jobs["resolve"])

    def test_a_release_always_forwards_its_id_to_both_demo_checks_on_main(self):
        common = DEMO.split("\njobs:\n", 1)[0]
        self.assertRegex(common, r"\n      release_id:\n        description: .+\n        required: false\n        type: string\n")
        self.assertIn("REQUESTED_RELEASE_ID: ${{ inputs.release_id }}", common)
        demo, = (step for step in steps(self.jobs["request"]) if "careboard-demo.yml" in step)
        self.assertIn("RELEASE_ID: ${{ github.event.release.id }}", demo)
        check = '[[ "$RELEASE_ID" =~ ^[1-9][0-9]{0,15}$ ]] || exit 1'
        dispatch = 'gh workflow run careboard-demo.yml --ref main -f "action=$action" -f "release_id=$RELEASE_ID"'
        self.assertLess(demo.index(check), demo.index(dispatch))
        self.assertEqual(demo.count("gh workflow run"), 1)

    def test_the_first_release_only_builds_both_sites_from_the_same_commit(self):
        request, build = self.jobs["request"], self.jobs["build"]
        self.assertIn('RELEASE_TAG: ${{ github.event.release.tag_name }}', request)
        self.assertIn('if [[ "$RELEASE_TAG" == v1.5.2 ]]; then action=build; fi', request)
        manual, = (step for step in steps(build) if "node build.mjs" in step)
        self.assertIn("inputs.action == 'build' && github.ref == 'refs/heads/main'", manual)
        self.assertIn("steps.prepare.outputs.tag == 'v1.5.2' && steps.prepare.outputs.commit == github.sha", manual)
        self.assertIn('node build.mjs --source "$GITHUB_WORKSPACE" --out "$RUNNER_TEMP/manual-site"', manual)
        self.assertIn("npm test", manual)
        self.assertIn("${{ runner.temp }}/manual-site", build)
        self.assertIn("inputs.action != 'build'", self.jobs["resolve"])

    def test_notices_travel_via_artifacts_even_when_jobs_fail(self):
        for name in ("resolve", "deploy"):
            upload = [step for step in steps(self.jobs[name]) if "Keep the notice" in step]
            self.assertEqual(len(upload), 1, name)
            self.assertIn("if: ${{ !cancelled() }}", upload[0], name)
            self.assertIn(f"careboard-notice-{name}-", upload[0], name)
        self.assertNotIn("plan_notice:", self.jobs["resolve"])
        self.assertNotIn("check_notice:", self.jobs["resolve"])
        self.assertNotIn("fallback:", self.jobs["resolve"])
        self.assertNotIn("outputs:", self.jobs["deploy"])
        self.assertNotIn("needs.deploy.outputs", self.jobs["report"])
        self.assertNotIn("needs.resolve.outputs", self.jobs["report"])
        self.assertIn("pattern: careboard-notice-*-${{ github.run_id }}-${{ github.run_attempt }}", self.jobs["report"])
        for filename in ("deploy.json", "fallback.json", "check.json", "plan.json"):
            self.assertIn(filename, self.jobs["report"])


class CommandTest(unittest.TestCase):
    def test_third_party_actions_are_pinned_and_commands_have_no_event_interpolation(self):
        for source in SOURCES:
            for action in re.findall(r"uses: (\S+)", source):
                if action.startswith("./"):
                    self.assertIn(action, ("./.github/actions/careboard-run", "./.github/actions/careboard-prepare"))
                else:
                    self.assertRegex(action, r"^actions/[a-z0-9_/-]+@[a-f0-9]{40}$")
            for match in re.finditer(r"^(\s*)run: (.*)$", source, re.M):
                body = match[2]
                if body == "|":
                    for line in source[match.end():].splitlines():
                        if line.strip() and len(line) - len(line.lstrip()) <= len(match[1]):
                            break
                        body += line
                self.assertNotIn("$" + "{{", body)


if __name__ == "__main__":
    unittest.main()
