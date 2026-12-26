"""Exercise the care-board CI decision with synthetic cumulative path lists, without invoking git."""
import importlib.util
from pathlib import Path
import re
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/ci_selection.py"
spec = importlib.util.spec_from_file_location("ci_selection", SCRIPT)
selection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selection)


class CareBoardSelectionTest(unittest.TestCase):
    def check_paths(self, expected, *paths):
        for path in paths:
            with self.subTest(path=path):
                level, reason = selection.select_with_reason([path])
                self.assertEqual(expected, level)
                self.assertEqual(level, selection.select([path]))
                self.assertTrue(reason)
                self.assertNotIn(path, reason)

    def test_empty_cumulative_diff_and_only_independent_documentation_can_skip(self):
        self.assertEqual("skip", selection.select([]))
        self.assertEqual("skip", selection.select(iter(())))
        self.assertNotEqual(selection.select_with_reason([]), selection.select_with_reason(["LICENSE"]))
        self.check_paths("skip", "LICENSE", "docs/development/DEVELOPMENT.md",
                         "docs/screenshots/other/visit.png", "docs/guides/合成 説明.md",
                         "changes/example.json", ".github/ISSUE_TEMPLATE/bug_report.yml",
                         "scripts/development/careboard_demo/README.md")

    def test_manual_sources_and_installation_references_need_the_head_build(self):
        self.check_paths("smoke", "docs/guides/manual/install.md", "docs/guides/manual/today.md", "CHANGELOG.md",
                         "docs/screenshots/careboard/visit.png", "README.md", "SECURITY.md",
                         "docs/guides/EASY_SETUP.md", "docs/guides/INSTALLATION.md", "docs/guides/AGENT_START.md",
                         "docs/guides/LOCAL_AGENT_INSTALL.md", "docs/guides/LOCAL_CHAT.md",
                         "docs/guides/SETUP_AGENT.md", "docs/guides/UPGRADE_AGENT.md")

    def test_manual_build_and_install_checks_keep_their_markdown_inputs_in_scope(self):
        # The build and the install checks use literal paths relative to the repository.
        # Chapters are covered as a directory, even before a new chapter is referenced.
        manual = SCRIPT.parent.parent / "manual_site"
        references = set()
        for script in ("build.mjs", "intake.test.mjs"):
            source = (manual / script).read_text(encoding="utf-8")
            references.update(re.findall(r"""["'`]((?:[\w.-]+/)*[\w.-]+\.md)["'`]""", source))
        self.assertEqual(selection._MANUAL_INPUTS, {
            path for path in references if not path.startswith("docs/guides/manual/")})
        self.check_paths("smoke", *sorted(references))

    def test_normal_ui_and_production_inputs_need_only_the_small_map(self):
        self.check_paths("smoke", "mcs/views/local_chat/index.html", "mcs/views/local_chat/enroll.html",
                         "mcs/views/local_chat/patient_documents.js", "mcs/views/local_chat/homecare.css",
                         "mcs/views/local_chat/mcs-reactions.png", "mcs/ops/local_chat/local_chat_assets.py",
                         "mcs/core/care_search.py", "mcs/homecare/core/homecare_store.py",
                         "mcs/homecare/core/migrations/0001_foundation.sql",
                         "mcs/homecare/pharmacy/migrations/0001_prescriptions.sql",
                         "mcs/homecare/pharmacy/migrations/0042_read_usage_mappings.sql",
                         "mcs/homecare/core/example.sqlite", "mcs/homecare/core/example.db",
                         "mcs/extract/llm/extract_llm_historical_contracts.json", "adapters/common/dispatch.py",
                         "mcs/medications/drug_map.py", "mcs/notify/processing_route.py",
                         "mcs/homecare/core/homecare_document_routes.py")

    def test_ui_with_regression_tests_and_change_record_still_uses_offline_roads(self):
        self.assertEqual("smoke", selection.select([
            "mcs/views/local_chat/visits.js", "tests/views/local_chat_dom/suites/visits.js",
            "tests/homecare/test_visits.py", "changes/visit.json", "docs/guides/LOCAL_CHAT.md"]))

    def test_real_map_on_road_sources_graph_routing_and_dedicated_map_ui(self):
        self.check_paths("map", "mcs/homecare/core/homecare_map_builder.py",
                         "mcs/homecare/core/homecare_map_graph.py", "mcs/homecare/core/homecare_map_source.py",
                         "mcs/homecare/core/homecare_osm.py", "mcs/homecare/core/homecare_roads.py",
                         "mcs/homecare/core/homecare_route_order.py", "mcs/homecare/core/homecare_local_route.py",
                         "mcs/homecare/core/homecare_visit_map.py", "mcs/homecare/core/homecare_locations.py",
                         "mcs/homecare/core/migrations/0053_visit_map_updates.sql",
                         "mcs/views/local_chat/map_settings.js", "mcs/views/local_chat/pharmacy_routes.js",
                         "mcs/views/local_chat/visit_map.js", "mcs/views/local_chat/visit_map.css",
                         "mcs/views/local_chat/visit_route.js")

    def test_stable_compatibility_for_seed_generator_dependencies_and_ci(self):
        demo = "scripts/development/careboard_demo/"
        self.check_paths("generator", demo + "build.py", demo + "python_assets.py", demo + "demo.css",
                         demo + "kitakyushu.tsv", demo + "synthetic_seed.py", demo + "fixtures/schema.sql",
                         demo + "package-lock.json", demo + "ci_selection.py", "scripts/development/local_chat_demo.py",
                         demo + "NOTICE.txt", demo + "operations.json", demo + "acceptance.py", demo + "site_layout.py",
                         demo + "cloudflare/deploy.py", demo + "cloudflare/cloudflare.config.ts", demo + "cloudflare/package-lock.json",
                         "resources/rx-usage/usage.tsv", "resources/rx-products/exclusions.json",
                         "deployment/requirements-standalone.lock", "pyproject.toml",
                         "mcs/views/local_chat/package-lock.json", ".github/workflows/careboard-demo.yml",
                         ".github/workflows/main-check.yml", ".github/workflows/ci.yml", "ci/ci_scope.py",
                         "ci/published_release.py", "tests/meta/careboard_fixture.py",
                         "tests/meta/test_careboard_ci_selection.py")

    def test_highest_level_wins_including_both_paths_of_renames_and_earlier_commits(self):
        paths = ["docs/guide.md", "mcs/core/care_search.py", "mcs/homecare/core/homecare_map_source.py",
                 "scripts/development/local_chat_demo.py"]
        for length, expected in enumerate(("skip", "smoke", "map", "generator"), 1):
            with self.subTest(length=length):
                self.assertEqual(expected, selection.select(paths[:length]))
                self.assertEqual(expected, selection.select(reversed(paths[:length])))
        self.assertEqual("generator", selection.select(["mcs/core/care_search.py", "future/tree.py"]))

    def test_unknown_missing_and_malformed_inputs_do_not_skip_or_leak_paths(self):
        for paths in (None, 3, {}, "README.md", b"", bytearray(), [None], [b"README.md"], [("M", "README.md")],
                      [""], ["docs/../README.md"], ["./README.md"], ["/README.md"], ["docs//image.png"],
                      ["docs\\guide.md"], ["docs/\udcff.md"], ["docs/line\nstep=value.md"], ["README.md\x00"],
                      ["unknown/file.py"], ["mcs/new_area/action.py"], ["mcs/views/local_chat/new.unknown"],
                      ["docs/metadata.json"], ["changes/logic.py"]):
            with self.subTest(paths=paths):
                level, reason = selection.select_with_reason(paths)
                self.assertEqual("generator", level)
                self.assertNotIn("step=value", reason)
                self.assertTrue(reason.isprintable())

        def failed_diff():
            yield "README.md"
            raise OSError("partial diff")

        self.assertEqual("generator", selection.select(failed_diff()))

    def test_full_coverage_cannot_be_downgraded(self):
        for paths in (None, [], ["README.md"], ["mcs/core/care_search.py"], ["mcs/views/local_chat/visit_map.js"]):
            with self.subTest(paths=paths):
                self.assertEqual("generator", selection.select(paths, full=True))


if __name__ == "__main__":
    unittest.main()
