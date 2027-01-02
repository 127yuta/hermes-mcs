"""連絡の記録・文面と訪問前の連絡の経路（#655・#1205）。"""
from datetime import date, timedelta

import homecare_contact_topics as topics
import homecare_contacts as contacts
import homecare_links as links
import homecare_registry
import homecare_schedule
import homecare_visits as visits
from homecare_records import record_id as _id
from homecare_store import transaction


def read_patient_contacts(db, params, ctx):
    """1人の患者の連絡の記録と、連絡できる相手。"""
    visit = _id(params["visit"]) if "visit" in params else None
    return contacts.for_patient(db, ctx.registry, _id(params.get("patient")), visit_id=visit)


def read_followups(db, params, ctx):
    """返事の記録がない用件。閲覧の範囲の患者だけ。"""
    return contacts.open_followups(db, ctx.registry, patients=links.in_scope_patient_ids(db, ctx.allowed))


def read_visit_contacts(db, params, ctx):
    """今日と明日の予定のうち、訪問前の連絡が確定していないもの。閲覧の範囲の患者だけ。"""
    today = visits.site_today()
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    return {"today": today, "items": contacts.pending_visits(
        db, today, tomorrow, patients=links.in_scope_patient_ids(db, ctx.allowed))}


def write_record(db, body, op, ctx):
    """連絡を1件記録する。"""
    with transaction(db):
        return {"record": contacts.record_tx(db, ctx.registry, _id(body.get("patient")), body.get("values"),
                                             after=body.get("after"), actor=body.get("actor"))}


def write_reverse(db, body, op, ctx):
    """連絡の記録を1件打ち消す。巡回への1回の連絡は、全員の分をまとめて打ち消す。"""
    with transaction(db):
        return {"record": contacts.reverse_tx(db, ctx.registry, _id(body.get("id")), body.get("reason"),
                                              actor=body.get("actor"))}


def write_visit_record(db, body, op, ctx):
    """訪問1件か巡回の全員への訪問前の連絡と、決まったことを記録する。日時の変更には訪問の変更と同じ確認が付く。"""
    with transaction(db):
        call_id, changed = contacts.record_visits_tx(db, ctx.registry, body, body.get("values"), actor=body.get("actor"),
                                                     patients=links.in_scope_patient_ids(db, ctx.allowed))
        warnings = homecare_schedule.checked_visit_warnings(
            db, ctx.registry, body, changed[0],
            position_patient_ids=links.in_scope_patient_ids(db, ctx.allowed)) if "visit" in body else []
        found = contacts.visit_contacts(db, [visit["visit_id"] for visit in changed])
    return {"record": {"call_id": call_id, "visits": [
        {**{field: visit[field] for field in ("visit_id", "patient_id", "version", "status", "visit_date", "start_time",
                                              "time_confirmed")}, "contact": found[visit["visit_id"]]}
        for visit in changed]}, "warnings": warnings}


def write_text(db, body, op, ctx):
    """相手に伝える文面を作る。送信はしない。"""
    with transaction(db):
        return contacts.text_tx(db, ctx.registry, _id(body.get("patient")), body.get("values"), actor=body.get("actor"))


READS = {"contact-topics": homecare_registry.read(topics.read, subject="patient"),
         "patient-contacts": homecare_registry.read(read_patient_contacts, subject="patient"),
         "contact-followups": homecare_registry.read(read_followups, subject="office"),
         "visit-contacts": homecare_registry.read(read_visit_contacts, subject="office")}
WRITES = {
    "contact.topics": homecare_registry.write(topics.write, level="nonclinical_write"),
    "contact.record": homecare_registry.write(write_record, level="nonclinical_write"),
    "contact.reverse": homecare_registry.write(write_reverse, level="nonclinical_write",
        row_refs=(("id", "contact_logs", "contact_id", False),)),
    "visit-contact.record": homecare_registry.write(write_visit_record, level="nonclinical_write",
        row_refs=(("visit", "visits", "visit_id", False), ("round", "visits", "round_id", False))),
    "contact.text": homecare_registry.write(write_text, level="nonclinical_write", effect="output"),
}
ROW_REFS = homecare_registry.row_references(WRITES)
DIRECT = frozenset({"contact.record", "contact.topics", "contact.text"})
ERRORS = frozenset({"visit_not_planned"})
