"""Drive the demo's gateway in a private process, so that no test can open an installed ledger."""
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

# Answer each [method, target, headers, body]. Null headers stand for the ones the page sends.
CHILD = """
import json, sys
from pathlib import Path
repo, folder = map(Path, sys.argv[1:3])
sys.path[:0] = [str(repo / "mcs"), str(repo)]
sys.path.append(str(repo / "scripts/development/careboard_demo"))
opened = []
sys.addaudithook(lambda event, args: event.startswith(("socket.", "_thread.start", "subprocess."))
                 and opened.append(event))
import board_gateway

job = json.load(sys.stdin)
if job["missing"] == "transcription":
    import homecare_api
    homecare_api.READS.pop("transcript-segments")
elif job["missing"] == "summary":
    import pharmacy_conversation
    pharmacy_conversation.PURPOSE.schema["properties"]["fields"]["items"]["properties"]["field"]["enum"].pop()
elif job["missing"] == "qr":
    import pharmacy_api
    pharmacy_api.WRITES.pop("prescription.scan")
elif job["missing"] == "notebook":
    import pharmacy_api
    del pharmacy_api.read_session.techo.parse
gateway = board_gateway.Gateway(folder / job["root"], folder / "fictional.db", job["operations"])
if job["broken"]:
    def fail(*args):
        raise RuntimeError(job["broken"])
    board_gateway.board.ChatHandler.do_GET = fail
dispatched = []
class Counted(board_gateway._Request):
    def __init__(self, server, method, target, headers, content):
        dispatched.append(method + " " + target)
        super().__init__(server, method, target, headers, content)
board_gateway._Request = Counted
csrf = ""
if not job["broken"]:
    csrf = json.loads(gateway.request("GET", "api/session", {}, "")["body"])["csrf"]
    dispatched.clear()
replies = []
for method, target, headers, body in job["requests"]:
    if headers is None:
        headers = {"content-type": "application/json", "x-mcs-csrf": csrf} if method in ("POST", "conversation", "qr_practice") else {}
    if method == "conversation":
        replies.append(gateway.conversation(headers, body))
    elif method == "qr_practice":
        replies.append(gateway.qr_practice(headers, body))
    else:
        replies.append(gateway.request(method, target, headers, body))
gateway.close()
print(json.dumps({"replies": replies, "dispatched": dispatched, "opened": opened, "example": gateway.example}))
"""
MARKER = "synthetic-marker"
OPEN = json.dumps({"sample": "visit-conversation", "version": 1, "actor": 1, "patient": 1, "visit": 1,
                   "action": "open"})


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def start(self, requests, *, root="demo", broken="", missing=""):
        (self.folder / "demo").mkdir(mode=0o700)
        (self.folder / "other").mkdir(mode=0o700)
        snapshot = self.folder / "fictional.db"
        snapshot.write_bytes(fixture.approved_seed())
        snapshot.chmod(0o600)
        table = fixture.operations.load()
        known = {row for name in ("read", "write", "simulate", "replay", "deny") for row in table[name]}
        job = {"root": root, "broken": broken, "missing": missing, "requests": requests,
               "operations": fixture.operations.select(known, table)[0]}
        env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "TMPDIR": str(self.folder),
               "MCS_ROOT": str(self.folder / "demo")}
        return subprocess.run([sys.executable, "-IB", "-c", CHILD, str(REPO), str(self.folder)], env=env,
                              cwd=self.folder, input=json.dumps(job), capture_output=True, text=True, check=False)

    def answers(self, *requests, **options):
        result = self.start(requests, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_the_demo_disables_private_drafts_and_context_review(self):
        found = self.answers(["GET", "api/session", None, ""],
                             ["POST", "api/hc/editor-draft", None, "{}"],
                             ["POST", "api/ops/context-recheck.preview", None, "{}"],
                             ["POST", "api/ops/context-recheck.confirm", None, "{}"])
        session, *private = found["replies"]
        self.assertIs(json.loads(session["body"])["editor_drafts"], False)
        self.assertEqual(found["dispatched"], ["GET api/session"])
        self.assertEqual([reply["status"] for reply in private], [403, 403, 403])

    def test_the_conversation_never_dispatches_a_board_operation(self):
        found = self.answers(
            ["conversation", "", None, OPEN],
            ["conversation", "", {"content-type": "application/json"}, OPEN],
            ["conversation", "", None, OPEN[:-1] + ', "patient": 1}'],
            ["conversation", "", None, "あ" * 21846],
            ["POST", "api/demo/conversation", None, OPEN],
            ["POST", "api/hc/inference.start", None, OPEN],
            ["POST", "api/hc/audio.transcribe", None, OPEN],
            ["GET", "api/hc/transcript-segments?visit=1&audio=1&version=1", None, ""],
        )
        self.assertEqual([r["status"] for r in found["replies"]], [200, 403, 400, 413, 403, 403, 403, 403])
        self.assertEqual(found["opened"], [])
        self.assertEqual(found["dispatched"], [])

    def _unsupported(self, feature):
        found = self.answers(["conversation", "", None, OPEN], missing=feature)
        self.assertNotIn("conversation", found["example"])
        self.assertEqual(found["example"]["conversation_unavailable"], feature)
        self.assertEqual(found["replies"][0]["status"], 403)
        self.assertEqual(found["dispatched"], [])

    def test_missing_segments_route_disables_the_example(self):
        self._unsupported("transcription")

    def test_a_changed_record_schema_disables_the_example(self):
        self._unsupported("summary")

    def _unsupported_qr(self, feature):
        body = json.dumps({"sample": "rx-qr-review", "version": 1, "actor": 1, "patient": 1, "action": "open"})
        found = self.answers(["qr_practice", "", None, body], ["GET", "api/chats", None, ""], missing=feature)
        self.assertNotIn("qr_practice", found["example"])
        self.assertEqual(found["example"]["qr_practice_unavailable"], "qr_reader_unavailable")
        self.assertEqual([r["status"] for r in found["replies"]], [403, 200])
        self.assertEqual(found["dispatched"], ["GET api/chats"])
        self.assertEqual(found["opened"], [])

    def test_prescriptions_without_a_scan_route_do_not_enable_qr_practice(self):
        self._unsupported_qr("qr")

    def test_a_prescription_reader_alone_cannot_offer_notebook_results(self):
        self._unsupported_qr("notebook")

    def test_synthetic_qr_review_and_document_draft_handoff_refuse_real_delivery(self):
        base = {"sample": "rx-qr-review", "version": 1, "actor": 1, "patient": 1}
        opened = self.answers(
            ["qr_practice", "", None, json.dumps({**base, "action": "open"})],
            ["qr_practice", "", {"content-type": "application/json"}, json.dumps({**base, "action": "open"})],
            ["POST", "api/demo/qr-practice", None, json.dumps({**base, "action": "open"})],
            ["qr_practice", "", None, json.dumps({**base, "patient": 2, "action": "open"})],
        )
        self.assertEqual([r["status"] for r in opened["replies"]], [200, 403, 403, 409])
        self.assertEqual(opened["opened"], [])
        self.assertEqual(opened["dispatched"], [])
        self.assertEqual(opened["example"]["qr_practice"], {"sample": "rx-qr-review", "version": 1})
        first = json.loads(opened["replies"][0]["body"])
        self.assertFalse(first["delivery_allowed"])
        self.assertIn("体験版", first["watermark"])
        self.assertEqual([c["kind"] for c in first["candidates"]], ["prescription_qr", "notebook_qr", "prescription_qr"])

        # Drive a full multi-step review in one isolated gateway session:
        # open -> reject-all -> draft fails (409) -> adopt+edit+reject -> draft succeeds with watermark -> deliver refused (403).
        flow = """
import json, sys
from pathlib import Path
repo, folder = map(Path, sys.argv[1:3])
sys.path[:0] = [str(repo / "mcs"), str(repo)]
sys.path.append(str(repo / "scripts/development/careboard_demo"))
opened = []
sys.addaudithook(lambda event, args: event.startswith(("socket.", "_thread.start", "subprocess.")) and opened.append(event))
import board_gateway
job = json.load(sys.stdin)
gw = board_gateway.Gateway(folder / "demo-flow", folder / "fictional.db", job["operations"])
csrf = json.loads(gw.request("GET", "api/session", {}, "")["body"])["csrf"]
headers = {"content-type": "application/json", "x-mcs-csrf": csrf}
base = {"sample": "rx-qr-review", "version": 1, "actor": 1, "patient": 1}
r_open = gw.qr_practice(headers, json.dumps({**base, "action": "open"}))
d_open = json.loads(r_open["body"])
req = d_open["request"]
# Reject all -> draft must be refused with 409 no_adopted_facts.
r_rej = gw.qr_practice(headers, json.dumps({**base, "action": "save", "request": req,
    "fields": {"rx_primary": "rejected"}, "values": {}}))
d_rej = json.loads(r_rej["body"])
r_empty_draft = gw.qr_practice(headers, json.dumps({**base, "action": "draft", "request": d_rej["request"],
    "doc_kind": "pharmacy.report"}))
# Save accepted + edited + rejected -> only accepted and edited enter draft.
c0 = d_open["candidates"][0]["proposed_text"]
r_save = gw.qr_practice(headers, json.dumps({**base, "action": "save", "request": d_rej["request"],
    "fields": {"rx_primary": "accepted", "notebook_dispensing": "edited", "rx_caution": "rejected"},
    "values": {"rx_primary": c0, "notebook_dispensing": "見本訂正: 朝カレンダーで確認済み"}}))
d_save = json.loads(r_save["body"])
r_draft = gw.qr_practice(headers, json.dumps({**base, "action": "draft", "request": d_save["request"],
    "doc_kind": "pharmacy.plan"}))
d_draft = json.loads(r_draft["body"])
r_deliver = gw.qr_practice(headers, json.dumps({**base, "action": "deliver", "request": d_draft["request"]}))
r_send = gw.qr_practice(headers, json.dumps({**base, "action": "send", "request": d_draft["request"]}))
r_final = gw.qr_practice(headers, json.dumps({**base, "action": "finalize", "request": d_draft["request"]}))
gw.close()
print(json.dumps({
    "opened": opened,
    "empty_draft": r_empty_draft,
    "draft_status": r_draft["status"],
    "draft": d_draft["draft"],
    "refusals": [r_deliver, r_send, r_final],
}))
"""
        (self.folder / "demo-flow").mkdir(mode=0o700, exist_ok=True)
        snapshot = self.folder / "fictional.db"
        snapshot.write_bytes(fixture.approved_seed())
        snapshot.chmod(0o600)
        table = fixture.operations.load()
        known = {row for name in ("read", "write", "simulate", "replay", "deny") for row in table[name]}
        ops = fixture.operations.select(known, table)[0]
        env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "TMPDIR": str(self.folder),
               "MCS_ROOT": str(self.folder / "demo-flow")}
        proc = subprocess.run([sys.executable, "-IB", "-c", flow, str(REPO), str(self.folder)],
                              env=env, cwd=self.folder, input=json.dumps({"operations": ops}),
                              capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["opened"], [])
        self.assertEqual(out["empty_draft"]["status"], 409)
        self.assertEqual(json.loads(out["empty_draft"]["body"])["error"], "no_adopted_facts")
        self.assertEqual(out["draft_status"], 200)
        draft = out["draft"]
        self.assertEqual(draft["doc_kind"], "pharmacy.plan")
        self.assertTrue(draft["is_demo"])
        self.assertFalse(draft["confirmed"])
        self.assertFalse(draft["finalized"])
        self.assertFalse(draft["delivery_allowed"])
        self.assertIn("体験版", draft["watermark"])
        self.assertIn("体験版", draft["preview_text"])
        self.assertIn("見本訂正: 朝カレンダーで確認済み", draft["preview_text"])
        self.assertNotIn("見本錠Ｂ １０ｍｇ", draft["preview_text"])
        self.assertEqual(draft["excluded_count"], 1)
        for reply in out["refusals"]:
            self.assertEqual(reply["status"], 403)
            body = json.loads(reply["body"])
            self.assertEqual(body["error"], "demo_delivery_refused")
            self.assertFalse(body["delivery_allowed"])

    def test_the_board_answers_and_keeps_its_own_checks_without_a_listener(self):
        memo = json.dumps({"actor": 1, "visit": 1, "body": "見本のメモ", "expected_memo_id": 0})
        found = self.answers(
            ["GET", "api/hc/patients", None, ""],
            ["POST", "api/hc/visit_memo.add", None, memo],
            ["GET", "api/hc/visits?patient=1", None, ""],
            ["POST", "api/hc/visit_memo.add", {"content-type": "application/json", "x-mcs-csrf": "wrong"}, memo],
            ["POST", "api/hc/visit_memo.add", None, '{"actor": 1, "visit": 1, "body": "\\ud800", "expected_memo_id": 1}'],
        )
        replies = found["replies"]
        self.assertEqual([reply["status"] for reply in replies], [200, 200, 200, 403, 400])
        self.assertEqual(len(json.loads(replies[0]["body"])["items"]), 100)
        self.assertEqual(json.loads(replies[2]["body"])["items"][0]["memo"]["latest"]["body"], "見本のメモ")
        self.assertEqual(found["opened"], [])

    def test_contact_and_pharmacy_routes_preserve_session_and_write_checks(self):
        requests = [
            ["GET", "api/hc/contact-topics?patient=1&recipient_kind=patient&recipient_id=1", None, ""],
            ["GET", "api/hc/pharmacy/life-support?patient=1", None, ""],
            ["POST", "api/hc/contact.topics", {"content-type": "application/json", "x-mcs-csrf": "wrong"}, "{}"],
            ["GET", "api/hc/pharmacy/onsite-checks?patient=1&actor=1&visit=1&version=1&scope=all", None, ""],
            ["POST", "api/hc/pharmacy/goal.report", None, '{"actor":1}'],
            ["POST", "api/hc/inference.start", None, "{}"],
        ]
        found = self.answers(*requests)
        self.assertEqual(found["opened"], [])
        self.assertEqual(found["dispatched"], [method + " " + target for method, target, *_ in requests[:-1]])
        replies = found["replies"]
        self.assertEqual([r["status"] for r in replies], [400, 200, 403, 400, 400, 403])
        # The demo has no authenticated staff session. No recipient or call topics may be exposed.
        denied = json.loads(replies[0]["body"])
        self.assertEqual(denied["error"], "actor_required")
        self.assertTrue({"recipient", "items", "total"}.isdisjoint(denied))
        self.assertEqual(json.loads(replies[1]["body"])["patient_id"], 1)
        self.assertEqual([json.loads(r["body"])["error"] for r in replies[3:]],
                         ["auth_required", "auth_required", "demo_unavailable"])

    def test_a_refused_request_never_reaches_the_board(self):
        post = {"content-type": "application/json"}
        cases = [
            (403, ["POST", "api/hc/map.download", None, "{}"]),
            (403, ["GET", "api/ops/statistics", None, ""]),
            (403, ["GET", "api/unknown", None, ""]),
            (403, ["GET", "api/hc/visit_memo.add", None, ""]),
            (403, ["PUT", "api/hc/patients", None, ""]),
            (400, ["POST", "api/hc/map.down\tload", None, "{}"]),
            (400, ["GET", "api/hc/patients\n", None, ""]),
            (400, ["GET", "api/o%70s/statistics", None, ""]),
            (400, ["GET", "/api/hc/patients", None, ""]),
            (400, ["GET", "index.html", None, ""]),
            (400, ["GET", "api/hc/patients#x", None, ""]),
            (400, ["GET", "api/hc/patients?q=\ud800", None, ""]),
            (400, ["GET", "api/hc/patients?q=" + "😀" * 4000, None, ""]),
            (400, ["GET", "api/hc/patients?q=" + "😀" * 8000, None, ""]),
            (400, ["GET", "api/hc/patients?" + "a=1&" * 16 + "a=1", None, ""]),
            (414, ["GET", "api/hc/patients?q=" + "x" * 8000, None, ""]),
            (400, ["GET", "api/hc/patients", {"host": "example.invalid"}, ""]),
            (400, ["GET", "api/hc/patients", {"x-mcs-csrf": "x" * 257}, ""]),
            (400, ["GET", "api/hc/patients", {"x-mcs-csrf": "a\nb"}, ""]),
            (400, ["GET", "api/hc/patients", {"x-mcs-csrf": 1}, ""]),
            (400, ["GET", "api/hc/patients", [], ""]),
            (400, ["GET", "api/hc/patients", None, "{}"]),
            (400, ["GET", 1, None, ""]),
            (400, ["POST", "api/hc/task.create", {}, "{}"]),
            (400, ["POST", "api/hc/task.create", {"content-type": "text/plain"}, "{}"]),
            (400, ["POST", "api/hc/task.create", {**post, "x-mcs-scan": "1"}, "{}"]),
            (400, ["POST", "api/hc/task.create", None, '"\ud800"']),
            (400, ["POST", "api/hc/task.create", None, None]),
            (413, ["POST", "api/hc/task.create", None, "あ" * 21846]),
            (413, ["POST", "api/hc/pharmacy/prescription.create", None, "x" * 262145]),
        ]
        found = self.answers(*[request for _, request in cases])
        for (status, request), reply in zip(cases, found["replies"], strict=True):
            with self.subTest(request=str(request)[:80]):
                self.assertEqual(reply["status"], status)
                self.assertEqual(json.loads(reply["body"]),
                                 {"error": "demo_unavailable" if status == 403 else "bad_request"})
        self.assertEqual(found["dispatched"], [])

    def test_the_limits_themselves_are_allowed(self):
        found = self.answers(
            ["GET", "api/hc/patients?".ljust(8000, "x"), None, ""],
            ["GET", "api/hc/patients", {"x-mcs-search": "x" * 6000, "if-none-match": "x" * 256}, ""],
            ["POST", "api/hc/task.create", None, "x" * 65536],
            ["POST", "api/hc/pharmacy/prescription.create", None, "x" * 262144],
        )
        self.assertEqual(len(found["dispatched"]), 4)

    def test_an_unexpected_failure_does_not_repeat_its_reason(self):
        found = self.answers(["GET", "api/hc/patients?q=" + MARKER, None, ""], broken=MARKER)
        reply, = found["replies"]
        self.assertEqual((reply["status"], json.loads(reply["body"])), (500, {"error": "demo_request_failed"}))
        self.assertNotIn(MARKER, json.dumps(reply))

    def test_nothing_is_opened_outside_the_root_of_the_application(self):
        result = self.start([], root="other")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected_application_root", result.stderr)
        self.assertEqual([*(self.folder / "other").iterdir(), *(self.folder / "demo").iterdir()], [])


if __name__ == "__main__":
    unittest.main()
