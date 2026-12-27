"""Only synthetic static files are used to test the care-board artifact inspector."""
from contextlib import closing
import gzip
import hashlib
import importlib.util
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
layout = inspector.site_layout
MIB = 1024 * 1024


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.parts = fixture.site_parts()
        self.count = 0
        self.site = self.write()

    def write(self):
        """Record the changed parts as consistently as a generator would."""
        self.count += 1
        self.site = self.root / f"site-{self.count}"
        layout.assemble(self.parts, self.site)
        return self.site

    def errors(self):
        report = inspector.inspect_artifact(self.site)
        self.assertEqual(report["valid"], not report["errors"])
        self.assertFalse(report["publishable"] and report["errors"])
        self.assertNotIn("private-test-body", json.dumps(report))
        return report["errors"]

    def rebuilt_errors(self):
        self.write()
        return self.errors()

    def path(self, role):
        return next(p for p in self.site.glob(f"assets/{role}/*") if p.exists())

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
        def snapshot():
            return {p.relative_to(self.site).as_posix(): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}

        before = snapshot()
        report = self.cli(self.root / "report.json", 0, "--publishable")
        self.assertEqual(snapshot(), before)
        self.assertEqual(report, inspector.inspect_artifact(self.site))
        self.assertTrue(report["valid"] and report["publishable"])
        self.assertEqual((report["tag"], report["commit"]), ("v1.5.1", "a" * 40))
        self.assertEqual([row["path"] for row in report["files"]], sorted(before))
        self.assertEqual(report["total_bytes"], sum(map(len, before.values())))
        for row in report["files"]:
            self.assertEqual((row["bytes"], row["sha256"]),
                             (len(before[row["path"]]), hashlib.sha256(before[row["path"]]).hexdigest()))
        self.assertEqual(report["office_members"], {name: hashlib.sha256(data).hexdigest()
                                                    for name, data in fixture.office_contents().items()})

    def test_sites_made_for_checks_are_valid_but_never_publishable(self):
        for marker in ("synthetic_roads", "variant"):
            with self.subTest(marker=marker):
                self.parts.release["ci_only"] = marker
                self.write()
                self.assertTrue(self.cli(self.root / f"{marker}.json")["valid"])
                self.assertFalse(self.cli(self.root / f"{marker}-2.json", 1, "--publishable")["publishable"])

    def test_changed_missing_and_extra_files_are_named(self):
        def replace(name, data):
            path = self.site / name
            old = path.read_bytes()
            path.write_bytes(data)
            return lambda: path.write_bytes(old)

        for name in ("index.html", "_headers", "NOTICE.txt", "mcs-reactions.png"):
            with self.subTest(name=name):
                undo = replace(name, b"other")
                self.assertIn("mismatch:version.json" if name != "_headers" else "mismatch:_headers", self.errors())
                undo()
        self.assertEqual(self.errors(), [])
        for name in (".env", "private.db", "assets/ui/extra.js", "office.zip"):
            with self.subTest(name=name):
                (self.site / name).write_bytes(b"synthetic")
                self.assertEqual(self.errors(), ["unexpected:" + name])
                (self.site / name).unlink()
        worker = next(self.site.glob("assets/worker/*/worker.js"))
        name = worker.relative_to(self.site).as_posix()
        worker.unlink()
        self.assertEqual(self.errors(), ["layout:missing:" + name])

    def test_a_name_must_be_the_digest_of_its_contents(self):
        for role in ("ui", "shell", "worker", "runtime", "office", "seed", "map", "manifest"):
            with self.subTest(role=role):
                self.write()
                path = self.path(role)
                name = path.relative_to(self.site).as_posix()
                wrong = name.replace(name.split("/")[2][:64], "0" * 64)
                path.rename(self.site / wrong)
                self.assertTrue(self.errors())
                # Updating the records does not make the wrong address acceptable.
                for record in ("version.json", "index.html", "_headers", *(
                        p.relative_to(self.site).as_posix() for p in self.site.glob("assets/manifest/*"))):
                    file = self.site / record
                    file.write_bytes(file.read_bytes().replace(name.encode(), wrong.encode()))
                self.assertTrue(self.errors())

    def test_a_consistent_record_does_not_authorize_another_file(self):
        self.parts.top["other.js"] = b"synthetic"
        self.assertEqual(self.rebuilt_errors(), ["invalid:ui_references"])
        del self.parts.top["other.js"]
        self.parts.folders["ui"]["parts/icon2.webp"] = b"synthetic"
        self.assertEqual(self.rebuilt_errors(), ["invalid:ui_references"])
        del self.parts.folders["ui"]["parts/icon2.webp"]
        self.parts.folders["ui"]["workspace.js"] += b'\nimg.src = "missing.png";'
        self.assertEqual(self.rebuilt_errors(), ["invalid:ui_references"])

    def test_the_demo_loader_must_come_first_and_be_complete(self):
        page = self.parts.page
        for old in (b"demo.svg", b"demo.css", b"demo.js"):
            with self.subTest(old=old):
                self.parts.page = page.replace(layout.SHELL.encode() + old, layout.UI.encode() + b"workspace.css")
                self.assertEqual(self.rebuilt_errors(), ["invalid:ui_references"])

    def test_hidden_files_links_databases_and_nested_containers_cannot_join_the_application(self):
        link = zipfile.ZipInfo("mcs/core/linked.py")
        link.external_attr = 0o120777 << 16
        nested = fixture.zipped({"config.json": b"private-test-body"})
        contents = fixture.office_contents()
        for name in (".env", "config.json", "logs/worker.log", "mcs/private.db", "workspace.js.map", "map.json",
                     "fictional.db", "mcs/core/../note.py", "debug.zip", "BROWSER.py", link, "mcs/core/new.py"):
            with self.subTest(name=str(name)):
                data = nested if name == "mcs/core/new.py" else b"private-test-body"
                self.parts.files["office"] = fixture.zipped({**contents, name: data})
                self.assertEqual(self.rebuilt_errors(), ["invalid:office"])
        for name in contents:
            with self.subTest(missing=name):
                self.parts.files["office"] = fixture.zipped({k: v for k, v in contents.items() if k != name})
                self.assertEqual(self.rebuilt_errors(), ["invalid:office"])

    def test_standard_library_rejects_private_files_and_nested_containers(self):
        for name, data in (("site-packages/.env", b"synthetic"), ("extra.db", b"synthetic"),
                           ("app/extra.py", fixture.zipped({"a.py": b"1"})), ("test.py", gzip.compress(b"inner"))):
            with self.subTest(name=name):
                self.parts.folders["runtime"]["python_stdlib.zip"] = fixture.zipped({"runtime.py": b"1", name: data})
                self.assertEqual(self.rebuilt_errors(), ["invalid:stdlib"])

    def test_only_reviewed_routes_ship_and_both_copies_agree(self):
        contents = fixture.office_contents()
        table = json.loads(contents["operations.json"])
        worker = self.parts.folders["worker"]
        original = worker["operations.js"]
        worker["operations.js"] = original.replace(b"api/chats", b"api/board")
        self.assertEqual(self.rebuilt_errors(), ["invalid:office"])
        for change in ({"allow": [*table["allow"], "POST api/hc/surprise"]}, {"allow": ["GET api/ops/status", *table["allow"]]},
                       {"needs_map": []}, {"limits": {**table["limits"], "body": 10**9}}):
            with self.subTest(change=change):
                raw = layout.canonical({**table, **change})
                self.parts.files["office"] = fixture.zipped({**contents, "operations.json": raw})
                worker["operations.js"] = inspector.operations.script(raw)
                self.assertEqual(self.rebuilt_errors(), ["invalid:office"])

    def test_recomputing_an_identity_does_not_authorize_other_records(self):
        snapshot = self.root / "fixture/public/ledger-snapshot.db"
        snapshot.parent.mkdir(parents=True)
        for table, column in (("messages", "sender_name"), ("messages", "body_text"), ("messages", "body_html"),
                              ("artifacts", "meta"), ("message_revisions", "body_state")):
            with self.subTest(table=table, column=column), closing(sqlite3.connect(":memory:")) as db:
                db.deserialize(fixture.published_fixture())
                with db:
                    db.execute(f"UPDATE {table} SET {column}='合成の差し替え' WHERE message_id IN (1,7)")
                snapshot.write_bytes(db.serialize())
                self.parts.files["seed"] = gzip.compress(inspector.synthetic_seed.seed_bytes(snapshot), mtime=0)
                self.assertEqual(self.rebuilt_errors(), ["invalid:seed"])

    def test_wasm_must_be_one_complete_module_in_either_transport(self):
        runtime = self.parts.folders["runtime"]
        self.assertEqual(self.errors(), [])  # Previous sites deliver the original module.
        packed = gzip.compress(runtime[layout.WASM])
        runtime[layout.PACKED_WASM] = packed
        with self.assertRaisesRegex(layout.LayoutError, "folder:runtime"):
            layout.render(self.parts)
        del runtime[layout.WASM]
        self.assertEqual(self.rebuilt_errors(), [])
        for bad in (packed[:-1], packed + b"\0", packed + gzip.compress(b""), gzip.compress(b"wrong module")):
            with self.subTest(size=len(bad)):
                runtime[layout.PACKED_WASM] = bad
                self.assertEqual(self.rebuilt_errors(), ["invalid:wasm"])
        del runtime[layout.PACKED_WASM]
        with self.assertRaisesRegex(layout.LayoutError, "folder:runtime"):
            layout.render(self.parts)

    def test_archives_are_one_complete_gzip_member(self):
        seed, road = self.parts.files["seed"], self.parts.files["map"]
        for damage in (lambda data: data[:-1], lambda data: data + b"\0", lambda data: data + gzip.compress(b""),
                       lambda data: data[:-8] + bytes([data[-8] ^ 1]) + data[-7:],  # CRC
                       lambda data: b"bad gzip"):
            self.parts.files = {**self.parts.files, "seed": damage(seed), "map": damage(road)}
            self.parts.region |= {"compressed_bytes": len(self.parts.files["map"]),
                                  "compressed_sha256": layout.digest(self.parts.files["map"])}
            self.assertEqual(self.rebuilt_errors(), ["invalid:map", "invalid:seed"])

    def test_gzip_header_can_span_chunks_but_nothing_can_follow_the_member(self):
        raw = b"synthetic road"
        packed = gzip.compress(raw, mtime=0)
        for size in (64 * 1024, 128 * 1024):
            # Set FNAME and insert a terminated name to end the member exactly at a chunk boundary.
            name = b"x" * (size - len(packed) - 1) + b"\0"
            member = packed[:3] + b"\x08" + packed[4:10] + name + packed[10:]
            self.assertEqual(b"".join(inspector._expand(member, len(raw))), raw)
            for extra in (b"\0", gzip.compress(b"", mtime=0)):
                with self.subTest(size=size, extra=len(extra)), self.assertRaisesRegex(ValueError, "^trailing_data$"):
                    next(inspector._expand(member + extra, len(raw)))

    def test_exceeding_the_limit_stops_expansion_before_a_bad_trailer(self):
        packed = gzip.compress(b"too long", mtime=0)
        with self.assertRaisesRegex(ValueError, "^expanded_size$"):
            next(inspector._expand(packed[:-4] + bytes(4), 1))

    def test_seed_limit_is_inclusive_and_checked_before_content_verification(self):
        size = len(fixture.approved_seed())
        with patch.object(inspector, "_MAX_SEED", size):
            self.assertEqual(self.errors(), [])
        with (patch.object(inspector, "_MAX_SEED", size - 1),
              patch.object(inspector.synthetic_seed, "verify_public_seed") as verify):
            self.assertEqual(self.errors(), ["invalid:seed"])
            verify.assert_not_called()

    def test_map_registration_requires_complete_matching_metadata(self):
        region = self.parts.region
        for field in region:
            with self.subTest(missing=field):
                self.parts.region = {k: v for k, v in region.items() if k != field}
                self.assertEqual(self.rebuilt_errors(), ["invalid:map"])
        for change in ({"edition": "2026-02-29"}, {"center": [33.8]}, {"center": ["", 33]}, {"center": [130, 91]},
                       {"radius": None}, {"lines": False}, {"arcs": 0}, {"arcs": 1.5}, {"bytes": region["bytes"] - 1},
                       {"bytes": region["bytes"] + 1}, {"digest": "0" * 64}, {"format": "parts"}, {"parts": []},
                       {"compressed_bytes": float(region["compressed_bytes"])}, {"compressed_sha256": "0" * 64}):
            with self.subTest(change=change):
                self.parts.region = {**region, **change}
                self.assertEqual(self.rebuilt_errors(), ["invalid:map"])

    def test_every_file_has_to_fit_the_delivery_limit(self):
        for size, state in ((20 * MIB - 1, "ok"), (20 * MIB, "warning"), (25 * MIB, "warning"), (25 * MIB + 1, "too_large")):
            with self.subTest(size=size):
                self.parts.top["mcs-reactions.png"] = bytes(size)
                self.write()
                report = self.cli(self.root / f"{size}.json", int(state == "too_large"))
                self.assertEqual(report["errors"], ["too_large:mcs-reactions.png"] if state == "too_large" else [])
                self.assertEqual(report["warning_files"], ["mcs-reactions.png"] if state == "warning" else [])
                row = next(row for row in report["files"] if row["path"] == "mcs-reactions.png")
                self.assertEqual(row["size"], state)

    def test_an_expanded_map_may_exceed_the_limit_of_its_archive(self):
        raw = bytes(26 * MIB)
        self.parts.files["map"] = gzip.compress(raw, mtime=0)
        self.parts.region = fixture.road_region(self.parts.files["map"], raw)
        self.assertEqual(self.rebuilt_errors(), [])

    def test_unreadable_records_produce_a_report_and_fail(self):
        for i, data in enumerate((b"", b"{", b"[]", b"{}", json.dumps({"tag": str(self.root)}).encode())):
            with self.subTest(data=data):
                (self.site / "version.json").write_bytes(data)
                report = self.cli(self.root / f"{i}.json", 1)
                self.assertIn("layout:record", report["errors"])
                self.assertIsNone(report["tag"])

    def test_no_links_overwrites_or_reports_in_site(self):
        outside = self.root / "outside"
        outside.write_bytes(b"untouched")
        alias = self.root / "alias"
        alias.symlink_to(self.site, target_is_directory=True)
        self.cli(outside, 2)
        self.cli(self.site / "bad.json", 2)
        self.cli(alias / "bad.json", 2)
        self.assertFalse((self.site / "bad.json").exists())
        self.assertEqual(outside.read_bytes(), b"untouched")
        self.assertEqual(inspector.inspect_artifact(alias)["errors"], ["invalid_site"])
        (self.site / "NOTICE.txt").unlink()
        (self.site / "NOTICE.txt").symlink_to(outside)
        self.assertEqual(self.errors(), ["layout:missing:NOTICE.txt", "not_regular:NOTICE.txt"])
        self.write()
        moved = self.root / "moved"
        (self.site / "assets").rename(moved)
        (self.site / "assets").symlink_to(moved, target_is_directory=True)
        self.assertIn("not_regular:assets", self.errors())

    def test_an_expanded_map_beyond_the_size_cap_is_rejected(self):
        self.parts.region = {**self.parts.region, "bytes": inspector._MAX_MAP_EXPANDED + 1}
        with self.assertRaisesRegex(ValueError, "^map_size$"):
            inspector._check_map(self.parts)
        self.assertEqual(self.rebuilt_errors(), ["invalid:map"])

    def test_publishable_flag_explains_ci_only_rejection_on_stderr(self):
        self.parts.release["ci_only"] = "synthetic_roads"
        self.write()
        plain = subprocess.run([sys.executable, "-IB", str(SCRIPT), str(self.site), "--output", str(self.root / "plain.json")],
                               capture_output=True, text=True, check=False)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertNotIn("ci_only:", plain.stderr)
        pub = subprocess.run([sys.executable, "-IB", str(SCRIPT), str(self.site), "--output", str(self.root / "pub.json"),
                              "--publishable"], capture_output=True, text=True, check=False)
        self.assertEqual(pub.returncode, 1)
        self.assertIn("Rejected: ci_only:synthetic_roads", pub.stderr)

    def test_too_many_files_is_rejected(self):
        count = len(inspector.inspect_artifact(self.site)["files"])
        with patch.object(inspector, "MAX_FILES", count):
            self.assertEqual(self.errors(), [])
        with patch.object(inspector, "MAX_FILES", count - 1):
            self.assertEqual(self.errors(), ["too_many_files"])


if __name__ == "__main__":
    unittest.main()
