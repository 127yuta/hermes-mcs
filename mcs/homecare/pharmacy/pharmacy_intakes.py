"""訪問薬剤管理の依頼受付票を患者別に記録し、追加確認では同じ票を版付きで更新する。"""
import json
import time

import homecare_records as records
import homecare_store
from pharmacy_intake_fields import FIELDS

# Only the latest call's handover essentials belong on the sheet. In particular,
# a reported condition or a negative answer is never a confirmed clinical entry.
_GLANCE = ("number", "received_date", "received_time", "requester", "requester_phone", "reported_condition",
           "needed_date", "needed_time", "reply_due_date", "reply_due_time", "reply_status", "decision", "handover")


def _answer(spec, value):
    """None means unanswered. It is distinct from explicit 'unknown' or 'none' choices."""
    kind = spec["kind"]
    if kind == "multi":
        if not isinstance(value, list) or any(not isinstance(item, str) or item not in spec["options"] for item in value):
            raise ValueError
        selected = set(value)
        if len(selected) != len(value) or len(selected) > 1 and selected.intersection(spec.get("exclusive", ())):
            raise ValueError
        return [code for code in spec["options"] if code in selected] or None
    if not isinstance(value, str):
        raise ValueError
    value = value.strip()
    if not value:
        return None
    if kind == "select":
        if value not in spec["options"]:
            raise ValueError
        return value
    if len(value) > spec["limit"] or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise ValueError
    if kind != "textarea" and ("\n" in value or "\r" in value):
        raise ValueError
    if kind == "date" and not records.calendar_date(value) or kind == "time" and not records.clock_time(value):
        raise ValueError
    if kind == "tel" and not records.reachable_phone(value):
        raise ValueError
    if kind == "age" and not (value.isascii() and value.isdigit()):
        raise ValueError
    value.encode("utf-8")
    return value


def _checked(values, *, previous=None):
    """Partial updates preserve unanswered-on-this-request fields. Explicit blanks clear an answer."""
    if not isinstance(values, dict) or not values or records.unknown_fields(values, FIELDS):
        raise records.InvalidFields(["intake"])
    bad = []
    answers = dict(previous or {})
    for key, value in values.items():
        try:
            answer = _answer(FIELDS[key], value)
        except ValueError:
            bad.append(key)
            continue
        if answer is None:
            answers.pop(key, None)
        else:
            answers[key] = answer
    if answers.get("rx_start") and answers.get("rx_end") and answers["rx_start"] > answers["rx_end"]:
        bad.append("rx_end")
    for kind in ("allergy", "reaction"):
        if answers.get(kind) == "none" and answers.get(kind + "_details"):
            bad.extend((kind, kind + "_details"))
    if answers.get("remaining_until") in ("none", "unknown") and answers.get("remaining_date"):
        bad.extend(("remaining_until", "remaining_date"))
    if answers.get("discharge_rx") == "no" and (answers.get("rx_start") or answers.get("rx_end")):
        bad.append("discharge_rx")
    if answers.get("reply_status") == "pending" and (answers.get("replied_date") or answers.get("replied_time")):
        bad.append("reply_status")
    if bad:
        raise records.InvalidFields(["intake_" + key for key in bad])
    encoded = json.dumps(answers, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if not answers or len(encoded.encode("utf-8")) > 65536:
        raise records.InvalidFields(["intake"])
    return encoded


def _decode(row):
    record = dict(row)
    record["values"] = json.loads(record.pop("values_json"))
    return record


def _get(db, patient_id, intake_id):
    row = db.execute("SELECT * FROM pharmacy_phone_intakes WHERE patient_id=? AND intake_id=?",
                     (patient_id, intake_id)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return _decode(row)


def history(db, patient_id, params):
    """A bounded page for one patient, keeping the intake order when a prior call is supplemented."""
    records.get(db, "patient", patient_id)

    def fetch(limit, offset):
        rows = db.execute("SELECT * FROM pharmacy_phone_intakes WHERE patient_id=? "
                          "ORDER BY intake_id DESC LIMIT ? OFFSET ?", (patient_id, limit, offset))
        return [_decode(row) for row in rows]

    return records.page(fetch, params, size=5)


def latest(db, patient_id):
    """The most recently registered intake, with only the fields used for the patient sheet."""
    row = db.execute("SELECT intake_id,values_json FROM pharmacy_phone_intakes WHERE patient_id=? "
                     "ORDER BY intake_id DESC LIMIT 1", (patient_id,)).fetchone()
    if row is None:
        return None
    values = json.loads(row["values_json"])
    return {"intake_id": row["intake_id"], **{key: values[key] for key in _GLANCE if key in values}}


def create_tx(db, patient_id, values, *, actor):
    """Record an initial or subsequent call, optionally in the same transaction as patient registration."""
    if not db.in_transaction:
        raise RuntimeError("intake write outside transaction")
    records.require_actor(db, actor)
    records.get(db, "patient", patient_id)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO pharmacy_phone_intakes(patient_id,values_json,created_by,updated_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?)", (patient_id, _checked(values), actor, actor, now, now))
    record = _get(db, patient_id, cursor.lastrowid)
    homecare_store.audit(db, actor, "pharmacy.phone_intake.create", cursor.lastrowid, None, record)
    return record


def update_tx(db, patient_id, intake_id, values, *, actor, expected_version):
    """Edit only the reviewed intake for this patient. A concurrent edit must be reviewed first."""
    if not db.in_transaction:
        raise RuntimeError("intake write outside transaction")
    records.require_actor(db, actor)
    if type(expected_version) is not int or expected_version < 1:
        raise records.InvalidFields(["expected_version"])
    before = _get(db, patient_id, intake_id)
    if before["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    encoded = _checked(values, previous=before["values"])
    cursor = db.execute("UPDATE pharmacy_phone_intakes SET values_json=?,updated_by=?,updated_at=?,version=version+1 "
                        "WHERE patient_id=? AND intake_id=? AND version=?",
                        (encoded, actor, time.time(), patient_id, intake_id, expected_version))
    if cursor.rowcount != 1:
        raise homecare_store.Conflict("version_conflict")
    record = _get(db, patient_id, intake_id)
    homecare_store.audit(db, actor, "pharmacy.phone_intake.update", intake_id, before, record)
    return record
