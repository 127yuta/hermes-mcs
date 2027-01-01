"""Exercise the build timer without Git, network, production records or a real road extract."""
import contextlib
import gzip
import hashlib
import importlib.util
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import ssl
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
import urllib.error
import zipfile


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/build.py"
SPEC = importlib.util.spec_from_file_location("careboard_build", SCRIPT)
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)
fixture_spec = importlib.util.spec_from_file_location("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixture)
favicon_spec = importlib.util.spec_from_file_location("careboard_favicon", SCRIPT.parent / "favicon.py")
favicon = importlib.util.module_from_spec(favicon_spec)
favicon_spec.loader.exec_module(favicon)


class BundledLicenses(unittest.TestCase):
    def test_distribution_keeps_both_reviewed_license_texts(self):
        self.assertEqual([name for name, _ in build.LICENSES],
                         [f"pyodide-{build.PYODIDE}.txt", "cpython-3.14.2.txt"])
        for name, expected in build.LICENSES:
            with self.subTest(name=name):
                raw = (SCRIPT.parent / "licenses" / name).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), expected)


class BuildTiming(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.root / "site"
        self.report = self.root / "timings.json"
        self.args = ["--tag", "v1.2.3", "--output", str(self.output), "--timings", str(self.report)]
        self.now = 0
        self.enterContext(patch.object(build, "perf_counter", lambda: self.now))
        self.enterContext(patch.dict(os.environ))
        self.enterContext(patch.object(sys, "path", sys.path[:]))
        self.enterContext(patch.object(build, "HERE", self.root))
        self.enterContext(patch.object(build.subprocess, "check_output", self.git))
        self.enterContext(patch.object(build.urllib.request, "build_opener", return_value=SimpleNamespace(open=self.fetch)))
        self.enterContext(patch.object(build, "runtime_files", return_value=[]))
        self.enterContext(patch.object(build, "snapshot_for_demo", self.snapshot))
        self.source = SimpleNamespace(editions=self.editions, download=self.download, MapError=RuntimeError)
        self.pin = {"edition": "2026-12-01", "region": "kyushu", "bytes": 5,
                    "sha256": hashlib.sha256(b"roads").hexdigest()}
        self.enterContext(patch.object(build.map_input, "pinned", return_value=self.pin))
        page = ('<html><head><title>別の題名</title><link rel="stylesheet" href="workspace.css">'
                '<script src="workspace.js" defer></script></head><body><header id="site-header"></header></body></html>').encode()
        assets = {"": (page,), "workspace.js": (b'img.src="mcs-reactions.png";',), "workspace.css": (b"body {}",)}
        self.enterContext(patch.dict(sys.modules, {
            "homecare_map_source": self.source, "homecare_map_builder": SimpleNamespace(build=self.map_build),
            "local_chat_assets": SimpleNamespace(ASSETS=self.root, resident_page=lambda: assets,
                BUNDLES={"workspace.js": "text/javascript", "workspace.css": "text/css"},
                FILES={"mcs-reactions.png": ("mcs-reactions.png", "image/png")}),
        }))
        self.enterContext(patch.object(build.operations, "declared", return_value={"GET api/chats", "GET api/hc/new-route"}))
        for filename in (*build.ENTRY, "demo.html", *build.site_layout.FOLDERS["shell"],
                         *build.site_layout.FOLDERS["worker"] - {"operations.js"}, "NOTICE.txt", "mcs-reactions.png"):
            (self.root / filename).write_bytes(b"stub")
        (self.root / "kitakyushu.tsv").write_text("role\tlon\tlat\noffice\t130\t33\n")
        package, timezone = BytesIO(), BytesIO()
        with tarfile.open(fileobj=package, mode="w") as tar:
            for name, data in fixture.engine_files().items():
                entry = tarfile.TarInfo("package/" + name)
                entry.size = len(data)
                tar.addfile(entry, BytesIO(data))
        with zipfile.ZipFile(timezone, "w") as files:
            for name in build.bundle_contract.TZ_FILES:
                files.writestr(name, b"synthetic")
        self.payloads = {"engine": package.getvalue(), "timezone": timezone.getvalue()}
        pins = {name: (name, hashlib.sha256(data).hexdigest()) for name, data in self.payloads.items()}
        self.license = self.root / "licenses" / "test.txt"
        self.license.parent.mkdir()
        self.license.write_bytes(b"test")
        self.enterContext(patch.multiple(build, ENGINE=pins["engine"], TIMEZONE=pins["timezone"],
                                         LICENSES=[(self.license.name, hashlib.sha256(b"test").hexdigest())]))

    def git(self, command, **kwargs):
        if command[1] == "ls-tree":
            return b"100644 blob " + b"c" * 40 + b"\tscripts/development/careboard_demo/build.py\0"
        if command[1] == "rev-parse":
            self.now += 1
            return {"refs/tags/v1.2.3^{commit}": "b" * 40, "HEAD^{commit}": "a" * 40}[command[-1]]
        self.assertEqual(command[1], "archive")
        self.now += 3
        return self.payloads["engine"]

    def fetch(self, url, timeout):
        self.now += 2
        return BytesIO(self.payloads[url])

    def editions(self, *args):
        self.now += 5
        return ["kyushu"], "2026-12-01"

    def download(self, *args):
        self.now += 7
        return BytesIO(b"roads")

    def map_build(self, path, center, radius, load, progress):
        self.now += 4
        for stream in load():
            self.assertEqual(stream.read(), b"roads")
        self.now += 6
        path.write_bytes(b"synthetic roads")
        return 2, 1

    def snapshot(self, folder):
        self.now += 11
        path = folder / "public/ledger-snapshot.db"
        path.parent.mkdir(parents=True)
        path.write_bytes(fixture.published_fixture())
        return path

    def test_lazy_download_excluded_from_conversion_and_dependency_reads_excluded_from_pack(self):
        cache = ["--cache", str(self.root / "cache")]
        build.main(self.args + cache)
        result = json.loads(self.report.read_text())
        self.assertEqual(result["status"], "success")
        self.assertIsNone(result["failed_phase"])
        self.assertEqual(result["compression"], {"python": build.platform.python_version(),
                                                 "zlib": build.zlib.ZLIB_RUNTIME_VERSION})
        self.assertEqual((result["tag"], result["commit"], result["generator_commit"]), ("v1.2.3", "b" * 40, "a" * 40))
        self.assertEqual(result["seconds"], {"git_archive": 3, "source_editions": 0, "source_download": 7,
                                            "map_convert": 10, "dependencies": 4, "pack": 11, "other": 2, "total": 37})
        self.assertEqual(result["map_input"], "download")
        self.assertEqual(result["map_input_definition"], self.pin)
        self.assertEqual(result["map_input_cache"], str(self.root / "cache"))
        self.assertIsNone(result["map_cache_key"])
        self.assertTrue(Path(result["map_workspace"]).name.startswith("careboard-"))
        self.assertEqual(result["map_network"], "reachable")
        self.assertEqual(result["pbf_bytes"], 5)
        self.assertEqual(result["cache"], {"persistent": True, "hits": 0, "misses": 2})
        self.assertEqual(result["operations"], {"read": 1, "write": 0, "simulate": 0, "replay": 0, "deny": 0,
                                                "unclassified": ["GET api/hc/new-route"],
                                                "absent": result["operations"]["absent"]})
        self.assertNotIn("GET api/chats", result["operations"]["absent"])
        self.assertEqual((self.output / "NOTICE.txt").read_bytes(), b"stub\n\ntest")
        self.assertEqual((self.output / "favicon.ico").read_bytes(), favicon.icon_bytes())
        second = self.root / "head.json"
        build.main(["--tag", "HEAD", "--output", str(self.root / "head"), "--timings", str(second)] + cache)
        head = json.loads(second.read_text())
        self.assertEqual(head["map_input"], "hit")
        self.assertEqual(head["map_network"], "not_needed")
        self.assertIsNone(head["pbf_bytes"])
        self.assertEqual(head["seconds"]["source_download"], 0)
        self.assertEqual(head["cache"], {"persistent": True, "hits": 2, "misses": 0})
        self.assertEqual(head["seconds"]["dependencies"], 0)
        self.assertEqual(head["commit"], head["generator_commit"])
        # A new release label alone must not make a returning visitor download anything but the page.
        first, second = self.files(self.output), self.files(self.root / "head")
        self.assertEqual({name for name in first if first[name] != second.get(name)}, {"index.html", "version.json"})
        self.assertEqual(set(first), set(second))
        wasm, = (data for name, data in first.items() if name.endswith("/pyodide.asm.wasm.gz"))
        self.assertEqual(gzip.decompress(wasm), fixture.engine_files()["pyodide.asm.wasm"])
        self.assertFalse(any(name.endswith(".wasm") for name in first))
        first_map = next(data for name, data in first.items() if name.startswith("assets/map/"))
        self.assertEqual(first_map[4:8], bytes(4), "gzip MTIME must be fixed")
        self.assertFalse(first_map[3] & 8, "do not include the source filename")
        self.assertEqual(gzip.decompress(first_map), b"synthetic roads")
        region = json.loads((self.output / "version.json").read_text())["map"]
        self.assertEqual(region["format"], "gzip")
        self.assertEqual(region["compressed_bytes"], len(first_map))
        self.assertEqual(region["compressed_sha256"], hashlib.sha256(first_map).hexdigest())
        self.assertEqual(region["digest"], hashlib.sha256(b"synthetic roads").hexdigest())
        renamed = self.root / "another-name.sqlite"
        renamed.write_bytes(b"synthetic roads")
        with patch("time.time", return_value=1_234_567_890):
            archive = self.root / "renamed.gz"
            build.map_cache.compress(renamed, archive)
        self.assertEqual(archive.read_bytes(), first_map)

        plain = self.root / "plain"
        with patch("time.time", return_value=1_234_567_890):
            build.main(["--tag", "v1.2.3", "--output", str(plain)] + cache)
        self.assertEqual(self.files(plain), first)

    @staticmethod
    def files(site):
        return {p.relative_to(site).as_posix(): p.read_bytes() for p in site.rglob("*") if p.is_file()}

    def test_a_site_that_fails_its_own_inspection_is_not_delivered(self):
        (self.root / "browser.py").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "invalid site: invalid:office"):
            build.main(self.args)
        self.assertEqual(json.loads(self.report.read_text())["failed_phase"], "pack")
        self.assertFalse(self.output.exists())

    def test_unreadable_optional_input_cache_and_failed_save_still_yield_verified_extract(self):
        cache = self.root / "slow"
        cache.mkdir()
        cached = cache / (self.pin["sha256"] + ".osm.pbf")
        cached.write_bytes(b"stale")
        original = Path.open

        def open_file(path, *args, **kwargs):
            if path == cached:
                raise PermissionError("fixture unreadable")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", open_file), patch.object(Path, "replace", side_effect=PermissionError()) as save:
            with build.map_input.open_extract(self.root, cache, self.pin, None, None) as source:
                self.assertEqual(source.read(), b"roads")
            save.assert_called_once_with(cached)
        self.assertEqual(list(cache.iterdir()), [cached])
        self.assertEqual(cached.read_bytes(), b"stale")

    def test_one_off_build_does_not_store_a_second_copy_of_the_extract(self):
        with patch.object(build.map_input, "open_extract", wraps=build.map_input.open_extract) as opened:
            build.main(self.args)
        self.assertIsNone(opened.call_args.args[1])

    def test_temporary_map_outage_retries_only_the_failed_read(self):
        self.source.editions = Mock(side_effect=[RuntimeError("network"), (["kyushu"], "2026-12-01")])
        self.source.download = Mock(side_effect=[RuntimeError("network"), BytesIO(b"roads")])
        with patch("time.sleep") as wait:
            self.assertEqual(build.map_input.check_edition(*build.area(), None), "2026-12-01")
            build.main(self.args)
        self.assertEqual(wait.call_args_list, [call(5), call(5)])
        self.assertEqual(self.source.editions.call_count, 2)
        self.assertEqual(self.source.download.call_count, 2)
        self.assertTrue(self.output.is_dir())
        self.assertIsNone(json.loads(self.report.read_text())["failed_phase"])

    def test_persistent_edition_probe_outage_does_not_change_or_block_the_pinned_map(self):
        self.source.editions = Mock(side_effect=RuntimeError("network"))
        with patch("time.sleep") as wait, self.assertRaisesRegex(RuntimeError, "network"):
            build.map_input.check_edition(*build.area(), None)
        self.assertEqual(wait.call_args_list, [call(5), call(15)])
        self.source.download = Mock(return_value=BytesIO(b"roads"))
        build.main(self.args)
        self.assertEqual(self.source.editions.call_count, 3)
        self.assertEqual(self.source.download.call_args.args[:2], ("kyushu", "2026-12-01"))
        self.assertEqual(json.loads(self.report.read_text())["status"], "success")

    def test_missing_edition_or_digest_mismatch_cannot_select_an_alternative(self):
        self.source.editions = Mock(side_effect=AssertionError("should never follow latest"))
        for i, value in enumerate((RuntimeError("network"), b"road!", b"shorter")):
            with self.subTest(value=value):
                target, report = self.root / f"site-{i}", self.root / f"report-{i}"
                stream = BytesIO(value) if isinstance(value, bytes) else None
                if stream is None:
                    value.__cause__ = urllib.error.HTTPError("https://example.invalid", 404, "gone", {}, None)
                self.source.download = Mock(return_value=stream, side_effect=value if not stream else None)
                with self.assertRaises((ValueError, RuntimeError)):
                    build.main(["--tag", "HEAD", "--output", str(target), "--timings", str(report)])
                self.assertEqual(self.source.download.call_count, 1)
                self.assertEqual(self.source.download.call_args.args[:2], ("kyushu", "2026-12-01"))
                self.assertEqual(json.loads(report.read_text())["failed_phase"], "source_download")
                self.assertEqual(json.loads(report.read_text())["map_error"], "input_invalid" if stream else "input_missing")
                self.assertEqual(json.loads(report.read_text())["map_network"], "reachable")
                self.assertFalse(target.exists())
                if stream:
                    self.assertTrue(stream.closed)

    def test_corrupt_input_cache_is_replaced_with_only_the_reviewed_edition(self):
        cache = self.root / "cold"
        cache.mkdir()
        archive = cache / (self.pin["sha256"] + ".osm.pbf")
        archive.write_bytes(b"stale")
        self.source.editions = Mock(side_effect=AssertionError("must not call latest"))
        self.source.download = Mock(return_value=BytesIO(b"roads"))
        build.main(self.args + ["--cache", str(cache)])
        self.assertEqual(archive.read_bytes(), b"roads")
        self.assertEqual(json.loads(self.report.read_text())["map_input"], "download")
        self.source.download.assert_called_once()

    def test_smoke_map_cannot_be_mixed_into_a_release_or_cached(self):
        for args in (self.args, ["--tag", "HEAD", "--output", str(self.output), "--map-cache", str(self.root / "converted")]):
            with self.subTest(args=args), contextlib.redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                build.main(args + ["--smoke-map"])
            self.assertFalse(self.output.exists())
        def fake_roads(path, *_):
            path.write_bytes(b"synthetic roads")
            return 1, 2
        self.source.download = Mock(side_effect=AssertionError("no download for a smoke test"))
        self.source.editions = Mock(side_effect=AssertionError("no probe for a smoke test"))
        with patch.object(build.smoke_map, "build", fake_roads):
            build.main(["--tag", "HEAD", "--output", str(self.output), "--smoke-map"])
        self.assertEqual(json.loads((self.output / "version.json").read_text())["ci_only"], "synthetic_roads")

    def test_failed_dependency_response_closes_without_filling_cache(self):
        error = urllib.error.HTTPError("https://example.invalid", 404, "missing", {}, BytesIO())
        with patch.object(build.urllib.request.build_opener.return_value, "open", side_effect=error):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                build.dependency(build.ENGINE, self.root)
        self.assertIs(caught.exception, error)
        self.assertTrue(error.closed)
        self.assertFalse((self.root / build.ENGINE[1]).exists())

    def test_map_integrity_and_permanent_http_errors_are_not_retried(self):
        refused = RuntimeError("network")
        refused.__cause__ = urllib.error.HTTPError("https://example.invalid", 403, "denied", {}, None)
        certificate = RuntimeError("network")
        certificate.__cause__ = urllib.error.URLError(ssl.SSLCertVerificationError("certificate"))
        direct = RuntimeError("network")
        direct.__cause__ = ssl.SSLError("certificate")
        direct.__cause__.reason = "CERTIFICATE_VERIFY_FAILED"
        for error in (RuntimeError("checksum"), RuntimeError("format"), refused, certificate, direct):
            with self.subTest(error=error), patch("time.sleep") as wait:
                self.source.download = Mock(side_effect=error)
                with self.assertRaises(RuntimeError):
                    build.map_assets(self.root, self.root)
                self.source.download.assert_called_once()
                wait.assert_not_called()
        self.assertTrue(refused.__cause__.closed)

    def test_road_archive_download_has_only_one_retry_and_keeps_the_edition(self):
        unavailable = RuntimeError("network")
        unavailable.__cause__ = urllib.error.HTTPError("https://example.invalid", 503, "busy", {}, None)
        self.source.download = Mock(side_effect=unavailable)

        def require_closed(delay):
            self.assertTrue(unavailable.__cause__.closed)

        with patch("time.sleep", side_effect=require_closed) as wait, self.assertRaisesRegex(RuntimeError, "network"):
            build.main(self.args)
        wait.assert_called_once_with(5)
        self.assertEqual([c.args[:2] for c in self.source.download.call_args_list], [("kyushu", "2026-12-01")] * 2)
        self.assertFalse(self.output.exists())
        self.assertEqual(json.loads(self.report.read_text())["failed_phase"], "source_download")
        self.assertEqual(json.loads(self.report.read_text())["map_error"], "source_unavailable")
        self.assertEqual(json.loads(self.report.read_text())["map_network"], "reachable")

    def test_network_unreachable_input_failure_is_recorded_before_generation(self):
        unreachable = RuntimeError("network")
        unreachable.__cause__ = urllib.error.URLError(OSError(101, "Network is unreachable"))
        self.source.download = Mock(side_effect=unreachable)
        with patch("time.sleep"), self.assertRaisesRegex(RuntimeError, "network"):
            build.main(self.args)
        result = json.loads(self.report.read_text())
        self.assertEqual((result["failed_phase"], result["map_error"]), ("source_download", "source_unavailable"))
        self.assertEqual(result["map_network"], "unavailable")
        self.assertIsNone(result["pbf_bytes"])
        self.assertFalse(self.output.exists())

    def test_offline_head_and_stable_only_convert_a_verified_cached_archive(self):
        self.source.editions = Mock(side_effect=AssertionError("must not call latest"))
        for tag in ("HEAD", "v1.2.3"):
            for state, data in (("hit", b"roads"), ("missing", None), ("partial", b"ro"), ("wrong", b"other")):
                with self.subTest(tag=tag, state=state), patch("time.sleep"):
                    folder = self.root / f"{tag}-{state}"
                    cache, target, report = folder / "inputs", folder / "site", folder / "report.json"
                    cache.mkdir(parents=True)
                    if data is not None:
                        (cache / (self.pin["sha256"] + ".osm.pbf")).write_bytes(data)
                    unreachable = RuntimeError("network")
                    unreachable.__cause__ = urllib.error.URLError(OSError(101, "Network is unreachable"))
                    self.source.download = Mock(side_effect=unreachable)
                    args = ["--tag", tag, "--output", str(target), "--timings", str(report), "--cache", str(cache)]
                    if state == "hit":
                        build.main(args)
                        self.source.download.assert_not_called()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "network"):
                            build.main(args)
                        self.assertEqual([call.args[:2] for call in self.source.download.call_args_list],
                                         [("kyushu", "2026-12-01")] * 2)
                    result = json.loads(report.read_text())
                    self.assertEqual(result["map_input_definition"], self.pin)
                    self.assertEqual(result["map_network"], "not_needed" if state == "hit" else "unavailable")
                    self.assertEqual(result["failed_phase"], None if state == "hit" else "source_download")
                    self.assertEqual(target.exists(), state == "hit")

    def test_conversion_failure_after_a_verified_download_is_not_an_input_failure(self):
        def broken(path, center, radius, load, progress):
            for stream in load():
                self.assertEqual(stream.read(), b"roads")
            raise RuntimeError("synthetic conversion failure")
        with patch.object(sys.modules["homecare_map_builder"], "build", broken):
            with self.assertRaisesRegex(RuntimeError, "conversion failure"):
                build.main(self.args)
        result = json.loads(self.report.read_text())
        self.assertEqual((result["failed_phase"], result["map_error"]), ("map_convert", None))
        self.assertEqual((result["map_input"], result["map_network"]), ("download", "reachable"))
        self.assertEqual(result["map_input_definition"], self.pin)
        self.assertFalse(self.output.exists())

    def test_report_records_the_converter_cache_key_workspace_and_reuse_locations(self):
        cache, maps = self.root / "inputs", self.root / "maps"
        key = "d" * 64
        with patch.object(build.map_cache, "key", return_value=key), \
             patch.object(build.map_cache, "restore", return_value=None), \
             patch.object(build.map_cache, "save") as save:
            build.main([*self.args, "--cache", str(cache), "--map-cache", str(maps)])
        result = json.loads(self.report.read_text())
        self.assertEqual(result["map_cache_key"], key)
        self.assertEqual(result["map_input_cache"], str(cache))
        self.assertTrue(Path(result["map_workspace"]).name.startswith("careboard-"))
        self.assertEqual(result["map_input_definition"], self.pin)
        self.assertEqual(result["map_network"], "reachable")
        save.assert_called_once()

    def test_partial_failure_preserves_the_failed_phase_and_does_not_copy_error_text(self):
        def fail(*args):
            self.now += 4
            raise OSError("private-test-message")
        self.source.download = fail
        with self.assertRaises(OSError):
            build.main(self.args)
        result = json.loads(self.report.read_text())
        self.assertEqual((result["status"], result["failed_phase"]), ("failed", "source_download"))
        self.assertIsNone(result["map_error"], "an unexpected local error is not an upstream outage")
        self.assertEqual(result["seconds"]["source_download"], 4)
        self.assertIsNone(result["seconds"]["dependencies"])
        self.assertIsNone(result["pbf_bytes"])
        self.assertFalse(result["cache"]["persistent"])
        self.assertNotIn("private-test-message", self.report.read_text())
        self.assertFalse(self.output.exists())

    def test_bad_dependency_still_stops_the_build(self):
        self.payloads["timezone"] = b"wrong"
        with self.assertRaisesRegex(ValueError, "unexpected dependency digest"):
            build.main(self.args)
        self.assertEqual(json.loads(self.report.read_text())["failed_phase"], "dependencies")
        self.assertFalse(self.output.exists())

    def test_licenses_are_required_locally_even_with_a_matching_old_download_in_the_cache(self):
        cache = self.root / "cache"
        cache.mkdir()
        (cache / build.LICENSES[0][1]).write_bytes(b"test")
        self.license.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "unexpected dependency digest"):
            build.main([*self.args, "--cache", str(cache)])
        self.assertEqual(json.loads(self.report.read_text())["failed_phase"], "dependencies")
        self.assertFalse(self.output.exists())

    def test_missing_license_never_falls_back_to_a_download(self):
        self.license.unlink()
        with self.assertRaises(FileNotFoundError):
            build.main(self.args)
        self.assertEqual(json.loads(self.report.read_text())["failed_phase"], "dependencies")
        self.assertFalse(self.output.exists())

    def test_invalid_input_is_not_copied_to_the_report(self):
        with self.assertRaisesRegex(ValueError, "stable version tag"):
            build.main(["--tag", "private-test-input", *self.args[2:]])
        result = json.loads(self.report.read_text())
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["tag"])
        self.assertIsNone(result["commit"])
        self.assertNotIn("private-test-input", self.report.read_text())

    def test_report_never_overwrites_a_file_or_lands_in_the_site(self):
        self.report.write_text("keep")
        with self.assertRaises(FileExistsError):
            build.main(self.args)
        self.assertEqual(self.report.read_text(), "keep")
        with contextlib.redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            build.main([*self.args[:-1], str(self.output / "report.json")])
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
