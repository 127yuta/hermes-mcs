"""#585 E2の合成ケースA。午前の訪問を再訪や別の宛先と取り違えず、訂正の影響をたどる。"""
import json
import time
import uuid
from datetime import datetime
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_keypersons
import homecare_organizations as organizations
import homecare_store
import homecare_testkit as kit
import pharmacy_copy
import pharmacy_hearings
import pharmacy_home_observations as home
import pharmacy_report_review
from pharmacy_record_fields import RECORD_FIELDS

CASE = json.loads((Path(__file__).resolve().parents[2] / "evaluation/previsit_workflows.json").read_text())["cases"]["A"]
DAY = CASE["day"]
PERSON, FAMILY = "朝の薬は一人で用意したい", "朝は一緒に用意したい"
DOCTOR, MANAGER = "袋が開けにくい", "朝は8時なら手伝える"
NOTE = "次回も確認"
REUSE = "pharmacy/hearing-reuse"


class _Desk:
    def __init__(self, db):
        self.db = db
        self.actor = kit.first_staff(db)["staff_id"]
        self.patient = kit.patient(db, self.actor, name=CASE["patient"], birth_date="1940-01-02")["patient_id"]
        kit.links.link(db, self.patient, 11, actor=self.actor)
        for key, value in (("core.office.name", "合成薬局"), ("pharmacy.report.document_form", True)):
            db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) VALUES(?,?,?,0,0)",
                       (key, key.split(".")[0], json.dumps(value)))
        for role, kind in (("physician", "medical"), ("caremanager", "caremanager")):
            org = organizations.create(db, {"name": "合成" + kind, "kind": kind}, actor=self.actor)
            with homecare_store.transaction(db):
                organizations.link_tx(db, dict(patient_id=self.patient, organization_id=org["organization_id"],
                                               relation=role, started_on="2027-03-01"), actor=self.actor)

    def context(self, actor):
        return dict(registry=kit.REGISTRY, allowed={11},
                    actor_context=dict(staff_id=actor or self.actor, resident=True, auth_method="session"))

    def read(self, route, *, actor=None, **params):
        return homecare_api.read(self.db, route, params, **self.context(actor))

    def write(self, op, *, actor=None, **body):
        return homecare_api.write(self.db, op, dict(actor=actor or self.actor, **body), **self.context(actor))

    def save(self, op, **body):
        return self.write("pharmacy/" + op, **body)["record"]

    def observation(self, visit, timing, clock):
        target, = self.read("pharmacy/home-observations", patient=self.patient)["targets"]
        values = dict(patient_id=self.patient, visit_id=visit["visit_id"], visit_version=visit["version"],
                      place_kind="calendar", place="居間", timing=timing, starts_on=DAY, ends_on=DAY,
                      source="direct", result="set", precision="minute", observed_at=f"{DAY}T{clock}",
                      targets=[{k: target[k] for k in (*home._IDS, "digest")}])
        self.save("home-observation.save", actor=visit["staff_id"], values=values, expected_version=0,
                  request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}")

    def hear(self, memo, choices, **extra):
        self.write("visit_memo.add", visit=self.visit, body=memo, expected_visit_version=1)
        src = next(s for s in self.read("pharmacy/hearings", patient=self.patient, visit=self.visit,
                                        sources="1")["sources"] if s["source_kind"] == "memo")
        facts = []
        for quote, speaker, purposes in choices:
            start = src["body"].index(quote)
            name = "長女" if speaker == "family" else ""
            facts.append({**{k: src[k] for k in pharmacy_hearings.ORIGIN}, "start": start, "end": start + len(quote),
                          "speaker": speaker, "speaker_name": name, "subject": speaker, "subject_name": name,
                          "kind": "statement", "certainty": "direct", "observed_on": DAY, "purposes": purposes, **extra})
        return self.save("hearing.save", patient=self.patient, visit=self.visit, expected_visit_version=1,
                         facts=facts)["fact_ids"]

    def choice(self, fact, quote, purpose, field, addition=""):
        origin = dict(patient=self.patient, visit=self.visit, id=fact)
        data = self.read(REUSE, **origin)
        target, = [t for t in data["targets"] if t["purpose"] == purpose and t["field"] == field]
        return dict(**origin, expected_version=data["version"], expected_visit_version=data["visit"]["version"],
                    target=target["token"], operation_id=uuid.uuid4().hex, start=0, end=len(quote),
                    addition=addition, decision="saved")


def _morning(w):
    header = w.save("discharge.save", expected_version=0, values=dict(
        patient_id=w.patient, hospital="合成病院", received_on="2027-03-13", discharged_on="2027-03-13",
        document="退院一覧に合成薬乙なし", document_version=1))
    w.save("discharge.save", expected_version=0, values=dict(patient_id=w.patient, transition_id=header["root_id"],
           transition_version=header["version"], drug="合成薬乙", state="unchecked", reason=CASE["sources"]["A-discharge"]))
    kit.prescriptions.create(w.db, dict(patient_id=w.patient, issued_on="2027-03-13", institution="合成病院",
                                       lines=[kit.rx_line("合成薬甲", days=7)]), actor=w.actor)
    visit = w.write("visit.create", values=dict(patient_id=w.patient, staff_id=w.actor, visit_date=DAY,
                    kind="pharmacy.home_visit", status="done", actual_start_time="09:00", actual_end_time="09:20"))["record"]
    w.visit = visit["visit_id"]
    w.observation(visit, "morning", "09:10")
    choices = [(PERSON, "patient", ["record", "plan"]), (FAMILY, "family", ["record"]),
               (DOCTOR, "patient", ["record", "doctor"]), (MANAGER, "family", ["record", "care_manager"])]
    memo = "\n".join(CASE["sources"]["A-" + k] for k in ("person", "family", "fact"))
    ids = w.hear(memo, choices)
    w.save("care-plan.create", values=dict(patient_id=w.patient, policy="朝の準備"))
    w.save("hearing-reuse.save", **w.choice(ids[0], PERSON, "plan", "policy"))
    draft = w.save("visit-record.create", expected_visit_version=1, values=dict(patient_id=w.patient,
                   visit_id=w.visit, guidance="朝の薬の準備を説明", patient_specific="夕は未確認"))
    for fact, (quote, _, _) in zip(ids, choices, strict=True):
        field = "consultation" if quote in (PERSON, FAMILY) else "support"
        w.save("hearing-reuse.save", **w.choice(fact, quote, "record", field))
    return draft["record_id"], ids, memo


def _revisit(w):
    evening, bag = [w.write("visit_carryover.add", visit=w.visit, body=body)["carryover"]["carryover_id"]
                    for body in ("居間の合成薬甲の水曜夕", "合成薬乙の別袋")]
    family = homecare_keypersons.create(w.db, w.patient, dict(name="合成家族", relation="長女"), actor=w.actor)
    call = dict(purpose="core.other", recipient_kind="keyperson", recipient_id=family["keyperson_id"],
                direction="in", channel="phone", contacted_at=DAY + "T10:30", visit_id=w.visit)
    w.write("contact.record", patient=w.patient, values=dict(call, result="replied", memo="夕の入替"))
    pending = w.write("contact.record", patient=w.patient, values=dict(call, result="waiting", memo="別袋の中身",
                      next_staff_id=w.actor, due_date=DAY, due_time="11:30"))["record"]
    deputy = kit.staff(w.db, w.actor, name="合成代行", codes=("pharmacy.pharmacist",))["staff_id"]
    later = w.write("visit.create", values=dict(patient_id=w.patient, staff_id=deputy, visit_date=DAY,
                    kind="pharmacy.home_visit", start_time="15:00", planned_minutes=30))["record"]["visit_id"]

    def handoff():
        items = w.read("visit-carryovers", actor=deputy, patient=w.patient, target=later)["items"]
        return {r["carryover_id"]: r for r in items}

    def mark(key, action, version):
        w.write("visit_carryover.mark", actor=deputy, carryover=key, visit=later, action=action,
                expected_version=1, expected_source_version=1, expected_visit_version=version)

    pending_items = {k: (r["order"], r["state"]) for k, r in handoff().items()}
    assert pending_items == dict.fromkeys([evening, bag], ("unknown", "open"))
    assert [r["timing"] for r in home.history(w.db, w.patient) if r["witnessed"]] == ["morning"]
    with TestCase().assertRaises(kit.records.InvalidFields):
        mark(evening, "checked", 1)
    done = w.write("visit.update", id=later, actor=deputy, expected_version=1, values=dict(
                   status="done", actual_start_time="15:00", actual_end_time="15:20"))["record"]
    assert handoff()[evening]["order"] == "earlier"
    with TestCase().assertRaises(homecare_store.Conflict):
        mark(evening, "checked", 1)
    w.observation(done, "evening", "15:10")
    mark(evening, "checked", done["version"])
    mark(bag, "carried", done["version"])
    rows = handoff()
    assert rows[evening]["state"] == "checked" and (rows[bag]["state"], rows[bag]["carried"]) == ("open", 1)
    assert {(r["visit_id"], r["timing"]) for r in home.history(w.db, w.patient) if r["witnessed"]} == {
        (w.visit, "morning"), (later, "evening")}
    assert [r["contact_id"] for r in w.read("contact-followups")["items"]] == [pending["contact_id"]]
    discharge = w.read("pharmacy/discharge", patient=w.patient)
    assert discharge["counts"]["pending"] == 1
    old, = [r for r in discharge["items"] if r["transition_id"]]
    assert old["details"]["drug"] == "合成薬乙" and old["state"] == "unchecked"
    assert not w.db.execute("SELECT 1 FROM pharmacy_intervention_outcomes").fetchone()


def _reports(w, record_id, ids, memo, clock):
    def record():
        row, = w.read("pharmacy/visit-records", patient_id=w.patient, visit=w.visit)["records"]
        return row

    draft = record()
    assert draft["record_id"] == record_id and draft["consultation"].splitlines() == [PERSON, FAMILY]
    assert draft["support"].splitlines() == [DOCTOR, MANAGER]
    plan, = w.read("pharmacy/care-plans", patient_id=w.patient)["plans"]
    assert plan["policy"] == "朝の準備\n" + PERSON
    confirmed = w.save("visit-record.confirm", id=record_id, expected_version=draft["version"], expected_visit_version=1)
    shown = w.read("pharmacy/visit-report-materials", record_id=record_id)
    recipients = [{k: r[k] for k in ("organization_id", "contact_id", "relation")} for r in shown["recipients"]]
    made = w.save("visit-report.prepare", record_id=record_id, recipients=recipients,
                  expected_record_version=confirmed["version"], expected_visit_version=1)
    docs = {r["relation"]: r["document_id"] for r in made["results"]}
    doctor, manager = docs["physician"], docs["caremanager"]
    assert doctor != manager and len(made["results"]) == 2
    for fact, allowed in zip(ids, ({"plan"}, set(), {"doctor"}, {"care_manager"}), strict=True):
        targets = w.read(REUSE, patient=w.patient, visit=w.visit, id=fact)["targets"]
        assert {t["purpose"] for t in targets} == allowed
    first = w.save("hearing-reuse.save", **w.choice(ids[2], DOCTOR, "doctor", "key_message", NOTE))
    assert first["target_id"] == doctor
    request = w.choice(ids[3], MANAGER, "care_manager", "key_message", NOTE)
    lookup = {k: request[k] for k in ("patient", "visit", "id", "operation_id")}
    assert w.read(REUSE, **lookup)["status"] == "unknown"
    w.save("hearing-reuse.save", **request)  # 最後の宛先は応答を使えない。
    receipt = w.read(REUSE, **lookup)["record"]
    assert (receipt["status"], receipt["target_id"], receipt["fact_id"]) == ("saved", manager, ids[3])
    with TestCase().assertRaises(homecare_store.Conflict):
        w.read(REUSE, **dict(lookup, id=ids[2]))
    assert w.read(REUSE, **lookup)["record"] == receipt
    assert w.db.execute("SELECT count(*) FROM pharmacy_hearing_uses WHERE operation_id=?",
                        (lookup["operation_id"],)).fetchone()[0] == 1

    def document(key):
        return w.read("document", id=key)["record"]

    before = {}
    for key, quote, other in ((doctor, DOCTOR, MANAGER), (manager, MANAGER, DOCTOR)):
        doc = document(key)
        assert doc["visit_id"] == w.visit and doc["status"] == "draft"
        assert doc["values"]["key_message"] == quote + "\n" + NOTE
        assert len(doc["evidence"]["key_message"]) == 1
        for private in (PERSON, FAMILY, "勤務先を変える", "本人は一人でもできると言っていた", other):
            assert private not in json.dumps(doc["values"], ensure_ascii=False)
        before[key] = doc["values"]
    assert not w.db.execute("SELECT 1 FROM document_provisions").fetchone()

    def review():
        rows = w.read(REUSE, patient=w.patient, visit=w.visit, version=1, impact="1")["items"]
        return {(r["purpose"], s["fact_id"]): s["use_id"] for r in rows for s in r["sources"] if s["reason"]}

    assert not review()
    clock.return_value = datetime.fromisoformat("2027-03-18T12:00:00+09:00")
    correction = "朝は9時なら手伝える"
    replacement, = w.hear(memo + "\n" + correction, [(correction, "family", ["record", "care_manager"])],
                          supersedes=ids[3], expected_version=1, reason="長女が支援時刻を訂正", observed_on="2027-03-18")
    affected = review()
    assert set(affected) == {("record", ids[3]), ("care_manager", ids[3])}
    assert affected["care_manager", ids[3]] == receipt["use_id"]
    corrected, = w.read("pharmacy/hearings", patient=w.patient, id=replacement)["items"]
    assert (corrected["supersedes"], corrected["quote"]) == (ids[3], correction)
    assert record()["support"] == draft["support"] and record()["status"] == "confirmed"
    assert {k: document(k)["values"] for k in before} == before
    assert document(manager)["problems"] == ["evidence_missing"]
    assert not document(doctor)["problems"]
    current = document(manager)
    with TestCase().assertRaisesRegex(ValueError, "evidence_missing"):
        w.write("document.confirm", id=manager, expected_version=current["version"], expected_digest=current["digest"])

    # 訂正の確認後に元の引用だけを外す。新しい時刻は職員の手入力として区別する。
    removed = w.write("document.save", id=manager, expected_version=current["version"],
                      values={"key_message": NOTE}, removed_hearing_uses=[receipt["use_id"]])["record"]
    w.write("document.save", id=manager, expected_version=removed["version"],
            values={"key_message": correction + "\n" + NOTE})
    values = {k: confirmed[k] for k in (*RECORD_FIELDS, "leftover_none")}
    w.save("visit-record.correct", id=record_id, expected_version=confirmed["version"], expected_visit_version=1,
           values=dict(values, support=DOCTOR), removed_hearing_uses=[affected["record", ids[3]]],
           reason="長女が訂正した時刻の引用を外す")
    detached = record()
    assert detached["support"] == DOCTOR and detached["consultation"] == draft["consultation"]
    w.save("visit-record.correct", id=record_id, expected_version=detached["version"], expected_visit_version=1,
           values=dict(values, support=DOCTOR + "\n" + correction), reason="確認した支援時刻を追記")
    assert record()["support"] == DOCTOR + "\n" + correction
    original, = w.db.execute("SELECT snapshot_json FROM pharmacy_visit_record_revisions WHERE record_id=? AND version=?",
                             (record_id, confirmed["version"]))
    assert json.loads(original[0])["support"] == draft["support"]
    assert document(doctor)["values"] == before[doctor]
    assert record()["status"] == "confirmed"
    assert not w.db.execute("SELECT 1 FROM document_provisions").fetchone()
    manager_values = document(manager)["values"]
    assert manager_values == dict(before[manager], key_message=correction + "\n" + NOTE)


def test_discharge_revisit_and_two_recipient_correction(db):
    with patch.object(kit.visits, "site_now", return_value=datetime.fromisoformat(DAY + "T20:00:00+09:00")) as clock, \
            patch.object(pharmacy_copy, "generic_resolver", return_value=None), \
            patch.object(pharmacy_report_review.pharmacy_drug_search, "config", return_value={}):
        w = _Desk(db)
        record_id, ids, memo = _morning(w)
        _revisit(w)
        _reports(w, record_id, ids, memo, clock)
