"""薬局保管の残薬を職員間で受け渡したときの照合の記録（#1953）。

確認は元の明細に紐づく追記で、持ち帰り量・残量・再利用・廃棄・配達を一切更新しない。
元の明細が訂正されれば版が進み、旧い確認は残ったまま未照合へ戻る。"""
import json
import time

from homecare_records import InvalidFields, get as record, require_same_version, text_field
from homecare_store import audit, transaction
from pharmacy_staff import require_pharmacist

# Quantities are REAL in the source row, so a comparison quantity is too.
def _item(db, key):
    row = db.execute("SELECT * FROM pharmacy_residual_items WHERE item_key=?", (key,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def confirm_tx(db, values, *, actor, registry):
    """One comparison of one kept-at-office line. The same handover retried is the registry's
    idempotency concern; a second, different look at the same version is a correction chain."""
    if not db.in_transaction:
        raise RuntimeError("handover confirm outside transaction")
    require_pharmacist(db, actor, registry)
    patient = record(db, "patient", values.get("patient_id"))
    item = _item(db, values.get("item_key"))
    if item["patient_id"] != patient["patient_id"]:
        raise InvalidFields(["item_key"])
    require_same_version(item, values.get("expected_item_version"), optional=False)
    # Only what the office actually keeps awaits a handover comparison: returned, disposed of,
    # removed or never-taken rows are nobody's handover.
    if item["removed"] or item["disposition"] != "kept_at_office" or item["taken_quantity"] is None:
        raise InvalidFields(["item_key"])
    result = values.get("result")
    if result not in ("match", "mismatch"):
        raise InvalidFields(["result"])
    bad = []
    actual = values.get("actual_quantity")
    if result == "mismatch":
        if type(actual) not in (int, float) or actual < 0 or actual == item["taken_quantity"]:
            bad.append("actual_quantity")
        reason = text_field(values, bad, "reason", 200, required=True)
    else:
        if actual is not None or values.get("reason"):
            bad.append("actual_quantity")
        reason = ""
    corrects = values.get("corrects")
    if corrects is not None:
        prior = db.execute("SELECT * FROM pharmacy_handover_confirmations WHERE confirmation_id=?",
                           (corrects,)).fetchone()
        if prior is None or prior["item_key"] != item["item_key"]:
            bad.append("corrects")
    if bad:
        raise InvalidFields(bad)
    now = time.time()
    row = dict(item_key=item["item_key"], item_version=item["version"], result=result,
               actual_quantity=actual if result == "mismatch" else None, reason=reason,
               corrects=corrects, confirmed_by=actor, confirmed_at=now, created_at=now)
    key = db.execute(
        "INSERT INTO pharmacy_handover_confirmations(item_key,item_version,result,actual_quantity,reason,corrects,"
        "confirmed_by,confirmed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)", tuple(row.values())).lastrowid
    audit(db, actor, "pharmacy_handover.confirm", key, None, {**row, "patient_id": item["patient_id"]})
    return dict(row, confirmation_id=key)


def confirm(db, values, *, actor, registry):
    with transaction(db):
        return confirm_tx(db, values, actor=actor, registry=registry)


def _latest_by_item(db, keys):
    latest = {}
    if not keys:
        return latest
    marks = ",".join("?" for _ in keys)
    for row in db.execute(
            f"SELECT * FROM pharmacy_handover_confirmations WHERE item_key IN ({marks}) "
            "ORDER BY confirmation_id", tuple(keys)):
        current = latest.get(row["item_key"])
        if current is None or current["item_version"] <= row["item_version"]:
            latest[row["item_key"]] = dict(row)
    return latest


def unconfirmed(db, patient_ids=None):
    """Kept-at-office lines whose current version no confirmation covers, with the facts to compare.

    A line confirmed and then corrected at the source reappears here: the old confirmation is kept
    and the new version awaits its own look. Lines returned, disposed of or removed never appear."""
    clause, args = "", ()
    if patient_ids is not None:
        clause = " AND patient_id IN (SELECT value FROM json_each(?))"
        args = (json.dumps(list(patient_ids)),)
    rows = [dict(row) for row in db.execute(
        "SELECT item_key,patient_id,visit_id,drug_name,code_system,drug_code,taken_at,taken_by,taken_quantity,"
        "unit,disposition_to,version FROM pharmacy_residual_items WHERE removed=0 AND disposition='kept_at_office' "
        "AND taken_quantity IS NOT NULL" + clause + " ORDER BY patient_id,item_key", args)]
    latest = _latest_by_item(db, [row["item_key"] for row in rows])
    out = []
    for row in rows:
        mark = latest.get(row["item_key"])
        if mark is not None and mark["item_version"] == row["version"] and mark["result"] == "match":
            continue
        out.append({**row, "confirmation": mark if mark and mark["item_version"] == row["version"] else None,
                    "prior": mark if mark and mark["item_version"] != row["version"] else None})
    return out


def history(db, item_key):
    """Every comparison of one line, oldest first: what changed, who confirmed, which it corrected."""
    _item(db, item_key)
    return [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_handover_confirmations WHERE item_key=? ORDER BY confirmation_id", (item_key,))]
