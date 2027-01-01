"""同じ指図の現在版に、保存済みの交付資料・手持ちの使用・服用期間を結ぶ。"""
from collections import defaultdict
import sqlite3

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_residual_reconciliation as reconciliation


def _record(book):
    row = {key: book[key] for key in ("read_source_id", "version", "linked_version", "prescription_version",
                                     "dispensed_on", "source_position", "unmatched_reason", "recheck_required")}
    row["days"] = None if book["recheck_required"] else book["days"]
    return row


def _delivery(line, effective, records):
    """日数は処方、照会反映後、服用全体、手帳を分ける。別の薬の変更で版を進めない。"""
    result = {key: line[key] for key in ("original_days", "effective_days", "planned_days", "started_on", "ended_on",
                                        "use_id", "full_stock", "recorded_quantity", "delivery_unit")}
    result.update(state=line["delivery_state"], records=records, reasons=line["delivery_reasons"],
                  conflict=line["delivery_conflict"], inquiry_id=effective["applied_inquiry_id"],
                  effective_prescription_id=effective["effective_prescription_id"],
                  allocation_reasons=sorted(reconciliation._ALLOCATION_BLOCKERS.intersection(line["reasons"])))
    if choice := line.get("course_decision"):
        result["course"] = {key: choice[key] for key in ("status", "action", "course", "supply")}
    if allocation := line.get("allocation"):
        result["allocation"] = {key: allocation[key] for key in (
            "item_key", "item_version", "required_quantity", "used_quantity", "outstanding_quantity",
            "reserved_elsewhere", "available_quantity", "reason", "status", "revision") if key in allocation}
    result["revision"] = payload_hash([line["line_key"], result])
    return result


def _attach_use(evidence, target, use):
    """照会をまたぐ使用も、残薬照合が有効と判定した同じ使用IDを一度だけ載せる。"""
    found = next((r for r in evidence["residual_uses"] if r["use_id"] == use["use_id"]), None)
    if found is None:
        found = dict(patient_id=target["patient_id"], prescription_id=target["prescription_id"],
                     use_id=use["use_id"], item_key=use["item_key"], removed=0, inquiry_id=use.get("inquiry_id"))
        evidence["residual_uses"].append(found)
    found.update(line_no=target["line_no"], unavailable=False, prescription_version=target["prescription_version"],
                 source_prescription_id=use["prescription_id"], source_prescription_version=use["prescription_version"])


def _project(order, targets, review):
    basis = review["basis"]
    original = basis["original_prescription"]
    if (basis["patient_id"] != order["patient_id"] or original["prescription_id"] != order["prescription_id"]
            or original["version"] != order["current_version"] or original["content_digest"] != order["current_digest"]):
        raise ValueError("version_conflict")
    books = defaultdict(list)
    for book in basis["dispensing_records"]:
        if book["line_key"] is not None:
            books[book["line_key"]].append(_record(book))
    active = {row["use_id"]: row for row in review["uses"] if row["state"] == "active"}
    effective_lines = basis["effective_after_inquiry"]["lines"]
    for target, raw, line, effective in zip(targets, original["lines"], review["lines"], effective_lines, strict=True):
        key = raw["line_key"]
        if (target["line_no"] != raw["ordinal"] or key != line["line_key"] or effective["line_key"] != key
                or line["delivery_preview"]):
            raise ValueError("unverified_line")
        use = active.get(line["use_id"])
        if line["use_id"] is not None and (not use or use["line_key"] != key or not positive(use["use_id"])):
            raise ValueError("unverified_use")
        yield target, _delivery(line, effective, books[key]), effective, use


def attach(db, order, evidence, *, ctx):
    """通常の詳細や一覧からは呼ばない。読取り失敗時に手帳なし・使用なしと扱わない。"""
    targets = [t for t in evidence["targets"] if t["line_no"] is not None]
    unavailable = evidence["unavailable_sources"]
    try:
        review = reconciliation.read(db, order["patient_id"], order["prescription_id"],
                                     actor=ctx.actor_context["staff_id"], allowed=ctx.allowed,
                                     expected_version=order["current_version"])
        rows = list(_project(order, targets, review))
    except (sqlite3.Error, Conflict, InvalidFields, ValueError, KeyError, IndexError, TypeError, AttributeError):
        unavailable.append("dispensing_records")
        for target in targets:
            target["delivery"] = dict(state="unavailable", records=[], reasons=[], conflict=False)
        return
    if review["basis"]["stale_unmatched"]:
        unavailable.append("unmatched_dispensing_records")
    for target, delivery, effective, use in rows:
        target["delivery"] = delivery
        points = target["recheck_points"]
        if use:
            _attach_use(evidence, target, use)
        if delivery["state"] in ("unverified", "unlinked"):
            if "dispensing_records" not in unavailable:
                unavailable.append("dispensing_records")
        if delivery["conflict"]:
            points.append("delivery_conflict")
        elif delivery["reasons"]:
            points.extend(delivery["reasons"])
        points.extend(delivery["allocation_reasons"])
        if allocation := delivery.get("allocation"):
            if not allocation.get("reason") and allocation.get("outstanding_quantity"):
                points.append("residual_partial" if allocation["used_quantity"] else "residual_planned")
        if (delivery.get("course") or {}).get("status") == "review":
            points.append("course_unverified")
        elif delivery["planned_days"] and (delivery.get("course") or delivery["inquiry_id"]):
            if effective["regimen_changed"] and effective["effective_prescription_id"] != target["prescription_id"]:
                target["effective_instruction"] = None
                points.append("regimen_changed")
            else:
                target["effective_instruction"].update(days=delivery["planned_days"], started_on=delivery["started_on"],
                                                       ended_on=delivery["ended_on"])
        for record in delivery["records"]:
            target["allowed_references"].append(dict(patient_id=order["patient_id"], prescription_id=order["prescription_id"],
                                                     **record))
