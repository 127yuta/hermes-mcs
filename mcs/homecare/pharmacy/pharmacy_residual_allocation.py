"""残薬の計数・使用・取消を元の明細版に結び、未保存の内訳は別に検査する。"""
from decimal import Decimal
from fractions import Fraction
import sys

from homecare_records import InvalidFields, require_same_version
from homecare_store import Conflict
from mcs_util import positive
import pharmacy_residual_adjustments as adjustments
import pharmacy_residuals as residuals


def _uncertain(amount):
    """SQLite REAL does not guarantee a round trip beyond its decimal precision."""
    return not residuals.quantity(amount) or len(Decimal(str(amount)).as_tuple().digits) > sys.float_info.dig


def _checked_balance(row):
    """Use the same exact balance check for an evidence page and a standalone reconciliation."""
    active = [u for u in row["uses"] if u["cancelled_at"] is None]
    amounts = [row["quantity"], row["taken_quantity"] or 0, *(u["used_quantity"] for u in active)]
    balance = row["remaining"]
    if any(_uncertain(v) for v in amounts) or _uncertain(balance):
        return None
    # Even a quantity with few significant digits can disappear when subtracted
    # from a much larger balance. Check the identity without rounding the sum.
    if Fraction(str(row["quantity"])) != sum(Fraction(str(v)) for v in (*amounts[1:], balance)):
        return None
    return balance


def related_items(db, patient, prescription):
    """Never expose an uncertain balance to a standalone preview or to the evidence reader."""
    rows = residuals.related_items(db, patient, prescription)
    for row in rows:
        row["remaining"] = _checked_balance(row)
    return rows


def _origins(db, rx):
    # A cancellation has a second balance event with the same use_id. Only the first
    # event identifies the measured edition, including its unit before any later edit.
    rows = db.execute("""
        SELECT u.use_id, u.prescription_digest, a.event_id,
               json_extract(a.before_json,'$.version') AS item_version,
               json_extract(a.before_json,'$.unit') AS unit
        FROM pharmacy_residual_uses u LEFT JOIN audit_events a ON a.event_id=(
            SELECT min(e.event_id) FROM audit_events e
            WHERE e.kind='pharmacy.residual.balance' AND e.entity_id=u.item_key
              AND CASE WHEN json_valid(e.before_json) AND json_valid(e.after_json) THEN
                  json_extract(e.before_json,'$.patient_id')=u.patient_id
                  AND json_extract(e.before_json,'$.item_key')=u.item_key
                  AND json_extract(e.after_json,'$.use_id')=u.use_id END
              AND (u.cancelled_at IS NULL OR e.event_id<(
                  SELECT min(c.event_id) FROM audit_events c
                  WHERE c.entity_id=u.use_id AND c.kind='pharmacy.residual.cancel-use')))
        WHERE u.patient_id=? AND u.prescription_id=?""", (rx["patient_id"], rx["prescription_id"]))
    return {row["use_id"]: row for row in rows}


def _same_unit(row, target):
    """A name-only legacy match does not establish the prescription unit."""
    return bool(target and target["unit"] and target["unit"] == row["unit"])


def registered(db, rx, original, items):
    """Keep an unresolved or cancelled use in history without assigning it to a corrected line."""
    origins = _origins(db, rx)
    targets = {line["ordinal"]: line for line in original["lines"]}
    retained = {rx["version"]: True}
    result = []
    for row in items:
        for use in row["uses"]:
            if use["prescription_id"] != rx["prescription_id"]:
                continue
            origin = origins[use["use_id"]]
            target = targets.get(use["line_no"])
            # Confirming a course can advance the edition without replacing a single line.
            # Reuse the same ordinal check as the inquiry reader when the digest is unchanged.
            version = use["prescription_version"]
            if version not in retained and version < rx["version"] and not use["content_changed"]:
                retained[version] = not adjustments._has_line_update_between(
                    db, rx["patient_id"], rx["prescription_id"], version, rx["version"])
            current = (target and retained.get(version)
                       and origin["prescription_digest"] == original["content_digest"]
                       and use["drug_system"] == target["code_system"]
                       and use["drug_key"] == (target["drug_code"] or target["drug_name"]))
            reasons = []
            if not current:
                reasons.append("target_changed")
            if use["cancelled_at"] is None and not row["drug_code"]:
                reasons.append("name_only")
            if not origin["item_version"]:
                reasons.append("item_version_unknown")
            elif use["cancelled_at"] is None:
                if origin["unit"] != row["unit"] or not _same_unit(row, target):
                    reasons.append("check_unit")
                if row["remaining"] is None:
                    reasons.append("check_balance")
            state = "cancelled" if use["cancelled_at"] is not None else "recheck" if reasons else "active"
            fields = {key: use[key] for key in (
                "use_id", "version", "prescription_id", "prescription_version", "current_version", "line_no",
                "rp_no", "drug_system", "drug_key", "used_quantity", "suggested_days", "created_by", "created_at",
                "cancelled_by", "cancelled_at", "reason")}
            result.append(dict(fields, item_key=row["item_key"], item_version=origin["item_version"],
                               current_item_version=row["version"], unit=origin["unit"], balance_event_id=origin["event_id"],
                               line_key=target["line_key"] if current else None, state=state, reasons=reasons))
    return result


def drafts(db, rx, original, items, requests, *, courses):
    """Validate against registered uses via #436 and check duplicates within this unsaved batch."""
    by_item = {row["item_key"]: row for row in items}
    seen, products = set(), []
    result = []
    for req in requests:
        if (not isinstance(req, dict) or req.keys() - {"item_key", "item_version", "line_no", "days", "used_quantity"}
                or not positive(req.get("item_key")) or req["item_key"] not in by_item
                or ("days" in req) == ("used_quantity" in req)):
            raise InvalidFields(["draft_uses"])
        row = by_item[req["item_key"]]
        require_same_version(row, req.get("item_version"))
        plan = residuals._plan(db, row, rx, req, row["uses"], courses=courses)
        balance = row["remaining"]
        if balance is None or _uncertain(plan["used_quantity"]):
            raise InvalidFields(["used_quantity"])
        remaining = Fraction(str(balance)) - Fraction(str(plan["used_quantity"]))
        if _uncertain(float(remaining)) or Fraction(str(float(remaining))) != remaining:
            raise InvalidFields(["used_quantity"])
        target = original["lines"][plan["line_no"] - 1]
        if row["item_key"] in seen or any(_same_product(target, other) for other in products):
            raise Conflict("residual_duplicate")
        seen.add(row["item_key"])
        products.append(target)
        reasons = [] if row["drug_code"] else ["name_only"]
        if not _same_unit(row, target):
            reasons.append("check_unit")
        result.append({"item_key": row["item_key"], "item_version": row["version"], "line_key": target["line_key"],
                       "line_no": plan["line_no"], "prescription_version": rx["version"], "unit": row["unit"],
                       "state": "recheck" if reasons else "draft", "reasons": reasons,
                       "used_quantity": plan["used_quantity"], "days": req.get("days")})
    return result


def _same_product(left, right):
    if not left["drug_code"] or not right["drug_code"]:
        return left["drug_name"] == right["drug_name"]
    return (left["code_system"], left["drug_code"]) == (right["code_system"], right["drug_code"])
