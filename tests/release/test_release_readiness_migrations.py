"""固定した二つの合成 Git ツリーだけで、台帳更新資料の整合性と拒否条件を確認する。"""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/development"))
try:
    import release_readiness_migrations as migrations
finally:
    sys.path.pop(0)


OLD, NEW = "a" * 40, "b" * 40
SCHEMA = "tests/fixtures/schema_upgrade/"
ORIGINS = SCHEMA + "origins.json"
PATHS = SCHEMA + "update-paths.json"
HOME = "tests/fixtures/homecare_released_migrations.json"
HOME_TEST = "tests/homecare/test_homecare_schema_contract.py"
PATH_TEST = "tests/ops/test_supported_update_paths.py"
CORE = "mcs/homecare/core/migrations/"
LEDGER = "mcs/core/ledger.py"
DEP = "mcs/core/ledger_schema.py"


def encoded(data):
    return json.dumps(data).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


DECL = "mcs/homecare/homecare_shipped.py"


def shipped_decl(modules):
    return ("SHIPPED = (" + "".join(f'"{name}", ' for name in modules) + ")\n").encode()


def migration_files(counts):
    return {f"mcs/homecare/{module}/migrations/{n:04d}_change.sql": f"SELECT {n};\n".encode()
            for module, count in counts.items() for n in range(1, count + 1)}


def homecare(release, counts):
    modules = {module: {} for module in counts}
    for path, content in migration_files(counts).items():
        modules[path.split("/")[2]][Path(path).name] = sha(content)
    return encoded({"release": release, "modules": modules})


def snapshot(candidate, occupation=("pharmacy",)):
    counts = dict.fromkeys(("core", *occupation), 0)
    counts.update({"core": 3 if candidate else 2,
                   **{name: (2 if candidate else 1) for name in occupation}})
    files = migration_files(counts)
    files[DECL] = shipped_decl(occupation)
    for name in ("mcs/ops/mcs_update.py", "mcs_standalone/__main__.py", "mcs/core/mcs_runtime.py"):
        files[name] = b"raise AssertionError('historical code ran')\n"
    files[LEDGER] = b"SCHEMA_VERSION = 13\nraise AssertionError('historical ledger ran')\n"
    files[DEP] = b"raise AssertionError('historical schema ran')\n"
    origins = {"format": 1, "synthetic": True, "releases": [], "pre_release_shapes": []}
    paths = {"format": 1, "synthetic": True, "origins": "origins.json", "current_paths": [],
             "source_features": [], "historical_paths": [{"source": "v1.5.0"}],
             "target": {"version": "v1.5.3" if candidate else "v1.5.2", "schema": "ledger.SCHEMA_VERSION"}}
    counts = {}
    for index in range(1, 3 if candidate else 2):
        tag = f"v1.5.{index}"
        commit = OLD if index == 2 else "c" * 40
        shape = f"shape-{index}.sql"
        ddl = (f"-- Audit-only schema from the exact {tag} tag {commit} on an empty in-memory DB.\n"
               f"CREATE TABLE synthetic_{index}(id INTEGER);\nPRAGMA user_version = 13;\n").encode()
        files[SCHEMA + shape] = ddl
        origins["releases"].append({
            "release": tag, "commit": commit, "schema_version": 13, "fixture": shape,
            "fixture_sha256": sha(ddl), "source": LEDGER, "source_sha256": sha(files[LEDGER]),
            "dependencies": [{"source": DEP, "source_sha256": sha(files[DEP])}], "update_route": "automatic"})
        paths["source_features"].append({"release": tag, "updater": True, "standalone": True})
        paths["current_paths"].extend([
            {"source": tag, "runtime": "hermes", "entry": "target_bootstrap", "external_plan": None},
            {"source": tag, "runtime": "standalone", "entry": "host", "external_plan": "standalone_external_apply"},
        ])
        counts[tag] = {"core": index, **{name: 1 for name in occupation}}
        files[HOME] = homecare(tag, counts[tag])
    files[ORIGINS], files[PATHS] = encoded(origins), encoded(paths)
    files[HOME_TEST] = (f"RELEASED_COUNTS = {counts!r}\n"
                        "@pytest.mark.parametrize('release', RELEASED_COUNTS)\n"
                        "def test_a_released_ledger_upgrades_to_the_fresh_schema_or_not_at_all(release):\n"
                        "    assert RELEASED_COUNTS[release]['core'] > 0\n").encode()
    files[PATH_TEST] = b"""
def test_manifest_preserves_exact_historical_26_and_supported_sources():
    assert MANIFEST["target"]["version"] == "v1.5.3"
    assert RELEASES[-1]["release"] == "v1.5.2"
    assert RELEASES[-1]["schema_version"] == 13
    assert RELEASES[-1]["fixture"] == "shape-2.sql"
    expected_sources = {"v1.5.1", "v1.5.2"}
    assert {origin["release"] for origin in RELEASES} == expected_sources
"""
    for path, name in (
        ("tests/core/test_supported_schema_upgrade.py", "test_the_latest_release_upgrades_to_the_fresh_ledger_schema"),
        ("tests/ops/test_release_origin_tick.py", "test_origin_migration_tick_extract_snapshot_view"),
        ("tests/homecare/test_released_migrations.py", "test_released_migration_files_are_unchanged"),
    ):
        files[path] = f"def {name}():\n    assert len(RELEASES) > 0\n".encode()
    return files


class MigrationCheckTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path("synthetic")
        self.old = snapshot(False)
        self.new = snapshot(True)

        def contents(repo, sha):
            self.assertEqual(repo, self.repo)
            return {OLD: self.old, NEW: self.new}[sha]

        def tree(repo, commit):
            return {key: ("100644", sha(raw)[:40], len(raw)) for key, raw in contents(repo, commit).items()}

        def blobs(repo, commit, paths):
            files = contents(repo, commit)
            try:
                return {path: files[path] for path in paths}
            except KeyError:
                raise ValueError("private diagnostic") from None

        self.enterContext(patch.object(migrations.git, "tree", tree))
        self.enterContext(patch.object(migrations.git, "blobs", blobs))

    def check(self, *, previous=OLD, version="1.5.3"):
        return migrations.check_migrations(self.repo, "v1.5.2", previous, version, NEW)

    def rejected(self, blocker):
        report = self.check()
        self.assertFalse(report["ok"])
        self.assertIn(blocker, report["blockers"])
        self.assertNotIn("private", json.dumps(report))
        for code in report["blockers"]:
            self.assertRegex(code, "^[a-z_]+$")

    def test_fixed_commits_use_released_counts_and_allow_append_only_migrations(self):
        self.assertEqual(self.check(), {"ok": True, "blockers": [],
                                        "released_counts": {"core": 2, "pharmacy": 1},
                                        "candidate_counts": {"core": 3, "pharmacy": 2}})
        self.assertFalse(self.check(previous="HEAD")["ok"])
        self.assertFalse(self.check(version="1.5.2")["ok"])

    def test_origin_record_binds_previous_commit_schema_sources_and_dependencies(self):
        for key, value in (("commit", NEW), ("schema_version", 12), ("source_sha256", "0"*64),
                           ("dependencies", []), ("dependencies", [{"source": DEP, "source_sha256": "0"*64}])):
            with self.subTest(key=key):
                origins = json.loads(snapshot(True)[ORIGINS])
                origins["releases"][-1][key] = value
                self.new[ORIGINS] = encoded(origins)
                self.rejected("migration_origins_invalid")
        self.new[ORIGINS] = snapshot(True)[ORIGINS]
        for files in (self.old, self.new):
            old_dep = files.pop(DEP)
            self.rejected("migration_origins_invalid")
            files[DEP] = old_dep

    def test_unchanged_ddl_inputs_allow_sharing_but_changed_sources_need_verification(self):
        origins = json.loads(self.new[ORIGINS])
        latest = origins["releases"][-1]
        latest.update(fixture="shape-1.sql", fixture_sha256=sha(self.old[SCHEMA + "shape-1.sql"]))
        self.new[ORIGINS] = encoded(origins)
        self.new[PATH_TEST] = self.new[PATH_TEST].replace(b"shape-2", b"shape-1")
        del self.new[SCHEMA + "shape-2.sql"]
        self.assertTrue(self.check()["ok"])
        self.old[DEP] = b"# changed schema source"
        latest["dependencies"][0]["source_sha256"] = sha(self.old[DEP])
        self.new[ORIGINS] = encoded(origins)
        self.rejected("migration_ddl_recheck_required")
        raw = self.old[SCHEMA + "shape-1.sql"]
        ddl = (raw.partition(b"\n")[2] if raw.startswith(b"--") else raw).strip()
        observed = {"release_sha": OLD, "candidate_sha": NEW, "ddl_sha256": sha(ddl),
                    "result": "passed", "run_id": 73, "attempt": 2}

        def verify(**updates):
            return migrations.check_migrations(self.repo, "v1.5.2", OLD, "1.5.3", NEW,
                                               extraction=observed | updates)

        self.assertTrue(verify()["ok"])
        self.assertEqual(verify()["ddl_extraction"]["run_id"], 73)
        for attr, value in (("release_sha", NEW), ("candidate_sha", OLD), ("ddl_sha256", "0"*64),
                            ("result", "failed"), ("attempt", False), ("run_id", 0)):
            self.assertFalse(verify(**{attr: value})["ok"])

    def test_schema_history_hashes_and_synthetic_fixture_are_preserved(self):
        for name in ("shape-1.sql", "shape-2.sql"):
            with self.subTest(name=name):
                self.new = snapshot(True)
                self.new[SCHEMA + name] += b"-- private diagnostic"
                self.rejected("migration_fixture_invalid")
        self.new = snapshot(True)
        origins = json.loads(self.new[ORIGINS])
        origins["releases"][0]["commit"] = NEW
        self.new[ORIGINS] = encoded(origins)
        self.rejected("migration_origins_invalid")

    def test_paths_reject_old_target_missing_runtime_and_deleted_history(self):
        for field in ("target", "current_paths", "source_features", "historical_paths"):
            with self.subTest(field=field):
                paths = json.loads(snapshot(True)[PATHS])
                if field == "target":
                    paths[field]["version"] = "v1.5.2"
                else:
                    paths[field].pop()
                self.new[PATHS] = encoded(paths)
                self.rejected("migration_paths_invalid")

    def test_old_or_missing_test_acceptance_cannot_be_satisfied_by_comments(self):
        for value in (b"v1.5.3", b"v1.5.2", b"shape-2.sql", b"v1.5.1"):
            with self.subTest(value=value):
                self.new[PATH_TEST] = snapshot(True)[PATH_TEST].replace(value, b"stale") + b"# " + value
                self.rejected("migration_tests_invalid")
        self.new = snapshot(True)
        del self.new["tests/ops/test_release_origin_tick.py"]
        self.rejected("migration_tests_invalid")

    def test_nonliteral_or_duplicated_counts_cannot_shadow_a_fixed_value(self):
        contract = self.new[HOME_TEST]
        for value in (b"count()", b"2, 'core': 2", b"True"):
            with self.subTest(value=value):
                self.new[HOME_TEST] = contract.replace(b"'core': 2", b"'core': " + value)
                self.rejected("migration_homecare_history_invalid")
        self.new[HOME_TEST] = contract.replace(b" = {", b" = {'v1.5.3': {'core': 2, 'pharmacy': 1}, ")
        self.rejected("migration_homecare_history_invalid")

    def test_homecare_rejects_stale_manifest_changed_files_missing_numbers_and_bad_counts(self):
        for path, raw, blocker in (
            (HOME, self.old[HOME], "migration_homecare_history_invalid"),
            (HOME, homecare("v1.5.2", {"core": 1, "pharmacy": 1}), "migration_homecare_history_invalid"),
            (HOME, homecare("v1.5.2", {"core": 3, "pharmacy": 2}), "migration_homecare_history_invalid"),
            (CORE + "0001_change.sql", b"SELECT 4;", "migration_homecare_history_invalid"),
            (CORE + "0002_change.sql", None, "migration_candidate_files_invalid"),
            (CORE + "0003_extra.sql", b"SELECT 1;", "migration_candidate_files_invalid"),
            (HOME_TEST, self.old[HOME_TEST], "migration_homecare_history_invalid"),
            (HOME_TEST, self.new[HOME_TEST].replace(b"'core': 2", b"'core': 3"), "migration_homecare_history_invalid"),
            (HOME_TEST, self.new[HOME_TEST].replace(b"'core': 1", b"'core': 2"), "migration_homecare_history_invalid"),
        ):
            with self.subTest(path=path):
                self.new = snapshot(True)
                if raw is None:
                    del self.new[path]
                else:
                    self.new[path] = raw
                self.rejected(blocker)

    def test_a_third_occupation_is_added_without_editing_the_checker(self):
        """2種の版から3種の版へ: 新規の職種は比較なしで数え、継続の2種は従来どおり伸びるだけ。"""
        # 前版の記録・件数表は薬局だけのまま、候補の宣言と移行ファイルにだけ clinic が現れる。
        self.new["mcs/homecare/clinic/migrations/0001_change.sql"] = b"SELECT 1;\n"
        self.new["mcs/homecare/clinic/migrations/0002_change.sql"] = b"SELECT 2;\n"
        self.new[DECL] = shipped_decl(("pharmacy", "clinic"))
        report = self.check()
        self.assertEqual(report, {"ok": True, "blockers": [],
                                  "released_counts": {"core": 2, "pharmacy": 1},
                                  "candidate_counts": {"core": 3, "pharmacy": 2, "clinic": 2}})

    def test_clinic_alone_from_the_start_never_assumes_pharmacy(self):
        """薬局を持たない系譜: 初回から clinic だけを同梱する2版どうしも固定の期待値なしで照合できる。"""
        self.old = snapshot(False, occupation=("clinic",))
        self.new = snapshot(True, occupation=("clinic",))
        report = self.check()
        self.assertTrue(report["ok"])
        self.assertEqual(report["released_counts"], {"core": 2, "clinic": 1})

    def test_a_disabled_occupation_stays_in_the_history_but_leaves_the_candidate(self):
        """無効化: 前版の記録と件数表は職種を残したまま、候補の同梱集合と移行ファイルからだけ外れる。"""
        self.old = snapshot(False, occupation=("pharmacy", "clinic"))
        self.new = snapshot(True, occupation=("pharmacy", "clinic"))
        # 前版は pharmacy+clinic、候補は clinic を外す。宣言とファイルの両方を消さない限り拒否される。
        for path in list(self.new):
            if "/clinic/" in path:
                del self.new[path]
        self.new[DECL] = shipped_decl(("pharmacy",))
        report = self.check()
        self.assertTrue(report["ok"], report)
        self.assertNotIn("clinic", report["candidate_counts"])
        self.assertEqual(report["released_counts"], {"core": 2, "pharmacy": 1, "clinic": 1})

    def test_rechecking_the_same_version_is_repeatable(self):
        first = self.check()
        self.assertEqual(first, self.check())
        self.assertTrue(first["ok"])

    def test_sql_files_without_a_declaration_are_never_adopted(self):
        """宣言外SQL: ファイルを足すだけでは職種は増えず、未登録のまま拒否する。"""
        self.new["mcs/homecare/clinic/migrations/0001_change.sql"] = b"SELECT 1;\n"
        self.rejected("migration_candidate_files_invalid")
        # 宣言に足してもファイルを欠けば同じく拒否する。
        self.new = snapshot(True)
        self.new[DECL] = shipped_decl(("pharmacy", "clinic"))
        self.rejected("migration_candidate_files_invalid")

    def test_counts_may_not_exceed_the_released_files_or_reach_the_future(self):
        contract = self.new[HOME_TEST]
        self.new[HOME_TEST] = contract.replace(b"'pharmacy': 1}", b"'pharmacy': 2}", 1)
        self.rejected("migration_homecare_history_invalid")
        self.new = snapshot(True)
        contract = self.new[HOME_TEST]
        self.new[HOME_TEST] = contract.replace(b"= {'v1.5.1'", b"= {'v1.9.9': {'core': 1, 'pharmacy': 1}, 'v1.5.1'", 1)
        self.rejected("migration_homecare_history_invalid")

    def test_rows_may_not_shrink_or_reorder_the_history(self):
        """件数は版が進むほど増えるだけで、過去の行の職種を減らしたり並べ替えたりできない。"""
        contract = self.new[HOME_TEST]
        self.new[HOME_TEST] = contract.replace(b"'core': 1, 'pharmacy': 1", b"'core': 2, 'pharmacy': 1", 1)
        self.rejected("migration_homecare_history_invalid")
        self.new = snapshot(True)
        contract = self.new[HOME_TEST]
        self.new[HOME_TEST] = contract.replace(b"'core': 1, 'pharmacy': 1", b"'core': 1", 1)
        self.rejected("migration_homecare_history_invalid")
