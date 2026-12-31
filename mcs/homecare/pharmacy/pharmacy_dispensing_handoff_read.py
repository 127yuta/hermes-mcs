"""調剤引継ぎの解決と詳細へ実 DB の読取りを結ぶ。再登録・再発行・書込みはしない。"""
from __future__ import annotations

import homecare_links
from homecare_records import calendar_date, record_id
from mcs_util import positive

import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view
import pharmacy_dispensing_handoff as handoff
import pharmacy_dispensing_order_review as order_review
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


def _packet_slot_change(slot, key, changes, proofs, current_prescription):
    """実包の旧行・今回の確定変更・移動先を照合し、観測状態の判定へ渡す。"""
    if (not isinstance(slot, dict) or not calendar_date(slot.get("day"))
            or slot.get("timing") not in SLOTS):
        return None
    old = packets._try_line_key(slot.get("target"))
    change, evidence = slot.get("change"), slot.get("evidence")
    if not old or not isinstance(change, dict) or not isinstance(evidence, dict):
        return None
    number = change.get("number")
    if not positive(number) or number > len(changes):
        return None
    item = changes[number - 1]
    if not isinstance(item, dict) or item.get("confirmation") != "confirmed":
        return None
    relation, previous = item.get("relation"), item.get("previous")
    if (relation in (None, "none", "unknown") or relation != change.get("relation")
            or not isinstance(previous, dict) or not order_review._change_previous_shape(previous)):
        return None
    if not isinstance(proofs, (set, frozenset)):
        return None
    if "prescription_id" in previous:
        # 版が違う参照は、旧包投影が同じ指示と確かめた版の組がある場合だけ通す。
        if not _same_id(previous.get("prescription_id"), old[0]) or not (
                _same_id(previous.get("version"), old[1])
                or ("same_instruction", old[0], previous.get("version"), old[1]) in proofs):
            return None
    elif old[0] != current_prescription:
        return None
    if (key, number, relation, order_review._change_previous_key(previous), old, slot["day"], slot["timing"]) not in proofs:
        return None
    if relation in ("stop", "hold"):
        if "position" in item or key != f"change:{number}":
            return None
    elif not positive(item.get("position")) or key != f"line:{item['position']}":
        return None
    return {"change_number": number, "change_relation": relation,
            "origin_prescription_id": old[0], "origin_prescription_version": old[1],
            "origin_position": old[2], "origin_instruction_version": old[3],
            "dated_on": slot["day"], "timing": slot["timing"]}


def _confirmed_slots(slot, key, changes, proofs, current_prescription):
    """一意に照合できた実包ごとへ、場所と観測の版を付ける。"""
    base = _packet_slot_change(slot, key, changes, proofs, current_prescription)
    if base is None:
        return []
    evidence = slot["evidence"]
    state = evidence.get("state")
    candidates, missing = evidence.get("candidates"), evidence.get("unconfirmed")
    if (state not in ("confirmed", "unconfirmed", "unknown") or not isinstance(candidates, list)
            or not isinstance(missing, list) or state == "confirmed" and (not candidates or missing)
            or state == "unknown" and (candidates or missing) or state == "unconfirmed" and not missing
            or not candidates):
        return []
    old = (base["origin_prescription_id"], base["origin_prescription_version"],
           base["origin_position"], base["origin_instruction_version"])
    rows, seen, matched_rows = [], set(), []
    for row in candidates:
        if (not isinstance(row, dict) or row.get("day") != slot["day"] or row.get("timing") != slot["timing"]
                or not positive(row.get("packets")) or not isinstance(row.get("matched_targets"), list)
                or not positive(row.get("observation_id")) or not positive(row.get("version"))
                or not isinstance(row.get("place_kind"), str) or not row["place_kind"]
                or not isinstance(row.get("place"), str) or not row["place"]):
            return []
        matched = list(map(packets._try_line_key, row["matched_targets"]))
        if None in matched:
            return []
        if matched.count(old):
            matched_rows.append((row, matched.count(old)))
    if any(count != 1 for _, count in matched_rows):
        return []
    for row, _ in matched_rows:
        identity = (row["observation_id"], row["version"], row["place_kind"], row["place"])
        if identity in seen:
            continue
        seen.add(identity)
        rows.append({**base, "packet_state": "confirmed", "place_kind": row["place_kind"], "place": row["place"],
                     "observation_id": row["observation_id"], "observation_version": row["version"]})
    return rows


def _unconfirmed_slots(slot, key, changes, proofs, current_prescription):
    """現物未確認の対象時点を場所ごとに分ける。場所付き内訳へ吸収される場所なし集約はリンクにしない。"""
    base = _packet_slot_change(slot, key, changes, proofs, current_prescription)
    if base is None:
        return []
    evidence = slot["evidence"]
    state = evidence.get("state")
    candidates, rows = evidence.get("candidates"), evidence.get("unconfirmed")
    if (state not in ("confirmed", "unconfirmed", "unknown") or not isinstance(candidates, list)
            or not isinstance(rows, list) or state == "confirmed" and (not candidates or rows)
            or state == "unknown" and (candidates or rows) or state == "unconfirmed" and not rows):
        return []
    old = (base["origin_prescription_id"], base["origin_prescription_version"],
           base["origin_position"], base["origin_instruction_version"])
    if state == "unknown":
        return [{**base, "packet_state": state}]
    if state == "confirmed" or not rows:
        return []
    entries = []
    for row in rows:
        if (not isinstance(row, dict) or row.get("day") != slot["day"] or row.get("timing") != slot["timing"]
                or not isinstance(row.get("target_lines"), list)):
            return []
        place_kind, place = row.get("place_kind"), row.get("place")
        located = isinstance(place_kind, str) and bool(place_kind) and isinstance(place, str) and bool(place)
        if not located and (place_kind is not None or place is not None):
            return []
        targets = list(map(packets._try_line_key, row["target_lines"]))
        if None in targets or targets.count(old) > 1:
            return []
        if targets.count(old) == 1:
            entries.append((place_kind, place, located))
    located_match = any(located for _, _, located in entries)
    if not located_match:
        for row in candidates:
            if (not isinstance(row, dict) or row.get("day") != slot["day"] or row.get("timing") != slot["timing"]
                    or not positive(row.get("packets")) or not isinstance(row.get("matched_targets"), list)
                    or not positive(row.get("observation_id")) or not positive(row.get("version"))
                    or not isinstance(row.get("place_kind"), str) or not row["place_kind"]
                    or not isinstance(row.get("place"), str) or not row["place"]):
                continue
            matched = list(map(packets._try_line_key, row["matched_targets"]))
            if None not in matched and matched.count(old) == 1:
                located_match = True
                break
    details, seen = [], set()
    for place_kind, place, located in entries:
        if not located and located_match:
            continue
        identity = (place_kind, place)
        if identity in seen:
            continue
        seen.add(identity)
        detail = {**base, "packet_state": state}
        if located:
            detail.update(place_kind=place_kind, place=place)
        details.append(detail)
    return details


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


def _old_pack_references(scope, key, order, current_version, changes, proofs, current):
    """日・時点ごとの旧包参照を返す。確認済みか未確認かは参照ごとに分ける。"""
    if not (isinstance(scope, dict) and scope.keys() == _OLD_PACK_KEYS and scope["origin"] == "packet_impact"
            and _same_id(scope["prescription_id"], order["prescription_id"])
            and _same_id(scope["prescription_version"], current_version)
            and type(scope["complete"]) is bool and scope["incomplete_history"] is False
            and scope["indefinite_unconfirmed"] == [] and isinstance(scope["pending"], list)
            and isinstance(scope["slots"], list) and isinstance(changes, list)):
        return []
    refs, seen = [], set()
    for slot in scope["slots"]:
        if not isinstance(slot, dict) or not all(_separate_pending(row, slot, scope) for row in scope["pending"]):
            continue
        details = _confirmed_slots(slot, key, changes, proofs, order["prescription_id"]) + \
            _unconfirmed_slots(slot, key, changes, proofs, order["prescription_id"])
        for detail in details:
            identity = tuple(detail.get(name) for name in
                             ("change_number", "origin_prescription_id", "origin_prescription_version",
                              "origin_position", "origin_instruction_version", "dated_on", "timing",
                              "packet_state", "observation_id", "observation_version", "place_kind", "place"))
            if identity in seen:
                continue
            seen.add(identity)
            ref = _base_reference(order, {"prescription_version": current_version}, "same_pack", key,
                                  detail["dated_on"], **current)
            ref.update(detail, old_pack_complete=scope["complete"])
            refs.append(ref)
    return refs


def _residual_reference(order, use, *, current_version, current_instruction_version):
    """残薬の使用行は保存済みの患者・処方・版だけを使う。行へ結べなかった use に行番号を補わない。"""
    if (not isinstance(use, dict) or not positive(use.get("use_id"))
            or not positive(use.get("prescription_version")) or use.get("cancelled_at") is not None
            or use.get("removed") != 0):
        return None
    direct = _same_prescription(use, order)
    linked = (not direct and use.get("linked_verified") is True and positive(use.get("linked_inquiry_id"))
              and isinstance(use.get("linked_prescription_ids"), (list, tuple))
              and any(_same_id(row, order["prescription_id"]) for row in use["linked_prescription_ids"]))
    if not (direct or linked):
        return None
    if linked:
        line_no = use.get("linked_line_no") if not use.get("unavailable") else None
        source_version = use["prescription_version"]
        use = dict(use, prescription_version=current_version)
    else:
        line_no = use.get("line_no") if use["prescription_version"] == current_version and not use.get("unavailable") else None
    ref = _base_reference(
        order, use, "on_hand", f"line:{line_no}" if positive(line_no) else None, None,
        current_version=current_version, current_instruction_version=current_instruction_version)
    if linked:
        ref["source_prescription_id"] = use["prescription_id"]
        ref["source_prescription_version"] = source_version
    return ref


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
        refs.extend(_old_pack_references(target.get("old_pack_scope"), key, order, current_version,
                                         changes, packet_proofs, current))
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
        evidence, registered, packet_proofs = order_review._assemble_evidence_with_proofs(db, order, rx, ctx=ctx)
        # 下書きから直接取り下げた照会も、未送信なら差分に残さない。
        evidence = {**evidence, "inquiries": [row for row in evidence.get("inquiries") or ()
                                             if _date_part(row.get("sent_at")) and row.get("status") != "draft"]}
        changes = rx.get("medication_changes")
        evidence["references"] = _references(
            order, evidence, changes=changes, packet_proofs=packet_proofs,
            current_version=header["version"], current_instruction_version=header["instruction_version"])
    kwargs = {"requested_order_id": order["order_id"], "requested_patient_id": patient,
              "requested_prescription_id": prescription, "requested_prescription_version": prescription_version,
              "registered_prescription": registered}
    resolved = handoff.instruction_detail(
        order, rx, viewer=viewer, evidence=evidence, instruction_version=header["instruction_version"], **kwargs)
    return {**base, "handoff": resolved}
