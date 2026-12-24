"""Run the separate edition report against stub metadata, without fetching or changing a map."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import BytesIO, StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path("scripts/development/careboard_demo/map_input.py")
SPEC = importlib.util.spec_from_file_location("careboard_map_input", ROOT / SCRIPT)
map_input = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(map_input)
PIN = {"edition": "2026-12-21", "region": "kyushu", "bytes": 100, "sha256": "a" * 64}
CHECKSUM = b"a" * 32 + b"  kyushu-261221.osm.pbf\n"


class EditionReport(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.pin = self.root / "map_input.json"
        self.pin.write_text(json.dumps(PIN), encoding="utf-8")
        self.source = SimpleNamespace(
            MapError=RuntimeError, editions=Mock(return_value=(["kyushu"], PIN["edition"])),
            _metadata=Mock(return_value=CHECKSUM), download=Mock(side_effect=AssertionError("downloaded a map")),
        )
        self.build = SimpleNamespace(area=Mock(return_value=((130.9, 33.9), 25)))
        self.enterContext(patch.object(map_input, "PIN_PATH", self.pin))
        self.enterContext(patch.dict(sys.modules, {"homecare_map_source": self.source,
                                                   "scripts.development.careboard_demo.build": self.build}))
        self.sleep = self.enterContext(patch("time.sleep"))

    def report(self, code, **expected):
        original = self.pin.read_bytes() if self.pin.exists() else None
        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            self.assertEqual(map_input.main(), code)
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertEqual(json.loads(output.getvalue()), expected)
        self.assertEqual(self.pin.read_bytes() if self.pin.exists() else None, original)
        self.source.download.assert_not_called()

    def test_current_edition_uses_only_the_index_even_after_retry(self):
        self.source.editions.side_effect = [RuntimeError("network"), (["kyushu"], PIN["edition"])]
        self.report(0, status="current", pinned=PIN["edition"], latest=PIN["edition"])
        self.sleep.assert_called_once_with(5)
        self.source._metadata.assert_not_called()

    def test_changed_index_checks_the_pin_without_updating_it(self):
        for status, edition in (("newer", "2026-12-22"), ("older", "2026-12-20")):
            self.source.editions.return_value = (["kyushu"], edition)
            self.report(0, status=status, pinned=PIN["edition"], latest=edition)
            self.assertEqual(self.source._metadata.call_args.args[:2], ("kyushu", "kyushu-261221.osm.pbf.md5"))
        del self.source._metadata
        self.report(0, status="older", pinned=PIN["edition"], latest="2026-12-20")

    def test_only_a_missing_pinned_checksum_is_reported_as_missing_input(self):
        self.source.editions.return_value = (["kyushu"], "2026-12-22")
        for code in (404, 410, 403, 503):
            error = RuntimeError("network")
            error.__cause__ = HTTPError("https://invalid.invalid", code, "private diagnostics", {}, BytesIO())
            self.source._metadata.side_effect = error
            if code in (404, 410):
                self.report(2, error="input_missing")
            else:
                self.report(1, error="source_unavailable")
            self.assertTrue(error.__cause__.closed)
        self.source._metadata.side_effect = None
        self.source._metadata.return_value = CHECKSUM.replace(b"261221", b"261222")
        self.report(1, error="source_unavailable")
        self.source.editions.side_effect = RuntimeError("unpublished diagnostic")
        self.report(1, error="source_unavailable")

    def test_invalid_or_missing_local_input_never_contacts_the_source(self):
        self.build.area.side_effect = StopIteration
        self.report(2, error="input_invalid")
        self.pin.write_bytes(b"{")
        self.report(2, error="input_invalid")
        self.pin.unlink()
        self.report(2, error="input_missing")
        self.source.editions.assert_not_called()

    def test_isolated_script_bootstraps_only_the_fixture_tree(self):
        script = self.root / SCRIPT
        script.parent.mkdir(parents=True)
        module = self.root / "mcs/homecare/core"
        module.mkdir(parents=True)
        shutil.copyfile(ROOT / SCRIPT, script)
        shutil.copyfile(self.pin, script.with_suffix(".json"))
        shutil.copyfile(ROOT / "mcs/_mcs_path.py", self.root / "mcs/_mcs_path.py")
        script.with_name("build.py").write_text("def area(): return (130.9, 33.9), 25\n", encoding="utf-8")
        (module / "homecare_map_source.py").write_text(
            "class MapError(Exception): pass\n"
            "def editions(center, radius, report): return ['kyushu'], '2026-12-21'\n", encoding="utf-8")
        result = subprocess.run([sys.executable, "-I", "-B", str(script)], cwd=self.root, capture_output=True,
                                check=True, text=True, timeout=10)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout),
                         {"status": "current", "latest": PIN["edition"], "pinned": PIN["edition"]})


if __name__ == "__main__":
    unittest.main()
