"""登録済み調剤指図の3版状態判定・薬剤師向け確認差分組立て・一般応答非漏洩投影（純粋読取）。"""
from __future__ import annotations

import copy
import re

from homecare_records import InvalidFields
import pharmacy_dispensing as dispensing
from pharmacy_staff import PHARMACIST

_CONTENT_KEYS = (
    "issued_on", "prescription_kind", "institution", "department",
    "prescriber", "lines", "prep_groups", "mixes",
)
_HEX64 = re.compile(r"[0-9a-f]{64}")
_GENERAL_ORDER_FIELDS = (
    "order_id", "patient_id", "prescription_id", "episode_id", "kind", "priority",
    "due_on", "step", "status", "version", "created_by", "created_at", "updated_at",
    "content_version", "content_digest", "current_version", "current_digest",
    "changed", "stale", "blocked_reasons", "required_detail_sections",
    "ready", "started", "assignee", "voided",
)
_FORBIDDEN = frozenset({
    "clerk_draft", "draft", "draft_text", "qr_body", "qr_raw", "qr_text",
    "memo", "staff_memo", "clerk_memo", "old_approval", "prior_approval", "previous_approval",
})
_UNRESOLVED_INQUIRIES = frozenset({"unanswered", "answered_pending_decision", "partially_reflected"})
_SEQ = (list, tuple)
_COLL = (set, frozenset, list, tuple)
BASIS_UNRECORDED = "basis_unrecorded"


def _pos_int(v) -> bool:
    return type(v) is int and v > 0


def _text(v) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _validate_order(order) -> dict:
    if not isinstance(order, dict):
        raise InvalidFields(["order"])
    bad = [k for k in ("order_id", "patient_id", "prescription_id", "version") if not _pos_int(order.get(k))]
    for k in ("step", "status"):
        if not _text(order.get(k)):
            bad.append(k)
    if bad:
        raise InvalidFields(bad)
    return order


def _rx_digest(rx) -> tuple[str | None, bool]:
    if not isinstance(rx, dict):
        return None, False
    pre = rx.get("content_digest")
    if pre is not None and not (isinstance(pre, str) and _HEX64.fullmatch(pre)):
        return None, True
    if all(k in rx for k in _CONTENT_KEYS):
        calc = dispensing.content_digest(rx)
        return (None, True) if (pre is not None and pre != calc) else (calc, False)
    return pre, pre is None


def _strip_forbidden(v):
    if isinstance(v, dict):
        if _text(v.get("source_kind")) in _FORBIDDEN:
            return None
        return {k: _strip_forbidden(val) for k, val in v.items() if k not in _FORBIDDEN}
    if isinstance(v, _SEQ):
        return [x for x in (_strip_forbidden(i) for i in v) if x is not None]
    return copy.deepcopy(v)


def project_general_order(order) -> dict:
    """一般の一覧・通常指図応答向けに許可項目のみを複製投影する（薬剤師限定情報は一切含めない）。"""
    _validate_order(order)
    return {k: copy.deepcopy(order[k]) for k in _GENERAL_ORDER_FIELDS if k in order}


def classify_inquiry_status(inquiry) -> str:
    """照会を 4 区分（未回答・回答あり未判定・一部反映・取下げ）および解決済み/下書き/不明へ分類する。"""
    if not isinstance(inquiry, dict):
        return "unknown"
    st = inquiry.get("status")
    if st in ("draft", "withdrawn"):
        return st
    if st == "partial" or (st == "reflected" and inquiry.get("reflected_scope") == "partial"):
        return "partially_reflected"
    if st == "sent":
        return "answered_pending_decision" if _text(inquiry.get("answered_at")) else "unanswered"
    if st in ("reflected", "rejected"):
        return "resolved"
    if st in _UNRESOLVED_INQUIRIES:
        return st
    return "unknown"


def evaluate_version_state(
    order, current_prescription, *, registered_prescription=None,
    expected_order_version=None, expected_prescription_version=None,
) -> dict:
    """登録時・現在・作業開始時の 3 版状態と遷移区分を読取専用・副作用 0 で判定する。"""
    _validate_order(order)
    bad = [k for k, v in (("expected_order_version", expected_order_version),
                          ("expected_prescription_version", expected_prescription_version))
           if v is not None and not _pos_int(v)]
    if bad:
        raise InvalidFields(bad)
    flags, unavailable = [], []
    if order["status"] == "cancelled":
        flags.append("order_cancelled")
    if expected_order_version is not None and expected_order_version != order["version"]:
        flags.append("stale_order_version")
    events = order.get("events")
    if isinstance(events, _SEQ) and events and isinstance(events[-1], dict) and events[-1].get("action") == "remand":
        flags.append("remand")

    reg_ver, reg_digest = order.get("registered_prescription_version"), None
    if (isinstance(registered_prescription, dict)
            and registered_prescription.get("patient_id") == order["patient_id"]
            and registered_prescription.get("prescription_id") == order["prescription_id"]):
        if _pos_int(registered_prescription.get("version")):
            reg_ver = registered_prescription["version"]
        reg_digest, _ = _rx_digest(registered_prescription)

    work_ver, work_digest = order.get("content_version"), order.get("content_digest")
    if work_ver is None and work_digest is None:
        lock_status = "cancelled_unfixed" if order["status"] == "cancelled" else "unfixed_at_registration"
    elif _pos_int(work_ver) and isinstance(work_digest, str) and _HEX64.fullmatch(work_digest):
        lock_status = "locked"
    else:
        lock_status = "inconsistent"
        flags.append("inconsistent_lock")
        unavailable.append("work_version_lock")

    cur_ver, cur_digest, voided, superseded_by = None, None, bool(order.get("voided")), None
    if not isinstance(current_prescription, dict) or order.get("prescription_unavailable"):
        flags.append("unavailable")
        unavailable.append("current_prescription")
    else:
        if current_prescription.get("patient_id") != order["patient_id"]:
            flags.append("patient_mismatch")
        if current_prescription.get("prescription_id") != order["prescription_id"]:
            flags.append("prescription_mismatch")
        if _pos_int(current_prescription.get("version")):
            cur_ver = current_prescription["version"]
        else:
            flags.append("unavailable")
            unavailable.append("current_prescription_version")
        cur_digest, digest_bad = _rx_digest(current_prescription)
        if digest_bad or cur_digest is None:
            flags.append("unavailable")
            unavailable.append("current_prescription_digest")
        if current_prescription.get("voided_at") is not None:
            voided = True
        if current_prescription.get("superseded_by") is not None:
            superseded_by = current_prescription["superseded_by"]
            flags.append("prescription_superseded")
        if current_prescription.get("unreadable_targets"):
            flags.append("unreadable_targets")
            unavailable.append("prescription_targets")
        if expected_prescription_version is not None and cur_ver is not None and expected_prescription_version != cur_ver:
            flags.append("stale_prescription_version")
        if lock_status == "locked" and cur_ver is not None and cur_ver < work_ver:
            flags.append("stale_prescription_version")
    if voided:
        flags.append("prescription_voided")

    blocking_anomalies = bool(set(flags) - {"remand"})
    changed, rework, follow, action = False, False, False, None
    if blocking_anomalies:
        mode = "anomalous"
    elif lock_status == "unfixed_at_registration":
        mode, follow = "pre_start_follow_current", True
    elif order.get("changed") is True or cur_digest != work_digest:
        mode, changed, rework, action = "post_start_substantive_change", True, True, "remand_or_restart"
    elif cur_ver > work_ver:
        mode = "content_unchanged_version_bump"
    else:
        mode = "matched_locked"
    if "remand" in flags and not blocking_anomalies:
        rework = True

    return {
        "versions": {
            "registered": {"prescription_version": reg_ver if _pos_int(reg_ver) else None, "digest": reg_digest},
            "current": {"prescription_id": order["prescription_id"], "prescription_version": cur_ver,
                        "digest": cur_digest, "voided": voided, "superseded_by": superseded_by},
            "work_started": {"lock_status": lock_status, "locked": lock_status == "locked",
                             "content_version": work_ver if lock_status == "locked" else None,
                             "content_digest": work_digest if lock_status == "locked" else None},
        },
        "transition_mode": mode, "changed": changed, "rework_required": rework, "action_required": action,
        "follow_current": follow, "synthesize_old_instructions": False,
        "status_flags": sorted(set(flags)), "unavailable_reasons": sorted(set(unavailable)),
        "current_reference": {"order_id": order["order_id"], "order_version": order["version"],
                              "prescription_id": order["prescription_id"], "prescription_version": cur_ver,
                              "digest": cur_digest, "follows_current_evidence": follow and not blocking_anomalies},
    }


def _origin_allowed(rx, allowed_origins, fallback=None) -> bool:
    if allowed_origins is None:
        return True
    if not isinstance(allowed_origins, _COLL):
        return False
    allowed = set(allowed_origins)
    src = rx if isinstance(rx, dict) else (fallback if isinstance(fallback, dict) else None)
    if src is None:
        return False
    return any(src.get(k) in allowed for k in ("source_id", "institution") if src.get(k) is not None)


def _in_general_scope(order, viewer, req_pid, req_oid) -> bool:
    if not isinstance(viewer, dict) or viewer.get("auth_method") != "session":
        return False
    if viewer.get("active", True) is not True or not _pos_int(viewer.get("staff_id")):
        return False
    pid = order["patient_id"]
    if (req_pid is not None and req_pid != pid) or (req_oid is not None and req_oid != order["order_id"]):
        return False
    allowed = viewer.get("allowed_patient_ids")
    if allowed is not None and (not isinstance(allowed, _COLL) or pid not in allowed):
        return False
    return True


def _is_authorized_pharmacist(order, rx, viewer, req_pid, req_oid, req_rx_id, req_rx_ver, allowed_origins) -> bool:
    if not _in_general_scope(order, viewer, req_pid, req_oid):
        return False
    if viewer.get("permission_changed") is True or viewer.get("role_changed") is True:
        return False
    quals, revoked = viewer.get("qualifications"), viewer.get("revoked_qualifications") or ()
    if not isinstance(quals, _COLL) or not isinstance(revoked, _COLL) or PHARMACIST not in (set(quals) - set(revoked)):
        return False
    if req_rx_id is not None and req_rx_id != order["prescription_id"]:
        return False
    if isinstance(rx, dict) and (rx.get("patient_id") != order["patient_id"] or rx.get("prescription_id") != order["prescription_id"]):
        return False
    if req_rx_ver is not None:
        linked = {v for v in (order.get("content_version"), order.get("current_version"),
                              order.get("registered_prescription_version"),
                              rx.get("version") if isinstance(rx, dict) else None) if _pos_int(v)}
        if not _pos_int(req_rx_ver) or req_rx_ver not in linked:
            return False
    eff_origins = allowed_origins if allowed_origins is not None else viewer.get("allowed_origins")
    return _origin_allowed(rx, eff_origins, fallback=order)


def _in_scope(item, order) -> bool:
    if not isinstance(item, dict) or _text(item.get("source_kind")) in _FORBIDDEN:
        return False
    if item.get("patient_id") is not None and item["patient_id"] != order["patient_id"]:
        return False
    if item.get("order_id") is not None and item["order_id"] != order["order_id"]:
        return False
    rx_id = item.get("prescription_id")
    return rx_id is None or rx_id == order["prescription_id"] or item.get("reflected_prescription_id") == order["prescription_id"]


def _clean_origin(v) -> str | dict:
    if isinstance(v, dict):
        if _text(v.get("source_kind")) in _FORBIDDEN or v.get("confirmed") is False:
            return BASIS_UNRECORDED
        cleaned = _strip_forbidden(v)
        return cleaned if cleaned else BASIS_UNRECORDED
    if isinstance(v, str):
        t = v.strip()
        return t if t and t not in _FORBIDDEN else BASIS_UNRECORDED
    return BASIS_UNRECORDED


def _ev_seq(ev, key) -> list:
    val = ev.get(key)
    if val is None:
        return []
    if not isinstance(val, _SEQ):
        raise InvalidFields([f"evidence.{key}"])
    return list(val)


def build_pharmacist_diff_view(
    order, current_prescription, *, viewer, evidence=None, registered_prescription=None,
    requested_patient_id=None, requested_order_id=None, requested_prescription_id=None,
    requested_prescription_version=None, expected_order_version=None,
    expected_prescription_version=None, allowed_origins=None,
) -> dict | None:
    """常駐薬剤師セッションかつ権限境界内の場合のみ確認差分ビューを純粋読取で返す。権限外は None。"""
    _validate_order(order)
    if not _is_authorized_pharmacist(
        order, current_prescription, viewer, requested_patient_id, requested_order_id,
        requested_prescription_id, requested_prescription_version, allowed_origins,
    ):
        return None
    if evidence is not None and not isinstance(evidence, dict):
        raise InvalidFields(["evidence"])
    state = evaluate_version_state(
        order, current_prescription, registered_prescription=registered_prescription,
        expected_order_version=expected_order_version, expected_prescription_version=expected_prescription_version,
    )
    ev = evidence or {}
    flags, unavailable = set(state["status_flags"]), set(state["unavailable_reasons"])
    for src in _ev_seq(ev, "unavailable_sources"):
        if name := _text(src):
            unavailable.add(name)
    for k in ("late_evidence", "evidence_corrected"):
        if ev.get(k):
            flags.add(k)

    eff_origins = allowed_origins if allowed_origins is not None else viewer.get("allowed_origins")
    residuals, active_res_inqs = [], set()
    for row in _ev_seq(ev, "residual_uses"):
        if not _in_scope(row, order):
            continue
        if row.get("unavailable") or row.get("removed") is None:
            unavailable.add(f"residual_use:{row.get('use_id', 'unknown')}")
        cancelled = row.get("cancelled_at") is not None
        if cancelled:
            flags.add("residual_use_cancelled")
        inq_id = row.get("inquiry_id") if _pos_int(row.get("inquiry_id")) else None
        if not cancelled and row.get("removed") not in (True, 1) and inq_id is not None:
            active_res_inqs.add(inq_id)
        residuals.append({"use_id": row.get("use_id"), "item_key": row.get("item_key"), "line_no": row.get("line_no"),
                          "inquiry_id": inq_id, "cancelled": cancelled, "needs_recheck": cancelled or row.get("removed") is None})

    inquiries, seen_inqs, dedup_inqs = [], set(), set()
    for row in _ev_seq(ev, "inquiries"):
        if not _in_scope(row, order):
            continue
        if row.get("unavailable"):
            unavailable.add(f"inquiry:{row.get('inquiry_id', 'unknown')}")
            continue
        kind = classify_inquiry_status(row)
        if kind == "draft":
            continue
        if kind == "unknown":
            unavailable.add(f"inquiry_status:{row.get('inquiry_id', 'unknown')}")
            continue
        inq_id = row.get("inquiry_id") if _pos_int(row.get("inquiry_id")) else None
        if inq_id is not None:
            if inq_id in active_res_inqs:
                dedup_inqs.add(inq_id)
                continue
            if inq_id in seen_inqs:
                continue
            seen_inqs.add(inq_id)
        inquiries.append({"inquiry_id": inq_id, "status_kind": kind,
                          "target_key": row.get("target_key") or row.get("target_drug"),
                          "unresolved": kind in _UNRESOLVED_INQUIRIES})

    cur_ver = state["versions"]["current"]["prescription_version"]
    allow_eff = not (set(state["status_flags"]) - {"remand"}) and cur_ver is not None
    targets = []
    for row in _ev_seq(ev, "targets"):
        if not _in_scope(row, order) or row.get("confirmed") is False:
            continue
        if row.get("prescription_version") is not None and cur_ver is not None and row["prescription_version"] != cur_ver:
            continue
        row_unavail = bool(row.get("unavailable"))
        if row_unavail:
            unavailable.add(f"target:{row.get('target_key', 'unknown')}")
        pkg, dt = _clean_origin(row.get("packaging_origin")), _clean_origin(row.get("date_origin"))
        unrec = row.get("basis_recorded") is False or pkg == BASIS_UNRECORDED or dt == BASIS_UNRECORDED
        refs = [_strip_forbidden(r) for r in (row.get("allowed_references") or ())
                if _in_scope(r, order) and _origin_allowed(r, eff_origins)]
        targets.append({
            "target_key": row.get("target_key"),
            "effective_instruction": _strip_forbidden(row.get("effective_instruction")) if allow_eff else None,
            "original_diff": _strip_forbidden(row.get("original_diff")),
            "packaging_origin": pkg, "date_origin": dt, "non_dispensed": bool(row.get("non_dispensed")),
            "residual_links": [u for u in residuals if u["line_no"] == row.get("line_no") or u["item_key"] == row.get("target_key")],
            "unresolved_inquiries": [i for i in inquiries if i["target_key"] == row.get("target_key") and i["unresolved"]],
            "old_pack_scope": _strip_forbidden(row.get("old_pack_scope")),
            "recheck_points": _strip_forbidden(row.get("recheck_points") or []),
            "allowed_references": refs,
            "basis_state": "partial_unavailable" if row_unavail else (BASIS_UNRECORDED if unrec else "confirmed"),
        })

    blocked = copy.deepcopy(order.get("blocked_reasons") or [])
    needs_review = bool(
        flags or state["changed"] or blocked
        or any(i["unresolved"] for i in inquiries) or any(u["needs_recheck"] for u in residuals)
        or any(t["non_dispensed"] or t["old_pack_scope"] or t["recheck_points"]
               or t["basis_state"] == BASIS_UNRECORDED or t["original_diff"] for t in targets)
    )
    return {
        "order_id": order["order_id"], "order_version": order["version"], "patient_id": order["patient_id"],
        "prescription_id": order["prescription_id"], "step": order["step"], "status": order["status"], **state,
        "status_flags": sorted(flags), "unavailable_sources": sorted(unavailable),
        "review_status": "partial_unavailable" if unavailable else ("review_required" if needs_review else "no_review_needed"),
        "targets": targets, "residual_uses": residuals, "inquiries": inquiries,
        "deduplicated_inquiry_ids": sorted(dedup_inqs), "blocked_reasons": blocked,
        "required_detail_sections": copy.deepcopy(order.get("required_detail_sections") or []),
    }


def project_order_response(order, current_prescription, *, viewer, **kwargs) -> dict | None:
    """一般応答へ薬剤師限定項目・存在フラグ・件数・理由を一切漏らさず、権限内薬剤師のみ差分を付与する。"""
    _validate_order(order)
    if not _in_general_scope(order, viewer, kwargs.get("requested_patient_id"), kwargs.get("requested_order_id")):
        return None
    general = project_general_order(order)
    diff = build_pharmacist_diff_view(order, current_prescription, viewer=viewer, **kwargs)
    return general if diff is None else {**general, "pharmacist_diff": diff}
