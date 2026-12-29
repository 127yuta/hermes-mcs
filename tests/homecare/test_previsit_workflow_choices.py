"""#585 E2。投稿の一部、希望の主体と利用先を、同じ患者の中でも混同しない。"""
from datetime import datetime
import json
from pathlib import Path
import re
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import homecare_api
import homecare_inference
import homecare_keypersons
import homecare_organizations as organizations
import homecare_store
import homecare_testkit as kit
import pharmacy_copy
import pharmacy_hearings
import pharmacy_report_review
import pharmacy_wishes
from problem_candidate_testkit import Candidates
from state_review_testkit import observation
from wish_testkit import GoalWorld

CASES = json.loads((Path(__file__).resolve().parents[2] / "evaluation/previsit_workflows.json").read_text("utf-8"))["cases"]
FAILS = TestCase().assertRaisesRegex


def _quotes(key, source):
    return re.findall("「([^」]+)」", CASES[key]["sources"][key + "-" + source])


def _office(db, key):
    w = Candidates(db)
    kit.records.update(db, "patient", w.patient, {"name": CASES[key]["patient"], "birth_date": "1940-01-02"},
                       expected_version=1, actor=w.actor, registry=kit.REGISTRY)
    other = kit.patient(db, w.actor, name=CASES[key]["patient"])["patient_id"]
    kit.links.link(db, other, 12, actor=w.actor)
    w.problem = w.save("problem.update", patient_id=w.patient, id=w.problem["problem_id"], expected_version=1,
                       values=dict(title=_quotes(key, "post")[1], assessment="夕の入替", precision="unknown", assignee=w.actor))
    return w


def _post(w, key):
    db = w.db
    day = CASES[key]["day"]
    post, _, bag = _quotes(key, "post")
    at = datetime.fromisoformat(day + "T10:10+09:00").timestamp()
    other = w.create(bag)
    # One published message with three individually identifiable facts, not three posts.
    w.posts = []
    portions = re.findall("[^。]+。?", post)
    assert len(portions) == 3 and "".join(portions) == post
    for i, part in enumerate(portions):
        row = observation(11, day, part, item="medication", source_kind="family")
        row.update(recorded_at=at, acquired_at=at, profession="家族", source_label="家族からの連絡")
        row["source"]["fact_id"] = f"{key}-{i}"
        w.posts.append(row)
    deputy = kit.staff(db, w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
    first, second, vague = portions
    candidates = {r["excerpt"]: r for r in w.query()["items"]}
    assert set(candidates) == set(portions)
    assert w.query(key=candidates[first]["key"])["source"]["situation"] == post
    w.choose(candidates[vague], "hold")
    with FAILS(ValueError, "version_conflict"):
        w.choose(candidates[vague], "adopt", actor=deputy)
    w.choose(candidates[first], "adopt")
    with FAILS(ValueError, "version_conflict"):
        w.choose(candidates[first], "adopt", actor=deputy)
    pick = next(r for r in w.query(problem=other)["items"] if r["excerpt"] == second)
    assert pick["source"] == candidates[first]["source"] and pick["fact_key"] != candidates[first]["fact_key"]
    w.choose(pick, "adopt", problem=other)
    assert [r["excerpt"] for r in w.query()["items"] if r["held"]] == [vague]
    assert not any(r["held"] for r in w.query(problem=other)["items"])

    person = "長女" if key == "A" else "長男"
    family = homecare_keypersons.create(db, w.patient, dict(name="合成 " + person, relation=person), actor=w.actor)
    for result, text, extra in (("replied", "夕の入替", {}),
                                ("waiting", "別袋の中身", dict(next_staff_id=w.actor, due_date=day, due_time="11:30"))):
        values = dict(purpose="core.other", recipient_kind="keyperson", recipient_id=family["keyperson_id"],
                      direction="in", channel="phone", contacted_at=day + "T10:30", result=result, memo=text, **extra)
        homecare_api.write(db, "contact.record", dict(actor=w.actor, patient=w.patient, values=values), **w._args())
    before = db.total_changes
    for problem, expected in ((w.problem, first), (other, second)):
        page = homecare_api.read(db, "pharmacy/problem", dict(patient=w.patient, id=problem["problem_id"]),
                                 **w._args(deputy))
        assert page["problem"]["status"] == "tracking"
        entry, = page["items"]
        assert entry["situation"] == expected
    assert db.total_changes == before
    with patch.object(w, "available", False):
        assert not w.query()["items"]
        stale, = w.timeline()
        assert stale["stale"] and not stale.get("situation")
    with patch.object(w, "allowed", {12}), FAILS(ValueError, "project_not_allowed"):
        w.query()
    assert db.execute("SELECT count(*) FROM pharmacy_problem_links").fetchone()[0] == 2


class _Hearing(GoalWorld):
    def __init__(self, w, key, *, profile):
        self.db, self.actor, self.patient, self.allowed = w.db, w.actor, w.patient, w.allowed
        self.problem = w.problem
        self.scope = {"problem": w.problem["problem_id"], "version": w.problem["version"]}
        self.day = CASES[key]["day"]
        self.visit = kit.visits.create(self.db, kit.REGISTRY, dict(patient_id=self.patient, staff_id=self.actor,
            visit_date=self.day, kind="pharmacy.home_visit", status="done", actual_start_time="09:00",
            actual_end_time="09:20"), actor=self.actor)["visit_id"]
        self.relative = "長女" if key == "A" else "長男"
        self.quotes = _quotes(key, "person") + _quotes(key, "family") + _quotes(key, "fact")
        self.memo = "。".join(self.quotes)
        self.write_memo(self.memo)
        self.allowed_uses = [["record", "plan"], ["record"], [], [], ["record", "doctor"], ["record", "care_manager"]]
        if profile:
            for uses in self.allowed_uses[:2]:
                uses.append("profile")
        facts = [self.span(i, text) for i, text in enumerate(self.quotes)]
        self.ids = self.save("hearing.save", patient=self.patient, visit=self.visit, expected_visit_version=1,
                             facts=facts)["fact_ids"]
        assert len(set(self.ids)) == 6

    def write_memo(self, text):
        homecare_api.write(self.db, "visit_memo.add", dict(actor=self.actor, visit=self.visit, body=text,
                           expected_visit_version=1), **self._context(None))
        self.source = next(s for s in self.read("hearings", visit=self.visit, sources="1")["sources"]
                           if s["source_kind"] == "memo")

    def span(self, i, text):
        family = i in (1, 2, 3, 5)
        start = self.source["body"].index(text)
        return dict({k: self.source[k] for k in pharmacy_hearings.ORIGIN}, start=start, end=start + len(text),
                    speaker="family" if family else "patient", speaker_name=self.relative if family else "",
                    subject="family" if family and i != 2 else "patient",
                    subject_name=self.relative if family and i != 2 else "", kind="statement",
                    certainty="reported" if i == 2 else "direct", observed_on=self.day, purposes=self.allowed_uses[i])

    def targets(self, i):
        return self.read("hearing-reuse", visit=self.visit, id=self.ids[i])["targets"]

    def choice(self, i, purpose, field, addition=""):
        target, = [t for t in self.targets(i) if (t["purpose"], t["field"]) == (purpose, field)]
        return dict(patient=self.patient, visit=self.visit, id=self.ids[i], expected_version=1, expected_visit_version=1,
                    target=target["token"], operation_id=uuid4().hex, start=0, end=len(self.quotes[i]),
                    addition=addition, decision="saved")


def _limited(w):
    facts = {r["fact_id"]: r for r in w.read("hearings", visit=w.visit)["items"]}
    assert [facts[i]["quote"] for i in w.ids] == w.quotes
    assert [(facts[i]["speaker"], facts[i]["subject"], facts[i]["certainty"]) for i in w.ids[:3]] == [
        ("patient", "patient", "direct"), ("family", "family", "direct"), ("family", "patient", "reported")]
    assert not w.read(select="1")["items"]
    for i in (0, 1):
        with FAILS(ValueError, "version_conflict"):
            w.wish(w.ids[i], sharing="internal", purposes=w.allowed_uses[i])
    assert not w.read()["items"]
    assert not w.targets(2) and not w.targets(3)
    with patch.object(w, "allowed", {12}), FAILS(ValueError, "project_not_allowed"):
        w.read("hearings", visit=w.visit, sources="1")


def _explicit_profile(w):
    assert {r["fact_id"] for r in w.read(select="1")["items"]} == set(w.ids[:2])
    w.wish_id = w.wish(w.ids[0], sharing="internal", purposes=["plan", "record"])
    family = w.wish(w.ids[1], sharing="internal", purposes=["record"])
    assert {(r["quote"], r["subject"], r["sharing"], tuple(r["purposes"])) for r in w.read()["items"]} == {
        (w.quotes[0], "patient", "internal", ("profile", "plan", "record")),
        (w.quotes[1], "family", "internal", ("profile", "record"))}
    plan = w.save("care-plan.create", values=dict(patient_id=w.patient, policy="合成の方針"))
    w.save("hearing-reuse.save", **w.choice(0, "plan", "policy"))
    w.save("care-plan.confirm", patient=w.patient, id=plan["plan_id"], expected_version=2)
    w.revision, = w.read("care-plan-revisions", id=plan["plan_id"])["revisions"]
    with FAILS(ValueError, "version_conflict"):
        w.goal(wish_id=family, review_on=w.day)
    goal = w.goal(goal=w.quotes[0], review_on=w.day)
    current, = w.goals()["items"]
    assert current["goal_id"] == goal and not current["reports"]
    with patch.object(w, "allowed", {12}), FAILS(ValueError, "project_not_allowed"):
        w.goals()
    w.wish(None, w.wish_id, response="withdrawn")
    old, = w.goals()["items"]
    assert old["unavailable"] and "goal" not in old and "wish" not in old
    assert w.read("care-plan-revisions", id=plan["plan_id"])["revisions"] == [w.revision]
    assert not w.targets(0)


def _doctor_receipt(w, clock):
    """B saves the manager draft first. The response lost here is the doctor's, unlike A."""
    for key, value in (("core.office.name", "合成薬局"), ("pharmacy.report.document_form", True)):
        w.db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) VALUES(?,?,?,0,0)",
                     (key, key.split(".")[0], json.dumps(value)))
    for role, kind in (("physician", "medical"), ("caremanager", "caremanager")):
        org = organizations.create(w.db, dict(name="合成" + kind, kind=kind), actor=w.actor)
        with homecare_store.transaction(w.db):
            organizations.link_tx(w.db, dict(patient_id=w.patient, organization_id=org["organization_id"],
                                            relation=role, started_on=w.day), actor=w.actor)
    w.save("care-plan.create", values=dict(patient_id=w.patient, policy="夕方の準備"))
    w.save("hearing-reuse.save", **w.choice(0, "plan", "policy"))
    plan, = w.read("care-plans", patient_id=w.patient)["plans"]
    assert plan["policy"].splitlines() == ["夕方の準備", w.quotes[0]]
    w.save("visit-record.create", expected_visit_version=1, values=dict(patient_id=w.patient, visit_id=w.visit,
           guidance="夕方の準備を説明", patient_specific="別袋は未確認"))
    for i in (0, 1, 4, 5):
        assert not {"doctor", "care_manager"}.intersection(t["purpose"] for t in w.targets(i))
        w.save("hearing-reuse.save", **w.choice(i, "record", "consultation" if i < 2 else "support"))
    draft, = w.read("visit-records", patient_id=w.patient, visit=w.visit)["records"]
    assert draft["consultation"].splitlines() == w.quotes[:2] and draft["support"].splitlines() == w.quotes[4:]
    clock.return_value = datetime.fromisoformat(w.day + "T16:30+09:00")
    rid = draft["record_id"]
    confirmed = w.save("visit-record.confirm", id=rid, expected_version=draft["version"], expected_visit_version=1)
    shown = w.read("visit-report-materials", record_id=rid)
    recipients = [{k: r[k] for k in ("organization_id", "contact_id", "relation")} for r in shown["recipients"]]
    made = w.save("visit-report.prepare", record_id=rid, recipients=recipients,
                  expected_record_version=confirmed["version"], expected_visit_version=1)
    docs = {r["relation"]: r["document_id"] for r in made["results"]}
    assert docs["physician"] != docs["caremanager"]
    for i, expected in enumerate(({"plan"}, set(), set(), set(), {"doctor"}, {"care_manager"})):
        assert {t["purpose"] for t in w.targets(i)} == expected
    note = "次回も確認"
    first = w.save("hearing-reuse.save", **w.choice(5, "care_manager", "key_message", note))
    assert first["target_id"] == docs["caremanager"]
    request = w.choice(4, "doctor", "key_message", note)
    lookup = dict(visit=w.visit, id=w.ids[4], operation_id=request["operation_id"])
    assert w.read("hearing-reuse", **lookup)["status"] == "unknown"
    w.save("hearing-reuse.save", **request)
    receipt = w.read("hearing-reuse", **lookup)["record"]
    assert (receipt["target_id"], receipt["fact_id"], receipt["status"]) == (docs["physician"], w.ids[4], "saved")
    assert w.db.execute("SELECT count(*) FROM pharmacy_hearing_uses WHERE operation_id=?",
                        (request["operation_id"],)).fetchone()[0] == 1

    def document(role):
        return homecare_api.read(w.db, "document", dict(id=docs[role]), **w._context(None))["record"]

    for role, i, opposite in (("physician", 4, 5), ("caremanager", 5, 4)):
        row = document(role)
        assert row["status"] == "draft" and row["values"]["key_message"] == w.quotes[i] + "\n" + note
        body = json.dumps(row["values"], ensure_ascii=False)
        assert all(text not in body for text in [*w.quotes[:4], w.quotes[opposite]])
    correction = "夕方は18時なら手伝える"
    after = "2027-04-15"
    clock.return_value = datetime.fromisoformat(after + "T12:00+09:00")
    # Preserve the complete original lines, as in case A. Rewriting a line invalidates its source edition.
    w.write_memo(w.memo + "\n" + correction)
    fact = dict(w.span(5, correction), observed_on=after, supersedes=w.ids[5], expected_version=1, reason="支援時刻の訂正")
    w.save("hearing.save", patient=w.patient, visit=w.visit, expected_visit_version=1, facts=[fact])
    impacts = w.read("hearing-reuse", visit=w.visit, version=1, impact="1")["items"]
    assert {(r["purpose"], s["fact_id"]) for r in impacts for s in r["sources"] if s["reason"]} == {
        ("record", w.ids[5]), ("care_manager", w.ids[5])}
    assert document("caremanager")["problems"] == ["evidence_missing"] and not document("physician")["problems"]
    assert document("physician")["values"]["key_message"] == w.quotes[4] + "\n" + note
    assert document("caremanager")["values"]["key_message"] == w.quotes[5] + "\n" + note


def _exercise(db, key, *, extra_permission=False):
    day = CASES[key]["day"]
    with patch.object(kit.visits, "site_now", return_value=datetime.fromisoformat(day + "T10:30+09:00")) as clock, \
            patch.object(pharmacy_wishes, "site_today", return_value=day), \
            patch.object(homecare_inference, "ask", side_effect=AssertionError("推論停止中")) as ask, \
            patch.object(pharmacy_copy, "generic_resolver", return_value=None), \
            patch.object(pharmacy_report_review.pharmacy_drug_search, "config", return_value={}):
        office = _office(db, key)
        if extra_permission:
            # Distinct from the frozen answers: X1 requires explicit permission for the patient profile.
            _explicit_profile(_Hearing(office, key, profile=True))
        else:
            for task in CASES[key]["order"]:
                if task == "07":
                    _post(office, key)
                elif task == "08":
                    w = _Hearing(office, key, profile=False)
                    _limited(w)
                elif task == "04" and key == "B":
                    _doctor_receipt(w, clock)
        assert not db.execute("SELECT 1 FROM document_provisions").fetchone()
        ask.assert_not_called()


def test_frozen_choices_a(db):
    _exercise(db, "A")


def test_frozen_choices_b(db):
    _exercise(db, "B")


def test_additional_profile_permission_a(db):
    _exercise(db, "A", extra_permission=True)


def test_additional_profile_permission_b(db):
    _exercise(db, "B", extra_permission=True)
