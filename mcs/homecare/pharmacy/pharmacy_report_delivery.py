"""薬局の訪問報告の提供日を、確定時に示された対象訪問の日付と照合する。"""
import json

import homecare_documents as documents
from homecare_document_context import ContextError
from homecare_records import calendar_date
from homecare_store import Conflict
from mcs_util import positive

BEFORE_VISIT = "provision_before_visit"
DATE_UNKNOWN = "provision_date_unknown"
VALID = "valid"
BEFORE = "before_visit"
UNKNOWN = "unknown"
UNRECORDED = "unrecorded"
VISIT_DAY_SOURCE = "pharmacy.visit_day"


def _object(text):
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _visit_date_in_audit(row):
    values = _object(row["after_json"]) if row else None
    day = values.get("visit_date") if values else None
    return day if calendar_date(day) else None


def legacy_target_date(db, report):
    """旧様式の報告が確定した時点の対象訪問日。復元できなければ None。

    訪問は後から移動できるため、現在の行ではなく report.confirm より前の visit.create/update の監査を読む。
    確定の監査・対象行・患者の一致が示せない旧記録は、日付を確認できないものとして扱う。"""
    confirmations = db.execute(
        "SELECT event_id FROM audit_events WHERE kind='report.confirm' AND entity_id=? ORDER BY event_id LIMIT 2",
        (report["report_id"],)).fetchall()
    if len(confirmations) != 1:
        return None
    record = db.execute(
        "SELECT visit_id FROM pharmacy_visit_records WHERE record_id=? AND patient_id=?",
        (report["record_id"], report["patient_id"])).fetchone()
    if record is None:
        return None
    visit = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (record["visit_id"],)).fetchone()
    if visit is None or visit["patient_id"] != report["patient_id"]:
        return None
    before = confirmations[0]["event_id"]
    updated = db.execute(
        "SELECT after_json FROM audit_events WHERE kind='visit.update' AND entity_id=? AND event_id<? "
        "ORDER BY event_id DESC LIMIT 1", (record["visit_id"], before)).fetchone()
    if updated is not None:
        return _visit_date_in_audit(updated)
    created = db.execute(
        "SELECT after_json FROM audit_events WHERE kind='visit.create' AND entity_id=? AND event_id<? "
        "ORDER BY event_id DESC LIMIT 1", (record["visit_id"], before)).fetchone()
    return _visit_date_in_audit(created)


def document_target_date(db, edition):
    """新様式の確定版が一意に示す対象訪問日。示せなければ None。"""
    if not isinstance(edition, dict):
        return None
    values = edition.get("values")
    if not isinstance(values, dict) and isinstance(edition.get("values_json"), str):
        values = _object(edition["values_json"])
    day = values.get("visit_date") if isinstance(values, dict) else None
    if not calendar_date(day):
        return None
    document_id, number = edition.get("document_id"), edition.get("confirmed_version")
    if not positive(document_id) or not positive(number):
        return None
    found = db.execute(
        "SELECT binding_json FROM document_versions WHERE document_id=? AND confirmed_version=?",
        (document_id, number)).fetchone()
    if found is None:
        return None
    try:
        session, evidence = documents.load_binding(found["binding_json"])
    except ContextError:
        return None
    if "recipient_organization_id" in edition:
        recipient = (edition.get("recipient_organization_id"), edition.get("recipient_contact_id"),
                     edition.get("recipient_relation"))
    else:
        recipient = edition.get("recipient")
        recipient = None if recipient is None else (
            recipient.get("organization_id"), recipient.get("contact_id"), recipient.get("relation"))
    period = edition.get("period")
    if period is None and edition.get("period_start") is not None:
        period = (edition.get("period_start"), edition.get("period_end"))
    period = None if period is None else tuple(period)
    bound_recipient = session.recipient
    bound_recipient = None if bound_recipient is None else (
        bound_recipient.organization_id, bound_recipient.contact_id, bound_recipient.relation)
    if ((session.patient_id, session.kind, session.version, session.visit_id, session.period, bound_recipient) !=
            (edition.get("patient_id"), edition.get("kind"), edition.get("schema_version"), edition.get("visit_id"),
             period, recipient)):
        return None
    refs = evidence.get("visit_date")
    if not isinstance(refs, list) or len(refs) != 1:
        return None
    ref = refs[0]
    if (not isinstance(ref, list) or len(ref) != 2 or ref[0] != VISIT_DAY_SOURCE
            or ref[1] != edition.get("visit_id") or session.visit_id != edition.get("visit_id")
            or session.patient_id != edition.get("patient_id")):
        return None
    visit = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (edition.get("visit_id"),)).fetchone()
    if visit is None or visit["patient_id"] != edition.get("patient_id"):
        return None
    return day


def state(target_date, provided_on):
    """提供日の事実と、確定時の対象訪問日との関係。事実そのものは消さずに区別する。"""
    if not provided_on:
        return UNRECORDED
    if not calendar_date(provided_on) or not target_date:
        return UNKNOWN
    if provided_on < target_date:
        return BEFORE
    return VALID


def require_target_date(target_date, provided_on):
    """新しく有効な提供として書けるときだけ通す。入力の日付欄に返す符号を持たせる。"""
    if target_date is None:
        error = Conflict(DATE_UNKNOWN)
        error.fields = ["provided_on"]
        raise error
    if provided_on < target_date:
        error = Conflict(BEFORE_VISIT)
        error.fields = ["provided_on"]
        error.provision_target_date = target_date
        raise error


def validate_legacy(db, report, provided_on):
    require_target_date(legacy_target_date(db, report), provided_on)


def validate_document(db, edition, provided_on):
    require_target_date(document_target_date(db, edition), provided_on)
