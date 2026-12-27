"""Exercise the linked-room comparison through the same entry points as the browser."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from access_log import AccessLogError
import homecare_store
import local_chat_homecare as chat
import test_mcs_professionals as fixtures


class TeamRouteTest(unittest.TestCase):
    def setUp(self):
        case = self.case = fixtures.ProfessionalTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.enterContext(patch("mcs_util.load_config_checked", return_value={}))
        case.post(1)
        case.publish()
        case.save(case.read()["items"][0])
        case.post(2, name="合成 改姓")
        case.publish()
        result = case.read("team", extra=f"&actor={case.actor}")
        self.assertEqual(result["projects"], [11, 22])
        self.assertNotIn("本文の固有マーカー", str(result))
        item, = result["items"]
        self.assertEqual(item["kind"], "post")
        self.body = {"actor": case.actor, "patient": case.patient, "action": "spelling", "revision": item["revision"]}

    def save(self, **kwargs):
        return chat.answer(self.case.server, "POST", "patient-professional.review", body=self.body, **kwargs)

    def test_refuses_changed_publication_and_repeat_submission(self):
        with patch.object(chat, "_snapshot_signature", side_effect=["first", "second"]):
            with self.assertRaises(homecare_store.Conflict):
                self.save()
        self.assertEqual(self.case.db.execute("SELECT COUNT(*) FROM patient_team_reviews").fetchone()[0], 0)
        self.assertTrue(self.save()["done"])
        with self.assertRaises(homecare_store.Conflict):
            self.save()
        self.assertEqual(self.case.db.execute("SELECT COUNT(*) FROM patient_team_reviews").fetchone()[0], 1)

    def test_resident_uses_session_and_aggregates_rooms_before_disclosure(self):
        case = self.case
        case.server.tailnet_host = "synthetic.invalid"
        logs, replies, errors = [], [], []
        handler = SimpleNamespace(server=case.server, user={"staff_id": case.actor}, _cookie_header=lambda: "",
                                  _audit=lambda *args, **kwargs: logs.append(kwargs) or True,
                                  _json=lambda *args: replies.append(args), _error=lambda *args: errors.append(args))
        query = f"patient={case.patient}&actor=99999"
        chat.handle(handler, "GET", "team", query)
        self.assertEqual(replies[0][0], 200)
        self.assertNotIn("projects", replies[0][1])
        self.assertEqual(len(logs), 1)
        handler._audit = lambda *args, **kwargs: False
        chat.handle(handler, "GET", "team", query)
        self.assertEqual(errors, [(503, "access_log_unavailable")])
        self.assertEqual(len(replies), 1)
        self.body["actor"] = 99999
        with self.assertRaises(AccessLogError):
            self.save(session_member=case.actor, record_rooms=lambda ids: False)
        rooms = []
        self.save(session_member=case.actor, record_rooms=lambda ids: rooms.append(ids) or True)
        self.assertEqual(rooms, [[11, 22]])
        self.assertEqual(case.db.execute("SELECT actor_staff_id FROM patient_team_reviews").fetchone()[0], case.actor)

    def test_sheet_records_the_union_once_before_returning_counts(self):
        case = self.case
        case.server.tailnet_host = "synthetic.invalid"
        events = []
        handler = SimpleNamespace(server=case.server, user={"staff_id": case.actor}, _cookie_header=lambda: "",
                                  _audit=lambda *args, **kwargs: events.append(("audit", kwargs)) or True,
                                  _json=lambda *args: events.append(args), _error=lambda *args: events.append(args))
        chat.handle(handler, "GET", "sheet", f"patient={case.patient}")
        self.assertEqual([e[0] for e in events], ["audit", 200])
        self.assertEqual(events[0][1]["patients"], [11, 22])
        self.assertEqual(events[1][1]["member_review"]["count"], 1)
        handler._audit = lambda *a, **kw: False
        chat.handle(handler, "GET", "sheet", f"patient={case.patient}")
        self.assertEqual(events[2:], [(503, "access_log_unavailable")])

    def test_revoked_scope_does_not_reveal_or_accept_old_selection(self):
        self.case.server.allowed = {22}
        result = self.case.read("team")
        self.assertEqual(result["projects"], [22])
        self.assertNotIn("合成 改姓", str(result))
        self.assertNotIn("metrics", result)
        with self.assertRaises(homecare_store.Conflict):
            self.save()
