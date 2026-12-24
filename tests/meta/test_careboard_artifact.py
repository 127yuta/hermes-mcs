"""Only synthetic static files are used to test the care-board artifact inspector."""
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/inspect_artifact.py"
spec = importlib.util.spec_from_file_location("inspect_artifact", SCRIPT)
inspector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspector)


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.site = self.root / "site"
        self.site.mkdir()
        for name in inspector.REQUIRED:
            (self.site / name).write_bytes(b"synthetic")
        self.raw = b"fictional-map" * 73
        (self.site / "kitakyushu.sqlite.gz").write_bytes(gzip.compress(self.raw))
        self.version = {"tag": "v1.5.1", "commit": "a" * 40,
                        "map": {"edition": "2026-10-20", "bytes": len(self.raw),
                                "digest": hashlib.sha256(self.raw).hexdigest()}}
        (self.site / "version.json").write_text(json.dumps(self.version), encoding="utf-8")
        self.office = {"map.json": json.dumps(self.version["map"]).encode(), "fictional.db": b"private-test-body",
                       "browser.py": b"x", "scenarios.py": b"y", "kitakyushu.tsv": b"z"}
        with zipfile.ZipFile(self.site / "office.zip", "w", compression=zipfile.ZIP_STORED) as archive:
            for name, data in self.office.items():
                archive.writestr(name, data)
        with zipfile.ZipFile(self.site / "python_stdlib.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("runtime.py", b"synthetic-runtime")

    def cli(self, output, expected=0):
        result = subprocess.run([sys.executable, "-IB", str(SCRIPT), str(self.site), "--output", str(output)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertNotIn(str(self.root), result.stdout + result.stderr)
        if expected != 2:
            text = output.read_text(encoding="utf-8")
            self.assertNotIn(str(self.root), text)
            self.assertNotIn("private-test-body", text)
            return json.loads(text)

    def test_complete_inventory_stays_outside_the_unchanged_site(self):
        (self.site / "extra").mkdir()
        (self.site / "extra/page.js").write_bytes(b"synthetic-script")

        def snapshot():
            return {p.relative_to(self.site).as_posix(): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}

        before = snapshot()
        report = self.cli(self.root / "report.json")
        self.assertEqual(snapshot(), before)
        self.assertEqual(report, inspector.inspect_artifact(self.site))
        self.assertTrue(report["valid"] and report["cloudflare"]["eligible"])
        self.assertEqual(report["tag"], self.version["tag"])
        self.assertEqual(report["commit"], self.version["commit"])
        self.assertEqual(report["unlisted_files"], ["extra/page.js"])
        self.assertEqual([row["path"] for row in report["files"]], sorted(before))
        self.assertEqual(report["total_bytes"], sum(map(len, before.values())))
        self.assertEqual(report["largest_file"], {"path": "office.zip", "bytes": len(before["office.zip"])})
        for row in report["files"]:
            data = before[row["path"]]
            self.assertEqual(row["bytes"], len(data))
            self.assertEqual(row["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(row["mime"], inspector.REQUIRED.get(row["path"], "text/javascript"))
        self.assertEqual(report["office"], {"compressed_bytes": len(before["office.zip"]),
                                            "expanded_bytes": sum(map(len, self.office.values())),
                                            "entries": len(self.office)})
        self.assertEqual(report["map"], {"edition": "2026-10-20",
                                         "compressed_bytes": len(before["kitakyushu.sqlite.gz"]),
                                         "expanded_bytes": len(self.raw), "sha256": self.version["map"]["digest"]})

    def test_map_comparison_requires_the_same_valid_edition_in_both_manifests(self):
        manifest = self.site / "version.json"
        for edition, problem in (("2026-02-29", "invalid:version.json"), ("2026-10-22", "map_manifest_mismatch")):
            with self.subTest(edition=edition):
                self.version["map"]["edition"] = edition
                manifest.write_text(json.dumps(self.version), encoding="utf-8")
                result = inspector.inspect_artifact(self.site)
                self.assertIn(problem, result["errors"])
                self.assertNotIn("edition", result["map"])

    def test_per_asset_boundaries_do_not_block_the_legacy_build(self):
        def resize(name, size):
            with (self.site / name).open("wb") as f:
                f.truncate(size)

        resize("workspace.css", 7 * 1024 * 1024)
        for size, state in [(20971519, "ok"), (20971520, "warning"), (20971521, "warning"),
                            (26214399, "warning"), (26214400, "warning"), (26214401, "too_large")]:
            with self.subTest(size=size):
                resize("workspace.js", size)
                report = self.cli(self.root / f"{size}.json")
                self.assertTrue(report["valid"])
                self.assertGreater(report["total_bytes"], 26214400)
                cloud = report["cloudflare"]
                self.assertEqual(cloud["limit_bytes"], 26214400)
                self.assertEqual(cloud["warning_bytes"], 20971520)
                self.assertEqual(cloud["eligible"], state != "too_large")
                self.assertEqual(cloud["oversized_files"], ["workspace.js"] if state == "too_large" else [])
                self.assertEqual(cloud["warning_files"], ["workspace.js"] if state == "warning" else [])
                asset = next(row for row in report["files"] if row["path"] == "workspace.js")
                self.assertEqual(asset["cloudflare"], state)

    def test_invalid_inputs_produce_a_report_and_fail(self):
        (self.site / "workspace.js").unlink()
        (self.site / "worker.js").write_bytes(b"")
        (self.site / "office.zip").write_bytes(b"broken zip")
        (self.site / "python_stdlib.zip").write_bytes(b"broken zip")
        (self.site / "kitakyushu.sqlite.gz").write_bytes(b"broken gzip")
        (self.site / "version.json").write_text(json.dumps({"tag": str(self.root), "commit": "a" * 40}))
        report = self.cli(self.root / "invalid.json", 1)
        self.assertFalse(report["valid"] or report["cloudflare"]["eligible"])
        self.assertCountEqual(report["errors"], ["missing:workspace.js", "empty:worker.js", "invalid:version.json",
                                                 "invalid:office.zip", "invalid:python_stdlib.zip",
                                                 "invalid:kitakyushu.sqlite.gz"])
        self.assertIsNone(report["tag"])

    def test_valid_zip_missing_the_synthetic_seed_and_truncated_map(self):
        with zipfile.ZipFile(self.site / "office.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in self.office.items():
                if name != "fictional.db":
                    archive.writestr(name, data)
        gz = self.site / "kitakyushu.sqlite.gz"
        gz.write_bytes(gz.read_bytes()[:-1])
        self.assertCountEqual(inspector.inspect_artifact(self.site)["errors"],
                              ["invalid:office.zip", "invalid:kitakyushu.sqlite.gz"])

    def test_zip_crc_is_verified_without_extracting(self):
        office = self.site / "office.zip"
        office.write_bytes(office.read_bytes().replace(b"private-test-body", b"changed-test-body"))
        self.assertIn("invalid:office.zip", inspector.inspect_artifact(self.site)["errors"])
        self.assertFalse((self.site / "fictional.db").exists())

    def test_map_is_checked_against_both_sources(self):
        (self.site / "kitakyushu.sqlite.gz").write_bytes(gzip.compress(b"0" * len(self.raw)))
        self.version["map"]["bytes"] += 1
        (self.site / "version.json").write_text(json.dumps(self.version), encoding="utf-8")
        report = inspector.inspect_artifact(self.site)
        self.assertCountEqual(report["errors"], ["map_manifest_mismatch", "map_content_mismatch"])

    def test_no_links_overwrites_or_reports_in_site(self):
        outside = self.root / "outside"
        outside.write_bytes(b"untouched")
        (self.site / "worker.js").unlink()
        (self.site / "worker.js").symlink_to(outside)
        alias = self.root / "alias"
        alias.symlink_to(self.site, target_is_directory=True)
        self.cli(outside, 2)
        self.cli(self.site / "bad.json", 2)
        self.cli(alias / "bad.json", 2)
        self.assertFalse((self.site / "bad.json").exists())
        self.assertEqual(outside.read_bytes(), b"untouched")
        report = self.cli(self.root / "invalid.json", 1)
        self.assertIn("not_regular:worker.js", report["errors"])
        self.assertNotIn("worker.js", {row["path"] for row in report["files"]})


if __name__ == "__main__":
    unittest.main()
