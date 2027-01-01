"""#1147: a restricted launch never answers with another patient's data when it names an in-scope patient or none.

``test_patient_scope_guard`` asks for the out-of-scope patient directly. A route declared ``patient`` can still
mix in office-wide rows, which neither the declaration nor the central guard notices. Here two patients share the
staff member, the day and the facility, and every text of the out-of-scope one carries a mark — fully synthetic."""
import json
import time
from datetime import date

import pytest

import homecare_absences as absences
import homecare_api
from module_testkit import all_modules, route_tables
import homecare_carryovers
import homecare_communications as communications
import homecare_contacts as contacts
import homecare_delivered_documents as delivered_docs
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_documents as documents
import homecare_external_visits as external
import homecare_facilities as facilities
import homecare_links as links
import homecare_meetings as meetings
import homecare_organizations as organizations
import homecare_received_documents as received
import homecare_records as records
import homecare_series as series
import homecare_store
import homecare_visits as visits
import homecare_workflows as workflows
import pharmacy_api
import pharmacy_care_plans as care_plans
import pharmacy_cooperation as cooperation
import pharmacy_count_exceptions as count_exceptions
import pharmacy_coverages as coverages
import pharmacy_episodes as episodes
import pharmacy_records_reports as records_reports
import pharmacy_requirements as pharmacy_reqs
import scope_read_testkit as scoped
from homecare_document_context import ContextRequest, Recipient
from homecare_document_contract import Field, Schema
from homecare_modules import Module, ReceivedKind, RecordRetention, Registry, Workflow
from rx_testkit import historical

# The document reads belong to the core, so the letter they answer with is a synthetic module's.
LETTER = Schema("nursing.letter", 1, "manual", (Field("memo", "multiline"),), audiences={"physician": ("memo",)})
# So is a record with a keeping period. Its reader ignores the patient it is asked for: the core must drop the others.
KEPT = RecordRetention("合成の記録", "nursing.keep_years", lambda db, _patients: [
    {"record_id": row["patient_id"], "patient_id": row["patient_id"], "completed_on": "2020-01-01"}
    for row in db.execute("SELECT patient_id FROM patients")])
STEPS = Workflow("合成の工程", {"open": "予定", "closed": "終わり"}, {"open": frozenset({"closed"}), "closed": frozenset()},
                 "open")
REGISTRY = Registry([*all_modules().modules[1:],
                     Module("nursing", "合成職種", documents=(LETTER,), record_retention={"nursing.record": KEPT},
                            workflows={"nursing.steps": STEPS},
                            received_kinds={"nursing.copy": ReceivedKind("合成の写し")},
                            settings={"nursing.keep_years": {"label": "合成の保存期間（年）", "type": "int", "default": 2,
                                                             "nullable": True, "min": 1, "max": 100}})])
TODAY = time.strftime("%Y-%m-%d", time.localtime())
MARK, MARK_ID = "範囲外目印", 987654321
SHARED = {"day": TODAY, "date": TODAY, "from": TODAY, "to": TODAY, "start": TODAY, "end": TODAY, "week": TODAY, "month": TODAY[:7]}

ROUTES = {prefix + name: spec["subject"] for prefix, api in route_tables(REGISTRY)
          for name, spec in getattr(api, "READS", {}).items()}
PATIENT_ROUTES = {route for route, subject in ROUTES.items() if subject == "patient"}

# A route that names its patient through a record: (the parameter, the kind of record in ``_seed``).
BY_RECORD = {
    "pharmacy/residual.history": ("item_key", "residual"),
    "pharmacy/dispensing.order": ("id", "order"),
    "external-visit-occurrences": ("id", "external"), "visit-move-preview": ("id", "visit"),
    "visit-move-slots": ("id", "visit"),
    "history/visit": ("id", "visit"), "absence-visits": ("absence", "absence"),
    "pharmacy/visit-choices": ("visit", "visit"), "pharmacy/visit-tasks": ("visit", "visit"), "pharmacy/visit-candidates": ("prescription_id", "rx"),
    "pharmacy/visit-record-revisions": ("id", "record"), "pharmacy/chart-copy": ("id", "record"),
    "pharmacy/visit-report-materials": ("record_id", "record"),
    "pharmacy/report-document": ("id", "report"),
    "pharmacy/care-plan-revisions": ("id", "plan"), "pharmacy/care-plan-review": ("id", "plan"),
    "pharmacy/prescription-copy": ("id", "rx"), "pharmacy/cooperation/case": ("id", "case"),
    "document": ("id", "letter"), "document-version": ("id", "letter"), "document-versions": ("id", "letter"),
    "document-provisions": ("id", "letter"), "document-review": ("id", "letter"), "audio-status": ("visit", "visit"),
}
# These need the MCS snapshot, which the ledger fixture does not have; their room check has its own tests.
NEEDS_SNAPSHOT = {"sheet-brief", "sheet-timeline", "sheet-post"}
# The text and the sound of a visit's conversation are given only to a signed-in staff member; their scope has its own
# tests (test_visit_transcript.py) and the probes of test_scope_guard_remaining.py.
NEEDS_SIGN_IN = {
    "transcript", "transcript-segments", "audio-clip", "pharmacy/dispensing-sources",
    "audio-stop-summary", "audio-recording",
    "transcript-marks", "transcript-segment-speakers", "transcript-speakers", "transcript-segment-confirmed",
    "pharmacy/transcript-usage-context", "pharmacy/transcript-claims", "pharmacy/transcript-leftover",
    "pharmacy/transcript-night-prn", "pharmacy/transcript-followup", "pharmacy/transcript-candidates",
}


def _seed_transcript(db, actor, patient_id, visit, text):
    """One recording turned into text, with ``text`` as its only statement; no sound file is needed to read it."""
    consent = db.execute("INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,actor,"
                         "created_at) VALUES(?,1,?,'self','agreed',?,1)", (patient_id, TODAY, actor)).lastrowid
    audio_id = db.execute(
        "INSERT INTO visit_audio(visit_id,patient_id,consent_id,actor,visit_date,session_tag,state,samples,"
        "storage_key,created_at,updated_at,delete_after) VALUES(?,?,?,?,?,?,'sealed',16000,?,1,1,?)",
        (visit, patient_id, consent, actor, TODAY, "a" * 32, f"{patient_id:032x}", time.time() + 86400)).lastrowid
    db.execute("INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,"
               "updated_at) VALUES(?,1,?,'ready',1,1,1)", (audio_id, "0" * 64))
    db.execute("INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,0,0,16000,?)",
               (audio_id, text))
    return audio_id


def _seed_letter(db, actor, patient_id, organization, text):
    """A letter confirmed, corrected and handed over, so that every document read has ``text`` to answer with."""
    with homecare_store.transaction(db):
        letter = documents.open_draft_tx(db, REGISTRY, ContextRequest(
            patient_id, "nursing.letter", 1, recipient=Recipient(organization, relation="physician")), actor=actor)
        key = letter["document_id"]
        letter = documents.save_draft_tx(db, REGISTRY, key, {"memo": text}, expected_version=letter["version"],
                                         actor=actor)
        letter = lifecycle.confirm_tx(db, REGISTRY, key, expected_version=letter["version"],
                                      expected_digest=letter["digest"], actor=actor)
        letter = lifecycle.start_correction_tx(db, REGISTRY, key, text, expected_version=letter["version"], actor=actor)
        letter = lifecycle.confirm_tx(db, REGISTRY, key, expected_version=letter["version"],
                                      expected_digest=letter["digest"], actor=actor)
        provided = delivery.provide_tx(db, REGISTRY, key, letter["confirmed_version"],
                                       {"method": "fax", "provided_on": TODAY, "note": text},
                                       expected_version=letter["version"], actor=actor)
        communications.confirm_tx(db, REGISTRY, "provision", provided["provision_id"],
                                  {"confirmed_by": text, "confirmed_on": TODAY},
                                  expected={"version": letter["confirmed_version"], "digest": letter["digest"]}, actor=actor)
    return key


def _seed(db, actor, patient_id, facility_id, text):
    """One row of each patient-scoped shape, with ``text`` in every free field; returns the ids by kind."""
    visit = visits.create(db, REGISTRY, {"patient_id": patient_id, "staff_id": actor, "kind": "pharmacy.home_visit",
                                         "visit_date": TODAY, "start_time": "09:00", "status": "planned",
                                         "note": text}, actor=actor)["visit_id"]
    pharmacy_api.write(db, "prep-default.save", {"patient": patient_id, "expected_revision": 0,
                                                "effective_on": "2020-01-01", "values": {"note": text}}, actor=actor)
    homecare_carryovers.add(db, visit, {"body": text}, actor=actor)
    problem = pharmacy_api.write(db, "problem.create", {"patient_id": patient_id, "values": {
        "title": text, "assessment": text, "precision": "unknown", "assignee": actor}},
        actor=actor, registry=REGISTRY)["record"]["problem_id"]
    rx = historical(db, {"patient_id": patient_id, "issued_on": TODAY, "institution": text, "prescriber": text,
                         "prescription_kind": "regular",
                         "lines": [{"drug_name": text, "days": 7}]}, actor=actor)["prescription_id"]
    # Linking a receipt below raises the prescription's version, so the order is opened first.
    order = pharmacy_api.write(db, "dispensing.create", {"prescription": rx, "expected_version": 1},
                               actor=actor, registry=REGISTRY)["record"]["order_id"]
    residual = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": patient_id, "visit_id": visit, "drug_name": text, "quantity": 1, "unit": "錠"}},
        actor=actor)["record"]["item_key"]
    receipt = pharmacy_api.write(db, "receipt.record", {"values": {"patient_id": patient_id, "channel": "fax",
                                 "received_at": TODAY + "T08:00", "note": text}}, actor=actor)["record"]
    pharmacy_api.write(db, "receipt.link", {"id": receipt["receipt_id"], "prescription": rx,
                                          "expected_version": 1}, actor=actor)
    inquiry = pharmacy_api.write(db, "inquiry.save", {"values": {
        "patient_id": patient_id, "content": text, "rationale": text, "channel": "phone", "to_whom": text,
        "category": "other", "kind": "proposal" if text == MARK else "inquiry", "prescription_id": rx}}, actor=actor)["record"]
    pharmacy_api.write(db, "inquiry.send", {"id": inquiry["inquiry_id"], "expected_version": 1,
                                           "sent_at": TODAY + "T09:00"}, actor=actor, registry=REGISTRY)
    # The visit and the inquiry joined as causes of the prescription's change, as the drug timeline lists them.
    for key, target, table in (("visit_id", visit, "visits"), ("inquiry_id", inquiry["inquiry_id"], "pharmacy_inquiries")):
        current = {name: db.execute(f"SELECT version FROM {name} WHERE {column}=?", (ident,)).fetchone()[0]
                   for name, column, ident in (("pharmacy_prescriptions", "prescription_id", rx), (table, key, target))}
        pharmacy_api.write(db, "change-cause.create", {
            "prescription_id": rx, "expected_prescription_version": current["pharmacy_prescriptions"], key: target,
            "expected_target_version": current[table]}, actor=actor, registry=REGISTRY)
    facilities.start_residency(db, {"patient_id": patient_id, "facility_id": facility_id, "started_on": TODAY},
                               actor=actor)
    absence = absences.create(db, {"patient_id": patient_id, "kind": "hospital", "started_on": TODAY, "note": text},
                              actor=actor)["absence_id"]
    # Keep the weekly series off TODAY so each patient has exactly one planned visit on TODAY on every weekday.
    next_weekday = (date.fromisoformat(TODAY).weekday() + 1) % 7
    series.create(db, REGISTRY, {"patient_id": patient_id, "kind": "pharmacy.home_visit", "staff_id": actor,
                                 "rule": "weekly", "weekday": next_weekday, "start_date": TODAY, "note": text},
                  actor=actor)
    coverages.create(db, {"patient_id": patient_id, "kind": "medical", "started_on": TODAY, "confirmed_on": TODAY,
                          "confirmed_method": "card", "note": text}, actor=actor)
    organization = organizations.create(db, {"name": "合成医院", "kind": "medical", "phone": "000"},
                                        actor=actor)["organization_id"]  # the office's own directory, not a patient's
    case = cooperation.create_case(db, {"patient_id": patient_id, "status": "reported",
                                        "requested_at": TODAY + "T09:00:00+09:00",
                                        "reported_at": TODAY + "T11:00:00+09:00",
                                        "service_category": "emergency_1", "time_band": "night",
                                        "physician_requested": True, "physician_name": text}, actor=actor)["case_id"]
    cooperation.save_enrollment(db, {"patient_id": patient_id, "status": "active", "note": text}, actor=actor)
    cooperation.save_profile(db, {"patient_id": patient_id, "allergy_side_effect": text}, actor=actor)
    with homecare_store.transaction(db):
        workflows.start_tx(db, REGISTRY, patient_id, {"kind": "nursing.steps", "reason": text}, expected_round=0,
                           actor=actor)
        contacts.record_tx(db, REGISTRY, patient_id, {
            "purpose": "core.other", "recipient_kind": "patient", "recipient_id": patient_id, "channel": "phone",
            "direction": "out", "result": "absent", "contacted_at": "2026-01-05T09:00", "memo": text}, actor=actor)
        organizations.link_tx(db, {"patient_id": patient_id, "organization_id": organization,
                                   "relation": "physician", "started_on": TODAY, "note": text}, actor=actor)
        received.record_tx(db, REGISTRY, {"patient_id": patient_id, "kind": "nursing.copy", "received_on": TODAY,
                                          "organization_id": organization, "document_version": text, "note": text},
                           actor=actor)
        delivered_docs.record_tx(db, REGISTRY, {"patient_id": patient_id, "doc_kind": "pharmacy.emergency_contact_doc",
                                                "delivered_on": TODAY, "method": "hand", "recipient": text,
                                                "note": text}, actor=actor)
        pharmacy_reqs.confirm_joint_multi_tx(db, visit, {"confirmation_kind": "physician_joint", "consent_on": TODAY,
                                                         "consent_recipient": text, "physician_name": text,
                                                         "physician_visit_source": "manual", "note": text},
                                             actor=actor)
        meetings.create_tx(db, REGISTRY, patient_id, {"meeting_date": TODAY, "kind": "core.discharge_conference",
                                                      "staff_ids": [actor], "note": text}, actor=actor)
        outside_visit = external.create_tx(db, REGISTRY, {"patient_id": patient_id, "kind": "house_call", "start_date": TODAY,
                                                "note": text}, actor=actor)["external_id"]
        count_exceptions.create_tx(db, patient_id, {"started_on": TODAY, "note": text}, actor=actor)
        # Keep the scope marker in both sources without copying a recorded statement into the report.
        record = records_reports.create_tx(db, {"visit_id": visit, "patient_id": patient_id, "guidance": f"指導記録：{text}"},
                                           actor=actor)["record_id"]
        db.execute("UPDATE pharmacy_visit_records SET status='confirmed' WHERE record_id=?", (record,))
        report = records_reports.draft_report_tx(db, REGISTRY, record, "physician", recipient=text,
                                                 actor=actor)["report_id"]
        plan = care_plans.create_tx(db, {"patient_id": patient_id, "policy": text}, actor=actor)["plan_id"]
    episodes.create_episode(db, {"visit_id": visit}, actor=actor)
    letter = _seed_letter(db, actor, patient_id, organization, text)
    recording = _seed_transcript(db, actor, patient_id, visit, f"録音した発言：{text}")
    ids = {"patient": patient_id, "problem": problem, "residual": residual, "visit": visit, "rx": rx, "absence": absence,
           "external": outside_visit, "record": record, "report": report, "plan": plan, "case": case, "letter": letter,
           "order": order, "audio": recording, "facility": facility_id}
    ids.update(scoped.prepare(db, REGISTRY, actor, patient_id, visit, text, TODAY))
    ids["rx_version"] = db.execute("SELECT version FROM pharmacy_prescriptions WHERE prescription_id=?", (rx,)).fetchone()[0]
    ids["addressed"] = scoped.confirmed_report(db, REGISTRY, actor, patient_id, organization, text, TODAY)
    ids["requests"] = scoped.requests(ids, actor, TODAY)
    return ids


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    seeded = []
    for room, text in ((11, "範囲内"), (12, MARK)):
        patient_id = records.create(db, "patient", {"name": text + " 花子", "kana": "ゴウセイ", "phone": "0"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
        if text == MARK:  # a one-digit id cannot be told from a date or a count in an answer
            db.execute("UPDATE patients SET patient_id=? WHERE patient_id=?", (MARK_ID, patient_id))
            patient_id = MARK_ID
        links.link(db, patient_id, room, actor=actor)
        seeded.append(_seed(db, actor, patient_id, facility, text))
    yield db, *seeded
    db.close()


def _named(route, ids):
    """The parameters with which a screen asks ``route`` about the patient of ``ids``."""
    if route in ids["requests"] and route != "visit-carryovers":
        return ids["requests"][route]
    if route == "pharmacy/zero-dispense-followups":
        return {"patient": str(ids["patient"]), "prescription": str(ids["rx"]), "version": str(ids["rx_version"])}
    if route in ("pharmacy/inquiries.of-prescription", "pharmacy/receipts.of-prescription",
                 "pharmacy/zero-dispense-adjustments"):
        return {"patient": str(ids["patient"]), "prescription": str(ids["rx"])}
    if route == "pharmacy/problem":
        return {"patient": str(ids["patient"]), "id": str(ids["problem"])}
    if route == "pharmacy/problem-sources":
        return {"patient": str(ids["patient"]), "kind": "prescription"}
    if route == "pharmacy/conversation-marks":
        return {k: str(ids[k]) for k in ("patient", "visit", "audio")} | {"version": "1"}
    if route == "pharmacy/visit-run":
        return {"patient": str(ids["patient"]), "visit": str(ids["visit"])}
    if route == "pharmacy/visit-marks":
        return {"patient": str(ids["patient"]), "visits": str(ids["visit"])}
    if route == "inference-run":
        return {"patient": str(ids["patient"]), "actor": "1", "run": "synthetic"}
    if route in ("transcript", "transcript-segments", "audio-clip"):
        return {"patient": str(ids["patient"]), "visit": str(ids["visit"]), "audio": str(ids["audio"]), "version": "1",
                "segment": "0"} if route != "transcript" else {"patient": str(ids["patient"]), "visit": str(ids["visit"])}
    if route == "recipient-communications":
        return {"recipient_type": "facility", "recipient_id": str(ids["facility"])}
    if route == "facility-sheet":
        return {"facility": str(ids["facility"]), "day": TODAY}
    if route in BY_RECORD:
        key, kind = BY_RECORD[route]
        return {key: str(ids[kind]), **({"format": "full"} if route == "pharmacy/prescription-copy" else {})}
    return {**SHARED, "patient": str(ids["patient"]), "patient_id": str(ids["patient"])}


def _ask(db, route, params, allowed, *, signed=False):
    """The answer as text, or None for a refusal. Any other error fails the test instead of hiding a leak."""
    rooms = [{"project_id": 11, "patient_name": "範囲内 花子", "project_type": "patient"},
             {"project_id": 12, "patient_name": MARK + " 花子", "project_type": "patient"}]
    try:
        context = scoped.session(1) if signed or route == "pharmacy/conversation-marks" else None
        answer = homecare_api.read(db, route, params, registry=REGISTRY, allowed=allowed, mcs_patients=lambda: rooms,
                                   actor_context=context)
    except ValueError:
        return None
    if route == "pharmacy/inquiries.timeline" and any(r["kind"] == "proposal" for r in answer["items"]):
        return MARK
    return json.dumps(answer, ensure_ascii=False, default=str)


def _marked(text):
    return text is not None and (MARK in text or str(MARK_ID) in text)


def test_a_restricted_launch_never_shows_the_patient_it_did_not_name(world):
    db, inside, _outside = world
    leaked = {(route, how) for route, subject in ROUTES.items() if subject != "self"
              for how, params in (("in-scope patient", _named(route, inside)), ("no patient", SHARED), ("bare", {}))
              for signed in ([False, True] if route in inside["requests"] else [False])
              if _marked(_ask(db, route, params, {11}, signed=signed))}
    assert leaked == set()


def test_scoped_work_and_intervention_counts_follow_the_visible_patients(world):
    db, inside, outside = world
    for route in ("pharmacy/change-worklist", "pharmacy/my-interventions"):
        params = _named(route, inside)
        for allowed, visible in (({11}, [inside]), ({12}, [outside]), (None, [inside, outside]), (set(), [])):
            result = json.loads(_ask(db, route, params, allowed, signed=True))
            assert {row["patient_id"] for row in result["items"]} == {r["patient"] for r in visible}
            assert result["total"] == len(result["items"])
            if route == "pharmacy/change-worklist":
                assert result["patients"] == result["visits"] == len(visible)
            else:
                assert result["total"] == result["counts"]["pending"] == len(visible)
                summary = json.loads(_ask(db, route, dict(params, aggregate="1"), allowed, signed=True))
                assert summary["counts"] == result["counts"] and summary["total"] == len(visible)
                assert "items" not in summary


def test_new_patient_reads_refuse_the_hidden_patient_with_a_valid_session(world):
    db, inside, outside = world
    routes = outside["requests"].keys() - {"pharmacy/change-worklist", "pharmacy/my-interventions"}
    assert routes <= PATIENT_ROUTES
    for route in sorted(routes):
        params = outside["requests"][route]
        with pytest.raises(ValueError, match="project_not_allowed"):
            homecare_api.read(db, route, params, registry=REGISTRY, allowed={11}, actor_context=scoped.session(1))
        assert _marked(_ask(db, route, params, {12}, signed=True)), route
        answer = _ask(db, route, inside["requests"][route], {11}, signed=True)
        assert answer is not None and not _marked(answer), route


def test_report_copy_is_bound_to_the_addressed_version_and_its_patient(world):
    db, inside, outside = world
    route = "pharmacy/report-copy"

    def state(ids, allowed):
        answer = _ask(db, route, _named(route, ids), allowed, signed=True)
        report = ids["addressed"]
        assert report["finding"] not in answer
        item = json.loads(answer)["record"]
        assert set(item) == {"document_id", "patient_id", "patient_name", "version", "confirmed_version", "digest", "actor",
                             "current", "marks", "recipient", "revision", "token"}
        assert item["patient_name"] == ("範囲内" if ids is inside else MARK) + " 花子"
        assert item["recipient"]["organization"] == "合成医院"
        assert item["document_id"] == report["id"] and item["patient_id"] == ids["patient"]
        assert all(item[key] == report[key] for key in ("version", "confirmed_version", "digest"))
        return item

    def save(op, allowed, item, **values):
        body = dict(actor=item["actor"], id=item["document_id"], expected_version=item["version"],
                    expected_digest=item["digest"], expected_revision=item["revision"],
                    confirmed_version=item["confirmed_version"])
        return homecare_api.write(db, route + "." + op, body | values, registry=REGISTRY, allowed=allowed,
                                  actor_context=scoped.session(item["actor"]))["record"]

    shown, hidden = state(inside, {11}), state(outside, {12})
    assert shown["token"] and hidden["token"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        save("mark", {11}, hidden, token=hidden["token"])
    with pytest.raises(ValueError, match="version_conflict"):
        save("mark", {11}, shown, confirmed_version=shown["confirmed_version"] + 1, token=shown["token"])
    with pytest.raises(ValueError, match="version_conflict"):
        save("mark", None, shown, token=hidden["token"])
    mark = save("mark", {12}, hidden, token=hidden["token"])
    current = state(outside, {12})
    assert current["current"] == mark["copy_id"]
    for item in (shown, current):
        with pytest.raises(ValueError, match="project_not_allowed"):
            save("reverse", {11}, item, copy_id=mark["copy_id"])
    with pytest.raises(ValueError, match="not_found"):
        save("reverse", None, shown, copy_id=mark["copy_id"])
    assert state(inside, {11})["marks"] == []
    assert save("reverse", {12}, current, copy_id=mark["copy_id"])["reverses"] == mark["copy_id"]
    assert state(outside, {12})["current"] is None


def test_the_facility_sheet_only_says_there_is_a_resident_outside_the_launch(world):
    """The control for the probe above: the sheet really answers, and the mark is there without the restriction."""
    db, inside, _outside = world
    params = _named("facility-sheet", inside)
    answer = json.loads(_ask(db, "facility-sheet", params, {11}))
    assert [row["patient_id"] for row in answer["items"]] == [inside["patient"]] and answer["outside"] is True
    assert _marked(_ask(db, "facility-sheet", params, None))


def test_document_suggestion_run_cannot_be_polled_for_an_outside_patient(world):
    db, inside, outside = world
    params = {**_named("inference-run", outside), "run": "synthetic-document", "id": str(inside["letter"])}
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "inference-run", params, registry=REGISTRY, allowed={11}, inference_runs=object())


def test_the_probe_reaches_every_patient_route(world):
    """The control for the test above: the routes really answer, and the mark is really there to be found."""
    db, inside, outside = world
    asked = PATIENT_ROUTES - NEEDS_SNAPSHOT - NEEDS_SIGN_IN

    def query(route, person, allowed):
        signed = route in person["requests"] and route != "visit-carryovers"
        return _ask(db, route, _named(route, person), allowed, signed=signed)

    assert {route for route in asked if query(route, inside, {11}) is None} == set()
    assert {route for route in asked if query(route, outside, {11}) is not None} == set()
    # Dates, revision lists and fixed candidates carry no text of the patient; no file or event is seeded.
    assert {route for route in asked if not _marked(query(route, outside, None))} == {
        "inference-run", "pharmacy/conversation-marks", "pharmacy/visit-marks",
        "external-visit-occurrences", "files", "pharmacy/care-plan-revisions", "pharmacy/cooperation/events",
        "pharmacy/usage-candidates", "pharmacy/visit-record-revisions", "visit-move-slots", "document-review"}


def test_only_the_known_patient_routes_answer_without_a_patient(world):
    """These two mix in office-wide or fixed choices. A new one needs its rows filtered to the launch scope."""
    db, *_ = world
    assert {route for route in PATIENT_ROUTES if _ask(db, route, SHARED, {11}) is not None} == {
        "pharmacy/sources", "pharmacy/usage-candidates"}
