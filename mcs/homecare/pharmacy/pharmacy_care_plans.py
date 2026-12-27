"""薬学的管理指導の計画・医師指示・同意・初回説明の記録（#434）。

確定は薬剤師だけ、下書きの入力は事務も可。版は追記だけの履歴に残し、3年保存を妨げないよう削除しない。
見直しの期限は確定から1か月。期限切れや未作成は「確認が必要」と出し、算定の可否は断定しない。"""
import calendar
import datetime
import json
import time

import homecare_records as records
import homecare_states
import homecare_visits
import pharmacy_plan_hearings as hearing
from homecare_store import Conflict, audit
from pharmacy_staff import require_pharmacist
from mcs_util import positive

TEXT_LIMITS = {"disease": 200, "policy": 500, "instructed_by": 100, "instruction_note": 500,
               "consent_note": 200, "management": 500, "guidance": 1000, "frequency": 100}
DATE_FIELDS = ("instructed_on", "consent_on", "first_explanation_on", "emergency_doc_on", "valid_from")
EDIT_FIELDS = tuple(TEXT_LIMITS) + DATE_FIELDS
# 確定した計画の見直しは下書きへ戻し、薬剤師がもう一度確定する。ended は台帳の制約にあるが、この状態にする操作はまだない。
TRANSITIONS = {"draft": frozenset({"confirmed"}), "confirmed": frozenset({"draft"}), "ended": frozenset()}


def _clean(values):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = []
    row = {}
    for field, limit in TEXT_LIMITS.items():
        value = values.get(field) or ""
        if not isinstance(value, str) or len(value) > limit:
            bad.append(field)
        row[field] = value if isinstance(value, str) else ""
    for field in DATE_FIELDS:
        value = values.get(field) or ""
        if value and not records.calendar_date(value):
            bad.append(field)
        row[field] = value
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return row


def of_patient(db, patient_id):
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_care_plans WHERE patient_id=? ORDER BY created_at DESC", (patient_id,))]
    review = hearing.checks(db, patient_id, rows)
    for row in rows:
        if row["plan_id"] in review:
            row["hearing_review"] = review[row["plan_id"]]
    return rows


def current(db, patient_id):
    row = db.execute(
        "SELECT * FROM pharmacy_care_plans WHERE patient_id=? AND status='confirmed' ORDER BY confirmed_at DESC LIMIT 1",
        (patient_id,)).fetchone()
    return dict(row) if row else None


def get(db, plan_id):
    row = db.execute("SELECT * FROM pharmacy_care_plans WHERE plan_id=?", (plan_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def versioned(db, plan_id, expected_version, *, patient_id=None):
    """Require the selected version and, for history and print requests, the open patient."""
    row = get(db, plan_id)
    if patient_id is not None and row["patient_id"] != patient_id:
        raise ValueError("not_found")
    records.require_same_version(row, expected_version)
    return row


def revision(db, plan_id, revision_id):
    """One immutable confirmation from the selected plan. Listing revisions returns metadata only."""
    row = db.execute("SELECT r.revision_id,r.version,r.actor,r.created_at,r.snapshot_json,r.plan_id,p.patient_id "
                     "FROM pharmacy_care_plan_revisions r JOIN pharmacy_care_plans p ON p.plan_id=r.plan_id "
                     "WHERE r.plan_id=? AND r.revision_id=?", (plan_id, revision_id)).fetchone()
    if row is None:
        raise ValueError("not_found")
    data = dict(row)
    stored = json.loads(data.pop("snapshot_json"))
    data["fields"] = {field: stored.get(field, "") for field in EDIT_FIELDS}
    return data


def revisions(db, plan_id):
    return [dict(row) for row in db.execute(
            "SELECT revision_id,version,actor,created_at FROM pharmacy_care_plan_revisions WHERE plan_id=? ORDER BY version",
            (plan_id,))]


def create_tx(db, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("care plan write outside transaction")
    records.require_actor(db, actor)
    patient_id = values.get("patient_id") if isinstance(values, dict) else None
    if not positive(patient_id):
        raise records.InvalidFields(["patient_id"])
    row = _clean(values)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO pharmacy_care_plans(patient_id,disease,policy,instructed_by,instructed_on,instruction_note,"
        "consent_on,consent_note,first_explanation_on,emergency_doc_on,management,guidance,frequency,valid_from,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (patient_id, row["disease"], row["policy"], row["instructed_by"], row["instructed_on"],
         row["instruction_note"], row["consent_on"], row["consent_note"], row["first_explanation_on"],
         row["emergency_doc_on"], row["management"], row["guidance"], row["frequency"], row["valid_from"], now, now))
    audit(db, actor, "care_plan.create", cursor.lastrowid, None, {"patient_id": patient_id})
    return {"plan_id": cursor.lastrowid, "patient_id": patient_id, "status": "draft", "version": 1, **row}


def _save_draft(db, plan_id, values, expected_version, actor, *, revising, reviewed_fields):
    if not db.in_transaction:
        raise RuntimeError("care plan write outside transaction")
    records.require_actor(db, actor)
    row = versioned(db, plan_id, expected_version)
    if revising and not homecare_states.allows(TRANSITIONS, row["status"], "draft"):
        raise Conflict("not_confirmed")
    if not revising and row["status"] != "draft":
        raise Conflict("already_confirmed")
    # Omitted fields belong to the checked version. An explicit empty string still clears a field.
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    if "patient_id" in values and values["patient_id"] != row["patient_id"]:
        raise ValueError("not_found")
    cleaned = _clean({**row, **values})
    changed = [field for field in EDIT_FIELDS if row[field] != cleaned[field]]
    if reviewed_fields is not None:
        if (not isinstance(reviewed_fields, list) or not all(isinstance(key, str) for key in reviewed_fields)
                or sorted(reviewed_fields) != sorted(changed)):
            raise Conflict("version_conflict")
    if not changed:
        raise records.InvalidFields(["values"])
    assignments = ",".join(f"{field}=?" for field in changed)
    db.execute(f"UPDATE pharmacy_care_plans SET {assignments},status='draft',version=version+1,updated_at=? "
               "WHERE plan_id=?", (*[cleaned[field] for field in changed], time.time(), plan_id))
    after = {"status": "draft"} if revising else cleaned
    if reviewed_fields:
        removed = hearing.reviewed_removals(db, row, cleaned, changed)
        if removed:
            after["removed_hearing_uses"] = removed
    if revising:
        audit(db, actor, "care_plan.revise", plan_id, {"status": row["status"]}, after)
    else:
        audit(db, actor, "care_plan.update", plan_id, None, after)
    return get(db, plan_id)


def update_tx(db, plan_id, values, *, expected_version, actor, reviewed_fields=None):
    """Edit only a draft's fields."""
    return _save_draft(db, plan_id, values, expected_version, actor, revising=False, reviewed_fields=reviewed_fields)


def confirm_tx(db, registry, plan_id, *, expected_version, actor):
    """Confirm a draft or a revision: pharmacists only. The whole snapshot is appended to the revisions."""
    if not db.in_transaction:
        raise RuntimeError("care plan write outside transaction")
    require_pharmacist(db, actor, registry)
    row = versioned(db, plan_id, expected_version)
    if not homecare_states.allows(TRANSITIONS, row["status"], "confirmed"):
        raise Conflict("already_confirmed")
    hearing.require_current(db, row)
    now = time.time()
    db.execute("UPDATE pharmacy_care_plans SET status='confirmed',confirmed_by=?,confirmed_at=?,version=version+1,"
               "updated_at=? WHERE plan_id=?", (actor, now, now, plan_id))
    updated = get(db, plan_id)
    db.execute("INSERT INTO pharmacy_care_plan_revisions(plan_id,version,snapshot_json,actor,created_at) VALUES(?,?,?,?,?)",
               (plan_id, updated["version"], json.dumps({key: updated[key] for key in EDIT_FIELDS}, ensure_ascii=False,
                                                        sort_keys=True), actor, now))
    audit(db, actor, "care_plan.confirm", plan_id, {"status": row["status"]}, {"status": "confirmed"})
    return updated


def revise_tx(db, plan_id, values, *, expected_version, actor, reviewed_fields=None):
    """Start from a confirmation. The revised text stays a draft until a pharmacist confirms it."""
    return _save_draft(db, plan_id, values, expected_version, actor, revising=True, reviewed_fields=reviewed_fields)


def review_status(db, patient_id, *, as_of=None):
    """The review deadline: one month after the last confirm. Never a billing judgment — 'confirmation needed'."""
    plan = current(db, patient_id)
    if plan is None:
        draft = db.execute("SELECT 1 FROM pharmacy_care_plans WHERE patient_id=? AND status='draft'",
                           (patient_id,)).fetchone()
        return {"state": "draft_open" if draft else "missing", "label": "確認が必要"}
    confirmed = datetime.datetime.fromtimestamp(plan["confirmed_at"] or 0, homecare_visits.SITE_TIME).date()
    year, month = confirmed.year + (confirmed.month == 12), confirmed.month % 12 + 1
    deadline = datetime.date(year, month, min(confirmed.day, calendar.monthrange(year, month)[1]))
    today = datetime.date.fromisoformat(as_of or homecare_visits.site_today())
    days = (deadline - today).days
    if days < 0:
        state = "overdue"
    elif days <= 7:
        state = "due_soon"
    else:
        state = "current"
    return {"state": state, "deadline": deadline.isoformat(), "days": days, "label": "確認が必要" if state != "current" else ""}
