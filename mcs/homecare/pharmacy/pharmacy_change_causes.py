"""処方の変化の「きっかけ」（#1425 の pharmacy_change_causes）。

年表の「変化のあった回」に、薬剤師が選んだ訪問や疑義照会・処方提案を結ぶ。近い日付の候補を並べるのは画面で、
並べただけでは何も結ばれない。結ぶ先は処方（その回）で、処方の行・版・確認の要約値は変えない。
訪問の側の「きっかけ」（visits.cause）は「なぜ訪問したか」で、向きの違う別の関係なので使い回さない。
行は消さず、外すと取消しが残る。誰がいつ結んだか・外したかは行と監査に残る。"""
from __future__ import annotations

import time

from homecare_records import InvalidFields, record_id, require_same_version
from homecare_store import Conflict, audit
from pharmacy_staff import require_pharmacist
import pharmacy_prescriptions as prescriptions

# The target kinds a cause can point at: the body key of its id, its table and its key column.
TARGETS = {"visit": ("visit_id", "visits"), "inquiry": ("inquiry_id", "pharmacy_inquiries")}


def _version(values, key):
    value = values.get(key)
    if type(value) is not int:
        raise InvalidFields([key])
    return value


def _target(db, values, patient_id):
    """The one visit or inquiry the body names, checked against the patient and the state that was shown."""
    given = [kind for kind, (key, _table) in TARGETS.items() if values.get(key) is not None]
    if len(given) != 1:
        raise InvalidFields(["visit_id", "inquiry_id"])
    kind = given[0]
    key, table = TARGETS[kind]
    row = db.execute(f"SELECT * FROM {table} WHERE {key}=?", (record_id(values[key]),)).fetchone()
    # A record of another patient answers as a missing one: nothing about it is confirmed to the caller.
    if row is None or row["patient_id"] != patient_id:
        raise InvalidFields([key])
    if kind == "visit" and row["status"] == "cancelled":
        raise InvalidFields([key])
    if kind == "inquiry" and (row["sent_at"] is None or row["status"] == "withdrawn"):
        # Only a communicated, standing inquiry can have moved a prescription.
        raise InvalidFields([key])
    if row["version"] != _version(values, "expected_target_version"):
        raise Conflict("version_conflict")
    return key, row[key]


def create_tx(db, values, *, actor, registry):
    """Join one visit or inquiry to one prescription as the cause of its change, inside a caller's transaction.

    ``values``: prescription_id with expected_prescription_version, and visit_id or inquiry_id with
    expected_target_version — the versions the pharmacist saw, so a record changed since is refused with
    ``version_conflict`` rather than joined unseen. Both must be the same patient's; the prescription's own
    version is read, never raised."""
    if not db.in_transaction:
        raise RuntimeError("change cause outside transaction")
    require_pharmacist(db, actor, registry)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    rx = prescriptions.prescription(db, record_id(values.get("prescription_id")))
    if rx["voided_at"] is not None:
        raise Conflict("prescription_voided")
    if rx["version"] != _version(values, "expected_prescription_version"):
        raise Conflict("version_conflict")
    key, target = _target(db, values, rx["patient_id"])
    if db.execute(f"SELECT 1 FROM pharmacy_change_causes WHERE prescription_id=? AND {key}=? AND cancelled_at IS NULL",
                  (rx["prescription_id"], target)).fetchone():
        raise Conflict("cause_already_linked")
    now = time.time()
    cause_id = db.execute(
        f"INSERT INTO pharmacy_change_causes(patient_id,prescription_id,{key},created_by,created_at,updated_at,"
        "prescription_version,target_version) VALUES (?,?,?,?,?,?,?,?)",
        (rx["patient_id"], rx["prescription_id"], target, actor, now, now,
         rx["version"], values["expected_target_version"])).lastrowid
    created = get_cause(db, cause_id)
    audit(db, actor, "pharmacy.change-cause.create", cause_id, None, created)
    return created


def remove_tx(db, cause_id, expected_version, *, actor, registry):
    """Remove one join: the row stays with who and when, and the change reads as it did before."""
    if not db.in_transaction:
        raise RuntimeError("change cause remove outside transaction")
    require_pharmacist(db, actor, registry)
    before = get_cause(db, cause_id)
    if before["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    require_same_version(before, expected_version)
    now = time.time()
    db.execute("UPDATE pharmacy_change_causes SET cancelled_at=?, cancelled_by=?, version=version+1, updated_at=? "
               "WHERE cause_id=?", (now, actor, now, cause_id))
    after = get_cause(db, cause_id)
    audit(db, actor, "pharmacy.change-cause.remove", cause_id, before, after)
    return after


def get_cause(db, cause_id):
    row = db.execute("SELECT * FROM pharmacy_change_causes WHERE cause_id=?", (cause_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def live(db, patient_id):
    """The patient's joins that are not removed, with who joined them and the visit as it stands now (moved,
    cancelled or done), so a joined cause is named even when it left the timeline's window."""
    return [dict(row) for row in db.execute(
        "SELECT c.cause_id,c.version,c.prescription_id,c.prescription_version,c.target_version,c.visit_id,c.inquiry_id,"
        "c.created_at,s.name AS created_by_name,"
        "v.visit_date,v.status AS visit_status,v.kind AS visit_kind,v.purposes AS visit_purposes,"
        "v.purpose_note AS visit_purpose_note "
        "FROM pharmacy_change_causes c LEFT JOIN staff s ON s.staff_id=c.created_by "
        "LEFT JOIN visits v ON v.visit_id=c.visit_id "
        "WHERE c.patient_id=? AND c.cancelled_at IS NULL ORDER BY c.cause_id", (patient_id,))]
