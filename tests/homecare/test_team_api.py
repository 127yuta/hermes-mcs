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

    def test_link_and_end_cannot_span_publication_change(self):
        case = self.case
        key = case.linked()[0]["professional_id"]
        with patch.object(chat, "_snapshot_signature", side_effect=["first", "second"]):
            with self.assertRaises(homecare_store.Conflict):
                case.end(key)
        self.assertEqual(case.linked()[0]["professional_id"], key)
        case.end(key)
        choice, = case.read()["items"]
        with patch.object(chat, "_snapshot_signature", side_effect=["first", "second"]):
            with self.assertRaises(homecare_store.Conflict):
                case.save(choice)
        self.assertEqual(case.linked(), [])
        self.assertTrue(case.save(choice)["professional_id"])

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

    def test_personal_deferral_and_changed_order_reach_the_embedded_view(self):
        case = self.case
        query = f"&actor={case.actor}"
        before = case.read("team", extra=query)
        self.assertEqual(before["metrics"]["oldest"]["patient_id"], case.patient)
        self.assertEqual(before["metrics"]["oldest"]["project_id"], 11)
        self.assertIsNone(before["metrics"]["sweep_seconds"])
        self.assertEqual(case.read("sheet", extra=query)["member_review"]["count"], 1)
        self.body["action"] = "later"
        self.save()
        updated = case.read("team", extra=query)
        self.assertNotEqual(before["page_revision"], updated["page_revision"])
        self.assertTrue(updated["items"][0]["deferred"])
        self.assertNotIn("member_review", case.read("sheet", extra=query))
        embedded = case.read("patient", extra=f"&visits=1{query}")["register"]["visits"]
        self.assertEqual(embedded["params"]["actor"], str(case.actor))
        self.assertEqual(case.read("sheet")["member_review"]["count"], 1)

    def test_phone_version_matches_displayed_number_only(self):
        import homecare_organizations as organizations

        case = self.case
        with homecare_store.transaction(case.db):
            org = organizations.create_tx(case.db, dict(name="合成事業所", kind="other", phone="000"), actor=case.actor)
            oid = org["organization_id"]
            contact = organizations.add_contact_tx(case.db, dict(organization_id=oid, name="合成 花子", phone="111"),
                                                   actor=case.actor)["contact_id"]
            link = organizations.link_tx(case.db, dict(patient_id=case.patient, organization_id=oid,
                                                       contact_id=contact, relation="other", started_on="2020-01-01"),
                                         actor=case.actor)["link_id"]
        def versions():
            return {v["contact_id"]: v["version"] for v in case.read("team")["phone_versions"] if v["link_id"] == link}

        old, = case.read("patient-organizations", extra="&professionals=1")["items"]
        self.assertEqual(versions(), {None: old["phone_version"], contact: old["contact"]["phone_version"]})
        with homecare_store.transaction(case.db):
            organizations.update_contact_tx(case.db, contact, {"phone": "222"}, expected_version=1, actor=case.actor)
        updated = versions()
        self.assertEqual(updated[None], old["phone_version"])
        self.assertNotEqual(updated[contact], old["contact"]["phone_version"])
        fresh, = case.read("patient-organizations", extra="&professionals=1")["items"]
        self.assertEqual(updated[contact], fresh["contact"]["phone_version"])

    def test_directory_omits_contact_details_and_revisions(self):
        case = self.case
        result = chat.answer(case.server, "GET", "team", query=f"actor={case.actor}&limit=1")
        item, = result["items"]
        self.assertFalse({"phone", "contacts", "revision", "actions", "history", "proposal"} & item.keys())
        self.assertNotIn("phone_versions", result)
        self.assertTrue(result["page_revision"])

    def test_only_explicit_patient_relationship_has_priority(self):
        from homecare_team_view import _ordering
        common = dict(pending=True, next_visit="2027-01-01", patient_id=1, project_id=11, kind="post",
                      registered=True, change_key="test")
        by_title = dict(common, role="医師", professional_id=1)
        other = dict(common, role="看護師", professional_id=2, phone={"relation": "nursing"})
        self.assertLess(_ordering(other), _ordering(by_title))
        self.assertLess(_ordering(dict(by_title, phone={"relation": "physician"})), _ordering(other))
