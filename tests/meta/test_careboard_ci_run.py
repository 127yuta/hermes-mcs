"""Exercise the Actions runner with a synthetic application, mock browser and isolated output."""
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/ci_run.py"
spec = importlib.util.spec_from_file_location("ci_run", SCRIPT)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class CheckVariantTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.calls = []
        self.failure = self.bad = None
        self.unclassified, self.varying = [], False
        self.failing = {}

    @staticmethod
    def name(call):
        words = ("cf", "node", "webkit", "/hermes-mcs/", "--measure", "--publishable")
        return " ".join([Path(call[2] if call[1] == "-IB" else call[1]).stem, *(w for w in words if w in call[2:])])

    @property
    def names(self):
        """The programs started, each with the options that tell its runs apart."""
        return [self.name(call) for call in self.calls]

    def fake(self, *args):
        self.calls.append(args)
        for word, code in self.failing.items():
            if word in self.name(args):
                return code, 2
        if "--tag" in args:
            output = args[args.index("--output") + 1]
            timing = args[args.index("--timings") + 1] if "--timings" in args else self.temp / "unused.json"
            tag = args[args.index("--tag") + 1]
            commit = "a" * 40 if tag == "HEAD" else "b" * 40
            small = "--smoke-map" in args
            data = dict(status="success", tag=tag, commit=commit, generator_commit="a" * 40,
                        map_cache="synthetic" if small else "hit", map_input="unused",
                        map_input_definition=None if small else {"region": "kyushu", "edition": "2026-12-01", "bytes": 5,
                                                                 "sha256": "d" * 64},
                        map_cache_key=None if small else "e" * 64,
                        map_workspace=None if small else "/runner/work/careboard-synthetic",
                        map_input_cache=None if small else "/runner/work/inputs",
                        map_network="not_applicable" if small else "not_needed",
                        seconds={"source_download": 2.5}, operations={"unclassified": self.unclassified})
            if self.failure:
                data.update(status="failed", failed_phase="source_download", map_error=self.failure,
                            map_network="unavailable" if self.failure == "source_unavailable" else "reachable")
                timing.write_text(json.dumps(data))
                return 1, 2
            version = dict(tag=tag, commit=commit, files={"index.html": "e" * 64}, manifest="assets/manifest/synthetic.json")
            if small:
                version["ci_only"] = "synthetic_roads"
            if self.bad:
                version.update(self.bad)
            output.mkdir()
            (output / "version.json").write_text(json.dumps(version))
            (output / "index.html").write_text(f"synthetic {len(self.calls) if self.varying else ''}")
            timing.write_text(json.dumps(data))
        return 0, 2

    def test_application_pr_starts_head_only_with_an_uncached_synthetic_map(self):
        result = runner.run("HEAD", "smoke", self.temp, candidate="a" * 40, command=self.fake)
        self.assertIsNone(result["failure"])
        self.assertEqual(result["map_cache"], "synthetic")
        self.assertIsNone(result["map_input_definition"])
        self.assertEqual(result["map_network"], "not_applicable")
        self.assertIsNone(result["download_seconds"])
        self.assertEqual(self.names, ["build", "inspect_artifact", "acceptance", "smoke"])
        self.assertIn("--smoke-map", self.calls[0])
        self.assertNotIn("--map-cache", self.calls[0])

    def test_real_map_uses_one_shared_cache_directory_and_no_http_for_map_edits(self):
        row = runner.run("HEAD", "map", self.temp, candidate="a" * 40, command=self.fake)
        self.assertIsNone(row["failure"])
        self.assertEqual(row["map_input_definition"]["edition"], "2026-12-01")
        self.assertEqual(row["map_cache_key"], "e" * 64)
        self.assertEqual((row["map_workspace"], row["map_input_cache"], row["map_network"]),
                         ("/runner/work/careboard-synthetic", "/runner/work/inputs", "not_needed"))
        self.assertEqual(self.names, ["build", "inspect_artifact", "acceptance", "smoke"])
        self.assertEqual(self.calls[0][self.calls[0].index("--map-cache") + 1], self.temp / "careboard-maps")
        self.assertNotIn("--smoke-map", self.calls[0])

    def test_generator_checks_both_servers_both_browsers_and_a_second_build_for_head_and_stable(self):
        for tag, name in (("HEAD", "head"), ("v1.5.1", "stable")):
            self.calls = []
            self.assertIsNone(runner.run(tag, "generator", self.temp, candidate="a" * 40, command=self.fake)["failure"])
            self.assertEqual(self.names[:3], ["build", "inspect_artifact", "acceptance"])
            self.assertCountEqual(self.names[3:-2], ["smoke", "http_check cf", "smoke cf", "http_check node /hermes-mcs/",
                                                     "smoke node /hermes-mcs/", "smoke webkit"])
            self.assertEqual(self.names[-2:], ["smoke --measure", "build"])
            report = json.loads((self.temp / f"careboard-reports/{name}-checks.json").read_text())["checks"]
            self.assertTrue(report["rebuild"]["identical"])

    def test_generator_overlaps_two_browsers_and_drains_them_before_measurement(self):
        pair = threading.Barrier(2, timeout=5)
        lock = threading.Lock()
        active, finished = set(), set()

        def check(*args):
            name = self.name(args)
            if not name.startswith("smoke") or name == "smoke --measure":
                if name == "smoke --measure":
                    self.assertEqual(finished, {"smoke", "smoke cf", "smoke node /hermes-mcs/", "smoke webkit"})
                return self.fake(*args)
            with lock:
                active.add(name)
                self.assertLessEqual(len(active), 2)
            pair.wait()
            with lock:
                active.remove(name)
                finished.add(name)
            return (9 if name == "smoke" else 1), 2

        result = runner.run("HEAD", "generator", self.temp, candidate="a" * 40, command=check)
        self.assertEqual(result["failure"], "smoke")
        report = json.loads((self.temp / "careboard-reports/head-checks.json").read_text())["checks"]
        self.assertEqual([report[name]["exit"] for name in ("smoke", "smoke_cf", "smoke_node", "smoke_webkit")],
                         [9, 1, 1, 1])
        self.assertTrue(report["rebuild"]["identical"])

    def test_a_build_that_cannot_be_repeated_is_a_failure(self):
        self.varying = True
        self.assertEqual(runner.run("HEAD", "generator", self.temp, candidate="a" * 40, command=self.fake)["failure"], "rebuild")

    def test_update_check_replaces_each_kind_of_file_once_without_a_regional_map(self):
        row = runner.run("HEAD", "update", self.temp, candidate="a" * 40, command=self.fake)
        self.assertIsNone(row["failure"])
        self.assertIn("--smoke-map", self.calls[0])
        self.assertEqual(self.names[2:], ["site_variant"] * 6 + ["update_check", "update_check webkit"])
        folders = [call[4] for call in self.calls[2:8]]
        self.assertEqual([folder.name for folder in folders], [call[-1] for call in self.calls[2:8]])
        self.assertEqual({folder.parent for folder in folders}, {self.calls[8][3], self.calls[9][3]})

    def test_unknown_operations_stop_head_but_only_warn_for_a_release(self):
        self.unclassified = ["POST api/new"]
        row = runner.run("HEAD", "smoke", self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual((row["failure"], row["unclassified"]), ("unclassified_operations", ["POST api/new"]))
        row = runner.run("v1.5.1", "pages", self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual((row["failure"], row["unclassified"]), (None, ["POST api/new"]))

    def test_publication_refuses_test_sites_and_names_the_exact_files(self):
        row = runner.run("v1.5.1", "pages", self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual(self.names, ["build", "inspect_artifact --publishable", "acceptance", "smoke", "http_check cf"])
        version = json.loads((self.temp / "site-stable/version.json").read_text())
        self.assertEqual(row["digest"], runner.site_layout.site_digest(version))

    def test_successful_build_of_a_different_generator_cannot_certify_the_planned_sha(self):
        for tag in ("HEAD", "v1.5.1"):
            row = runner.run(tag, "generator", self.temp, candidate="c" * 40, command=self.fake)
            self.assertEqual(row["failure"], "wrong_revision")
        self.assertEqual(len(self.calls), 2)

    def test_publication_never_uses_head_or_synthetic_roads(self):
        for tag, level in (("HEAD", "pages"), ("v1.2.0", "smoke"), ("main", "map"), ("v1.1.0-beta", "generator"),
                           ("v1.5.1", "update")):
            with self.assertRaises(ValueError):
                runner.run(tag, level, self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual(self.calls, [])
        self.bad = {"ci_only": "synthetic_roads"}
        self.assertEqual(runner.run("v1.5.1", "pages", self.temp, candidate="a" * 40, command=self.fake)["failure"], "wrong_revision")
        self.assertEqual(len(self.calls), 1)

    def test_upstream_failure_is_not_a_browser_or_code_failure(self):
        self.assertEqual(runner.transfer(dict(map_input="download", pbf_bytes=None)), "download size unknown")
        self.assertEqual(runner.transfer(dict(map_input="hit", pbf_bytes=None)), "no download")
        self.assertEqual(runner.transfer(dict(map_input="download", pbf_bytes=12, download_seconds=2.5)),
                         "download 12 bytes in 2.50 s")
        self.failure = "source_unavailable"
        for tag, variant in (("HEAD", "head"), ("v1.5.1", "stable")):
            self.calls = []
            result = runner.run(tag, "generator", self.temp, candidate="a" * 40, command=self.fake)
            self.assertEqual((result["failure"], result["failed_phase"], result["map_error"]),
                             (self.failure, "source_download", self.failure))
            self.assertEqual(result["map_network"], "unavailable")
            self.assertEqual(len(self.calls), 1)
            self.assertFalse((self.temp / f"site-{variant}").exists())

    def test_missing_application_reference_is_not_an_upstream_failure(self):
        self.failing = {"inspect_artifact": 1}
        row = runner.run("HEAD", "smoke", self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual(row["failure"], "inventory")
        self.assertEqual(len(self.calls), 2)

    def test_the_first_failure_names_the_problem_and_keeps_the_other_evidence(self):
        self.failing = {"acceptance": 9, "smoke webkit": 1}
        result = runner.run("HEAD", "generator", self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual(result["failure"], "acceptance")
        report = json.loads((self.temp / "careboard-reports/head-checks.json").read_text())["checks"]
        self.assertEqual([report[name]["exit"] for name in ("acceptance", "smoke", "smoke_webkit", "measure")], [9, 0, 1, 0])


if __name__ == "__main__":
    unittest.main()
