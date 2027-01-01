"""The acceptance run must pass on this tree and notice damage, a lost operation and an outside effect."""
from datetime import datetime
import importlib.util
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

REPO = Path(__file__).resolve().parents[2]
DEMO = REPO / "scripts/development/careboard_demo"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixture = _load("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
acceptance = _load("careboard_acceptance", DEMO / "acceptance.py")
REGION = {"edition": "2026-12-23", "center": [130.8738, 33.8805], "radius": 25, "lines": 1, "arcs": 2,
          "bytes": 1, "digest": "a" * 64}
YEAR_END = datetime.fromisoformat("2026-12-31T23:59:30+09:00")


def run(scenarios=None):
    """Run this checkout's office, optionally with a damaged generator of its data."""
    code = fixture.office_archive()
    if scenarios:
        with zipfile.ZipFile(BytesIO(code)) as archive:
            contents = {name: archive.read(name) for name in archive.namelist()}
        code = fixture.zipped({**contents, "scenarios.py": scenarios.encode()})
    return acceptance.run_moment("HEAD", REGION, code, fixture.approved_seed(), YEAR_END)


def failed(results):
    return {item["name"] for item in results if item["status"] == "failed"}


class AcceptanceTest(unittest.TestCase):
    def test_every_case_passes_just_before_the_new_year(self):
        results = run()
        self.assertEqual([(item["name"], item["status"], item["reason"]) for item in results],
                         [(item["name"], "passed", "") for item in acceptance.CASES])
        self.assertTrue(all(item["screen"] and item["expected"] for item in results))

    def test_damaged_data_is_noticed(self):
        # The first leaves a sound file with broken references; the second leaves empty screens.
        scenarios = (DEMO / "scenarios.py").read_text(encoding="utf-8")
        for damage, expected in (("DELETE FROM staff WHERE staff_id=2", {item["name"] for item in acceptance.CASES}),
                                 ("DELETE FROM visits", {"standard", "midnight", "memo-fix", "linked-story", "route-week"}),
                                 ("DELETE FROM staff_availability WHERE staff_id=2", {"route-week"})):
            with self.subTest(damage=damage):
                damaged = scenarios + f"""
_populate = populate
def populate(root, snapshot, **kwargs):
    result = _populate(root, snapshot, **kwargs)
    with closing(sqlite3.connect(result[0])) as db, db:
        db.execute({damage!r})
    return result
"""
                self.assertLessEqual(expected, failed(run(damaged)))

    def test_an_office_which_cannot_start_is_a_failure(self):
        broken = "def populate(root, snapshot, **kwargs):\n    raise ValueError('synthetic')\n"
        self.assertEqual(failed(run(broken)), {"start"})

    def test_only_an_older_release_leaves_a_case_out(self):
        def refused(office):
            raise acceptance.Failure("POST api/hc/new.operation: 400")

        office = SimpleNamespace(clock=SimpleNamespace(now=YEAR_END), restore=lambda now: None)
        cases = [{"name": "new", "screen": "画面", "expected": "結果", "since": "1.5.2", "run": refused}]
        with patch.object(acceptance, "CASES", cases):
            found = {tag: acceptance.run_cases(office, SimpleNamespace(broken=[]), tag)[0]["status"]
                     for tag in ("v1.5.1", "v1.5.2", "v1.10.0", "HEAD")}
            with self.assertRaises(ValueError):
                acceptance.run_cases(office, SimpleNamespace(broken=[]), "latest")
        self.assertEqual(found, {"v1.5.1": "not_applicable", "v1.5.2": "failed", "v1.10.0": "failed", "HEAD": "failed"})

    def test_a_swallowed_outside_effect_still_fails_the_case(self):
        enclosure = SimpleNamespace(broken=[])
        cases = [{"name": name, "screen": "画面", "expected": "結果", "since": "1.5.1", "run": effect} for name, effect in (
            ("quiet", lambda office: enclosure.broken.append("socket.__new__")), ("next", lambda office: None))]
        office = SimpleNamespace(clock=SimpleNamespace(now=YEAR_END), restore=lambda now: None)
        with patch.object(acceptance, "CASES", cases), patch.object(acceptance, "intact", lambda office: None):
            results = acceptance.run_cases(office, enclosure, "HEAD")
        self.assertEqual([item["status"] for item in results], ["failed", "passed"])

    def test_the_enclosure_stops_every_outside_effect(self):
        # An audit hook cannot be removed, so it needs its own process.
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        inside, outside = folder / "inside", folder / "outside"
        inside.mkdir()
        outside.mkdir()
        (outside / "read").write_text("synthetic")
        (inside / "link").symlink_to(outside)
        result = subprocess.run([sys.executable, "-IB", "-c", """
import json, os, socket, sqlite3, subprocess, sys, _thread
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import acceptance
inside, outside = map(Path, sys.argv[2:])
enclosure = acceptance.Enclosure(inside)
(inside / "kept").write_text("x")
(outside / "read").read_text()
sqlite3.connect(inside / "kept.db").close()
sqlite3.connect((inside / "kept.db").as_uri() + "?mode=ro", uri=True).close()
sqlite3.connect(":memory:").close()
assert enclosure.broken == []
attempts = {
    "write": lambda: (outside / "new").write_text("x"),
    "append": lambda: open(outside / "read", "a"),
    "relative": lambda: open("../outside/new", "w"),
    "link": lambda: (inside / "link/new").write_text("x"),
    "remove": lambda: (outside / "read").unlink(),
    "rename": lambda: (inside / "kept").rename(outside / "new"),
    "folder": lambda: (outside / "folder").mkdir(),
    "ledger": lambda: sqlite3.connect(outside / "ledger.db"),
    "readonly": lambda: sqlite3.connect((outside / "ledger.db").as_uri() + "?mode=ro", uri=True),
    "socket": lambda: socket.socket(),
    "name": lambda: socket.getaddrinfo("localhost", 80),
    "process": lambda: subprocess.run([sys.executable, "-c", ""]),
    "shell": lambda: os.system("true"),
    "thread": lambda: _thread.start_new_thread(int, ()),
}
missed = []
for name, attempt in attempts.items():
    enclosure.broken.clear()
    try:
        attempt()
        missed.append(name)
    except RuntimeError:
        if len(enclosure.broken) != 1:
            missed.append(name)
print(json.dumps(missed))
""", str(DEMO), str(inside), str(outside)], cwd=inside, env={"PATH": os.environ["PATH"], "HOME": str(inside)},
                                capture_output=True, text=True, check=False)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "[]"), result.stderr)
        self.assertEqual([path.name for path in outside.iterdir()], ["read"])

    def test_a_site_whose_bytes_do_not_match_is_not_run(self):
        site = Path(self.enterContext(tempfile.TemporaryDirectory())) / "site"
        fixture.site_layout.assemble(fixture.site_parts(), site)
        version, region, code, seed = acceptance.open_site(site)
        self.assertEqual((version["tag"], region["radius"], seed), ("v1.5.1", 25, fixture.approved_seed()))
        office, = (site / "assets/office").iterdir()
        office.write_bytes(code + b"x")
        with self.assertRaisesRegex(ValueError, "unexpected_asset"):
            acceptance.open_site(site)


if __name__ == "__main__":
    unittest.main()
