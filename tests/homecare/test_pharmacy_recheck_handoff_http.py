"""#1810 #1819 再照合と指図引継ぎを常駐HTTP入口で通し、資格とログイン境界を確かめる。完全合成。"""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import homecare_links
import homecare_records
import homecare_testkit as kit
import local_chat_homecare
import mcs_local_chat
from test_homecare import TAILNET, enroll_session, resident_request
import test_pharmacy_evidence_resume as evidence
from test_pharmacy_workday import Member


class RecheckHandoffHttp(TestCase):
    """実ハンドラへ Cookie を渡す。listen はせず、準備だけを直接台帳へ行う。"""

    def setUp(self):
        self.enterContext(patch.object(local_chat_homecare, "mcs_patients", lambda snapshot, allowed: [
            {"project_id": 11, "patient_name": "合成 患者"}]))
        self.resume = evidence.ResumeTest("test_basis_and_target_only")
        self.addCleanup(self.resume.doCleanups)
        self.resume.setUp()
        self.db, self.w = self.resume.db, self.resume.w
        homecare_links.link(self.db, self.w.pid, 11, actor=self.w.actor)
        db_path = self.db.execute("PRAGMA database_list").fetchone()[2]
        self.server = SimpleNamespace(
            server_port=8765, token="synthetic-capability", csrf="synthetic-csrf", snapshot="unused", allowed={11},
            homecare=db_path, homecare_registry=kit.REGISTRY, route_settings=None, tailnet_host=TAILNET,
            cmd_int=None, denials=mcs_local_chat.DenialRecords(), mark_activity=lambda: None,
            access_log_dir=Path(db_path).parent)
        owner = SimpleNamespace(db=self.db, pharmacist=self.w.actor)
        self.pharmacist = Member(owner, self.server, "合成 薬剤師", "pharmacist@example.invalid",
                                 "pharmacy.pharmacist")
        self.clerk = Member(owner, self.server, "合成 事務", "clerk@example.invalid")
        self.resume.send = self.send

    def send(self, action, *, ctx=None, allowed=None, cookie=None, **params):
        """ResumeTest の prepare/capture が使う送信先だけを実POSTに差し替える。"""
        self.assertIsNone(ctx)
        self.assertIsNone(allowed)
        body = {**self.resume.base, "actor": self.pharmacist.id, "action": action, **params}
        status, raw = resident_request(self.server, "POST", "/api/hc/pharmacy/prescription.recheck", body,
                                       login=self.pharmacist.login, cookie=cookie or self.pharmacist.cookie)
        self.assertEqual(status, 200, raw)
        return json.loads(raw)

    def order(self):
        row = self.db.execute("SELECT order_id,version FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                              (self.resume.rx["prescription_id"],)).fetchone()
        return row[0], row[1]

    def handoff_query(self, *, pharmacist_diff=False):
        order_id, version = self.order()
        if pharmacist_diff:
            return dict(part="pharmacist-diff", id=order_id, patient=self.w.pid)
        return dict(part="handoff", id=order_id, version=version, patient=self.w.pid,
                    prescription=self.resume.rx["prescription_id"],
                    prescription_version=self.resume.rx["version"])

    def order_path(self, query):
        return "pharmacy/dispensing.order?" + urlencode(query)

    def plain_order(self, member):
        order_id, _version = self.order()
        answer = member.read("pharmacy/dispensing.order?" + urlencode({"id": order_id}))
        self.assertNotIn("handoff", answer)
        self.assertNotIn("pharmacist_diff", answer["record"])
        return answer

    def answer_inquiry(self):
        values = dict(patient_id=self.w.pid, prescription_id=self.resume.rx["prescription_id"],
                      kind="proposal", category="residual", target_drug="合成薬A", content="合成提案",
                      rationale="合成理由", to_whom="合成医", channel="phone")
        inquiry = self.w.write("inquiry.save", {"values": values}, actor=self.pharmacist.id)["record"]
        key = inquiry["inquiry_id"]
        sent = self.w.write("inquiry.send", dict(id=key, expected_version=inquiry["version"],
                                                 sent_at="2026-01-06T10:00"),
                            actor=self.pharmacist.id)["record"]
        self.w.write("inquiry.answer", dict(id=key, expected_version=sent["version"],
                                            answered_at="2026-01-06T11:00", answer="合成回答",
                                            answer_source="合成医"), actor=self.pharmacist.id)
        return key

    def capture(self):
        self.resume.count()
        key = self.resume.capture()
        self.assertEqual(self.send("compare", recheck_id=key)["status"], "unchanged")
        return key

    def revoke_pharmacist_qualification(self):
        row = homecare_records.get(self.db, "staff", self.pharmacist.id)
        homecare_records.update(self.db, "staff", self.pharmacist.id, {"qualifications": []},
                                expected_version=row["version"], actor=self.w.actor, registry=kit.REGISTRY)
        self.assertEqual(homecare_records.qualifications(self.db, self.pharmacist.id), [])

    def assert_general_detail_hides_pharmacist_evidence(self, member):
        general = member.read(self.order_path(self.handoff_query()))["handoff"]
        self.assertEqual(general["role"], "general")
        self.assertNotIn("diff", general)
        self.assertNotIn("links", general)
        explicit = member.read(self.order_path(self.handoff_query(pharmacist_diff=True)))["record"]
        self.assertNotIn("pharmacist_diff", explicit)
        self.plain_order(member)

    def test_revoked_qualification_makes_compare_uncomparable_and_hides_handoff_evidence(self):
        inquiry = self.answer_inquiry()
        key = self.capture()
        view = self.pharmacist.read(self.order_path(self.handoff_query()))["handoff"]
        self.assertEqual(view["role"], "pharmacist")
        self.assertIn("diff", view)
        self.assertTrue(any(row["kind"] == "inquiry" and row["inquiry_id"] == inquiry for row in view["links"]))
        self.assertIn("pharmacist_diff", self.pharmacist.read(self.order_path(self.handoff_query(pharmacist_diff=True)))["record"])
        self.assert_general_detail_hides_pharmacist_evidence(self.clerk)

        self.revoke_pharmacist_qualification()
        lost = self.send("compare", recheck_id=key)
        self.assertEqual(lost, dict(
            status="uncomparable", comparable=False, revision_changed=None, boundary_reasons=["fetch_failed"],
            targets={}, groups={}, shared_rps={}))
        self.assert_general_detail_hides_pharmacist_evidence(self.pharmacist)

    def test_new_cookie_cannot_compare_and_signout_retires_the_old_cookie(self):
        key = self.capture()
        second, _staff = enroll_session(self.server, self.pharmacist.login)
        foreign = self.send("compare", cookie=second, recheck_id=key)
        self.assertEqual(foreign["status"], "uncomparable")
        self.assertFalse(foreign["comparable"])
        self.assertEqual(self.send("compare", recheck_id=key)["status"], "unchanged")

        status, answer = self.pharmacist.call("POST", "session.signout", {})
        self.assertEqual((status, answer), (200, {"revoked": True}))
        order_id, _version = self.order()
        for method, path, body in (
                ("GET", f"/api/hc/pharmacy/dispensing.order?id={order_id}", None),
                ("POST", "/api/hc/pharmacy/prescription.recheck",
                 {**self.resume.base, "action": "compare", "recheck_id": key})):
            with self.subTest(method=method, path=path):
                status, _raw = resident_request(self.server, method, path, body,
                                                login=self.pharmacist.login, cookie=self.pharmacist.cookie)
                self.assertEqual(status, 403)
        self.assertEqual(self.send("compare", cookie=second, recheck_id=key)["status"], "uncomparable")
