"""予定表に、訪問に結び付いた薬の準備で次に確認することを一つだけ載せる（#651）。"""
from collections import defaultdict
import json
import sqlite3

from homecare_store import in_values
import homecare_visits
import pharmacy_dispensing as dispensing
import pharmacy_visit_effort
from pharmacy_episodes import EPISODE_KINDS, progress_index


def _orders(db, links):
    # Start with the visible visits. The active-order index starts with prescription_id, not episode_id.
    rows = [dict(row) for row in db.execute(
        "SELECT v.visit_id,o.order_id,o.prescription_id,o.status,o.step,o.content_version,"
        "o.content_digest AS prescription_digest,p.version AS current_version,p.voided_at,"
        "EXISTS(SELECT 1 FROM pharmacy_rx_receipts r WHERE r.prescription_id=o.prescription_id "
        "AND r.patient_id=v.patient_id AND r.visit_id IS NULL AND r.cancelled_at IS NULL) AS office_receipt "
        "FROM json_each(?) e CROSS JOIN visits v ON v.visit_id=CAST(e.key AS INTEGER) "
        "CROSS JOIN pharmacy_prescriptions p ON p.patient_id=v.patient_id "
        "CROSS JOIN pharmacy_dispensing_orders o ON o.prescription_id=p.prescription_id "
        "AND o.patient_id=v.patient_id AND o.episode_id=e.value "
        "WHERE e.value IS NOT NULL AND o.status<>'cancelled'", (links,))]
    dispensing.attach_content_changes(db, rows, "prescription_id", "content_version")
    orders = defaultdict(list)
    for row in rows:
        orders[row["visit_id"]].append(row)
    return orders


def _corrected(order):
    return order["voided_at"] is not None or order["content_changed"]


def _stage(visit, papers, orders, phase):
    if phase in ("blocked", "cancelled", "visit_finished"):
        return "visit_check"
    if None in papers:
        return "entry"
    if any(_corrected(order) for order in orders):
        return "corrected"
    ordered = {order["prescription_id"] for order in orders}
    # A fax can be tied to the prescription rather than the appointment. A receipt
    # recorded on another visit of the same patient is not evidence for this one.
    received = papers | {order["prescription_id"] for order in orders if order["office_receipt"]}
    if ordered - received:
        return "no_receipt" if visit["no_receipt"] and not received else "receipt_unknown"
    if papers - ordered:
        return "unlinked"
    if not orders:
        if visit["no_receipt"]:
            return "no_receipt"
        if visit["latest"] is None:
            return "no_record"
        return "import_unknown" if visit["latest"] == "import" else "receipt_unknown"
    # A recorded step describes the order alone. It cannot attest to receipt or delivery.
    pending = [order["step"] for order in orders if order["status"] == "open"]
    if pending:
        return min(pending, key=dispensing.STEPS.index)
    if any(not order["content_version"] for order in orders):
        return "unavailable"
    return {"blocked": "delivery_blocked", "open": "delivery", "done": "delivery_done"}.get(
        visit["delivery"], "delivery_unknown")


def _read(db, ids, progress, episodes):
    marks, args = in_values(ids)
    papers = defaultdict(set)
    for visit_id, rx in db.execute(
            "SELECT v.visit_id,p.prescription_id FROM visits v CROSS JOIN pharmacy_rx_receipts r "
            "ON r.patient_id=v.patient_id AND r.visit_id=v.visit_id "
            "LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=r.prescription_id "
            "AND p.patient_id=v.patient_id AND p.voided_at IS NULL "
            f"WHERE v.visit_id IN ({marks}) AND r.cancelled_at IS NULL", args):
        papers[visit_id].add(rx)
    # Keep visits without episodes, including delivery-only appointments. These IDs stay server-side.
    links = json.dumps({vid: episodes.get(vid) for vid in ids})
    orders = _orders(db, links)
    # A patient's latest prescription can distinguish missing history from an unverified receipt.
    # It is never linked by date, name or patient alone. A split delivery requires every active task.
    rows = db.execute(
        "SELECT v.visit_id,v.patient_id,v.version,d.no_receipt,"
        "(SELECT entry_method FROM pharmacy_prescriptions WHERE patient_id=v.patient_id AND voided_at IS NULL "
        "ORDER BY issued_on DESC,prescription_id DESC LIMIT 1) AS latest,"
        "(SELECT CASE WHEN min(status='done') THEN 'done' WHEN max(status='blocked') THEN 'blocked' ELSE 'open' END "
        "FROM pharmacy_work_items WHERE episode_id=e.value AND patient_id=v.patient_id "
        "AND kind='delivery' AND status<>'cancelled' HAVING count(*)) AS delivery "
        "FROM json_each(?) e CROSS JOIN visits v ON v.visit_id=CAST(e.key AS INTEGER) "
        "LEFT JOIN pharmacy_visit_run_details d ON d.episode_id=e.value "
        "WHERE v.status='planned'", (links,))
    result = {}
    for row in rows:
        key = row["visit_id"]
        if ids[key]["patient_id"] != row["patient_id"] or ids[key]["version"] != row["version"]:
            continue
        linked = orders[key]
        stage = _stage(row, papers[key], linked, (progress.get(key) or {}).get("phase"))
        result[key] = {"stage": stage}
        if stage == "corrected":
            targets = (o for o in linked if _corrected(o))
        elif stage in dispensing.STEPS:
            targets = (o for o in linked if o["status"] == "open" and o["step"] == stage)
        else:
            continue
        result[key]["order_id"] = min(order["order_id"] for order in targets)
    return result


def attach_preparation(db, items, *, ctx=None):
    """Read the selected day only. Unavailable evidence must not look like a missing prescription."""
    visible = [v["visit_id"] for v in items]
    rows = {v["visit_id"]: v for v in items
            if v["status"] == "planned" and v["kind"] in (*EPISODE_KINDS, "pharmacy.delivery")}
    if not rows:
        return progress_index(db, visible)[0]
    as_of = int(homecare_visits.site_now().timestamp())
    sample = None
    try:
        sample = list(pharmacy_visit_effort.episode_rows(db, rows, as_of, visible=visible))
        durations = pharmacy_visit_effort.reference(db, rows.values(), as_of=as_of, rows=sample)
    except sqlite3.OperationalError:
        durations = {}
    # The narrow progress read remains available if the history query itself failed.
    progress, episodes = progress_index(db, visible, rows=sample)
    try:
        result = _read(db, rows, progress, episodes)
    except sqlite3.OperationalError:
        result = {}
    work = pharmacy_visit_effort.work(db, rows, ctx=ctx)
    for key, row in rows.items():
        row["visit_history"] = durations.get(key, {"status": "unavailable"})
        row["visit_history"]["work"] = work[key]
        row["preparation"] = result.get(key, {"stage": "unavailable"})
    return progress
