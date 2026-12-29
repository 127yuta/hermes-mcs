"""#585 E2の10→02。代行者の予定・現地確認を薬局内の監査や条件の違う実績と区別する。"""
import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import homecare_api
import homecare_inference
import homecare_keypersons
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_visit_effort
from rx_testkit import line
from wish_testkit import World

DENIED = TestCase().assertRaisesRegex
CASES = json.loads((Path(__file__).resolve().parents[2] / "evaluation/previsit_workflows.json").read_text())["cases"]


def _key():
    return f"{int(time.time() * 1000)}-{uuid4().hex}"


class _Appointment(World):
    def __init__(self, db, code):
        self.db, self.allowed = db, {11}
        self.actor = kit.first_staff(db)["staff_id"]
        self.deputy = kit.staff(db, self.actor, "合成 代行", ("pharmacy.pharmacist",))["staff_id"]
        self.day = CASES[code]["day"]
        self.patient = kit.patient(db, self.actor, name=CASES[code]["patient"])["patient_id"]
        kit.links.link(db, self.patient, 11, actor=self.actor)

    def write(self, op, **body):
        return homecare_api.write(self.db, op, dict(actor=self.actor, **body), **self._context(self.actor))

    def visit(self, staff, clock, **values):
        fields = dict(patient_id=self.patient, staff_id=staff, kind="pharmacy.home_visit",
                      visit_date=self.day, start_time=clock)
        return self.write("visit.create", values=fields | values)["record"]

    def schedule(self, who):
        data = homecare_api.read(self.db, "schedule", dict(date=self.day, actor=who), **self._context(who))
        target, = [r for r in data["visits"] if r["visit_id"] == self.pm["visit_id"]]
        return target

    def questions(self):
        return self.read("onsite-checks", who=self.deputy, actor=self.deputy, visit=self.pm["visit_id"],
                         version=self.pm["version"], scope="all")["items"]

    def check(self, row, **values):
        return self.save("onsite.save", who=self.deputy, patient=self.patient, visit=self.pm["visit_id"],
                         scope="all", expected_visit_version=self.pm["version"], expected_version=row["version"],
                         key=row["key"], revision=row["revision"], values=values, request_key=_key())

    def plan(self):
        for row in self.questions():
            self.check(row, action="plan", methods=["present", "physical"], reason="家族同席で現物を確認")

    def finish(self, start, end):
        self.pm = homecare_api.write(self.db, "visit.update", dict(actor=self.deputy, id=self.pm["visit_id"],
            values=dict(status="done", actual_start_time=start, actual_end_time=end),
            expected_version=self.pm["version"]), **self._context(self.deputy))["record"]


def _audit(w, drug):
    receipt = w.save("receipt.record", values=dict(patient_id=w.patient, channel="fax", received_at=w.day + "T08:00"))
    rid = w.save("prescription.create", values=dict(patient_id=w.patient, issued_on=w.day, institution="合成病院",
                 prescription_kind="regular", lines=[line(drug, days=7)], prep_groups=[], mixes=[]))["prescription_id"]
    w.save("receipt.link", id=receipt["receipt_id"], expected_version=receipt["version"], prescription=rid)
    order, = w.read("dispensing.board", prescription=rid, active=1)["items"]
    episode = w.save("episode.create", values={"visit_id": w.pm["visit_id"]})
    order = w.save("dispensing.schedule", id=order["order_id"], expected_version=order["version"],
                   episode_id=episode["episode_id"], due_on=w.day)
    assert order["step"] == "packaging"
    w.save("dispensing.step", id=order["order_id"], expected_version=order["version"], step="packaging", action="done")
    return order["order_id"]


def _handoff(w, family, topics):
    am = w.visit(w.actor, "09:00", status="done", actual_start_time="09:00", actual_end_time="09:20")
    person = homecare_keypersons.create(w.db, w.patient, dict(name="合成 " + family, relation=family), actor=w.actor)
    contact = dict(recipient_kind="keyperson", recipient_id=person["keyperson_id"])
    for body in topics:
        w.write("visit_carryover.add", visit=am["visit_id"], body=body)
        w.write("contact.record", patient=w.patient, values=dict(contact, purpose="core.other", direction="out",
                channel="phone", contacted_at=w.day + "T10:15", result="waiting", memo=body))
    page = homecare_api.read(w.db, "contact-topics", dict(patient=w.patient, **contact), **w._context(w.actor))
    replies = []
    for item in page["items"]:
        carry, = [r for r in page["carryovers"] if r["body"] == item["subject"]]
        answer = (dict(answer_kind="none", result="waiting", memo="別袋の中身は返事待ち",
                       next_staff_id=w.actor, due_date=w.day, due_time="11:30") if "別袋" in item["subject"] else
                  dict(answer_kind="direct", result="replied", memo="夕の入替済み"))
        replies.append(dict(thread_id=item["thread_id"], after=item["after"], source_stamp=item["source_stamp"],
                            carryover_id=carry["carryover_id"], source_version=carry["source_version"], **answer))
    w.write("contact.topics", patient=w.patient, common=dict(contact, recipient_version=page["recipient_version"],
            channel="phone", direction="in", contacted_at=w.day + "T10:30"), topics=replies, request_key=_key())


def _check_burden(w, oid, minutes, source, bag, evening, packet):
    before = w.schedule(w.deputy)
    assert before["preparation"] == {"stage": "audit", "order_id": oid}
    assert before["visit_history"]["work"]["present"] is False
    assert before["visit_history"]["work"]["discharge"] == 0 and not w.read("discharge")["items"]
    # 退院日の後に資料を受け取っても、訪問の予定と薬局内の進捗は変更しない。
    header = w.save("discharge.save", expected_version=0, values=dict(patient_id=w.patient,
        hospital="合成病院", received_on=w.day, discharged_on=source[:10],
        document="退院一覧に" + bag + "なし", document_version=1))
    details = w.read("discharge")["items"][0]["details"]
    assert details["received_on"] == w.day and details["discharged_on"] == source[:10]
    w.save("discharge.save", expected_version=0, values=dict(patient_id=w.patient, drug=bag,
        transition_id=header["root_id"], transition_version=header["version"], state="unchecked", reason=source))
    w.plan()
    target = w.schedule(w.deputy)
    history = target["visit_history"]
    assert target["planned_minutes"] == minutes and target["preparation"] == before["preparation"]
    assert history["source"] is None and history["work"]["discharge"] == 1
    assert history["joined"] and history["count"] == 0 and "median" not in history
    assert history["excluded"] == {"planned": 1, "round": 1, "joined": 1}
    assert history["work"]["present"] is True and w.schedule(w.actor)["visit_history"]["work"]["present"] is None
    with patch.object(pharmacy_visit_effort, "reference", side_effect=sqlite3.OperationalError):
        unavailable = w.schedule(w.deputy)
        assert unavailable["visit_history"] == {"status": "unavailable", "work": history["work"]}
        assert unavailable["preparation"] == target["preparation"] and unavailable["planned_minutes"] == minutes
    assert w.schedule(w.deputy)["visit_history"] == history
    planned = w.questions()
    assert {r["title"]: r["phone"]["confirmed"] for r in planned} == {evening: True, packet: False}
    assert all(not r["answered"] and r["order"] == "unknown" for r in planned)
    with DENIED(ValueError, "invalid_fields"):
        w.check(planned[0], action="checked", note="予定のまま")


def _revisit(w, start, end, minutes, place, evening, packet, oid):
    # 実績の境界が同時という異常を注入。予定時刻や家族の返事では前後を補わない。
    w.finish("09:20", end)
    w.plan()
    stale, other = w.questions()
    assert stale["order"] == other["order"] == "unknown"
    with DENIED(ValueError, "invalid_fields"):
        w.check(stale, action="checked", note="順序不明")
    w.finish(start, end)
    with DENIED(homecare_store.Conflict, "version_conflict"):
        w.check(stale, action="checked", note="訂正前の行")
    w.plan()
    current = w.questions()
    assert {r["title"] for r in current} == {evening, packet}
    for row in current:
        assert row["order"] == "earlier"
        if row["title"] == evening:
            w.check(row, action="checked", note=place + "で家族同席で水曜夕を現認")
        else:
            w.check(row, action="missed", note="別袋が見つからず持越し")
            with DENIED(homecare_store.Conflict, "version_conflict"):
                w.check(row, action="checked", note="別端末の古い入力")
    left, = w.questions()
    assert left["title"] == packet and left["carried_note"] == "別袋が見つからず持越し"
    done = w.schedule(w.deputy)
    assert (done["planned_minutes"], done["actual_start_time"], done["actual_end_time"]) == (minutes, start, end)
    assert done["patient_id"] == w.patient and "visit_history" not in done
    assert w.read("dispensing.order", id=oid)["record"]["step"] == "audit"
    assert w.read("discharge")["counts"]["pending"] == 1


def _exercise(db, code, start, minutes, place, drug, bag, family):
    case = CASES[code]
    assert f"{start}から{minutes}分" in case["sources"][code + "-plan"]
    at = {task: datetime.fromisoformat(check["at"] + "+09:00") for check in case["checkpoints"] for task in check["tasks"]}
    with patch.object(homecare_visits, "site_today", return_value=case["day"]), \
            patch.object(homecare_visits, "site_now", return_value=at["10"]) as now, \
            patch.object(homecare_inference, "ask", side_effect=AssertionError("推論停止中")) as ask:
        w = _Appointment(db, code)
        pair = [{"staff_id": w.actor}]
        prior = at["10"].date() - timedelta(days=17)
        round_day = (prior + timedelta(days=1)).isoformat()
        w.visit(w.deputy, "10:00", visit_date=prior.isoformat(), planned_minutes=40, companions=pair)
        facility = kit.old_row(db, "facilities", name="合成施設")
        group = kit.old_row(db, "visit_rounds", facility_id=facility, round_date=round_day)
        kit.old_row(db, "visits", patient_id=w.patient, staff_id=w.actor, kind="pharmacy.home_visit",
                    visit_date=round_day, status="done", start_time="11:00", actual_start_time="11:00",
                    actual_end_time="11:35", actual_end_next_day=0, round_id=group)
        evening, packet = place + "の" + drug + "の水曜夕", bag + "の別袋"
        _handoff(w, family, (evening, packet))
        w.pm = w.visit(w.deputy, start, planned_minutes=minutes, companions=pair, purpose_note="退院後の現物を家族同席で照合")
        oid = _audit(w, drug)
        _check_burden(w, oid, minutes, case["sources"][code + "-discharge"], bag, evening, packet)
        now.return_value = at["02"]
        _revisit(w, start, at["02"].strftime("%H:%M"), minutes, place, evening, packet, oid)
        ask.assert_not_called()


def test_case_a_burden_and_revisit(db):
    _exercise(db, "A", "15:00", 30, "居間", "合成薬甲", "合成薬乙", "長女")


def test_case_b_burden_and_revisit(db):
    _exercise(db, "B", "16:00", 25, "寝室", "合成薬丁", "合成薬戊", "長男")
