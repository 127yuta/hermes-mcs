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
    visit = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (edition.get("visit_id"),)).fetchone()
    if visit is None or visit["patient_id"] != edition.get("patient_id"):
        return None
    try:
        session, evidence = documents.load_binding(found["binding_json"])
    except ContextError:
        return None
    return _bound_day(edition, session, evidence, day)


def _bound_day(edition, session, evidence, day):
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
    return day


def current_provisions(db, targets):
    """閲覧範囲内の文書番号と患者番号の組から、現行確定版の提供を1件ずつ読む。取消分は除く。"""
    if not targets:
        return {}
    rows = db.execute("""
        SELECT d.document_id,d.patient_id,d.kind,d.visit_id,d.period_start,d.period_end,d.recipient_organization_id,
               d.recipient_contact_id,d.recipient_relation,d.version,d.confirmed_version,c.schema_version,
               c.values_json,c.header_json,c.binding_json,c.digest,c.reason,
               (SELECT json_group_array(json_array(p.provision_id,p.provided_on)) FROM document_provisions p
                WHERE p.document_id=d.document_id AND p.confirmed_version=d.confirmed_version
                  AND p.reverses IS NULL AND NOT EXISTS (
                     SELECT 1 FROM document_provisions x WHERE x.reverses=p.provision_id)) AS deliveries
          FROM json_each(?) requested JOIN documents d ON d.document_id=CAST(requested.key AS INTEGER)
            AND d.patient_id=requested.value
          JOIN visits v ON v.visit_id=d.visit_id AND v.patient_id=d.patient_id
          JOIN document_versions c USING(document_id,confirmed_version)
         WHERE d.kind='pharmacy.visit_report' AND d.status='confirmed'""", (json.dumps(targets),))
    result = {}
    for row in rows:
        doc = dict(row)
        try:
            values = documents.verified_values(doc)
            session, evidence = documents.load_binding(doc["binding_json"])
        except ContextError:
            continue
        day = values.get("visit_date")
        if not calendar_date(day) or not _bound_day(doc, session, evidence, day):
            continue
        pins = [pin.row_id for pin in session.pins if pin.source == "pharmacy.visit_record"]
        if len(pins) != 1:
            continue
        receipt = dict(document_id=doc["document_id"], confirmed_version=doc["confirmed_version"],
                       report_id=None, report_version=doc["version"], provision_target_date=day,
                       organization_id=doc["recipient_organization_id"], contact_id=doc["recipient_contact_id"],
                       digest=doc["digest"])
        result[doc["document_id"]] = {
            "record_id": pins[0], "visit_id": doc["visit_id"],
            "events": [dict(receipt, provision_id=key, provided_on=date, provided_date_state=state(day, date))
                       for key, date in sorted(json.loads(doc["deliveries"]))]}
    return result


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
