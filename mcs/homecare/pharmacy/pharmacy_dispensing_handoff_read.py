"""調剤引継ぎの解決と詳細へ実 DB の読取りを結ぶ。再登録・再発行・書込みはしない。"""
from __future__ import annotations

import sqlite3

import homecare_links
from homecare_records import calendar_date, record_id
from mcs_util import positive

import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view
import pharmacy_dispensing_handoff as handoff
import pharmacy_dispensing_order_review as order_review
import pharmacy_order_packet_evidence as order_packets
import pharmacy_packet_impact as packet_impact
from pharmacy_medication_changes import SLOTS
import pharmacy_packet_evidence as packets

_PAGE_SIZE = 50
_INQUIRY_REFERENCE_STATUSES = frozenset({"sent", "reflected", "partial", "rejected", "withdrawn"})
_OLD_PACK_KEYS = frozenset({"origin", "prescription_id", "prescription_version", "complete", "incomplete_history",
                            "slots", "indefinite_unconfirmed", "pending"})


def _required_id(params, key):
    return record_id(params.get(key))


def _optional_id(params, key):
    return None if params.get(key) in (None, "") else record_id(params.get(key))


def _same_id(value, expected):
    return positive(value) and type(expected) is int and value == expected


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


def _same_prescription(row, order):
    return diff_view._in_scope(row, order) \
        and _same_id(row.get("prescription_id"), order["prescription_id"])


def _target_key(target):
    """#1819 の target と line_no の対応が取れるキーだけを返す。形の合わない手掛かりは表示しない。"""
    key, line_no = target.get("target_key"), target.get("line_no")
    if not isinstance(key, str) or not key:
        return None
    if positive(line_no):
        return key if key == f"line:{line_no}" else None
    number = key.removeprefix("change:")
    if line_no is None and number != key and number.isascii() and number.isdecimal() and not number.startswith("0"):
        return key
    return None


def _current_target(target, order, current_version):
    return isinstance(target, dict) and _same_prescription(target, order) \
        and _same_id(target.get("prescription_version"), current_version)


def _packet_proofs(db, rx):
    """旧包投影が解決した変更と旧行の組だけを返す。表示順を保存位置へここで写さない。"""
    if rx.get("voided_at") is not None or rx.get("unreadable_targets"):
        return frozenset()
    lines = rx.get("lines") if isinstance(rx.get("lines"), list) else []
    positions = order_review._line_positions(db, rx.get("prescription_id"), len(lines))
    if positions is None:
        return frozenset()
    try:
        projection = packet_impact.collect(db, rx, for_order=True)
    except (sqlite3.OperationalError, AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return frozenset()
    if not isinstance(projection, dict) or projection.get("patient_id") != rx.get("patient_id") \
            or not isinstance(projection.get("slots"), list):
        return frozenset()
    items = rx.get("medication_changes")
    if not isinstance(items, list):
        return frozenset()
    proofs = set()
    for slot in projection["slots"]:
        if (not isinstance(slot, dict) or not calendar_date(slot.get("day")) or slot.get("timing") not in SLOTS
                or not isinstance(slot.get("changes"), list)):
            continue
        for entry in slot["changes"]:
            if not isinstance(entry, dict):
                continue
            change, old = entry.get("change"), packets._try_line_key(entry.get("target"))
            if (not isinstance(change, dict) or old is None
                    or not _same_id(change.get("prescription_id"), rx.get("prescription_id"))
                    or not _same_id(change.get("version"), rx.get("version"))
                    or not positive(change.get("number")) or not isinstance(change.get("relation"), str)):
                continue
            if change["number"] > len(items):
                continue
            item = items[change["number"] - 1]
            previous = item.get("previous") if isinstance(item, dict) else None
            if not isinstance(previous, dict) or not _previous_shape(previous):
                continue
            if key := order_packets._target_key(rx, positions, change):
                proofs.add((key, change["number"], change["relation"], _previous_key(previous), old,
                            slot["day"], slot["timing"]))
    return frozenset(proofs)


def _previous_shape(previous):
    keys = previous.keys()
    return keys in ({"position"}, {"prescription_id", "version", "position"}) \
        and all(positive(value) for value in previous.values())


def _previous_key(previous):
    if previous.keys() == {"position"}:
        return ("local", previous["position"])
    return ("versioned", previous["prescription_id"], previous["version"], previous["position"])


def _confirmed_slot(slot, key, changes, proofs, current_prescription):
    """実包の観測と旧行の保存キー、今回の確定変更と移動先をそれぞれ照合する。"""
    if (not isinstance(slot, dict) or not calendar_date(slot.get("day"))
            or slot.get("timing") not in SLOTS):
        return False
    old = packets._try_line_key(slot.get("target"))
    change, evidence = slot.get("change"), slot.get("evidence")
    if not old or not isinstance(change, dict) or not isinstance(evidence, dict):
        return False
    number = change.get("number")
    if not positive(number) or number > len(changes):
        return False
    item = changes[number - 1]
    if not isinstance(item, dict) or item.get("confirmation") != "confirmed":
        return False
    relation, previous = item.get("relation"), item.get("previous")
    if (relation in (None, "none", "unknown") or relation != change.get("relation")
            or not isinstance(previous, dict) or not _previous_shape(previous)):
        return False
    if "prescription_id" in previous:
        if not (_same_id(previous.get("prescription_id"), old[0]) and _same_id(previous.get("version"), old[1])):
            return False
    elif old[0] != current_prescription:
        return False
    if not isinstance(proofs, (set, frozenset)) \
            or (key, number, relation, _previous_key(previous), old, slot["day"], slot["timing"]) not in proofs:
        return False
    if relation in ("stop", "hold"):
        if "position" in item or key != f"change:{number}":
            return False
    elif not positive(item.get("position")) or key != f"line:{item['position']}":
        return False
    candidates = evidence.get("candidates")
    if evidence.get("state") != "confirmed" or evidence.get("unconfirmed") != [] \
            or not isinstance(candidates, list) or len(candidates) != 1:
        return False
    row = candidates[0]
    if not isinstance(row, dict) or row.get("day") != slot["day"] or row.get("timing") != slot["timing"] \
            or not positive(row.get("packets")) or not isinstance(row.get("matched_targets"), list):
        return False
    matched = list(map(packets._try_line_key, row["matched_targets"]))
    return None not in matched and matched.count(old) == 1


def _separate_pending(row, slot, scope):
    """同じ変更で、保留の日・時点が実際に観察した時点と別だと確認する。"""
    if not isinstance(row, dict) or not calendar_date(row.get("day")):
        return False
    change = row.get("change")
    return (isinstance(change, dict)
            and _same_id(change.get("prescription_id"), scope["prescription_id"])
            and _same_id(change.get("version"), scope["prescription_version"])
            and _same_id(change.get("number"), slot["change"]["number"])
            and packets._try_line_key(row.get("target")) == packets._try_line_key(slot["target"])
            and (row["day"] != slot["day"] or row.get("timing") in SLOTS and row["timing"] != slot["timing"]))


def _backed_old_pack(scope, key, order, current_version, changes, proofs):
    """一部の日だけ観測済みでも、その実包へ戻れる。未確認や保留だけでは結ばない。"""
    return (isinstance(scope, dict) and scope.keys() == _OLD_PACK_KEYS and scope["origin"] == "packet_impact"
            and _same_id(scope["prescription_id"], order["prescription_id"])
            and _same_id(scope["prescription_version"], current_version)
            and type(scope["complete"]) is bool and scope["incomplete_history"] is False
            and scope["indefinite_unconfirmed"] == [] and isinstance(scope["pending"], list)
            and isinstance(scope["slots"], list) and isinstance(changes, list)
            and any(_confirmed_slot(slot, key, changes, proofs, order["prescription_id"])
                    and all(_separate_pending(row, slot, scope) for row in scope["pending"])
                    for slot in scope["slots"]))


def _residual_reference(order, use, *, current_version, current_instruction_version):
    """残薬の使用行は保存済みの患者・処方・版だけを使う。行へ結べなかった use に行番号を補わない。"""
    if (not isinstance(use, dict) or not _same_prescription(use, order) or not positive(use.get("use_id"))
            or not positive(use.get("prescription_version")) or use.get("cancelled_at") is not None
            or use.get("removed") != 0):
        return None
    line_no = use.get("line_no") if use["prescription_version"] == current_version and not use.get("unavailable") else None
    return _base_reference(
        order, use, "on_hand", f"line:{line_no}" if positive(line_no) else None, None,
        current_version=current_version, current_instruction_version=current_instruction_version)


def _inquiry_reference(order, inquiry, *, current_version, current_instruction_version):
    """伝達済みの照会だけを、送信版または反映版と実際の送信日・回答日で結ぶ。自由記載の対象薬は使わない。"""
    if not isinstance(inquiry, dict) or not isinstance(inquiry.get("status"), str) \
            or inquiry["status"] not in _INQUIRY_REFERENCE_STATUSES \
            or not positive(inquiry.get("inquiry_id")) or not diff_view._in_scope(inquiry, order):
        return None
    prescription = order["prescription_id"]
    source = inquiry.get("prescription_id")
    reflected_id = inquiry.get("reflected_prescription_id")
    if (source is not None and not positive(source)) or (reflected_id is not None and not positive(reflected_id)):
        return None
    source_match, reflected_match = source == prescription, reflected_id == prescription
    if not (source_match or reflected_match):
        return None
    sent_at, answered_at = inquiry.get("sent_at"), inquiry.get("answered_at")
    sent_day = _date_part(sent_at)
    if sent_day is None:
        return None
    if answered_at is not None:
        answered_day = _date_part(answered_at)
        if answered_day is None or answered_at < sent_at:
            return None
        dated_on = answered_day
    else:
        dated_on = sent_day
    sent_version = inquiry.get("sent_prescription_version")
    reflected_version = inquiry.get("reflected_version")
    if reflected_match and positive(reflected_version):
        version = reflected_version
    elif source_match and positive(sent_version):
        version = sent_version
    else:
        return None
    row = {"prescription_version": version}
    ref = _base_reference(order, row, "inquiry", None, dated_on,
                          current_version=current_version, current_instruction_version=current_instruction_version)
    ref["inquiry_id"] = inquiry["inquiry_id"]
    if positive(source) and source != prescription:
        if not positive(sent_version):
            return None
        ref["source_prescription_id"] = source
        ref["source_prescription_version"] = sent_version
    return ref


def _needs_packet_proofs(evidence):
    targets = evidence.get("targets")
    if not isinstance(targets, list):
        return False
    for target in targets:
        if not isinstance(target, dict) or not isinstance(target.get("old_pack_scope"), dict):
            continue
        slots = target["old_pack_scope"].get("slots")
        if isinstance(slots, list) and any(isinstance(slot, dict) and isinstance(slot.get("evidence"), dict)
                                           and slot["evidence"].get("state") == "confirmed" for slot in slots):
            return True
    return False


def _references(order, evidence, *, current_version, current_instruction_version, changes=None, packet_proofs=None):
    """#1881 の references へ、根拠行の患者・処方・版を移す。F（前回非交付）はここでは結ばない。"""
    refs = []
    current = {"current_version": current_version, "current_instruction_version": current_instruction_version}
    for use in evidence.get("residual_uses") or ():
        if ref := _residual_reference(order, use, **current):
            refs.append(ref)
    for target in evidence.get("targets") or ():
        if not _current_target(target, order, current_version) or (key := _target_key(target)) is None:
            continue
        if calendar_date(dated_on := target.get("change_first")):
            refs.append(_base_reference(order, target, "change_first", key, dated_on, **current))
        if target.get("period_unknown") is True and target.get("line_no") is not None:
            refs.append(_base_reference(order, target, "period_unknown", key, None, **current))
        if _backed_old_pack(target.get("old_pack_scope"), key, order, current_version, changes, packet_proofs):
            refs.append(_base_reference(order, target, "same_pack", key, None, **current))
    for inquiry in evidence.get("inquiries") or ():
        if ref := _inquiry_reference(order, inquiry, **current):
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
        # 下書きから直接取り下げた照会も、未送信なら差分に残さない。
        evidence = {**evidence, "inquiries": [row for row in evidence.get("inquiries") or ()
                                             if _date_part(row.get("sent_at")) and row.get("status") != "draft"]}
        changes = rx.get("medication_changes")
        packet_proofs = (_packet_proofs(db, rx) if isinstance(changes, list) and _needs_packet_proofs(evidence)
                         else frozenset())
        evidence["references"] = _references(
            order, evidence, changes=changes, packet_proofs=packet_proofs,
            current_version=header["version"], current_instruction_version=header["instruction_version"])
    kwargs = {"requested_order_id": order["order_id"], "requested_patient_id": patient,
              "requested_prescription_id": prescription, "requested_prescription_version": prescription_version,
              "registered_prescription": registered}
    resolved = handoff.instruction_detail(
        order, rx, viewer=viewer, evidence=evidence, instruction_version=header["instruction_version"], **kwargs)
    return {**base, "handoff": resolved}
