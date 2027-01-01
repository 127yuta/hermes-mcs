"""The demo initializes only the enabled occupations of the permitted configuration, never the rest."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fixture)

# Build one office in a private child, then answer what each occupation left in it.
CHILD = """
import json, sys
from pathlib import Path
repo, folder = map(Path, sys.argv[1:3])
sys.path[:0] = [str(repo / "mcs"), str(repo)]
sys.path.append(str(repo / "scripts/development/careboard_demo"))

job = json.load(sys.stdin)
migrations = folder / "clinic-migrations"
migrations.mkdir()
(migrations / "0001_requests.sql").write_text(
    "CREATE TABLE clinic_requests (request_id INTEGER PRIMARY KEY, body TEXT NOT NULL);")

import _mcs_path  # noqa: F401
import homecare_catalog
import homecare_modules
import scenarios
import board_gateway

clinic = homecare_modules.Module(
    "clinic", "合成診療", migrations=migrations,
    tables={"clinic_requests": "mutable_root"},
    shared_qualifications=("core.physician",),
    roles={"clinic.primary_physician": homecare_modules.Role("合成の主治医", ("core.physician",))},
    visit_kinds={"clinic.home_visit": "合成の訪問診療"}, regular_kinds=("clinic.home_visit",),
    record_kinds=("clinic.home_visit",),
    done_requires={"clinic.home_visit": ("core.physician",)},
)
shipped = dict(homecare_catalog.AVAILABLE)
if job["shipped"]:
    shipped["clinic"] = clinic
homecare_catalog.AVAILABLE.clear()
homecare_catalog.AVAILABLE.update(shipped)
homecare_catalog.permitted_modules = lambda: frozenset(("pharmacy", "clinic"))


class Clinic:
    def begin(self, ctx):
        ctx.actor = ctx.register("staff", {"name": "デモ 医師", "qualifications": ["core.physician"]})

    def finish(self, ctx):
        ctx.db.execute("INSERT INTO clinic_requests(body) VALUES('合成の要請')")


operations = json.loads((folder / "operations.json").read_bytes())
contribs = {} if job["bare"] else {"clinic": Clinic(), "pharmacy": scenarios.CONTRIBUTIONS["pharmacy"]}
gateway = board_gateway.Gateway(folder / "demo", folder / "fictional.db", operations,
                                modules=job["modules"], contributions=contribs)
db = gateway._ledger()
tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
out = {
    "tables": sorted(name for name in tables if name.startswith(("pharmacy_", "clinic_"))),
    "patients": db.execute("SELECT count(*) FROM patients").fetchone()[0],
    "staff": db.execute("SELECT count(*) FROM staff").fetchone()[0],
    "prescriptions": (db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0]
                      if "pharmacy_prescriptions" in tables else 0),
    "clinic_rows": (db.execute("SELECT count(*) FROM clinic_requests").fetchone()[0]
                    if "clinic_requests" in tables else 0),
    "example": sorted(gateway.example),
    "modules": list(gateway.modules),
}
db.close()
csrf = json.loads(gateway.request("GET", "api/session", {}, "")["body"])["csrf"]
headers = {"content-type": "application/json", "x-mcs-csrf": csrf}
out["pharmacy_write"] = gateway.request(
    "POST", "api/hc/pharmacy/prescription.create", headers, "{}")["status"]
out["staff_read"] = gateway.request("GET", "api/hc/staff", {}, "")["status"]
gateway.close()
print(json.dumps(out))
"""


class DemoModulesTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.folder / "demo").mkdir(mode=0o700)
        snapshot = self.folder / "fictional.db"
        snapshot.write_bytes(fixture.approved_seed())
        snapshot.chmod(0o600)
        table = fixture.operations.load()
        known = {row for name in ("read", "write", "simulate", "replay", "deny") for row in table[name]}
        (self.folder / "operations.json").write_bytes(
            json.dumps(fixture.operations.select(known, table)[0]).encode())

    def build(self, modules, *, shipped=True):
        job = {"modules": modules, "shipped": shipped, "bare": False}
        env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "TMPDIR": str(self.folder),
               "MCS_ROOT": str(self.folder / "demo")}
        result = subprocess.run([sys.executable, "-IB", "-c", CHILD, str(REPO), str(self.folder)],
                                env=env, cwd=self.folder, input=json.dumps(job),
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_pharmacy_alone_keeps_the_present_demo(self):
        found = self.build(["pharmacy"], shipped=False)
        self.assertEqual(found["modules"], ["pharmacy"])
        self.assertGreaterEqual(found["patients"], 3)
        self.assertGreater(found["prescriptions"], 0)
        self.assertEqual(found["clinic_rows"], 0)
        self.assertNotIn("clinic_requests", found["tables"])
        self.assertIn("conversation", found["example"])

    def test_synthetic_clinic_alone_has_no_pharmacy_rows_and_no_pharmacy_calls(self):
        found = self.build(["clinic"])
        self.assertEqual(found["modules"], ["clinic"])
        # The shared patients and staff initialize; nothing of the pharmacy does.
        self.assertGreaterEqual(found["patients"], 3)
        self.assertEqual(found["staff"], 1)
        self.assertEqual(found["prescriptions"], 0)
        self.assertNotIn("pharmacy_prescriptions", found["tables"])
        self.assertEqual(found["clinic_rows"], 1)
        self.assertNotIn("conversation", found["example"])
        # No pharmacy API call is even registered: the route never reaches a handler.
        self.assertNotEqual(found["pharmacy_write"], 200)
        self.assertEqual(found["staff_read"], 200)

    def test_multi_shipped_with_only_pharmacy_enabled_matches_pharmacy_alone(self):
        found = self.build(["pharmacy"], shipped=True)
        self.assertEqual(found["modules"], ["pharmacy"])
        self.assertGreater(found["prescriptions"], 0)
        self.assertNotIn("clinic_requests", found["tables"])
        self.assertEqual(found["clinic_rows"], 0)
        self.assertIn("conversation", found["example"])

    def test_a_configuration_without_any_contribution_is_not_an_office(self):
        # clinic without a contribution: nothing provides the demo actor
        job = {"modules": ["clinic"], "shipped": True, "bare": True}
        env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "TMPDIR": str(self.folder),
               "MCS_ROOT": str(self.folder / "demo")}
        result = subprocess.run([sys.executable, "-IB", "-c", CHILD, str(REPO), str(self.folder)],
                                env=env, cwd=self.folder, input=json.dumps(job),
                                capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no enabled occupation provides the demo actor", result.stderr)


if __name__ == "__main__":
    unittest.main()
