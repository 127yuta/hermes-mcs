"""Exercise the release dependency collector with synthetic source trees only."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/python_assets.py"
spec = importlib.util.spec_from_file_location("python_assets", SCRIPT)
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


class PythonAssetsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "release"
        self.entry = self.root.parent / "generator/browser.py"
        self.entry.parent.mkdir()
        self.entry.write_text("import scenarios, app\n")
        self.gateway = self.entry.with_name("board_gateway.py")
        self.gateway.write_text("import scenarios\n")
        self.conversation = self.entry.with_name("conversation_practice.py")
        self.conversation.write_text("import scenarios\n")
        self.scenarios = self.entry.with_name("scenarios.py")
        self.scenarios.write_text("from pharmacy_usage_master import data\n")
        self.write("mcs/app.py", "from pharmacy_rx_exclusions import check\n")
        self.hashed = self.write("mcs/contract/witness.py", "import witness_dep\n")
        self.write("mcs/contract/witness_dep.py")
        self.write("adapters/common/__init__.py", "from . import action\n")
        self.write("adapters/common/action.py", "from .forms import run\n")
        self.write("adapters/common/forms.py", "import form_format\n")
        self.write("mcs/render/form_format.py")
        self.write("mcs/homecare/core/migrations/0001_init.sql", "select 1;")
        self.write("mcs/homecare/pharmacy/migrations/0001_init.sql", "select 1;")
        self.write("mcs/views/local_chat/enroll.html", "<p></p>")
        self.write("mcs/extract/llm/extract_llm_historical_contracts.json", "{}")
        self.resources = ("resources/rx-usage/usage.tsv", "resources/rx-products/exclusions.json")
        for name, module in zip(self.resources, ("pharmacy_usage_master", "pharmacy_rx_exclusions")):
            raw = self.write(name, "{}" if name.endswith("json") else "a\tb\n").read_bytes()
            self.write(f"mcs/homecare/pharmacy/{module}.py", f"_SHA256 = {hashlib.sha256(raw).hexdigest()!r}\n")

    def write(self, name, contents="# synthetic\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def collect(self, **updates):
        options = dict(entries=(self.entry, self.gateway, self.scenarios, self.conversation),
                       resources=self.resources, loaded=iter([self.hashed]))
        options.update(updates)
        return list(assets.runtime_files(self.root, **options))

    def test_exact_closure_handles_cycles_and_lazy_and_relative_imports_without_execution(self):
        self.write("mcs/__init__.py", "import root_setup\n")
        self.write("mcs/feature/__init__.py", "from . import setup_feature\n")
        self.write("mcs/feature/setup_feature.py")
        self.write("mcs/core/root_setup.py")
        self.write("mcs/feature/main_page.py", "raise AssertionError()\nfrom . import child\n")
        self.write("mcs/feature/child.py", "from . import main_page\n")
        self.write("mcs/feature/extra.py")
        self.write("mcs/app.py", "def open_page():\n    import pharmacy_rx_exclusions\n"
                   "    from mcs.feature import main_page, extra\n    import zoneinfo, sqlite3\n")
        expected = sorted(p for p in self.root.rglob("*") if p.is_file())
        self.write("mcs/unrelated.py", "import outside_dependency\n")
        self.write("mcs/extract/v2/child.py")
        self.write("mcs/homecare/core/cache.sqlite")
        self.write("adapters/common/private.json")
        self.assertEqual(expected, self.collect())

    def test_both_generator_modules_bring_their_own_imports(self):
        needed = self.write("mcs/feature/only_for_gateway.py")
        self.assertNotIn(needed, self.collect())
        self.gateway.write_text("import only_for_gateway\n")
        self.assertIn(needed, self.collect())

    def test_flat_import_has_no_parent_even_when_also_imported_as_a_package(self):
        self.write("mcs/feature/main_page.py", "from . import child\n")
        self.write("mcs/feature/child.py")
        for stmt in ("import main_page", "import main_page, mcs.feature.main_page"):
            with self.subTest(stmt=stmt):
                self.write("mcs/app.py", "import pharmacy_rx_exclusions\n" + stmt + "\n")
                with self.assertRaisesRegex(ValueError, "invalid_relative_import: mcs/feature/main_page.py"):
                    self.collect()

    def test_assigned_import_aliases_are_followed_or_report_unresolved_calls(self):
        screen = self.write("mcs/feature/new_screen.py")
        for alias in ("import importlib\nload = importlib.import_module",
                      "from importlib import import_module as use\nloader = use\nload = loader",
                      "load: object = __import__"):
            with self.subTest(alias=alias):
                def call(argument):
                    self.entry.write_text(f"import scenarios, app\n{alias}\ndef open_page():\n    load({argument})\n")
                    return self.collect()
                self.assertIn(screen, call("'new_screen'"))
                with self.assertRaisesRegex(ValueError, "unresolved_import: browser.py.*missing_page"):
                    call("'missing_page'")
                with self.assertRaisesRegex(ValueError, "unresolved_dynamic_import: browser.py"):
                    call("variable")

    def test_import_failure_is_explicit_even_in_deferred_and_nested_paths(self):
        for stmt in ("import local_missing", "from mcs.other import stuff", "from . import absent",
                     "from ..outside import hidden", "import mcs_standalone", "import adapters.slack.cards",
                     "from adapters.common import missing", "importlib.import_module(target)",
                     "from importlib import import_module as use\n    use(variable)", "__import__(dynamic)",
                     "importlib.import_module('/private/fake/fake.py')"):
            with self.subTest(stmt=stmt):
                self.write("mcs/app.py", "import pharmacy_rx_exclusions\n\ndef trigger():\n    " + stmt + "\n")
                with self.assertRaisesRegex(ValueError, "import: mcs/app.py") as error:
                    self.collect()
                self.assertNotIn(str(self.root), str(error.exception))
                self.assertNotIn("/private/fake", str(error.exception))

    def test_invalid_syntax_and_new_host_specific_dependencies_fail_closed(self):
        self.write("mcs/app.py", "import pharmacy_rx_exclusions, setup_helper\n")
        self.write("mcs/ops/setup_helper.py", "from adapters.sdc import missing_host_dependency\n")
        with self.assertRaisesRegex(ValueError, "unresolved_import: mcs/ops/setup_helper.py.*adapters.sdc.missing_host_dependency"):
            self.collect()
        self.write("mcs/ops/setup_helper.py", "synthetic confidential value =\n")
        with self.assertRaisesRegex(ValueError, "^invalid_python: mcs/ops/setup_helper.py$"):
            self.collect()

    def test_unrecognized_sql_location_needs_explicit_review(self):
        self.write("mcs/homecare/unknown/migrations/0001_init.sql", "select 1;")
        with self.assertRaisesRegex(ValueError, "unknown_migration_location"):
            self.collect()

    def test_the_shipped_declaration_decides_the_migration_folders(self):
        """A synthetic clinic ships when the declaration names it; SQL files alone never decide."""
        self.write("mcs/homecare/homecare_shipped.py", 'SHIPPED = ("pharmacy", "clinic",)\n')
        self.write("mcs/homecare/clinic/migrations/0001_new.sql", "select 1;")
        self.write("mcs/homecare/pharmacy/migrations/0002_more.sql", "select 2;")
        collected = self.collect()
        self.assertIn(self.root / "mcs/homecare/clinic/migrations/0001_new.sql", collected)

    def test_sql_without_a_declaration_stays_an_unknown_location(self):
        self.write("mcs/homecare/homecare_shipped.py", 'SHIPPED = ("pharmacy",)\n')
        self.write("mcs/homecare/clinic/migrations/0001_new.sql", "select 1;")
        with self.assertRaisesRegex(ValueError, "unknown_migration_location"):
            self.collect()

    def test_a_declaration_without_migrations_or_with_bad_shape_is_rejected(self):
        self.write("mcs/homecare/homecare_shipped.py", 'SHIPPED = ("pharmacy", "clinic",)\n')
        with self.assertRaisesRegex(ValueError, "missing_or_linked"):
            self.collect()
        for broken in ('SHIPPED = "pharmacy"\n', 'SHIPPED = ()\n', 'SHIPPED = ("core",)\n',
                       'SHIPPED = ("pharmacy", "pharmacy",)\n', 'shipped = ("pharmacy",)\n'):
            with self.subTest(broken=broken):
                self.setUp()
                self.write("mcs/homecare/homecare_shipped.py", broken)
                with self.assertRaisesRegex(ValueError, "invalid_shipped_declaration"):
                    self.collect()

    def test_unknown_dynamic_tables_fail_without_disclosing_values(self):
        self.entry.write_text("import scenarios, app, semantic_candidate\n")
        for assign in ("", "_MODULES = unknown()\n", "_MODULES = None\n", "_MODULES = ('/outside/generated.py',)\n"):
            with self.subTest(assignment=assign):
                self.write("mcs/semantic/semantic_candidate.py", assign + "importlib.import_module(name)\n")
                with self.assertRaisesRegex(ValueError, "mcs/semantic/semantic_candidate.py$") as error:
                    self.collect()
                self.assertNotIn("/outside", str(error.exception))

    def test_bad_historical_json_is_rejected(self):
        self.write("mcs/extract/llm/extract_llm_historical_contracts.json", "{")
        with self.assertRaisesRegex(ValueError, "invalid_resource"):
            self.collect()

    def test_dynamic_targets_are_resolved_but_host_only_handlers_stay_out(self):
        self.entry.write_text("import scenarios, app, semantic_candidate, importlib\n"
                              "importlib.import_module('dynamic_screen')\n")
        self.write("mcs/semantic/semantic_candidate.py",
                   "import importlib\n_MODULES = ('rollup_scan', 'semantic')\n_MODULES += ('lookup',)\n"
                   "for name in _MODULES:\n    importlib.import_module(name)\n")
        self.write("adapters/common/dispatch.py", "def host_command():\n    import metadata_report\n")
        for name in ("metadata_report", "rollup_scan", "semantic", "lookup", "dynamic_screen"):
            self.write(f"mcs/core/{name}.py")
        names = {p.stem for p in self.collect()}
        self.assertTrue({"lookup", "dynamic_screen"} <= names)
        self.assertFalse(names & {"metadata_report", "rollup_scan", "semantic"})
        self.write("mcs/core/lookup.py", "import metadata_report\n")
        self.assertIn("metadata_report", {p.stem for p in self.collect()})

    def test_flat_namespace_cannot_shadow_another_file_or_the_standard_library(self):
        for name in ("mcs/other/app.py", "mcs/other/browser.py", "mcs/other/urllib.py"):
            with self.subTest(name=name):
                path = self.write(name)
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    self.collect()
                path.unlink()

    def test_invalid_hashed_paths_entries_and_resources_fail_without_printing_private_paths(self):
        outside = self.root.parent / "outside.py"
        outside.write_text("import missing\n")
        for options in (dict(loaded=[]), dict(loaded=[outside]), dict(loaded=[self.root / "mcs/lost.py"]),
                        dict(loaded=[self.root / "mcs/contract/../app.py"]), dict(loaded=[self.entry]),
                        dict(resources=("resources/hidden.json", *self.resources)), dict(resources=()),
                        dict(entries=(outside, self.gateway, self.scenarios, self.conversation)),
                        dict(entries=(self.entry, self.scenarios, self.conversation)),
                        dict(entries=(self.entry, self.gateway, self.scenarios)),
                        dict(entries=(self.entry, self.entry, self.scenarios, self.conversation))):
            with self.subTest(keys=tuple(options)):
                with self.assertRaises(ValueError) as error:
                    self.collect(**options)
                self.assertNotIn(str(self.root.parent), str(error.exception))

    def test_symlinked_files_and_directories_are_refused_including_internal_targets(self):
        for name in ("mcs/contract", "mcs/app.py", "adapters/common", "resources/rx-usage", self.resources[1]):
            with self.subTest(name=name):
                path = self.root / name
                saved = path.with_suffix(".saved")
                path.rename(saved)
                path.symlink_to(saved)
                try:
                    with self.assertRaisesRegex(ValueError, "link"):
                        self.collect()
                finally:
                    path.unlink()
                    saved.rename(path)

    def test_missing_data_including_relative_module_and_dictionary_tampering_fail(self):
        for name in (*self.resources, "adapters/common/forms.py", "mcs/views/local_chat/enroll.html",
                     "mcs/extract/llm/extract_llm_historical_contracts.json"):
            with self.subTest(name=name):
                path = self.root / name
                raw = path.read_bytes()
                path.unlink()
                with self.assertRaises(ValueError):
                    self.collect()
                if name in self.resources:
                    path.write_bytes(raw + b"changed")
                    with self.assertRaisesRegex(ValueError, "dictionary_digest"):
                        self.collect()
                path.write_bytes(raw)

    def test_both_migration_sets_must_exist_and_be_contiguous(self):
        path = self.root / "mcs/homecare/pharmacy/migrations/0001_init.sql"
        path.unlink()
        with self.assertRaisesRegex(ValueError, "missing_migrations"):
            self.collect()
        for name in ("0002_skipped.sql", "1_invalid.sql", "0001_bad-name.sql"):
            with self.subTest(name=name):
                wrong = path.with_name(name)
                wrong.write_text("select 1;")
                with self.assertRaisesRegex(ValueError, "invalid_migration"):
                    self.collect()
                wrong.unlink()
        for raw in (b"", b"\n  ", b"\xff"):
            path.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "invalid_migration"):
                self.collect()

    def test_a_module_without_tables_needs_no_migrations_folder_but_shipped_still_lists_it(self):
        self.write("mcs/homecare/homecare_shipped.py", 'SHIPPED = ("pharmacy", "clinic")\n')
        self.write("mcs/homecare/clinic/clinic_tables.py", "TABLES = {}\n")
        self.assertEqual(assets.shipped_modules(self.root), ("pharmacy", "clinic"))
        self.assertNotIn("mcs/homecare/clinic/migrations", assets.migration_locations(self.root))
        self.collect()
        for broken in ('TABLES = {"clinic_visits": 1}\n', "no declaration\n"):
            with self.subTest(broken=broken):
                self.write("mcs/homecare/clinic/clinic_tables.py", broken)
                self.assertIn("mcs/homecare/clinic/migrations", assets.migration_locations(self.root))
                with self.assertRaisesRegex(ValueError, "missing_or_linked"):
                    self.collect()
        (self.root / "mcs/homecare/clinic/clinic_tables.py").unlink()
        self.assertIn("mcs/homecare/clinic/migrations", assets.migration_locations(self.root))
        with self.assertRaisesRegex(ValueError, "missing_or_linked"):
            self.collect()


if __name__ == "__main__":
    unittest.main()
