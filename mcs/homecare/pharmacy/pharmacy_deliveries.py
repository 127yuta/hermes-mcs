"""薬局から患者側への配達の正本（#438）: 明細・状態・受領確認を版つきで追う。

持ち帰り・抜薬・返納は配達ではない。受領確認と配達完了は別の事実で、受領待ちの分は
自動で再配達にも服用日数の補正にも使わない。内訳の合わない残りは計算を止める。"""
import time

from homecare_records import InvalidFields, calendar_date, get as record, text_field
from homecare_store import Conflict, audit
from pharmacy_staff import require_pharmacist

KINDS = ("regular", "extraordinary", "partial")
RECIPIENTS = ("self", "family", "facility_staff", "other")
# The hand carries the packs forward one step at a time. Nothing jumps or repeats itself.
_FORWARD = {"preparing": {"ready", "cancelled"}, "ready": {"out_for_delivery", "cancelled"},
            "out_for_delivery": {"delivered", "failed", "returned"}, "delivered": {"confirmed"},
            "failed": {"cancelled"}, "returned": {"cancelled"}, "confirmed": set(), "cancelled": set()}
LINE_KEYS = ("line_key", "unit", "quantity")


def _order(db, key, patient_id):
    row = db.execute("SELECT * FROM pharmacy_dispensing_orders WHERE order_id=?", (key,)).fetchone()
    if row is None or row["patient_id"] != patient_id:
        raise ValueError("not_found")
    return row


def _lines(db, delivery_id):
    return [dict(row) for row in db.execute(
        "SELECT line_key,unit,quantity,total FROM pharmacy_delivery_lines WHERE delivery_id=? ORDER BY line_key",
        (delivery_id,))]


def get(db, delivery_id):
    row = db.execute("SELECT * FROM pharmacy_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row, lines=_lines(db, delivery_id))


def _clean_lines(db, order, lines):
    if not isinstance(lines, list) or not lines or len(lines) > 200:
        raise InvalidFields(["lines"])
    out = []
    for line in lines:
        if not isinstance(line, dict) or set(line) - {"line_key", "unit", "quantity", "total"}:
            raise InvalidFields(["lines"])
        key, unit = line.get("line_key"), line.get("unit")
        quantity, total = line.get("quantity"), line.get("total")
        if (not isinstance(key, str) or not key.strip() or len(key) > 40
                or not isinstance(unit, str) or not unit.strip() or len(unit) > 20
                or type(quantity) is not int or quantity <= 0
                or total is not None and (type(total) is not int or total < quantity)):
            raise InvalidFields(["lines"])
        out.append({"line_key": key.strip(), "unit": unit.strip(), "quantity": quantity, "total": total})
    if len({line["line_key"] for line in out}) != len(out):
        raise InvalidFields(["lines"])
    # A quantity already carried away by another run cannot be planned again on the same line.
    handed = {}
    for row in db.execute(
            "SELECT l.line_key,SUM(l.quantity) AS gone FROM pharmacy_delivery_lines l "
            "JOIN pharmacy_deliveries d USING(delivery_id) WHERE d.order_id=? "
            "AND d.state IN ('delivered','confirmed') GROUP BY l.line_key", (order["order_id"],)):
        handed[row["line_key"]] = row["gone"]
    for line in out:
        if line["total"] is not None and line["total"] - handed.get(line["line_key"], 0) < line["quantity"]:
            raise Conflict("quantity_conflict")
    return out


def create_tx(db, values, *, actor, registry):
    """One delivery run for one dispensing order. Never creates a visit for the delivery's sake."""
    if not db.in_transaction:
        raise RuntimeError("delivery create outside transaction")
    require_pharmacist(db, actor, registry)
    missing = [key for key in ("patient_id", "order_id", "kind", "lines") if values.get(key) in (None, "")]
    if missing:
        raise InvalidFields(missing)
    patient = record(db, "patient", values["patient_id"])
    order = _order(db, values["order_id"], patient["patient_id"])
    if order["status"] == "cancelled":
        raise InvalidFields(["order_id"])
    expected = values.get("expected_order_version")
    if type(expected) is not int or expected != order["version"]:
        raise Conflict("version_conflict")
    kind = values["kind"]
    if kind not in KINDS:
        raise InvalidFields(["kind"])
    bad = []
    planned_on = values.get("planned_on")
    if planned_on is not None and not calendar_date(planned_on):
        bad.append("planned_on")
    visit_id = values.get("visit_id")
    if visit_id is not None:
        visit = record(db, "visit", visit_id)
        if visit["patient_id"] != patient["patient_id"]:
            bad.append("visit_id")
    redelivers = values.get("redelivers")
    if redelivers is not None:
        source = get(db, redelivers)
        if source["order_id"] != order["order_id"] or source["state"] not in ("failed", "returned"):
            bad.append("redelivers")
    band = text_field(values, bad, "time_band", 40)
    method = text_field(values, bad, "method", 100)
    if bad:
        raise InvalidFields(bad)
    lines = _clean_lines(db, order, values["lines"])
    now = time.time()
    row = dict(patient_id=patient["patient_id"], order_id=order["order_id"], order_version=order["version"],
               visit_id=visit_id, kind=kind, state="preparing", planned_on=planned_on, time_band=band,
               assignee=values.get("assignee"), method=method, redelivers=redelivers,
               created_by=actor, created_at=now, updated_at=now)
    key = db.execute(
        "INSERT INTO pharmacy_deliveries(patient_id,order_id,order_version,visit_id,kind,state,planned_on,time_band,"
        "assignee,method,redelivers,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        tuple(row.values())).lastrowid
    for line in lines:
        db.execute("INSERT INTO pharmacy_delivery_lines(delivery_id,line_key,unit,quantity,total) VALUES(?,?,?,?,?)",
                   (key, line["line_key"], line["unit"], line["quantity"], line["total"]))
    audit(db, actor, "pharmacy_delivery.create", key, None, {**row, "lines": lines})
    return dict(row, delivery_id=key, version=1, lines=lines)


def create(db, values, *, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return create_tx(db, values, actor=actor, registry=registry)


def advance_tx(db, delivery_id, values, *, actor, registry):
    """One explicit transition. Awaiting receipt never advances by itself and is never redelivered."""
    if not db.in_transaction:
        raise RuntimeError("delivery advance outside transaction")
    require_pharmacist(db, actor, registry)
    row = db.execute("SELECT * FROM pharmacy_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if type(values.get("expected_version")) is not int or values["expected_version"] != row["version"]:
        raise Conflict("version_conflict")
    target = values.get("state")
    if target not in _FORWARD[row["state"]]:
        raise InvalidFields(["state"])
    bad = []
    sets = {"state": target}
    now = time.time()
    if target == "delivered":
        recipient = values.get("recipient_kind")
        if recipient not in RECIPIENTS:
            bad.append("recipient_kind")
        sets.update(delivered_at=now, delivered_by=actor, recipient_kind=recipient,
                    recipient_name=text_field(values, bad, "recipient_name", 100),
                    recipient_note=text_field(values, bad, "recipient_note", 200),
                    method=text_field(values, bad, "method", 100) or row["method"])
    elif target == "confirmed":
        # Who confirmed receipt is a fact of its own; the recipient's answer is never assumed.
        sets.update(confirmed_at=now, confirmed_by=actor)
    elif target in ("failed", "returned"):
        reason = text_field(values, bad, "failure_reason", 200, required=True)
        sets["failure_reason"] = reason
    if bad:
        raise InvalidFields(bad)
    version = row["version"] + 1
    db.execute("UPDATE pharmacy_deliveries SET " + ",".join(f"{key}=?" for key in sets)
               + ",version=?,updated_at=? WHERE delivery_id=? AND version=?",
               (*sets.values(), version, now, delivery_id, row["version"]))
    audit(db, actor, "pharmacy_delivery.advance", delivery_id, None,
          {"from": row["state"], "to": target, "version": version,
           **{key: value for key, value in sets.items() if key != "state"}})
    return dict(get(db, delivery_id))


def remainder(db, order_id):
    """What is left to deliver of one order, per instruction line (#438, the #1952 basis).

    handed counts what reached the patient's side, whether or not receipt is confirmed; the awaiting
    part is never available again. Returns and failures leave their packs unreconciled: the breakdown
    is refused instead of guessed. A drift between the order's current version and the version a run
    was planned from flags the line for review without touching any number."""
    order = db.execute("SELECT * FROM pharmacy_dispensing_orders WHERE order_id=?", (order_id,)).fetchone()
    if order is None:
        raise ValueError("not_found")
    lines = {}
    blocked = []
    runs = [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_deliveries WHERE order_id=? AND state!='cancelled' ORDER BY delivery_id", (order_id,))]
    for run in runs:
        unreconciled = run["state"] in ("failed", "returned") and run["redelivers"] is None and not any(
            other["redelivers"] == run["delivery_id"] and other["state"] != "cancelled" for other in runs)
        for line in _lines(db, run["delivery_id"]):
            entry = lines.setdefault(line["line_key"], {"unit": line["unit"], "total": None, "handed": 0,
                                                        "awaiting_receipt": 0, "planned": 0, "review": False})
            if entry["unit"] != line["unit"]:
                blocked.append({"line_key": line["line_key"], "reason": "unit_mismatch"})
            if line["total"] is not None:
                if entry["total"] is not None and entry["total"] != line["total"]:
                    blocked.append({"line_key": line["line_key"], "reason": "total_mismatch"})
                entry["total"] = line["total"] if entry["total"] is None else entry["total"]
            if run["state"] in ("delivered",):
                entry["handed"] += line["quantity"]
                entry["awaiting_receipt"] += line["quantity"]
            elif run["state"] == "confirmed":
                entry["handed"] += line["quantity"]
            elif run["state"] in ("preparing", "ready", "out_for_delivery"):
                entry["planned"] += line["quantity"]
            if unreconciled:
                blocked.append({"line_key": line["line_key"], "reason": run["state"]})
            if run["order_version"] != order["version"]:
                entry["review"] = True
    out = []
    for key, entry in sorted(lines.items()):
        left = entry["total"] - entry["handed"] - entry["planned"] if entry["total"] is not None else None
        if left is not None and left < 0:
            blocked.append({"line_key": key, "reason": "overdrawn"})
        out.append({"line_key": key, **entry, "remaining": left})
    return {"order_id": order_id, "order_version": order["version"], "lines": out,
            "reconcilable": not blocked, "blocked": blocked}


def advance(db, delivery_id, values, *, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return advance_tx(db, delivery_id, values, actor=actor, registry=registry)


def of_order(db, order_id):
    """Every run of one order with its lines, oldest first."""
    return [dict(row, lines=_lines(db, row["delivery_id"])) for row in db.execute(
        "SELECT * FROM pharmacy_deliveries WHERE order_id=? ORDER BY delivery_id", (order_id,))]


def assign_tx(db, delivery_id, visit_id, *, expected_version, expected_visit_version, actor, registry):
    """Link one delivery to one existing planned visit of the same patient, both versions rechecked (#1952).

    The visit must exist already: a delivery never spawns one, and a cancelled or different
    patient's visit is refused. Relinking keeps the audit of both facts."""
    if not db.in_transaction:
        raise RuntimeError("delivery assign outside transaction")
    require_pharmacist(db, actor, registry)
    row = db.execute("SELECT * FROM pharmacy_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if type(expected_version) is not int or expected_version != row["version"]:
        raise Conflict("version_conflict")
    if row["state"] in ("delivered", "confirmed", "cancelled"):
        raise InvalidFields(["state"])
    import homecare_visits as visits
    visit = visits.visit(db, visit_id)
    if visit["version"] != expected_visit_version:
        raise Conflict("version_conflict")
    if visit["patient_id"] != row["patient_id"] or visit["status"] == "cancelled":
        raise InvalidFields(["visit_id"])
    now = time.time()
    db.execute("UPDATE pharmacy_deliveries SET visit_id=?,version=?,updated_at=? WHERE delivery_id=? AND version=?",
               (visit_id, row["version"] + 1, now, delivery_id, row["version"]))
    audit(db, actor, "pharmacy_delivery.assign", delivery_id, None,
          {"visit_id": visit_id, "version": row["version"] + 1})
    return dict(get(db, delivery_id))


def assign(db, delivery_id, visit_id, *, expected_version, expected_visit_version, actor, registry):
    from homecare_store import transaction
    with transaction(db):
        return assign_tx(db, delivery_id, visit_id, expected_version=expected_version,
                         expected_visit_version=expected_visit_version, actor=actor, registry=registry)


def candidates(db, order_id, *, today):
    """Existing visits that could carry what is left of one order (#1952).

    Only the same patient's planned, non-cancelled visits on or after today qualify — never a
    building-mate's visit, never a fabricated one. The answer carries what each visit is so the
    pharmacist compares; nothing is assigned and nothing is filtered away silently: when no visit
    qualifies, the reason says which fact is missing."""
    order = db.execute("SELECT * FROM pharmacy_dispensing_orders WHERE order_id=?", (order_id,)).fetchone()
    if order is None:
        raise ValueError("not_found")
    rest = remainder(db, order_id)
    carry = [row for row in rest["lines"] if row["remaining"]]
    if not rest["reconcilable"]:
        return {"order_id": order_id, "remainder": rest, "candidates": [], "reason": "reconcile_first"}
    if not carry:
        return {"order_id": order_id, "remainder": rest, "candidates": [], "reason": "nothing_left"}
    rows = [dict(row) for row in db.execute(
        "SELECT visit_id,visit_date,start_time,staff_id,status FROM visits WHERE patient_id=? AND status='planned' "
        "AND visit_date>=? ORDER BY visit_date,start_time,visit_id", (order["patient_id"], today))]
    if not rows:
        return {"order_id": order_id, "remainder": rest, "candidates": [], "reason": "no_planned_visit"}
    return {"order_id": order_id, "remainder": rest,
            "candidates": [{"visit_id": row["visit_id"], "visit_date": row["visit_date"],
                            "start_time": row["start_time"], "staff_id": row["staff_id"]} for row in rows],
            "reason": ""}
