"""人が直した見込み日（#624 の pharmacy_supply_adjustments）。

薬剤師が服用期間の計算ではなく実情で直した日付。行は消えず、取消しも行に残る。
直した値が効くのは、元にした処方がその処方元の直近でありつづける間だけ——新しい処方が入れば
読取り時に外れる。決まった規則だけで行い、推論は使わない。"""
from __future__ import annotations

import time

from homecare_records import InvalidFields, get as records_get
from homecare_store import Conflict, audit
from pharmacy_staff import require_pharmacist
import pharmacy_prescriptions as prescriptions
from pharmacy_sources import group_key, key_of

KINDS = ("next", "runout")


def _clean_kind(kind):
    if kind not in KINDS:
        raise InvalidFields(["kind"])
    return kind


def adjust_tx(db, values, *, actor, registry):
    """A pharmacist's correction of one expectation inside a caller's transaction.

    ``values``: patient_id, kind ('next' | 'runout'), adjusted_on, reason, basis_prescription_id.
    One active adjustment per patient, kind and source: a second one is refused until the first is cleared,
    so the audit always reads which correction replaced which — never a silent overwrite."""
    if not db.in_transaction:
        raise RuntimeError("supply adjust outside transaction")
    require_pharmacist(db, actor, registry)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    missing = [key for key in ("patient_id", "kind", "adjusted_on", "reason", "basis_prescription_id")
               if values.get(key) in (None, "")]
    if missing:
        raise InvalidFields(missing)
    kind = _clean_kind(values["kind"])
    patient = records_get(db, "patient", values["patient_id"])
    basis = prescriptions.prescription(db, values["basis_prescription_id"])
    if basis["patient_id"] != patient["patient_id"]:
        raise InvalidFields(["basis_prescription_id"])
    if basis["voided_at"] is not None or basis["prescription_kind"] == "temporary":
        # the read side never applies a correction whose basis is void or temporary — saving one
        # would only block the correction meant for the same series until somebody clears the dead row
        raise InvalidFields(["basis_prescription_id"])
    import datetime
    try:
        adjusted_on = datetime.date.fromisoformat(str(values["adjusted_on"])).isoformat()
    except (TypeError, ValueError):
        raise InvalidFields(["adjusted_on"]) from None
    reason = str(values["reason"]).strip()
    if not reason or len(reason) > 200:
        raise InvalidFields(["reason"])
    source_id = key_of(db, basis)
    key = group_key(source_id, basis["institution"], basis.get("department"))
    siblings = db.execute(
        "SELECT adjustment_id, basis_prescription_id FROM pharmacy_supply_adjustments "
        "WHERE patient_id=? AND kind=? AND cancelled_at IS NULL",
        (patient["patient_id"], kind)).fetchall()
    # Only a live correction blocks: one whose basis stopped being the newest of its source no longer
    # applies at read time either, so refusing the new correction would dead-end the series with no
    # screen to clear the dead row — the same rule _live_adjustments reads by.
    effective = db.execute(
        f"SELECT prescription_id, institution, department, source_id FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND {prescriptions.EFFECTIVE} AND prescription_kind<>'temporary' "
        "ORDER BY issued_on, prescription_id", (patient["patient_id"],)).fetchall()
    newest = {}
    for row in effective:
        newest[group_key(key_of(db, row), row["institution"], row["department"])] = row["prescription_id"]
    for sibling in siblings:
        other = prescriptions.prescription(db, sibling["basis_prescription_id"])
        other_key = group_key(key_of(db, other), other["institution"], other.get("department"))
        if other_key == key and newest.get(other_key) == sibling["basis_prescription_id"]:
            raise Conflict("supply_adjustment_exists")
    now = time.time()
    adjustment_id = db.execute(
        "INSERT INTO pharmacy_supply_adjustments(patient_id,kind,adjusted_on,reason,basis_prescription_id,"
        "source_id,created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (patient["patient_id"], kind, adjusted_on, reason, basis["prescription_id"],
         source_id, actor, now, now)).lastrowid
    created = get_adjustment(db, adjustment_id)
    audit(db, actor, "pharmacy.supply.adjust", adjustment_id, None, created)
    return created


def adjust(db, values, *, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return adjust_tx(db, values, actor=actor, registry=registry)


def clear_tx(db, adjustment_id, *, actor, registry):
    """Cancel one adjustment: the row stays with who and when, and stops applying from that moment."""
    if not db.in_transaction:
        raise RuntimeError("supply clear outside transaction")
    require_pharmacist(db, actor, registry)
    row = db.execute("SELECT * FROM pharmacy_supply_adjustments WHERE adjustment_id=?", (adjustment_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    before = dict(row)
    now = time.time()
    db.execute("UPDATE pharmacy_supply_adjustments SET cancelled_at=?, cancelled_by=?, version=version+1,"
               "updated_at=? WHERE adjustment_id=?", (now, actor, now, adjustment_id))
    after = get_adjustment(db, adjustment_id)
    audit(db, actor, "pharmacy.supply.clear", adjustment_id, before, after)
    return after


def clear(db, adjustment_id, *, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return clear_tx(db, adjustment_id, actor=actor, registry=registry)


def get_adjustment(db, adjustment_id):
    row = db.execute("SELECT * FROM pharmacy_supply_adjustments WHERE adjustment_id=?", (adjustment_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def uncancelled(db, patient_ids):
    """Every uncancelled adjustment of the patients in one read, however many patients are asked for.

    Whether one still applies is decided by the reader (pharmacy_expected), who knows which prescription
    is the newest of its source; this module only stores the rows."""
    ids = sorted({int(patient_id) for patient_id in patient_ids})
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    out = {}
    for row in db.execute(
            f"SELECT * FROM pharmacy_supply_adjustments WHERE patient_id IN ({marks}) AND cancelled_at IS NULL", ids):
        out.setdefault(row["patient_id"], []).append(dict(row))
    return out
