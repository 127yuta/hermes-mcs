"""Only synthetic static files are used to test the care-board artifact inspector."""
from contextlib import closing
import gzip
import hashlib
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/inspect_artifact.py"
spec = importlib.util.spec_from_file_location("inspect_artifact", SCRIPT)
inspector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspector)
fixture_spec = importlib.util.spec_from_file_location("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixture)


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
                        "map": {"edition": "2026-10-20", "center": [130.8, 33.8], "radius": 25,
                                "lines": 12, "arcs": 24, "bytes": len(self.raw),
                                "digest": hashlib.sha256(self.raw).hexdigest()}}
        (self.site / "version.json").write_text(json.dumps(self.version), encoding="utf-8")
        snapshot = self.root / "fixture/public/ledger-snapshot.db"
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(fixture.published_fixture())
        from scripts.development.careboard_demo.synthetic_seed import seed_bytes
        self.office = {"map.json": json.dumps(self.version["map"]).encode(), "fictional.db": seed_bytes(snapshot),
                       "browser.py": b"# private-test-body", "scenarios.py": b"y", "kitakyushu.tsv": b"z"}
        with zipfile.ZipFile(self.site / "office.zip", "w", compression=zipfile.ZIP_STORED) as archive:
            for name, data in self.office.items():
                archive.writestr(name, data)
        with zipfile.ZipFile(self.site / "python_stdlib.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("runtime.py", b"synthetic-runtime")

    def cli(self, output, expected=0, *options):
        result = subprocess.run([sys.executable, "-IB", str(SCRIPT), str(self.site), "--output", str(output), *options],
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
        report = self.cli(self.root / "report.json", 1)
        self.assertEqual(snapshot(), before)
        self.assertEqual(report, inspector.inspect_artifact(self.site))
        self.assertFalse(report["valid"] or report["cloudflare"]["eligible"])
        self.assertEqual(report["errors"], ["unapproved:extra/page.js"])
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

    def declare_public_assets(self):
        contract = inspector.bundle_contract
        (self.site / "version.json").unlink()
        (self.site / "index.html").write_text('<link rel="stylesheet" href="workspace.css">'
                                              '<script defer src="workspace.js"></script>')
        (self.site / "workspace.js").write_text('img.src = "mcs-reactions.png";')
        (self.site / "workspace.css").write_text('@import "parts/print.css";')
        (self.site / "parts").mkdir()
        (self.site / "parts/print.css").write_text('body {background: url(icon.webp)}')
        (self.site / "parts/icon.webp").write_bytes(b"fixture")
        ui = {"workspace.js": "text/javascript", "workspace.css": "text/css", "mcs-reactions.png": "image/png",
              "parts/print.css": "text/css", "parts/icon.webp": "image/webp"}
        with zipfile.ZipFile(self.site / "office.zip") as archive:
            members = contract.office_members(archive)
        self.version["bundle"] = contract.describe(self.site, ui, members)
        (self.site / "version.json").write_text(json.dumps(self.version))

    def test_declared_public_ui_and_exact_archive_members_are_verified_again(self):
        self.declare_public_assets()
        result = self.cli(self.root / "valid.json", 0, "--require-cloudflare")
        self.assertTrue(result["valid"] and result["cloudflare"]["eligible"])
        self.assertEqual(result["unlisted_files"], [])
        self.assertEqual(result["office_members"], {name: hashlib.sha256(data).hexdigest() for name, data in self.office.items()})
        self.assertIn(("parts/icon.webp", "image/webp"), [(row["path"], row["mime"]) for row in result["files"]])
        (self.site / "parts/icon.webp").write_bytes(b"new")
        self.assertIn("bundle_content_mismatch", inspector.inspect_artifact(self.site)["errors"])
        (self.site / "parts/print.css").write_text("body {}")
        self.assertIn("invalid:ui_references", inspector.inspect_artifact(self.site)["errors"])
        (self.site / "parts/icon.webp").unlink()
        self.assertIn("missing:parts/icon.webp", inspector.inspect_artifact(self.site)["errors"])

    def test_invalid_declarations_and_a_second_database_block_shipping(self):
        self.declare_public_assets()
        manifest = self.site / "version.json"
        for name, mime in (("worker.js", "text/javascript"), ("workspace.js", "text/plain"),
                           ("../page.css", "text/css"), ("enroll.js", "text/javascript"),
                           ("workspace.css/extra.js", "text/javascript"), ("Parts/ICON.webp", "image/webp")):
            with self.subTest(name=name):
                bundle = self.version["bundle"]
                manifest.write_text(json.dumps({**self.version, "bundle": {**bundle, "ui": {**bundle["ui"], name: mime}}}))
                self.assertIn("invalid:bundle", inspector.inspect_artifact(self.site)["errors"])
        manifest.write_text(json.dumps(self.version))
        (self.site / "fictional.db").write_bytes(self.office["fictional.db"])
        self.assertIn("unapproved:fictional.db", inspector.inspect_artifact(self.site)["errors"])

    def test_hidden_files_links_databases_and_nested_containers_cannot_join_the_application(self):
        path = self.site / "office.zip"
        previous = path.read_bytes()
        link = zipfile.ZipInfo("mcs/core/linked.py")
        link.external_attr = 0o120777 << 16
        nested = BytesIO()
        with zipfile.ZipFile(nested, "w") as inner:
            inner.writestr("config.json", b"private-test-body")
        for name in (".env", "config.json", "logs/worker.log", "mcs/private.db", "workspace.js.map",
                     "mcs/core/../note.py", "debug.zip", "BROWSER.py", link, "mcs/core/new.py"):
            with self.subTest(name=str(name)):
                path.write_bytes(previous)
                with zipfile.ZipFile(path, "a") as archive:
                    archive.writestr(name, nested.getvalue() if name == "mcs/core/new.py" else b"private-test-body")
                report = inspector.inspect_artifact(self.site)
                self.assertFalse(report["cloudflare"]["eligible"])
                self.assertIn("invalid:office.zip", report["errors"])
                self.assertNotIn("private-test-body", json.dumps(report))
                self.assertNotIn("fictional.db", report["office_members"])

    def test_standard_library_rejects_private_files_and_nested_containers(self):
        path = self.site / "python_stdlib.zip"
        previous = path.read_bytes()
        for name, data in (("site-packages/.env", b"synthetic"), ("extra.db", b"synthetic"),
                           ("app/extra.py", previous), ("test.py", gzip.compress(b"inner"))):
            with self.subTest(name=name):
                path.write_bytes(previous)
                with zipfile.ZipFile(path, "a") as archive:
                    archive.writestr(name, data)
                self.assertIn("invalid:python_stdlib.zip", inspector.inspect_artifact(self.site)["errors"])

    def test_legacy_fixture_is_inspectable_but_never_a_newly_frozen_seed(self):
        from scripts.development.careboard_demo.synthetic_seed import verify_public_seed
        raw = fixture.published_fixture()
        verify_public_seed(raw, legacy=True)
        with self.assertRaisesRegex(ValueError, "invalid_seed_generation"):
            verify_public_seed(raw, legacy=False)
        self.office["fictional.db"] = raw
        self.update_map(self.version["map"])
        self.assertTrue(inspector.inspect_artifact(self.site)["valid"])

    def test_recomputing_an_identity_does_not_authorize_other_records_or_metadata(self):
        from scripts.development.careboard_demo.synthetic_seed import seed_bytes
        snapshot = self.root / "fixture/public/ledger-snapshot.db"
        for table, column in (("messages", "sender_name"), ("messages", "body_text"), ("messages", "body_html"),
                              ("artifacts", "meta"), ("message_revisions", "body_state")):
            with self.subTest(table=table, column=column), closing(sqlite3.connect(":memory:")) as db:
                db.deserialize(fixture.published_fixture())
                with db:
                    db.execute(f"UPDATE {table} SET {column}='合成の差し替え' WHERE message_id IN (1,7)")
                snapshot.write_bytes(db.serialize())
                self.office["fictional.db"] = seed_bytes(snapshot)
                self.update_map(self.version["map"])
                self.assertIn("invalid:office.zip", inspector.inspect_artifact(self.site)["errors"])

    def test_order_working_directory_and_date_do_not_change_the_archive_or_a_data_identity(self):
        contract = inspector.bundle_contract
        first, second = self.root / "app1", self.root / "another" / "app2"
        second.parent.mkdir()
        first_members = contract.write_office(first, self.office)
        with patch("time.time", return_value=1798460400):
            other_members = contract.write_office(second, dict(reversed(self.office.items())))
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(first_members, other_members)
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(archive.namelist(), sorted(self.office))
            for item in archive.infolist():
                self.assertEqual(item.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(item.external_attr >> 16, 0o100644)
        before = {"index.html": "label-1", "version.json": "release-1", "workspace.js": "ui"}
        after = {**before, "index.html": "label-2", "version.json": "release-2"}
        ui = {"workspace.js": "text/javascript"}
        groups = contract.fingerprints(before, first_members, ui)
        self.assertEqual(set(groups), {"application", "seed", "map", "map_metadata", "runtime", "shell"})

        def diff(other):
            return {key for key in groups if other[key] != groups[key]}

        self.assertEqual(diff(contract.fingerprints(after, first_members, ui)), {"shell"})
        for name, group in (("mcs/homecare/core/migrations/0001_first.sql", "application"),
                            ("resources/rx-usage/usage.tsv", "application"), ("map.json", "map_metadata"),
                            ("fictional.db", "seed"), ("tzdata/zoneinfo/Asia/Tokyo", "runtime")):
            changed = {**first_members, name: "changed"}
            self.assertEqual(diff(contract.fingerprints(before, changed, ui)), {group})
        self.assertEqual(diff(contract.fingerprints({**before, contract.ROAD: "new"}, first_members, ui)), {"map"})

    def test_map_comparison_requires_the_same_valid_edition_in_both_manifests(self):
        manifest = self.site / "version.json"
        for edition, problem in (("2026-02-29", "invalid:version.json"), ("2026-10-22", "map_manifest_mismatch")):
            with self.subTest(edition=edition):
                self.version["map"]["edition"] = edition
                manifest.write_text(json.dumps(self.version), encoding="utf-8")
                result = inspector.inspect_artifact(self.site)
                self.assertIn(problem, result["errors"])
                self.assertNotIn("edition", result["map"])
                self.assertIsNone(result["cloudflare"]["map_format"])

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

    def test_cloudflare_gate_keeps_every_oversized_asset_out_of_the_new_delivery(self):
        mib = 1024 * 1024
        extra = self.site / "extra"
        extra.mkdir()
        for path in (extra / "another.wasm", self.site / "pyodide.asm.wasm"):
            with path.open("wb") as stream:
                stream.truncate(25 * mib + 1)
        block = bytes(mib)
        for name in ("python_stdlib.zip", "office.zip"):
            with zipfile.ZipFile(self.site / name, "a") as archive, archive.open("padding", "w") as stream:
                for _ in range(25):
                    stream.write(block)
        report = self.cli(self.root / "legacy.json", 1)
        strict = self.cli(self.root / "cf.json", 1, "--require-cloudflare")
        self.assertEqual(report, strict)
        self.assertFalse(report["valid"])
        self.assertCountEqual(report["errors"], [
            "invalid:office.zip", "invalid:python_stdlib.zip", "unapproved:extra/another.wasm"])
        self.assertFalse(report["cloudflare"]["eligible"])
        self.assertFalse(report["cloudflare"]["map_split_required"])
        self.assertEqual(report["cloudflare"]["oversized_files"], [
            "extra/another.wasm", "office.zip", "pyodide.asm.wasm", "python_stdlib.zip"])

    def update_map(self, region):
        self.version["map"] = region
        (self.site / "version.json").write_text(json.dumps(self.version), encoding="utf-8")
        self.office["map.json"] = json.dumps(region).encode()
        with zipfile.ZipFile(self.site / "office.zip", "w") as archive:
            for name, data in self.office.items():
                archive.writestr(name, data)

    def test_expanded_map_can_exceed_25_mib_only_the_compressed_file_needs_to_fit(self):
        path = self.site / inspector.MAP_FILE
        block = bytes(1024 * 1024)
        for level in (6, 0):
            digest = hashlib.sha256()
            with gzip.open(path, "wb", compresslevel=level) as stream:
                for _ in range(26):
                    digest.update(block)
                    stream.write(block)
            self.update_map({**self.version["map"], "bytes": 26 * len(block), "digest": digest.hexdigest()})
            report = self.cli(self.root / f"map-{level}.json", int(level == 0), "--require-cloudflare")
            self.assertTrue(report["valid"])
            self.assertEqual(report["cloudflare"]["map_format"], "gzip")
            self.assertEqual(report["cloudflare"]["eligible"], level != 0)
            self.assertEqual(report["cloudflare"]["map_split_required"], level == 0)
            self.assertEqual(report["cloudflare"]["oversized_files"], [inspector.MAP_FILE] if not level else [])

    def test_registration_requires_complete_metadata_even_when_both_copies_agree(self):
        data = (self.site / inspector.MAP_FILE).read_bytes()
        base = self.version["map"]
        formats = (base, {**base, "format": "gzip", "compressed_bytes": len(data),
                          "compressed_sha256": hashlib.sha256(data).hexdigest()})
        for region in formats:
            for field in base:
                with self.subTest(missing=field, layout=region.get("format")):
                    self.update_map({k: v for k, v in region.items() if k != field})
                    self.assertFalse(inspector.inspect_artifact(self.site)["cloudflare"]["eligible"])
        for field, value in (("center", [33.8]), ("center", ["", 33]), ("center", [130, 91]),
                             ("radius", None), ("lines", False), ("arcs", 0), ("arcs", 1.5)):
            with self.subTest(field=field, value=value):
                self.update_map({**base, field: value})
                self.assertFalse(inspector.inspect_artifact(self.site)["cloudflare"]["eligible"])

    def test_single_map_manifest_and_transport_must_match(self):
        path = self.site / inspector.MAP_FILE
        data = path.read_bytes()
        region = {**self.version["map"], "format": "gzip", "compressed_bytes": len(data),
                  "compressed_sha256": hashlib.sha256(data).hexdigest()}
        self.update_map(region)
        self.assertTrue(self.cli(self.root / "ok.json", 0, "--require-cloudflare")["cloudflare"]["eligible"])
        for change in ({"format": "parts"}, {"format": None}, {"parts": []}, {"bytes": 1},
                       {"compressed_bytes": float(len(data))},
                       {"compressed_bytes": len(data) + 1}, {"compressed_sha256": "0" * 64}):
            with self.subTest(change=change):
                self.update_map({**region, **change})
                report = inspector.inspect_artifact(self.site)
                self.assertFalse(report["valid"])
                self.assertFalse(report["cloudflare"]["eligible"])
        self.update_map(region)
        # JSON numbers with decimal points compare equal to integer sizes in Python.
        for field in ("bytes", "compressed_bytes"):
            changed = {**region, field: float(region[field])}
            (self.site / "version.json").write_text(json.dumps({**self.version, "map": changed}))
            self.assertIn("invalid:version.json", inspector.inspect_artifact(self.site)["errors"])
        self.update_map(region)
        # Even identical expanded bytes are a different asset if the gzip header changed.
        path.write_bytes(data[:4] + bytes([data[4] ^ 1]) + data[5:])
        self.assertEqual(gzip.decompress(path.read_bytes()), self.raw)
        self.assertIn("map_archive_mismatch", inspector.inspect_artifact(self.site)["errors"])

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
        report = inspector.inspect_artifact(self.site)
        self.assertEqual(report["errors"], ["invalid:office.zip"])
        self.assertEqual(report["map"]["expanded_bytes"], len(self.raw))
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
