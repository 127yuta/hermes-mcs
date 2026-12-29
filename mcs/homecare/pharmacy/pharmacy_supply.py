"""人が直した見込み日（#624 の pharmacy_supply_adjustments）。

薬剤師が服用期間の計算ではなく実情で直した日付。行は消えず、取消しも行に残る。
直した値が効くのは、元にした処方がその処方元の直近でありつづける間だけ——新しい処方が入れば
読取り時に外れる。決まった規則だけで行い、推論は使わない。"""
from __future__ import annotations

import time

from homecare_records import InvalidFields, calendar_date, get as records_get, require_same_version, text_field
from homecare_store import Conflict, audit
from pharmacy_staff import require_pharmacist
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions
from pharmacy_sources import group_key, key_of

KINDS = ("next", "runout")


def _clean_kind(kind):
    if kind not in KINDS:
        raise InvalidFields(["kind"])
    return kind


def adjust_tx(db, values, *, actor, registry, expected_basis_version=None, expected_observation_version=None):
    """A pharmacist's correction of one expectation inside a caller's transaction.

    ``values``: patient_id, kind ('next' | 'runout'), adjusted_on, reason, basis_prescription_id.
    One active adjustment per patient, kind and source: a second one is refused until the first is cleared,
    so the audit always reads which correction replaced which — never a silent overwrite.
    ``expected_basis_version`` is the version of the prescription the screen showed; the route always sends one.
    An ``observation_id`` says that the date was counted from the remaining days of a visit (#638): it must still
    be the count in use and give this very date. The row keeps which count and version it was."""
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
    require_same_version(basis, expected_basis_version, optional=True)
    if (basis["voided_at"] is not None
            or basis["prescription_kind"] == "temporary"
            or expected.expected_after(basis["lines"], basis["issued_on"], instructions=basis.get("instructions")) is None):
        raise InvalidFields(["basis_prescription_id"])
    bad = []
    adjusted_on = values["adjusted_on"]
    if not calendar_date(adjusted_on):
        bad.append("adjusted_on")
    reason = text_field(values, bad, "reason", 200, required=True)
    if bad:
        raise InvalidFields(bad)
    source_id = key_of(db, basis)
    key = group_key(source_id, basis["institution"], basis.get("department"))
    # The same order and merge rule as _live_adjustments. Only the newest prescription
    # of this source can carry a live correction, even after two sources were merged.
    effective = db.execute(
        "SELECT p.prescription_id, p.institution, p.department, COALESCE(s.merged_into, p.source_id) AS source_id "
        "FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s ON s.source_id=p.source_id "
        f"WHERE p.patient_id=? AND p.{prescriptions.EFFECTIVE} AND p.prescription_kind<>'temporary' "
        "ORDER BY p.issued_on DESC, p.prescription_id DESC", (patient["patient_id"],))
    newest = next((row["prescription_id"] for row in effective
                   if group_key(row["source_id"], row["institution"], row["department"]) == key), None)
    if db.execute("SELECT 1 FROM pharmacy_supply_adjustments WHERE patient_id=? AND kind=? "
                  "AND basis_prescription_id=? AND cancelled_at IS NULL",
                  (patient["patient_id"], kind, newest)).fetchone():
        raise Conflict("supply_adjustment_exists")
    if newest != basis["prescription_id"]:
        raise InvalidFields(["basis_prescription_id"])
    observed = _observed(db, values, basis, expected_observation_version)
    now = time.time()
    adjustment_id = db.execute(
        "INSERT INTO pharmacy_supply_adjustments(patient_id,kind,adjusted_on,reason,basis_prescription_id,"
        "source_id,observation_id,observation_version,created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (patient["patient_id"], kind, adjusted_on, reason, basis["prescription_id"],
         source_id, observed.get("observation_id"), observed.get("version"), actor, now, now)).lastrowid
    created = get_adjustment(db, adjustment_id)
    visit = {"observation_visit_id": observed["visit_id"]} if observed else {}
    audit(db, actor, "pharmacy.supply.adjust", adjustment_id, None, {**created, **visit})
    return created


def _observed(db, values, basis, expected_version):
    """The count a correction is taken from; empty for the pharmacist's own date."""
    if values.get("observation_id") is None:
        return {}
    source = next((row for row in expected.correctable(db, basis["patient_id"])
                   if row["prescription_id"] == basis["prescription_id"]), {})
    held = source.get("observed")
    if held is None or held["observation_id"] != values["observation_id"]:
        raise InvalidFields(["observation_id"])
    require_same_version(held, expected_version)
    if held["dates"] is None or held["dates"][values["kind"]] != values["adjusted_on"]:
        raise InvalidFields(["observation_id"])
    return held


def adjust(db, values, *, actor, registry, expected_basis_version=None, expected_observation_version=None):
    from homecare_store import transaction
    with transaction(db):
        return adjust_tx(db, values, actor=actor, registry=registry, expected_basis_version=expected_basis_version,
                         expected_observation_version=expected_observation_version)


def clear_tx(db, adjustment_id, *, expected_version, actor, registry):
    """Cancel one adjustment: the row stays with who and when, and stops applying from that moment."""
    if not db.in_transaction:
        raise RuntimeError("supply clear outside transaction")
    require_pharmacist(db, actor, registry)
    row = db.execute("SELECT * FROM pharmacy_supply_adjustments WHERE adjustment_id=?", (adjustment_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    require_same_version(row, expected_version)
    before = dict(row)
    now = time.time()
    db.execute("UPDATE pharmacy_supply_adjustments SET cancelled_at=?, cancelled_by=?, version=version+1,"
               "updated_at=? WHERE adjustment_id=?", (now, actor, now, adjustment_id))
    after = get_adjustment(db, adjustment_id)
    audit(db, actor, "pharmacy.supply.clear", adjustment_id, before, after)
    return after


def clear(db, adjustment_id, *, expected_version, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return clear_tx(db, adjustment_id, expected_version=expected_version, actor=actor, registry=registry)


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
