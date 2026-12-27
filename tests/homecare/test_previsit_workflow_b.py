"""#585 E2 合成症例B。代行訪問から実施回の再評価まで同じ患者・台帳で照合する。"""
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import homecare_api
import homecare_carryovers
import homecare_inference
import homecare_keypersons
import homecare_memos
import homecare_testkit as kit
import homecare_visits
import pharmacy_hearings
import pharmacy_home_observations as observations
import pharmacy_life_timeline
import pharmacy_prescriptions as rx
import pharmacy_round_summary
import pharmacy_rounds
import pharmacy_wishes
from round_testkit import Rounds
from rx_testkit import line

CASE = json.loads((Path(__file__).resolve().parents[2] / "evaluation/previsit_workflows.json").read_text("utf-8"))["cases"]["B"]
DAY = CASE["day"]
END = "2027-04-20"
DENIED = TestCase().assertRaises


def _key():
    return f"{int(time.time() * 1000)}-{uuid4().hex}"


class CaseB(Rounds):
    """Keep the round API helpers, replacing their default patient, dates and materials with case B."""

    def __init__(self, db):
        self.db = db
        self.actor = kit.first_staff(db)["staff_id"]
        self.deputy = kit.staff(db, self.actor, name="合成 代行", codes=("pharmacy.pharmacist",))["staff_id"]
        self.allowed = {11}
        self.patient = kit.patient(db, self.actor, name="合成 みどり", address="南棟の自宅",
                                   caution_note="玄関に段差がある。本人が出るまで待つ")["patient_id"]
        self.other = kit.patient(db, self.actor, name="合成 みどり", address="西棟の自宅",
                                 caution_note="呼び鈴が聞こえにくい。到着時は電話する")["patient_id"]
        kit.links.link(db, self.patient, 11, actor=self.actor)
        kit.links.link(db, self.other, 12, actor=self.actor)

    def visit(self, who, at, **values):
        return homecare_visits.create(self.db, kit.REGISTRY, dict(patient_id=self.patient, staff_id=who,
            kind="pharmacy.home_visit", start_time=at, planned_minutes=25, visit_date=DAY) | values, actor=self.actor)

    def onsite(self, **params):
        return self.read("onsite-checks", who=self.deputy, visit=self.pm["visit_id"], version=self.pm["version"],
                         actor=self.deputy, scope="all", handoff="1", **params)

    def check(self, row, **values):
        return self.save("onsite.save", who=self.deputy, patient=self.patient, visit=self.pm["visit_id"],
            expected_visit_version=self.pm["version"], expected_version=row["version"], scope="all",
            key=row["key"], revision=row["revision"], values=values, request_key=_key())

    def phone(self):
        family = homecare_keypersons.create(self.db, self.patient, dict(name="合成 長男", relation="長男"), actor=self.actor)
        person = dict(recipient_kind="keyperson", recipient_id=family["keyperson_id"])
        for subject in ("夕の入替", "別袋"):
            call = dict(person, purpose="core.other", direction="out", channel="phone", contacted_at=DAY + "T10:15",
                        result="waiting", memo=subject)
            homecare_api.write(self.db, "contact.record", dict(actor=self.actor, patient=self.patient, values=call),
                               **self._context(self.actor))
        source = homecare_api.read(self.db, "contact-topics", dict(patient=self.patient, **person), **self._context(self.actor))
        common = dict(person, recipient_version=source["recipient_version"], channel="phone", direction="in",
                      contacted_at=DAY + "T10:30")
        topics = []
        for item in source["items"]:
            bag = item["subject"] == "別袋"
            carry, = [c for c in source["carryovers"] if ("別袋" in c["body"]) == bag]
            answer = (dict(answer_kind="none", result="waiting", memo="別袋の中身は返事待ち",
                           next_staff_id=self.actor, due_date=DAY, due_time="11:30") if bag else
                      dict(answer_kind="direct", result="replied", memo="夕の入替済み"))
            topics.append(dict(thread_id=item["thread_id"], after=item["after"], source_stamp=item["source_stamp"],
                               carryover_id=carry["carryover_id"], source_version=carry["source_version"], **answer))
        homecare_api.write(self.db, "contact.topics", dict(actor=self.actor, patient=self.patient, common=common,
                           topics=topics, request_key=_key()), **self._context(self.actor))

    def witness(self, visit, timing, clock):
        target, = self.read("home-observations", who=visit["staff_id"])["targets"]
        values = dict(patient_id=self.patient, visit_id=visit["visit_id"], visit_version=visit["version"],
                      place_kind="calendar", place="寝室", timing=timing, starts_on=DAY, ends_on=DAY,
                      source="direct", result="set", precision="minute", observed_at=DAY + "T" + clock,
                      targets=[{k: target[k] for k in (*observations._IDS, "digest")}])
        self.save("home-observation.save", who=visit["staff_id"], values=values, expected_version=0, request_key=_key())

    def handoff(self):
        self.visit(self.deputy, "10:00", visit_date="2027-03-28", companions=[{"staff_id": self.actor}], planned_minutes=40)
        facility = kit.old_row(self.db, "facilities", name="合成施設")
        visit_round = kit.old_row(self.db, "visit_rounds", facility_id=facility, round_date="2027-03-29")
        kit.old_row(self.db, "visits", patient_id=self.patient, staff_id=self.actor, kind="pharmacy.home_visit",
                    visit_date="2027-03-29", status="done", start_time="11:00", actual_start_time="11:00",
                    actual_end_time="11:35", actual_end_next_day=0, round_id=visit_round)
        header = self.save("discharge.save", expected_version=0, values=dict(patient_id=self.patient,
            hospital="合成病院", received_on="2027-04-10", discharged_on="2027-04-10",
            document="退院一覧に合成薬戊なし", document_version=1))
        self.save("discharge.save", expected_version=0, values=dict(patient_id=self.patient, drug="合成薬戊",
            transition_id=header["root_id"], transition_version=header["version"], state="unchecked",
            reason=CASE["sources"]["B-discharge"]))
        self.prescribe(DAY, line("合成薬丁", started_on=DAY, days=1, timings=["morning", "noon", "evening"],
                                 per_day=3, amount="3", usage="毎食後"))
        self.am = self.visit(self.actor, "09:00", status="done", actual_start_time="09:00", actual_end_time="09:20")
        self.witness(self.am, "morning", "09:10")
        for body in ("寝室の合成薬丁は水曜夕を確認", "合成薬戊の別袋の中身を確認"):
            homecare_carryovers.add(self.db, self.am["visit_id"], {"body": body}, actor=self.actor)
        self.phone()
        self.pm = self.visit(self.deputy, "16:00", companions=[{"staff_id": self.actor}],
                             purpose_note="退院後の現物を家族同席で照合")
        self.allowed = {11, 12}
        before = self.onsite()
        assert before["handoff"]["patient_id"] == self.patient
        assert before["visit"]["staff_id"] == self.deputy and before["visit"]["visit_id"] == self.pm["visit_id"]
        assert before["handoff"]["caution_note"] == "玄関に段差がある。本人が出るまで待つ"
        assert before["handoff"]["caution_note"] in CASE["sources"]["B-id"]
        assert "呼び鈴" not in str(before)
        with DENIED(ValueError):
            self.onsite(patient=self.other)
        with DENIED(ValueError):
            self.read("onsite-checks", visit=self.pm["visit_id"], version=1, actor=self.actor, scope="all", handoff="1")
        self.allowed = {12}
        with DENIED(ValueError):
            self.onsite()
        self.allowed = {11}
        assert [r["order"] for r in self.onsite()["items"]] == ["unknown", "unknown"]
        for row in self.onsite()["items"]:
            self.check(row, action="plan", methods=["present", "physical"], reason="家族の報告だけでは未確認")
        plan = homecare_api.read(self.db, "schedule", {"date": DAY, "actor": self.deputy}, **self._context(self.deputy))
        target, = [r for r in plan["visits"] if r["visit_id"] == self.pm["visit_id"]]
        history = target["visit_history"]
        assert target["planned_minutes"] == 25 and history["joined"] and history["work"]["present"]
        assert history["count"] == 0 and "median" not in history
        assert history["excluded"] == {"round": 1, "planned": 1, "joined": 1}
        assert {r["title"]: r["phone"]["confirmed"] for r in self.onsite()["items"]} == {
            "寝室の合成薬丁は水曜夕を確認": True, "合成薬戊の別袋の中身を確認": False}
        assert all(not r["answered"] for r in self.onsite()["items"])

    def lunch(self):
        homecare_keypersons.create(self.db, self.patient, dict(name="合成 通所職員", relation="通所職員"), actor=self.actor)

        def read(day=DAY):
            return self.read("life-support", day=day)

        def apply(op, **fields):
            return self.save(op, values=dict(patient_id=self.patient, **fields), expected_version=0,
                             request_key=_key(), revision=read()["revision"])

        people = {r["supporter"]: r for r in read()["supporters"]}
        for role, who in (("prepare", "合成 長男"), ("carry", "合成 みどり"), ("assist", "合成 通所職員")):
            rule = apply("life-rule.save", role=role, weekdays=[2], starts_on="2027-04-01", ends_on="2027-04-30",
                         scene="lunch", time_band="noon", place="通所先", source=CASE["sources"]["B-rule"], **people[who])
            if role != "carry":
                apply("life-exception.save", rule_id=rule["rule_id"], rule_version=1, day=DAY,
                      kind="closed" if role == "assist" else "away", status="confirmed", reason=CASE["sources"]["B-exception"])
        today = {r["role"]: r for r in read()["items"]}
        assert not today["assist"]["supporter"] and not today["prepare"]["supporter"]
        assert not read("2027-04-21")["exceptions"]
        assert {r["role"]: r["supporter"] for r in read("2027-04-21")["items"]} == {
            "prepare": "合成 長男", "carry": "合成 みどり", "assist": "合成 通所職員"}

        def daily():
            return self.read("life-timeline", day=DAY)

        target, = [r for r in daily()["items"] if r["timing"] == "noon"]
        for kind, source in (("prepare", "11:40 長男が出発前に準備"), ("carry", "本人が親族の家へ持参したと申告")):
            values = dict(patient_id=self.patient, prescription_id=target["prescription_id"], prescription_version=1,
                          position=1, day=DAY,
                          timing="noon", kind=kind, source=source, cancelled=False)
            body = dict(values=values, revision=daily()["revision"], expected_version=0, request_key=_key())
            saved = self.save("life-event.save", **body)
            assert self.save("life-event.save", **body) == saved
        row, = [r for r in daily()["items"] if r["timing"] == "noon"]
        assert sorted(e["kind"] for e in row["events"]) == ["carry", "prepare"] and not row["uses"]
        with patch.object(pharmacy_life_timeline, "compare", side_effect=sqlite3.OperationalError):
            unavailable = self.onsite()["handoff"]
            assert "support" in unavailable["unavailable"] and "support" not in unavailable
        lunch, = [r for r in self.onsite()["handoff"]["support"]["items"] if r["timing"] == "noon"]
        assert (lunch["carried"], lunch["used"]) == (1, 0)

    def prescribe(self, day, *lines):
        values = dict(patient_id=self.patient, issued_on=day, lines=[dict(row, rp_no=i) for i, row in enumerate(lines, 1)])
        return rx.create(self.db, values, actor=self.actor)["prescription_id"]

    def revisit(self):
        assert [r["timing"] for r in observations.history(self.db, self.patient) if r["witnessed"]] == ["morning"]
        old = self.onsite()["items"][0]
        with DENIED(ValueError):
            self.check(old, action="checked", note="予定だけでは未確認")
        self.pm = homecare_visits.update(self.db, kit.REGISTRY, self.pm["visit_id"],
            dict(status="done", actual_start_time="16:00", actual_end_time="16:20"),
            expected_version=self.pm["version"], actor=self.deputy)
        with DENIED(ValueError):
            self.check(old, action="checked", note="古い画面")
        for row in self.onsite()["items"]:
            assert row["order"] == "earlier"
            self.check(row, action="plan", methods=["present", "physical"], reason="家族と現物を照合")
        for row in self.onsite()["items"]:
            if "合成薬丁" in row["title"]:
                self.check(row, action="checked", note="家族同席で寝室の水曜夕を現認")
            else:
                self.check(row, action="missed", note="別袋が見つからず持越し")
        self.witness(self.pm, "evening", "16:10")
        assert {(r["visit_id"], r["timing"]) for r in observations.history(self.db, self.patient) if r["witnessed"]} == {
            (self.am["visit_id"], "morning"), (self.pm["visit_id"], "evening")}
        assert self.read("discharge")["counts"]["pending"] == 1
        pending, = homecare_api.read(self.db, "contact-followups", {}, **self._context(self.actor))["items"]
        assert pending["patient_id"] == self.patient and pending["due_time"] == "11:30" and "別袋" in pending["memo"]
        left, = self.onsite()["items"]
        assert "合成薬戊" in left["title"] and left["carried_note"] == "別袋が見つからず持越し"

    def wish_and_plan(self):
        words = "夕方の薬は自分で取り出したい"
        visit = self.am["visit_id"]
        homecare_memos.add(self.db, visit, words + "。長男「家の修理に立ち会う」", actor=self.actor)
        material = self.read("hearings", visit=visit, sources="1")
        source, = material["sources"]
        fact = {key: source[key] for key in pharmacy_hearings.ORIGIN}
        fact.update(start=0, end=len(words), speaker="patient", subject="patient", kind="statement",
                    certainty="direct", observed_on=DAY, purposes=["profile", "plan", "record"])
        saved = self.save("hearing.save", patient=self.patient, visit=visit, expected_visit_version=self.am["version"],
                          facts=[fact])
        self.wish_id = self.wish(saved["fact_ids"][0], sharing="internal", purposes=["plan", "record"])
        self.problem = self.save("problem.create", patient_id=self.patient, values={
            "title": "カレンダーの入替", "assessment": "夕方の準備", "assignee": self.actor, "precision": "unknown"})
        draft = self.save("care-plan.create", values={"patient_id": self.patient, "policy": words})
        self.plan = self.save("care-plan.confirm", patient=self.patient, id=draft["plan_id"], expected_version=draft["version"])
        self.revision = self.read("care-plan-revisions", id=self.plan["plan_id"])["revisions"][0]
        self.scope = {"problem": self.problem["problem_id"], "version": self.problem["version"]}

    def propose(self, day, rid=None):
        draft = self.save("inquiry.save", values=dict(patient_id=self.patient, prescription_id=rid, kind="proposal",
            category="support", target_drug="合成薬丁・合成薬己" if rid else "合成薬丁", content="服用時点の見直し",
            rationale="夕方の準備が難しい", channel="phone", to_whom="合成医"))
        return self.save("inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=day + "T08:00")["inquiry_id"]

    def change(self):
        day = "2027-04-16"
        untouched = line("合成薬己", days=7, drug_code="690000002", timings=["evening"], usage="夕食後")
        old = self.prescribe("2027-04-15", line("合成薬丁", days=7, timings=["evening"], usage="夕食後"), untouched)
        rid = self.prescribe(day, untouched, line("合成薬丁", days=7, timings=["morning"], usage="朝食後"))
        ident = self.propose(day, rid)
        later = self.visit(self.actor, "10:00", visit_date="2027-04-19")
        homecare_visits.update(self.db, kit.REGISTRY, later["visit_id"], dict(visit_date=END),
                               expected_version=later["version"], actor=self.actor)

        def reasons(key, pos):
            return self.read("change-reasons", prescription=key, version=1, position=pos)["items"]

        assert not reasons(rid, 2)
        quote = "夕方の準備が難しいため"
        self.save("inquiry.answer", id=ident, expected_version=2, answered_at=day + "T09:00",
                  answer=quote + "、合成薬丁の服用時点を変えました", answer_source="医師に電話で確認")
        link = self.save("change-cause.create", prescription_id=rid, expected_prescription_version=1,
                         inquiry_id=ident, expected_target_version=3)
        assert not reasons(rid, 2)
        reason = self.save("change-reason.create", patient=self.patient, prescription_id=rid, prescription_version=1, position=2,
                  expected_head=0, previous_id=old, previous_position=1, previous_version=1, change_kind="direction",
                  reason_kind="explicit", cause_id=link["cause_id"], target_version=3, source_field="answer",
                  source_quote=quote, speaker="合成医", stated_on=day, confirmation="confirmed")
        item, = reasons(rid, 2)
        assert item["source_quote"] == quote and item["target_version"] == 3
        assert [item["pair"][side]["line"]["usage"] for side in ("before", "after")] == ["夕食後", "朝食後"]
        assert not reasons(rid, 1) and not reasons(old, 1)
        self.reason = reason["reason_id"]
        return ident, rid

    def reassess(self, ident, rid):
        base = dict(patient=self.patient, id=ident, inquiry_version=3, target_version=1, reflection_version=None)
        common = dict(prescription_id=rid, position=2, source_kind="direct", informant="本人", precision="minute")
        first = self.save("outcome.record", **base, expected_version=0, values=dict(common, kind="use", result="used",
                          observed_at="2027-04-16T10:00", evidence="合成薬丁を直接確認"))
        basis = self.read("intervention-rounds", inquiry=ident, inquiry_version=3)
        row = self.save("round.record", patient=self.patient, inquiry=ident, inquiry_version=3,
                        history_version=basis["history_version"], expected_version=basis["revision"],
                        values=dict(state="partial", purpose="自己管理の支援", effective_on="2027-04-16",
                                    performers=[self.deputy], use_ids=[first["outcome_id"]]))
        goal = self.goal(first, review_on=END)
        self.goal(first, goal="薬の文字を確認する", review_on=END)
        self.report(goal, 0, "patient", "まだ袋の文字が読みにくい", observed_on="2027-04-18")
        for version, day in enumerate(("2027-04-17", "2027-04-18"), 1):
            self.save("outcome.record", **base, expected_version=version, values=dict(common, kind="assessment",
                      result="better", use_id=first["outcome_id"], item="準備", value="準備は改善",
                      observed_at=day + "T11:00", evidence="職員の再評価"))
        for num, day in ((2, "2027-04-17"), (3, "2027-04-17"), (4, "2027-04-18"), (5, "2027-04-18")):
            proposal = self.propose(day)
            uses = [] if num == 5 else [self.outcome(proposal, observed_at=day + "T11:00")]
            fields = {2: {}, 3: dict(review_on="2027-04-18"), 4: dict(closed_on=day, closure="hospital"),
                      5: dict(state="unused")}[num]
            self.record(proposal, uses, performers=[self.deputy], effective_on=day, **fields)
            if num == 2:
                self.evaluate(proposal, uses[0], 1, result="uncertain", day="2027-04-18")
        span = {"from": "2027-04-16", "to": END, "as_of": END}
        assert not self.review(**span)["total"]
        report = self.review(who=self.deputy, **span)
        assert report["total"] == len(report["items"]) == 4
        assert {r["category"]: (r["implemented_on"], r["state"]) for r in report["items"]} == {
            "assessed": ("2027-04-16", "partial"), "difficult": ("2027-04-17", "done"),
            "pending": ("2027-04-17", "done"), "closed": ("2027-04-18", "done")}
        assert all(report["counts"][k] == 1 for k in ("assessed", "difficult", "closed", "pending", "overdue", "partial", "unused"))
        detail = dict(detail=row["round_id"], patient=self.patient, revision=report["revision"])
        data = self.review(who=self.deputy, **detail, **span)["detail"]
        assert len(data["goals"]) == 2
        assert [(e["kind"], e["position"]) for e in data["history"]] == [("use", 2), ("assessment", 2), ("assessment", 2)]
        assert [e["value"] for e in data["history"] if e["kind"] == "assessment"] == ["準備は改善"] * 2
        assert [r["words"] for g in data["goals"] for r in g["reports"]] == ["まだ袋の文字が読みにくい"]
        assert [r["source_quote"] for r in data["reasons"]] == ["夕方の準備が難しいため"]
        assert "家の修理" not in str(data) and "呼び鈴" not in str(data)
        self.allowed = {12}
        with DENIED(ValueError):
            self.review(who=self.deputy, **detail, **span)
        assert not self.review(who=self.deputy, **span)["total"]
        self.allowed = {11}
        self.save("change-reason.remove", patient=self.patient, id=self.reason, expected_version=1, withdrawal="根拠の撤回")
        with DENIED(ValueError):
            self.review(who=self.deputy, **detail, **span)
        current = self.review(who=self.deputy, **span)
        assert current["counts"] == report["counts"]
        latest = self.review(who=self.deputy, **span, detail=row["round_id"], patient=self.patient,
                             revision=current["revision"])["detail"]
        assert not latest["reasons"] and latest["history"] == data["history"] and latest["goals"] == data["goals"]


def test_deputy_from_handoff_to_reevaluation_without_inference(db):
    with ExitStack() as stack:
        for module in (pharmacy_round_summary, pharmacy_rounds, pharmacy_wishes):
            stack.enter_context(patch.object(module, "site_today", return_value=END))
        today = stack.enter_context(patch.object(homecare_visits, "site_today", return_value=DAY))
        ask = stack.enter_context(patch.object(homecare_inference, "ask", side_effect=AssertionError("推論停止中")))
        now = stack.enter_context(patch.object(homecare_visits, "site_now"))
        now.return_value = datetime.fromisoformat(DAY + "T15:00+09:00")
        w = CaseB(db)
        w.handoff()
        w.lunch()
        now.return_value = datetime.fromisoformat(DAY + "T16:20+09:00")
        w.revisit()
        w.wish_and_plan()
        today.return_value = END
        now.return_value = datetime.fromisoformat(END + "T18:00+09:00")
        w.reassess(*w.change())
        ask.assert_not_called()
