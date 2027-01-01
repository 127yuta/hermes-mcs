"""同じ指図の現在版に、保存済みの交付資料・手持ちの使用・服用期間を結ぶ。"""
from collections import defaultdict
import sqlite3

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_residual_reconciliation as reconciliation


def _record(book):
    row = {key: book[key] for key in ("read_source_id", "read_at", "version", "linked_version", "prescription_version",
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
    if line.get("provision_changes"):
        result["provision_changes"] = line["provision_changes"]
    if records_zero := line.get("non_delivery_records"):
        result["non_delivery_records"] = records_zero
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
    # 期間だけを確定しても使用時の版は変わらない。旧版の使用は現行行へ直結しない。
    same = use["prescription_id"] == target["prescription_id"]
    version = use["prescription_version"] if same else target["prescription_version"]
    found.update(line_no=target["line_no"] if version == target["prescription_version"] else None,
                 unavailable=False, prescription_version=version, source_prescription_id=use["prescription_id"],
                 source_prescription_version=use["prescription_version"])


def _by_line(rows):
    indexed = {}
    for row in rows:
        key = row["line_key"]
        if not isinstance(key, str) or not key or key in indexed:
            raise ValueError("unverified_line")
        indexed[key] = row
    return indexed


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
    # 照会後の明細は有効な剤ごとに並び替わる。指図の表示順は原処方のまま保つ。
    originals = _by_line(original["lines"])
    reviewed = _by_line(review["lines"])
    effective_lines = _by_line(basis["effective_after_inquiry"]["lines"])
    if not originals.keys() == reviewed.keys() == effective_lines.keys():
        raise ValueError("unverified_line")
    for target, (key, raw) in zip(targets, originals.items(), strict=True):
        line, effective = reviewed[key], effective_lines[key]
        if target["line_no"] != raw["ordinal"] or line["delivery_preview"]:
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
        if delivery.get("non_delivery_records"):
            target["non_dispensed"] = not delivery["conflict"]
            if target["non_dispensed"]:
                points.append("zero_delivery")
        if delivery["state"] == "unverified":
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
