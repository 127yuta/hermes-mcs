"""Only reviewed routes may reach a visitor, whatever a release declares."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts.development.careboard_demo import operations

TABLE = {
    "schema": 1, "limits": dict.fromkeys(sorted(operations.LIMITS), 10),
    "read": ["GET api/board", "GET api/hc/new"], "write": ["POST api/hc/note.add", "POST api/hc/route.map"],
    "simulate": ["POST api/hc/send"], "replay": ["POST api/hc/start"], "deny": ["GET api/ops/state"],
    "needs_map": ["POST api/hc/route.map"], "large_body": ["POST api/hc/note.add"],
}


class OperationsTable(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def load(self, **changes):
        path = self.root / "table.json"
        path.write_text(json.dumps({**TABLE, **changes}), encoding="utf-8")
        return operations.load(path)

    def test_ambiguous_tables_stop_the_build(self):
        self.assertEqual(self.load(), TABLE)
        for changes in ({"schema": 2}, {"extra": []}, {"limits": {}}, {"limits": {**TABLE["limits"], "body": 0}},
                        {"limits": {**TABLE["limits"], "body": True}},
                        {"read": TABLE["read"][::-1]}, {"read": ["GET api/board", "GET api/board"]},
                        {"read": ["PUT api/board"]}, {"read": ["GET /api/board"]}, {"read": ["GET api/board?x=1"]},
                        {"deny": ["GET api/board"]}, {"needs_map": ["POST api/hc/start"]},
                        {"large_body": ["POST api/hc/unknown"]}, {"write": "POST api/hc/note.add"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load(**changes)

    def test_a_release_gets_only_its_own_reviewed_routes(self):
        declared = {"GET api/board", "POST api/hc/route.map", "POST api/hc/start", "GET api/ops/state", "POST api/hc/surprise"}
        shipped, report = operations.select(declared, TABLE)
        self.assertEqual(shipped, {"schema": 1, "limits": TABLE["limits"], "allow": ["GET api/board", "POST api/hc/route.map"],
                                   "needs_map": ["POST api/hc/route.map"], "large_body": []})
        self.assertEqual(report, {"read": 1, "write": 1, "simulate": 0, "replay": 1, "deny": 1,
                                  "unclassified": ["POST api/hc/surprise"],
                                  "absent": ["GET api/hc/new", "POST api/hc/note.add", "POST api/hc/send"]})

    def module(self, name, text):
        path = self.root / "release/mcs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def release(self):
        self.module("_mcs_path.py", "import sys\nfrom pathlib import Path\nsys.path.append(str(Path(__file__).parent / 'ops'))\n")
        self.module("mcs_util.py", "import os\nHOME = os.environ.get('MCS_ROOT', '~/.mcs')\n"
                    "assert set(os.environ) <= {'PATH', 'HOME', 'MCS_ROOT', 'TMPDIR', 'LC_CTYPE', '__CF_USER_TEXT_ENCODING'}\n"
                    "assert os.environ['HOME'] == HOME and not os.listdir(HOME)\n")
        self.module("homecare_api.py", "READS = {'days': 1}\nWRITES = {'note.add': 1}\n")
        self.module("homecare_catalog.py", """from types import SimpleNamespace as N
AVAILABLE = {'pharmacy': 1}
def registry(names):
    return N(modules=[N(name='core', api=None), *(N(name=name, api=N(READS={'list': 1}, WRITES={})) for name in names)])
""")
        self.module("ops/mcs_local_chat.py", """import keys
SNAPSHOT_ROUTES, ROOM_ROUTES, SCOPED_VIEWS = {'chats'}, {'board'}, {'board', 'brief'}
REQUEST_OPS = {'api/requests': 1}
DIRECT_ROUTES = {'api/direct'}
class ChatHandler:
    def do_GET(self):
        return self.route in ('api/session', 'api/files/') or self.route in keys.ROUTES or self.route in DIRECT_ROUTES
    def do_POST(self):
        return self.route == 'api/hc/stamp'
    def other(self):
        return 'api/never'
""")
        self.module("ops/keys.py", "ROUTES = {'api/key.begin': 1, 'other': 2}\n")

    def test_every_dispatcher_source_is_listed_in_an_empty_environment(self):
        self.release()
        with patch.dict(os.environ, {"MCS_ROOT": str(self.root / "installed"), "PRIVATE_TEST_VALUE": "1"}):
            routes = operations.declared(self.root / "release")
        self.assertEqual(routes, {
            "GET api/hc/days", "POST api/hc/note.add", "GET api/hc/pharmacy/list", "GET api/chats", "GET api/board",
            "GET api/brief", "GET api/session", "GET api/key.begin", "GET api/direct", "POST api/hc/stamp",
            "POST api/requests"})

    def test_an_application_outside_the_private_folder_or_an_unknown_dispatcher_is_refused(self):
        self.release()
        self.module("mcs_util.py", "HOME = '/'\n")
        with self.assertRaises(operations.subprocess.CalledProcessError):
            operations.declared(self.root / "release")
        self.release()
        self.module("ops/mcs_local_chat.py", "class ChatHandler:\n    pass\n")
        with self.assertRaises(operations.subprocess.CalledProcessError):
            operations.declared(self.root / "release")

    def test_the_present_application_can_be_listed(self):
        routes = operations.declared(ROOT)
        self.assertLessEqual({"GET api/chats", "POST api/hc/route.map", "POST api/hc/pharmacy/prescription.create"}, routes)
        table = operations.load()
        shipped, report = operations.select(routes, table)
        self.assertEqual(report["unclassified"], [])
        directories = {"GET api/hc/professional-directory", "GET api/hc/professional-roles"}
        self.assertLessEqual(directories, set(table["read"]))
        self.assertLessEqual(directories, set(shipped["allow"]))
        self.assertIn("POST api/hc/route.map", shipped["needs_map"])

        # Only local records and existing results. A goal report records progress, not delivery.
        reads = {"GET api/hc/contact-topics", *("GET api/hc/pharmacy/" + key for key in (
            "change-impact", "change-reasons", "change-worklist", "hearing-organization", "hearing-reuse", "hearings",
            "home-observations", "intervention-rounds", "life-support", "life-timeline", "my-interventions",
            "onsite-checks", "problem-candidates", "state-review", "wish-goals", "wishes",
            "zero-dispense-adjustments", "zero-dispense-followups"))}
        writes = {"POST api/hc/contact.topics", *("POST api/hc/pharmacy/" + key for key in (
            "change-reason.create", "change-reason.remove", "goal.record", "goal.report", "hearing-reuse.save",
            "hearing.save", "hearing.withdraw", "home-observation.save", "life-event.save", "life-exception.save",
            "life-rule.save", "onsite.save", "problem.decide", "round.record", "state.baseline", "state.confirm",
            "state.resolve", "state.review", "wish.record",
            "zero-dispense.cancel", "zero-dispense.review", "zero-dispense.save"))}
        self.assertLessEqual(reads, set(table["read"]))
        self.assertLessEqual(writes, set(table["write"]))
        self.assertLessEqual(reads | writes, set(shipped["allow"]))
        for subset in operations.SUBSETS:
            self.assertFalse((reads | writes).intersection(shipped[subset]))
        self.assertFalse({"POST api/hc/inference.start", "POST api/hc/editor-draft"}.intersection(shipped["allow"]))


if __name__ == "__main__":
    unittest.main()
