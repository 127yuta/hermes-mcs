"""調剤引継ぎの解決と詳細へ実 DB の読取りを結ぶ。再登録・再発行・書込みはしない。"""
from __future__ import annotations

import homecare_links
from homecare_records import calendar_date, record_id
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_handoff as handoff
import pharmacy_dispensing_order_review as order_review

_PAGE_SIZE = 50


def _required_id(params, key):
    return record_id(params.get(key))


def _optional_id(params, key):
    return None if params.get(key) in (None, "") else record_id(params.get(key))


def _check_actor(params, viewer):
    if params.get("actor") in (None, ""):
        return
    if record_id(params.get("actor")) != viewer.get("staff_id"):
        raise ValueError("bad_request")


def _prescription_header(db, patient, prescription):
    row = db.execute(
        "SELECT patient_id,prescription_id,version,instruction_version,voided_at "
        "FROM pharmacy_prescriptions WHERE prescription_id=?", (prescription,)).fetchone()
    if row is None or row["patient_id"] != patient:
        raise ValueError("not_found")
    return dict(row)


def _receipt_page(db, patient, ctx):
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "r.patient_id")
    rows = db.execute(
        "SELECT r.receipt_id,r.patient_id,r.prescription_id,r.cancelled_at FROM pharmacy_rx_receipts r "
        "WHERE r.patient_id=?" + clause + " ORDER BY r.received_at DESC,r.receipt_id DESC LIMIT ?",
        (patient, *values, _PAGE_SIZE + 1)).fetchall()
    return {"items": [dict(row) for row in rows[:_PAGE_SIZE]], "more": len(rows) > _PAGE_SIZE}


def _date_part(value):
    return value[:10] if isinstance(value, str) and calendar_date(value[:10]) else None


def _base_reference(order, row, kind, target_key, dated_on, *, current_version, current_instruction_version):
    """版が現行と確かめられた参照にだけ、現行の追加指示版を付ける。旧版の指示版は推測しない。"""
    patient, prescription = order["patient_id"], order["prescription_id"]
    version = row.get("prescription_version")
    ref = {"kind": kind, "patient_id": patient, "prescription_id": prescription,
           "prescription_version": version, "target_key": target_key, "dated_on": dated_on}
    if version == current_version:
        ref["instruction_version"] = current_instruction_version
    return ref


def _flag_date(value):
    if isinstance(value, dict):
        return next((day for key in ("dated_on", "starts_on", "start", "date")
                     if (day := _date_part(value.get(key)))), None)
    return _date_part(value)


def _period_unknown(target):
    if target.get("period_unknown") is True:
        return True
    origin = target.get("date_origin")
    origin = origin.get("origin") if isinstance(origin, dict) else origin
    return target.get("basis_recorded") is True and origin in ("unknown_draft", "period_unknown")


def _backed_old_pack(scope):
    """#1819 の構造化された旧包範囲だけを認める。自由記述や形の合わない値は根拠にしない。"""
    keys = {"origin", "prescription_id", "prescription_version", "complete", "incomplete_history",
            "slots", "indefinite_unconfirmed"}
    return isinstance(scope, dict) and scope.keys() == keys and scope["origin"] == "packet_impact" \
        and type(scope["prescription_id"]) is int and scope["prescription_id"] > 0 \
        and type(scope["prescription_version"]) is int and scope["prescription_version"] > 0 \
        and type(scope["complete"]) is bool and type(scope["incomplete_history"]) is bool \
        and isinstance(scope["slots"], list) and type(scope["indefinite_unconfirmed"]) is bool \
        and bool(scope["slots"] or scope["indefinite_unconfirmed"])


def _references(order, evidence, *, current_version, current_instruction_version):
    """#1881 の references へ、根拠行の患者・処方・版を移す。F（前回非交付）はここでは結ばない。"""
    refs = []
    prescription = order["prescription_id"]
    current = {"current_version": current_version, "current_instruction_version": current_instruction_version}
    for use in evidence.get("residual_uses") or ():
        if not isinstance(use, dict):
            continue
        line_no = use.get("line_no") if use.get("prescription_version") == current_version else None
        refs.append(_base_reference(
            order, use, "on_hand", f"line:{line_no}" if type(line_no) is int and line_no > 0 else None, None,
            **current))
    for target in evidence.get("targets") or ():
        if not isinstance(target, dict):
            continue
        key = target.get("target_key") if isinstance(target.get("target_key"), str) else None
        if target.get("change_first"):
            refs.append(_base_reference(order, target, "change_first", key, _flag_date(target.get("change_first")), **current))
        if _period_unknown(target):
            refs.append(_base_reference(order, target, "period_unknown", key, None, **current))
        if _backed_old_pack(target.get("old_pack_scope")):
            refs.append(_base_reference(order, target, "same_pack", key, None, **current))
    for inquiry in evidence.get("inquiries") or ():
        if not isinstance(inquiry, dict) or inquiry.get("status") == "draft":
            continue
        reflected = inquiry.get("reflected_prescription_id") == prescription
        version = inquiry.get("reflected_version") if reflected else inquiry.get("sent_prescription_version")
        row = {"prescription_version": version}
        ref = _base_reference(order, row, "inquiry", inquiry.get("target_key"),
                              next((day for key in ("answered_at", "sent_at")
                                    if (day := _date_part(inquiry.get(key)))), None), **current)
        ref["inquiry_id"] = inquiry.get("inquiry_id")
        source = inquiry.get("prescription_id")
        if type(source) is int and source > 0 and source != prescription:
            ref["source_prescription_id"] = source
            ref["source_prescription_version"] = inquiry.get("sent_prescription_version")
        refs.append(ref)
    return refs


def resolve(db, params, ctx):
    """prescriptions?part=dispensing-handoff の読取り。版が現在と違う要求では候補を確定しない。"""
    if params.get("part") != "dispensing-handoff":
        raise ValueError("bad_request")
    patient = _required_id(params, "patient")
    prescription = _required_id(params, "id")
    expected_version = _required_id(params, "version")
    order_id = _optional_id(params, "order")
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    viewer = order_review.viewer(db, ctx)
    _check_actor(params, viewer)
    header = _prescription_header(db, patient, prescription)
    if header["version"] != expected_version:
        raise ValueError("version_conflict")
    board = dispensing.board(db, {"patient": patient, "prescription": prescription}, ctx)
    resolved = handoff.resolve_instruction(
        board, patient_id=patient, prescription_id=prescription, viewer=viewer, order_id=order_id,
        prescription=header, receipts=_receipt_page(db, patient, ctx))
    return {"handoff": resolved}


def detail(db, params, ctx):
    """dispensing.order?part=handoff の読取り。既存詳細を保ち、職種別の結果だけを handoff に添える。"""
    if params.get("part") != "handoff":
        raise ValueError("bad_request")
    patient = _required_id(params, "patient")
    prescription = _required_id(params, "prescription")
    prescription_version = _required_id(params, "prescription_version")
    requested_order_version = _required_id(params, "version")
    viewer = order_review.viewer(db, ctx)
    _check_actor(params, viewer)
    base = dispensing.detail(db, params, ctx)
    order, rx = base["record"], base["prescription"]
    if order["patient_id"] != patient or order["prescription_id"] != prescription:
        raise ValueError("not_found")
    if order["version"] != requested_order_version or rx["version"] != prescription_version:
        raise ValueError("version_conflict")
    header = _prescription_header(db, patient, prescription)
    if header["version"] != prescription_version or header["version"] != rx["version"]:
        raise ValueError("version_conflict")

    evidence = registered = None
    if order_review._pharmacist_candidate(viewer):
        evidence, registered = order_review.assemble_evidence(db, order, rx, ctx=ctx)
        evidence = {**evidence, "references": _references(
            order, evidence, current_version=header["version"], current_instruction_version=header["instruction_version"])}
    kwargs = {"requested_order_id": order["order_id"], "requested_patient_id": patient,
              "requested_prescription_id": prescription, "requested_prescription_version": prescription_version,
              "registered_prescription": registered}
    resolved = handoff.instruction_detail(
        order, rx, viewer=viewer, evidence=evidence, instruction_version=header["instruction_version"], **kwargs)
    return {**base, "handoff": resolved}
