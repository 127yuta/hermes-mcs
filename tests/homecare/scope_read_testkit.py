"""合成患者の閲覧範囲を比べるため、訪問時の聞き取りから介入までを同じ職員で記録する。"""
from datetime import date, timedelta

import homecare_api
import homecare_memos
import homecare_visits
import pharmacy_hearings


def session(actor):
    return {"staff_id": actor, "auth_method": "session", "resident": True}


def prepare(db, registry, actor, patient, visit, text, day):
    context = {"registry": registry, "allowed": None, "actor_context": session(actor)}

    def save(op, **values):
        return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **values}, **context)["record"]

    homecare_memos.add(db, visit, text, actor=actor)
    material = homecare_api.read(db, "pharmacy/hearings", {"patient": patient, "visit": visit, "sources": "1"}, **context)
    memo, = [s for s in material["sources"] if s["source_kind"] == "memo"]
    fact = {key: memo[key] for key in pharmacy_hearings.ORIGIN}
    fact.update(start=0, end=len(text), speaker="patient", subject="patient", kind="statement", certainty="direct",
                observed_on=day, purposes=["record", "profile", "plan"])
    ident, = save("hearing.save", patient=patient, visit=visit, expected_visit_version=material["visit"]["version"],
                  facts=[fact])["fact_ids"]
    save("wish.record", patient=patient, expected_version=0, values={
        "response": "stated", "sharing": "internal", "purposes": ["plan"], "fact_id": ident, "fact_version": 1})

    # Keep the proposal out of today's timeline, whose kind distinguishes the two patients.
    previous = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    inquiry = save("inquiry.save", values={"patient_id": patient, "kind": "proposal", "category": "support",
                   "content": text, "rationale": text, "channel": "phone", "to_whom": text})["inquiry_id"]
    sent = save("inquiry.send", id=inquiry, expected_version=1, sent_at=previous + "T09:00")
    anchor = dict(patient=patient, inquiry=inquiry, inquiry_version=sent["version"])
    use = save("outcome.record", patient=patient, id=inquiry, expected_version=0, inquiry_version=sent["version"],
               target_version=None, reflection_version=None,
               values=dict(kind="use", result="used", informant=text, source_kind="direct", precision="minute",
                           observed_at=previous + "T10:30", evidence=text))
    data = homecare_api.read(db, "pharmacy/intervention-rounds", anchor, **context)
    save("round.record", **anchor, history_version=data["history_version"], expected_version=data["revision"],
         values=dict(state="done", purpose=text, effective_on=day, performers=[actor], use_ids=[use["outcome_id"]]))
    return {"fact": ident, "inquiry": inquiry, "inquiry_version": sent["version"],
            "visit_version": homecare_visits.visit(db, visit)["version"]}


def requests(ids, actor, day):
    previous = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    patient = {"patient": str(ids["patient"])}
    visit = dict(patient, visit=str(ids["visit"]), version=str(ids["visit_version"]), actor=str(actor))
    rx = dict(patient, prescription=str(ids["rx"]), version=str(ids["rx_version"]))
    problem = dict(patient, problem=str(ids["problem"]), version="1")
    query = {"change-impact": rx, "change-reasons": rx, "hearings": patient, "hearing-organization": visit,
             "hearing-reuse": dict(patient, visit=visit["visit"], id=str(ids["fact"])),
             "home-observations": patient, "life-support": dict(patient, day=day), "life-timeline": dict(patient, day=day),
             "onsite-checks": dict(visit, handoff="1"), "problem-candidates": dict(problem, kind="prescription"),
             "wish-goals": dict(problem, select="1"),
             "wishes": patient, "state-review": patient,
             "intervention-rounds": dict(patient, inquiry=str(ids["inquiry"]), inquiry_version=str(ids["inquiry_version"])),
             "change-worklist": {"actor": str(actor), "date": day},
             "my-interventions": {"actor": str(actor), "from": previous, "to": day, "as_of": day}}
    return {"pharmacy/" + route: values for route, values in query.items()} | {
        "contact-topics": dict(patient, recipient_kind="patient", recipient_id=patient["patient"]),
        "visit-carryovers": dict(patient, target=visit["visit"])}
