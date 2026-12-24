"""Exercise the Actions runner with a synthetic application, mock browser and isolated output."""
import importlib.util
import json
from pathlib import Path
import tempfile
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

    def fake(self, *args):
        self.calls.append(args)
        if "--output" in args and "--timings" in args:
            output = args[args.index("--output") + 1]
            timing = args[args.index("--timings") + 1]
            tag = args[args.index("--tag") + 1]
            commit = "a" * 40 if tag == "HEAD" else "b" * 40
            small = "--smoke-map" in args
            data = dict(status="success", tag=tag, commit=commit, generator_commit="a" * 40,
                        map_cache="synthetic" if small else "hit", map_input="unused",
                        seconds={"source_download": 2.5})
            if self.failure:
                data.update(status="failed", failed_phase="source_download", map_error=self.failure)
                timing.write_text(json.dumps(data))
                return 1, 2
            version = dict(tag=tag, commit=commit)
            if small:
                version["ci_only"] = "synthetic_roads"
            if self.bad:
                version.update(self.bad)
            output.mkdir()
            (output / "version.json").write_text(json.dumps(version))
            timing.write_text(json.dumps(data))
        return 0, 2

    def test_application_pr_starts_head_only_with_an_uncached_synthetic_map(self):
        result = runner.run("HEAD", "smoke", self.temp, candidate="a" * 40, command=self.fake)
        self.assertIsNone(result["failure"])
        self.assertEqual(result["map_cache"], "synthetic")
        self.assertIsNone(result["download_seconds"])
        self.assertEqual(len(self.calls), 3)
        self.assertIn("--smoke-map", self.calls[0])
        self.assertNotIn("--map-cache", self.calls[0])
        self.assertEqual(self.calls[1][2].name, "inspect_artifact.py")
        self.assertEqual(self.calls[2][1].name, "smoke.mjs")
        self.assertNotIn("--measure", self.calls[2])

    def test_real_map_uses_one_shared_cache_directory_and_no_http_for_map_edits(self):
        row = runner.run("HEAD", "map", self.temp, candidate="a" * 40, command=self.fake)
        self.assertIsNone(row["failure"])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0][-2:], ("--map-cache", self.temp / "careboard-maps"))
        self.assertNotIn("--smoke-map", self.calls[0])

    def test_generator_keeps_separate_head_and_stable_http_and_artifact_reports(self):
        for tag in ("HEAD", "v1.5.1"):
            self.assertIsNone(runner.run(tag, "generator", self.temp, candidate="a" * 40, command=self.fake)["failure"])
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(self.calls[0][-4:], self.calls[4][-4:])
        for name, start in (("head", 0), ("stable", 4)):
            self.assertEqual(self.calls[start + 1][-1].name, f"{name}-artifact.json")
            self.assertIn("--measure", self.calls[start + 3])
            self.assertEqual(self.calls[start + 3][-3].name, f"{name}-browser.json")
            self.assertTrue((self.temp / f"careboard-reports/{name}-chrome.json").is_file())

    def test_successful_build_of_a_different_generator_cannot_certify_the_planned_sha(self):
        for tag in ("HEAD", "v1.5.1"):
            row = runner.run(tag, "generator", self.temp, candidate="c" * 40, command=self.fake)
            self.assertEqual(row["failure"], "wrong_revision")
        self.assertEqual(len(self.calls), 2)

    def test_publication_never_uses_head_or_synthetic_roads(self):
        for tag, level in (("HEAD", "pages"), ("v1.2.0", "smoke"), ("main", "map"), ("v1.1.0-beta", "generator")):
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
        result = runner.run("HEAD", "map", self.temp, candidate="a" * 40, command=self.fake)
        self.assertEqual(result["failure"], self.failure)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.temp / "site-head").exists())

    def test_missing_application_reference_is_not_an_upstream_failure(self):
        def command(*args):
            code, elapsed = self.fake(*args)
            return (1 if "--timings" not in args else code), elapsed
        row = runner.run("HEAD", "smoke", self.temp, candidate="a" * 40, command=command)
        self.assertEqual(row["failure"], "inventory")
        self.assertEqual(len(self.calls), 2)

    def test_failed_smoke_retains_independent_http_evidence(self):
        def command(*args):
            code, elapsed = self.fake(*args)
            return (9 if args[0] == "node" and "--measure" not in args else code), elapsed
        result = runner.run("HEAD", "generator", self.temp, candidate="a" * 40, command=command)
        self.assertEqual(result["failure"], "smoke")
        report = json.loads((self.temp / "careboard-reports/head-chrome.json").read_text())
        self.assertEqual((report["smoke_exit"], report["http_exit"]), (9, 0))


if __name__ == "__main__":
    unittest.main()
