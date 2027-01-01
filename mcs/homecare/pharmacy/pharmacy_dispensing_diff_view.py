"""登録済み調剤指図の3版状態判定・薬剤師向け確認差分組立て・一般応答非漏洩投影（純粋読取）。"""
from __future__ import annotations

import copy
import re

from homecare_records import InvalidFields
import pharmacy_dispensing as dispensing
from pharmacy_staff import PHARMACIST

_CONTENT_KEYS = ("issued_on", "prescription_kind", "institution", "department", "prescriber", "lines", "prep_groups", "mixes")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_GENERAL_ORDER_FIELDS = ("order_id", "patient_id", "prescription_id", "episode_id", "kind", "priority", "due_on", "step", "status",
                         "version", "created_by", "created_at", "updated_at", "content_version", "content_digest", "current_version",
                         "current_digest", "changed", "stale", "blocked_reasons", "required_detail_sections", "ready", "started", "assignee", "voided")
_FORBIDDEN = frozenset({"clerk_draft", "draft", "draft_text", "qr_body", "qr_raw", "qr_text", "memo", "staff_memo", "clerk_memo", "old_approval", "prior_approval", "previous_approval"})
_UNRESOLVED_INQUIRIES = frozenset({"unanswered", "answered_pending_decision", "partially_reflected"})
_SEQ, _COLL = (list, tuple), (set, frozenset, list, tuple)
BASIS_UNRECORDED = "basis_unrecorded"


def _pos_int(v) -> bool:
    return type(v) is int and v > 0


def _same_id(v, expected) -> bool:
    return type(v) is int and type(expected) is int and v == expected


def _text(v) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _validate_order(order) -> dict:
    if not isinstance(order, dict):
        raise InvalidFields(["order"])
    if bad := [k for k in ("order_id", "patient_id", "prescription_id", "version") if not _pos_int(order.get(k))] + [k for k in ("step", "status") if not _text(order.get(k))]:
        raise InvalidFields(bad)
    return order


def _rx_digest(rx) -> tuple[str | None, bool]:
    if not isinstance(rx, dict):
        return None, False
    pre = rx.get("content_digest")
    if (pre is not None and not (isinstance(pre, str) and _HEX64.fullmatch(pre))) or (
            (po := rx.get("paper_origin")) is not None and not isinstance(po, dict)):
        return None, True
    if all(k in rx for k in _CONTENT_KEYS):
        try:
            calc = dispensing.content_digest(rx)
        except (AttributeError, TypeError, ValueError):
            return None, True
        return (None, True) if (pre is not None and pre != calc) else (calc, False)
    return pre, pre is None


def _strip_forbidden(v):
    if isinstance(v, dict):
        if _text(v.get("source_kind")) in _FORBIDDEN:
            return None
        out = {k: c for k, val in v.items() if k not in _FORBIDDEN
               and (c := _strip_forbidden(val)) is not None and not (isinstance(c, (dict, list)) and not c)}
        return out or None
    if isinstance(v, _SEQ):
        return [x for x in (_strip_forbidden(i) for i in v) if x is not None]
    return copy.deepcopy(v)


def _delivery_view(row):
    data = row.get("delivery")
    if not isinstance(data, dict) or not (clean := _strip_forbidden(data)):
        return None
    clean.setdefault("records", [])
    clean.setdefault("reasons", [])
    return clean


def project_general_order(order) -> dict:
    """一般の一覧・通常指図応答向けに許可項目のみを複製投影する（薬剤師限定情報は一切含めない）。"""
    _validate_order(order)
    return {k: copy.deepcopy(order[k]) for k in _GENERAL_ORDER_FIELDS if k in order}


def classify_inquiry_status(inquiry) -> str:
    """照会の回答と反映の状態を区別し、反映先が変わったときは要確認にする。"""
    if not isinstance(inquiry, dict) or not isinstance((st := inquiry.get("status")), str):
        return "unknown"
    if st in ("draft", "withdrawn") or st in _UNRESOLVED_INQUIRIES:
        return st
    if st in ("reflected", "partial") and (inquiry.get("reflection_unverified") or inquiry.get("content_changed")):
        return "answered_pending_decision"
    if st == "partial" or (st == "reflected" and inquiry.get("reflected_scope") == "partial"):
        return "partially_reflected"
    if st == "sent":
        return "answered_pending_decision" if _text(inquiry.get("answered_at")) else "unanswered"
    return "resolved" if st in ("reflected", "rejected") else "unknown"


def evaluate_version_state(
    order, current_prescription, *, registered_prescription=None, expected_order_version=None, expected_prescription_version=None,
) -> dict:
    """登録時・現在・作業開始時の 3 版状態と遷移区分を読取専用・副作用 0 で判定する。"""
    _validate_order(order)
    if bad := [k for k, v in (("expected_order_version", expected_order_version), ("expected_prescription_version", expected_prescription_version)) if v is not None and not _pos_int(v)]:
        raise InvalidFields(bad)
    status = _text(order["status"])
    flags, unavail = ({"order_cancelled"} if status == "cancelled" else set()), set()
    if expected_order_version is not None and not _same_id(expected_order_version, order["version"]):
        flags.add("stale_order_version")
    if isinstance((ev := order.get("events")), _SEQ) and ev and isinstance(ev[-1], dict) and ev[-1].get("action") == "remand":
        flags.add("remand")
    reg_ver, reg_digest = order.get("registered_prescription_version"), None
    if isinstance(registered_prescription, dict) and _same_id(registered_prescription.get("patient_id"), order["patient_id"]) and _same_id(registered_prescription.get("prescription_id"), order["prescription_id"]):
        reg_ver = registered_prescription["version"] if _pos_int(registered_prescription.get("version")) else reg_ver
        reg_digest, _ = _rx_digest(registered_prescription)
    work_ver, work_digest = order.get("content_version"), order.get("content_digest")
    if work_ver is None and work_digest is None:
        lock_status = "cancelled_unfixed" if status == "cancelled" else "unfixed_at_registration"
    elif _pos_int(work_ver) and isinstance(work_digest, str) and _HEX64.fullmatch(work_digest):
        lock_status = "locked"
    else:
        lock_status = "inconsistent"
        flags.add("inconsistent_lock")
        unavail.add("work_version_lock")
    cur_ver, cur_digest, voided, superseded_by = None, None, bool(order.get("voided")), None
    if not isinstance(current_prescription, dict) or order.get("prescription_unavailable"):
        flags.add("unavailable")
        unavail.add("current_prescription")
    else:
        flags |= {f for k, f in (("patient_id", "patient_mismatch"), ("prescription_id", "prescription_mismatch")) if not _same_id(current_prescription.get(k), order[k])}
        if (cur_ver := current_prescription["version"] if _pos_int(current_prescription.get("version")) else None) is None:
            unavail.add("current_prescription_version")
        cur_digest, digest_bad = _rx_digest(current_prescription)
        if digest_bad or cur_digest is None:
            unavail.add("current_prescription_digest")
        if unavail & {"current_prescription_version", "current_prescription_digest"}:
            flags.add("unavailable")
        voided = voided or current_prescription.get("voided_at") is not None
        if (superseded_by := current_prescription.get("superseded_by")) is not None:
            flags.add("prescription_superseded")
        if current_prescription.get("unreadable_targets"):
            flags.add("unreadable_targets")
            unavail.add("prescription_targets")
        if cur_ver is not None and ((expected_prescription_version is not None and not _same_id(expected_prescription_version, cur_ver)) or (lock_status == "locked" and cur_ver < work_ver)):
            flags.add("stale_prescription_version")
    if voided:
        flags.add("prescription_voided")
    anomalies = bool(flags - {"remand"})
    changed, rework, follow, action = False, "remand" in flags and not anomalies, False, None
    cur_matched = isinstance(order.get("current_digest"), str) and order["current_digest"] == cur_digest
    is_changed = order["changed"] if cur_matched and type(order.get("changed")) is bool else (order.get("changed") is True or cur_digest != work_digest)
    if anomalies:
        mode = "anomalous"
    elif lock_status == "unfixed_at_registration":
        mode, follow = "pre_start_follow_current", True
    elif is_changed:
        mode, changed, rework, action = "post_start_substantive_change", True, True, "remand_or_restart"
    else:
        mode = "content_unchanged_version_bump" if cur_ver > work_ver else "matched_locked"
    return {
        "versions": {"registered": {"prescription_version": reg_ver if _pos_int(reg_ver) else None, "digest": reg_digest},
                     "current": {"prescription_id": order["prescription_id"], "prescription_version": cur_ver, "digest": cur_digest, "voided": voided, "superseded_by": superseded_by},
                     "work_started": {"lock_status": lock_status, "locked": lock_status == "locked", "content_version": work_ver if lock_status == "locked" else None, "content_digest": work_digest if lock_status == "locked" else None}},
        "transition_mode": mode, "changed": changed, "rework_required": rework, "action_required": action,
        "follow_current": follow, "synthesize_old_instructions": False, "status_flags": sorted(flags), "unavailable_reasons": sorted(unavail),
        "current_reference": {"order_id": order["order_id"], "order_version": order["version"], "prescription_id": order["prescription_id"], "prescription_version": cur_ver, "digest": cur_digest, "follows_current_evidence": follow and not anomalies}}


def _origin_allowed(rx, allowed_origins, fallback=None) -> bool:
    if allowed_origins is None:
        return True
    src = rx if isinstance(rx, dict) else (fallback if isinstance(fallback, dict) else None)
    if not isinstance(allowed_origins, _COLL) or src is None or not all(isinstance(x, str) or type(x) is int for x in allowed_origins):
        return False
    return any((isinstance(v, str) or type(v) is int) and any(type(v) is type(a) and v == a for a in allowed_origins)
               for k in ("source_id", "institution") if (v := src.get(k)) is not None)


def _in_general_scope(order, viewer, req_pid, req_oid) -> bool:
    if not isinstance(viewer, dict) or viewer.get("auth_method") != "session" or viewer.get("active", True) is not True or not _pos_int(viewer.get("staff_id")):
        return False
    pid = order["patient_id"]
    if (req_pid is not None and not _same_id(req_pid, pid)) or (req_oid is not None and not _same_id(req_oid, order["order_id"])):
        return False
    allowed = viewer.get("allowed_patient_ids")
    return allowed is None or (isinstance(allowed, _COLL) and any(_same_id(x, pid) for x in allowed))


def _is_authorized_pharmacist(order, rx, viewer, req_pid, req_oid, req_rx_id, req_rx_ver, allowed_origins) -> bool:
    if not _in_general_scope(order, viewer, req_pid, req_oid):
        return False
    quals, revoked = viewer.get("qualifications"), () if viewer.get("revoked_qualifications") is None else viewer.get("revoked_qualifications")
    if (any(viewer.get(k) not in (None, False) or type(viewer.get(k)) not in (type(None), bool) for k in ("permission_changed", "role_changed"))
            or not isinstance(quals, _COLL) or not isinstance(revoked, _COLL) or not all(isinstance(x, str) for x in (*quals, *revoked))
            or PHARMACIST not in (set(quals) - set(revoked)) or (req_rx_id is not None and not _same_id(req_rx_id, order["prescription_id"]))
            or (isinstance(rx, dict) and (not _same_id(rx.get("patient_id"), order["patient_id"]) or not _same_id(rx.get("prescription_id"), order["prescription_id"])))):
        return False
    if req_rx_ver is not None:
        linked = {v for v in (order.get("content_version"), order.get("current_version"), order.get("registered_prescription_version"), rx.get("version") if isinstance(rx, dict) else None) if _pos_int(v)}
        if not _pos_int(req_rx_ver) or req_rx_ver not in linked:
            return False
    return _origin_allowed(rx, viewer.get("allowed_origins"), fallback=order) and _origin_allowed(rx, allowed_origins, fallback=order)


def _in_scope(item, order) -> bool:
    if not isinstance(item, dict) or _text(item.get("source_kind")) in _FORBIDDEN or not _same_id(item.get("patient_id"), order["patient_id"]):
        return False
    if item.get("order_id") is not None and not _same_id(item["order_id"], order["order_id"]):
        return False
    rx_id = item.get("prescription_id")
    return rx_id is None or _same_id(rx_id, order["prescription_id"]) or _same_id(item.get("reflected_prescription_id"), order["prescription_id"])


def _clean_origin(v) -> str | dict:
    if isinstance(v, dict):
        return BASIS_UNRECORDED if (_text(v.get("source_kind")) in _FORBIDDEN or v.get("confirmed") is False) else (_strip_forbidden(v) or BASIS_UNRECORDED)
    return t if isinstance(v, str) and (t := v.strip()) and t not in _FORBIDDEN else BASIS_UNRECORDED


def _ev_seq(ev, key) -> list:
    if (val := ev.get(key)) is None:
        return []
    if not isinstance(val, _SEQ):
        raise InvalidFields([f"evidence.{key}"])
    return list(val)


def build_pharmacist_diff_view(
    order, current_prescription, *, viewer, evidence=None, registered_prescription=None, requested_patient_id=None,
    requested_order_id=None, requested_prescription_id=None, requested_prescription_version=None,
    expected_order_version=None, expected_prescription_version=None, allowed_origins=None,
) -> dict | None:
    """常駐薬剤師セッションかつ権限境界内の場合のみ確認差分ビューを純粋読取で返す。権限外は None。"""
    _validate_order(order)
    if not _is_authorized_pharmacist(order, current_prescription, viewer, requested_patient_id, requested_order_id,
                                     requested_prescription_id, requested_prescription_version, allowed_origins):
        return None
    if evidence is not None and not isinstance(evidence, dict):
        raise InvalidFields(["evidence"])
    state = evaluate_version_state(order, current_prescription, registered_prescription=registered_prescription,
                                   expected_order_version=expected_order_version, expected_prescription_version=expected_prescription_version)
    ev = {} if evidence is None else evidence
    flags = set(state["status_flags"]) | {k for k in ("late_evidence", "evidence_corrected") if ev.get(k)}
    unavail = set(state["unavailable_reasons"]) | ({"evidence"} if evidence is None else set()) | {t for s in _ev_seq(ev, "unavailable_sources") if (t := _text(s))}
    v_origins, residuals, active_res = viewer.get("allowed_origins"), [], {}
    unrestricted = v_origins is None and allowed_origins is None
    for row in _ev_seq(ev, "residual_uses"):
        if not _in_scope(row, order):
            continue
        rem, row_unavail, cancelled = row.get("removed"), bool(row.get("unavailable")), row.get("cancelled_at") is not None
        active_rem = rem is False or (type(rem) is int and rem == 0)
        if row_unavail or rem is None:
            unavail.add(f"residual_use:{row.get('use_id', 'unknown')}")
        if cancelled:
            flags.add("residual_use_cancelled")
        inq_id = row.get("inquiry_id") if _pos_int(row.get("inquiry_id")) else None
        rec = {"use_id": row.get("use_id"), "item_key": row.get("item_key"), "line_no": row.get("line_no"), "inquiry_id": inq_id,
               "cancelled": cancelled, "status_kind": None, "unresolved": False, "needs_recheck": cancelled or row_unavail or not active_rem}
        if not cancelled and not row_unavail and active_rem and inq_id is not None:
            active_res.setdefault(inq_id, []).append(rec)
        residuals.append(rec)
    inquiries, seen_inqs, dedup_inqs = [], set(), set()
    for row in _ev_seq(ev, "inquiries"):
        if not _in_scope(row, order):
            continue
        if row.get("unavailable") or (kind := classify_inquiry_status(row)) == "unknown":
            unavail.add(f"{'inquiry' if row.get('unavailable') else 'inquiry_status'}:{row.get('inquiry_id', 'unknown')}")
            continue
        if kind == "draft":
            continue
        inq_id, unresolved = (row.get("inquiry_id") if _pos_int(row.get("inquiry_id")) else None), kind in _UNRESOLVED_INQUIRIES
        if inq_id is not None:
            if inq_id in seen_inqs:
                continue
            seen_inqs.add(inq_id)
            if inq_id in active_res:
                dedup_inqs.add(inq_id)
                for u in active_res[inq_id]:
                    u["status_kind"], u["unresolved"], u["needs_recheck"] = kind, unresolved, u["needs_recheck"] or unresolved
                continue
        inquiries.append({"inquiry_id": inq_id, "status_kind": kind, "target_key": row.get("target_key") or row.get("target_drug"), "unresolved": unresolved})
    for inq_id, recs in active_res.items():
        if inq_id not in dedup_inqs:
            unavail.add(f"inquiry:{inq_id}")
            for u in recs:
                u["needs_recheck"] = True
    cur_ver = state["versions"]["current"]["prescription_version"]
    allow_eff, targets = not (set(state["status_flags"]) - {"remand"}) and cur_ver is not None, []
    for row in _ev_seq(ev, "targets"):
        if not _in_scope(row, order) or row.get("confirmed") is False or ((row_ver := row.get("prescription_version")) is not None and (not _pos_int(row_ver) or (cur_ver is not None and not _same_id(row_ver, cur_ver)))):
            continue
        if (row_unavail := bool(row.get("unavailable"))):
            unavail.add(f"target:{row.get('target_key', 'unknown')}")
        pkg, dt = _clean_origin(row.get("packaging_origin")), _clean_origin(row.get("date_origin"))
        unrec, refs_raw = row_ver is None or row.get("basis_recorded") is False or pkg == BASIS_UNRECORDED or dt == BASIS_UNRECORDED, row.get("allowed_references")
        if refs_raw is not None and not isinstance(refs_raw, _SEQ):
            unavail.add(f"target_refs:{row.get('target_key', 'unknown')}")
            refs = []
        else:
            refs = [c for r in (refs_raw or ()) if _in_scope(r, order) and _origin_allowed(r, v_origins) and _origin_allowed(r, allowed_origins) and (c := _strip_forbidden(r)) is not None]
        tkey, lno = row.get("target_key"), row.get("line_no")
        pack = _strip_forbidden(row.get("old_pack_scope"))
        points = _strip_forbidden(row.get("recheck_points") or []) or []
        if not unrestricted or not row_ver:
            if isinstance(pack, dict) and isinstance(pack.get("slots"), list):
                for slot in pack["slots"]:
                    if isinstance(slot, dict) and isinstance(slot.get("evidence"), dict):
                        slot["evidence"].pop("linked_stock", None)
            points = [p for p in points if p != "zero_delivery"]
        targets.append({
            "target_key": tkey, "effective_instruction": _strip_forbidden(row.get("effective_instruction")) if allow_eff and row_ver is not None else None,
            "delivery": _delivery_view(row) if row_ver and unrestricted else None,
            "evidence_recheck": _strip_forbidden(row.get("evidence_recheck")),
            "original_diff": _strip_forbidden(row.get("original_diff")), "packaging_origin": pkg, "date_origin": dt, "non_dispensed": bool(unrestricted and row_ver and row.get("non_dispensed")),
            "residual_links": [u for u in residuals if (_pos_int(lno) and _same_id(u["line_no"], lno)) or (tkey is not None and type(u["item_key"]) is type(tkey) and u["item_key"] == tkey)],
            "unresolved_inquiries": [i for i in inquiries if i["unresolved"] and tkey is not None and type(i["target_key"]) is type(tkey) and i["target_key"] == tkey],
            "old_pack_scope": pack, "recheck_points": points,
            "allowed_references": refs, "basis_state": "partial_unavailable" if row_unavail else (BASIS_UNRECORDED if unrec else "confirmed")})
    followups = [clean for group in ("followups", "confirmed_followups") for row in _ev_seq(ev, group)
                 if unrestricted and _in_scope(row, order) and _same_id(row.get("prescription_id"), order["prescription_id"])
                 and _same_id(row.get("prescription_version"), cur_ver) and (clean := _strip_forbidden(row))]
    pending = [row for row in followups if row.get("state") in ("pending", "inquiring", "answered")]
    done = [row for row in followups if row.get("state") == "confirmed"]
    blocked = copy.deepcopy(order.get("blocked_reasons") or [])
    needs_review = bool(pending or flags or state["changed"] or blocked or any(i["unresolved"] for i in inquiries) or any(u["needs_recheck"] for u in residuals)
                        or any(t["non_dispensed"] or t["old_pack_scope"] or t["recheck_points"] or t["basis_state"] == BASIS_UNRECORDED or t["original_diff"] for t in targets))
    return {"order_id": order["order_id"], "order_version": order["version"], "patient_id": order["patient_id"], "prescription_id": order["prescription_id"],
            "step": _text(order["step"]), "status": _text(order["status"]), **state, "status_flags": sorted(flags), "unavailable_sources": sorted(unavail),
            "review_status": "partial_unavailable" if unavail else ("review_required" if needs_review else "no_review_needed"), "targets": targets,
            "followup_state": ev.get("followup_state", "unavailable") if unrestricted else "unavailable",
            "followups": pending, "confirmed_followups": done,
            "residual_uses": residuals, "inquiries": inquiries, "deduplicated_inquiry_ids": sorted(dedup_inqs),
            "blocked_reasons": blocked, "required_detail_sections": copy.deepcopy(order.get("required_detail_sections") or [])}


def project_order_response(order, current_prescription, *, viewer, **kwargs) -> dict | None:
    """一般応答へ薬剤師限定項目・存在フラグ・件数・理由を一切漏らさず、権限内薬剤師のみ差分を付与する。"""
    _validate_order(order)
    if not _in_general_scope(order, viewer, kwargs.get("requested_patient_id"), kwargs.get("requested_order_id")):
        return None
    general, diff = project_general_order(order), build_pharmacist_diff_view(order, current_prescription, viewer=viewer, **kwargs)
    return general if diff is None else {**general, "pharmacist_diff": diff}
