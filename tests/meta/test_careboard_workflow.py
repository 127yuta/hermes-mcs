"""Keep the unprivileged candidate check independent of the shipping site and required gates."""
from pathlib import Path
import re
import unittest


GITHUB = Path(__file__).resolve().parents[2] / ".github"
CHECK = (GITHUB / "workflows/careboard-check.yml").read_text()
PAGES = (GITHUB / "workflows/careboard-demo.yml").read_text()
PREPARE = (GITHUB / "actions/careboard-prepare/action.yml").read_text()
RUN = (GITHUB / "actions/careboard-run/action.yml").read_text()


class CheckBoundaryTest(unittest.TestCase):
    def test_no_pr_can_trigger_pages_or_use_a_published_pr_artifact(self):
        self.assertNotIn("pull_request", PAGES)
        self.assertIn("cancel-in-progress: false", PAGES)
        self.assertIn("workflows: [release-publish]", PAGES)
        self.assertIn("!github.event.release.prerelease", PAGES)
        self.assertIn("github.ref_name == github.event.repository.default_branch", PAGES)
        self.assertIn("needs: build", PAGES)
        self.assertNotIn("download-artifact", PAGES)
        self.assertNotIn("tag: HEAD", PAGES)
        self.assertIn("steps.prepare.outputs.tag", PAGES)
        self.assertIn("runner.temp }}/site-stable", PAGES)
        self.assertNotIn("pages: write", PAGES.split("\n  deploy:")[0])

    def test_pr_jobs_are_read_only_for_all_bases_and_never_save_sites(self):
        events = CHECK.split("  pull_request:", 1)[1].split("  push:", 1)[0]
        for event in ("synchronize", "ready_for_review", "reopened", "labeled", "edited"):
            self.assertIn(event, events)
        self.assertNotIn("paths:", events)
        self.assertNotIn("branches:", events)
        for token in ("pull_request_target", "workflow_run:", ": write", "secrets.", "deploy-pages",
                      "upload-pages", "id-token:", "repository_dispatch", "ci/gates.py", "ci/ci_scope.py"):
            self.assertNotIn(token, CHECK + PREPARE + RUN)
        self.assertIn("github.event.label.name == 'full-ci'", CHECK)
        self.assertIn("github.event.changes.base.ref.from", CHECK)
        self.assertIn("github.run_attempt > 1 && format('careboard-rerun-{0}', github.run_id)", CHECK)
        self.assertEqual(CHECK.count("candidate: ${{ steps.plan.outputs.candidate }}"), 2)
        self.assertIn("candidate: ${{ steps.generator.outputs.commit }}", PAGES)
        self.assertIn('--candidate "$EXPECTED"', RUN)
        self.assertIn("careboard-reports/*.json", CHECK)
        self.assertIn("retention-days: 14", CHECK)
        self.assertIn("persist-credentials: false", CHECK)
        # The first checkout always follows the event, not a dispatch input. Only the
        # verified bot sync can replace it, with an immutable same-repository merge.
        self.assertNotIn("refs/pull/", CHECK)
        self.assertEqual(re.findall(r"^ +ref: (.+)$", CHECK, re.M), ["${{ steps.sync.outputs.merge_sha }}"])
        self.assertEqual(CHECK.count("persist-credentials: false"), 2)
        self.assertLess(CHECK.index("--resolve-sync"), CHECK.index("ref: ${{ steps.sync.outputs.merge_sha }}"))
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.pr_number != ''", CHECK)
        self.assertIn("github.ref != format('refs/heads/{0}', github.event.repository.default_branch)", CHECK)
        self.assertIn("steps.sync.outputs.merge_sha != ''", CHECK)
        self.assertIn("ci_plan.py", CHECK)
        self.assertIn("github.event_name == 'pull_request' || inputs.pr_number", CHECK)
        self.assertIn("inputs.merged_main", CHECK)

    def test_full_only_adds_release_compatibility_and_edition_probe_is_schedule_only(self):
        self.assertIn("tag: HEAD", CHECK)
        self.assertIn("steps.plan.outputs.level == 'generator'", CHECK)
        self.assertIn("inputs.level == 'generator' || inputs.level == 'pages'", PREPARE)
        self.assertIn("ci/published_release.py", PREPARE)
        self.assertIn('git rev-parse --verify "refs/tags/$tag"', PREPARE)
        self.assertIn('value: ${{ steps.release.outputs.tag_oid }}', PREPARE)
        self.assertIn("Check generator compatibility with ${{ steps.prepare.outputs.tag }} "
                      "${{ steps.prepare.outputs.tag_oid }}", CHECK)
        probe = CHECK.split("Check public road edition metadata", 1)[1].split("      - name:", 1)[0]
        self.assertIn("github.event_name == 'schedule'", probe)
        self.assertIn("map_input.py", probe)
        self.assertNotIn("map_input.py", PAGES + PREPARE + RUN)

    def test_only_successful_default_branch_checks_may_seed_reusable_road_files(self):
        self.assertIn("inputs.level != 'smoke'", RUN)
        self.assertIn("actions/cache/restore@", RUN)
        self.assertIn("actions/cache/save@", RUN)
        control = RUN.split("Save validated roads", 1)[1].split("uses: actions/cache/save", 1)[0]
        self.assertIn("github.ref == 'refs/heads/main'", control)
        self.assertIn("github.event_name == 'push' || github.event_name == 'schedule'", control)
        self.assertIn("github.event.inputs.merged_main == 'true'", control)
        self.assertIn("!github.event.inputs.pr_number && inputs.level != 'pages'", control)
        self.assertNotIn("always()", control)
        self.assertIn("steps.exercise.outputs.cache == 'invalid'", control)
        self.assertEqual(RUN.count("runner.temp }}/careboard-maps/"), 2)
        self.assertNotIn("careboard-inputs", RUN)
        self.assertEqual(RUN.count("restore-keys:"), 1)
        self.assertIn("restore-keys: careboard-map-" + "$" + "{{ steps.map.outputs.identity }}-", RUN)

    def test_third_party_actions_are_pinned_and_commands_have_no_event_interpolation(self):
        for source in (CHECK, PAGES, PREPARE, RUN):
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
