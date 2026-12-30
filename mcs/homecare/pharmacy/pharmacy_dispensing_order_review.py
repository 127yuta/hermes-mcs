"""調剤指図詳細を開いた薬剤師へ、実 DB の根拠を #1818 の evidence 契約へ変換する読取専用接続。"""
from __future__ import annotations

import homecare_links
from homecare_records import qualifications, record_id
from mcs_util import loads_dict, positive
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view
from pharmacy_staff import PHARMACIST

# 所有者が接続しないと決めた確認済み非交付 (#1856)、採用スナップショットの保存先がない再照合 (#1789)、
# 行ごとの包装由来・原本差・旧包の扱いを現行 DB だけから確定できない区分。空欄を解決済みに読み替えない。
_ALWAYS_UNAVAILABLE = ("packaging_origin", "original_diff", "old_pack_review", "evidence_recheck", "zero_dispense_confirmations")
_LINE_FIELDS = ("drug_name", "code_system", "drug_code", "dose", "usage", "days", "times", "started_on", "ended_on",
                "line_kind", "timings", "per_day", "daily_quantity", "quantity_unit", "interval_days", "route",
                "administration", "one_pack", "mixing", "rp_no", "mix_no", "pack_exclusion", "pack_exclusion_note")


def viewer(db, ctx):
    """サーバーが渡したセッションと台帳の職員状態から #1818 の viewer を作る。権限の判定は純粋モジュールに残す。"""
    session = getattr(ctx, "actor_context", None) or {}
    staff_id = session.get("staff_id")
    active, codes = False, []
    if session.get("auth_method") == "session" and session.get("resident") is True and positive(staff_id):
        row = db.execute("SELECT active FROM staff WHERE staff_id=?", (staff_id,)).fetchone()
        active = bool(row and row["active"])
        if active:
            codes = qualifications(db, staff_id)
    return {"auth_method": session.get("auth_method"), "staff_id": staff_id if positive(staff_id) else None,
            "active": active, "qualifications": codes, "revoked_qualifications": [],
            "allowed_patient_ids": homecare_links.in_scope_patient_ids(db, ctx.allowed) if active else [], "allowed_origins": None}


def _pharmacist_candidate(v):
    return (v.get("auth_method") == "session" and v.get("active") is True
            and positive(v.get("staff_id")) and PHARMACIST in set(v.get("qualifications") or ()))


def _registered(db, patient, prescription):
    """処方作成監査が一意なときだけ登録版と period_origins を読む。欠けた旧台帳を推測で埋めない。"""
    rows = db.execute(
        "SELECT after_json FROM audit_events WHERE entity_id=? AND kind='pharmacy.prescription.create' "
        "AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,'$.patient_id')=? "
        "AND json_extract(after_json,'$.prescription_id')=? END", (prescription, patient, prescription)).fetchall()
    if len(rows) != 1:
        return None, None
    saved = loads_dict(rows[0]["after_json"])
    if not isinstance(saved, dict):
        return None, None
    periods = saved.get("period_origins")
    return saved, periods if isinstance(periods, list) else None


def _use_rows(db, patient, prescription):
    return [dict(row) for row in db.execute(
        "SELECT u.*,i.removed FROM pharmacy_residual_uses u LEFT JOIN pharmacy_residual_items i "
        "ON i.item_key=u.item_key AND i.patient_id=u.patient_id WHERE u.patient_id=? AND u.prescription_id=?",
        (patient, prescription))]


def _inquiry_rows(db, patient, prescription):
    rows = []
    for row in db.execute(
            "SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND (prescription_id=? OR reflected_prescription_id=?)",
            (patient, prescription, prescription)):
        item = dict(row)
        # target_drug は自由記載であり、現在行への構造化された対応ではない。ここで推測して結ばない。
        item.pop("target_drug", None)
        item["target_key"] = None
        rows.append(item)
    return rows


def _safe_line(line):
    return {key: line[key] for key in _LINE_FIELDS if key in line}


def _date_origin(period):
    if not isinstance(period, dict):
        return "unknown_draft"
    return {"origin": period.get("origin") or "unknown_draft", "previous_end": period.get("previous_end"),
            "basis_recorded": bool(period.get("basis"))}


def assemble_evidence(db, order, rx, *, ctx):
    """1件の指図詳細について、保存済みの残薬使用・照会・登録時の日付由来を #1818 の evidence へ変換する。

    呼出し側は既に指図の行を患者範囲で読んでいる前提でも、ここで患者範囲を再確認する。書込み・版固定・
    作業状態の更新は行わない。現行 DB に保存根拠のない区分は _ALWAYS_UNAVAILABLE のとおり未取得に残す。
    """
    patient, prescription = order["patient_id"], order["prescription_id"]
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    if rx.get("patient_id") != patient or rx.get("prescription_id") != prescription:
        raise ValueError("not_found")
    registered, periods = _registered(db, patient, prescription)
    if not registered or registered.get("version") != rx.get("version"):
        periods = None  # 訂正後の同じ行番号が登録時と同じ薬とは限らない。
    targets = []
    lines = rx.get("lines") if isinstance(rx.get("lines"), list) else []
    if periods is not None and len(periods) != len(lines):
        periods = None
    for number, line in enumerate(lines, 1):
        period = periods[number - 1] if isinstance(periods, list) and len(periods) == len(lines) else None
        targets.append({"target_key": f"line:{number}", "patient_id": patient, "prescription_id": prescription,
                        "prescription_version": rx.get("version"), "line_no": number,
                        "effective_instruction": _safe_line(line), "packaging_origin": None,
                        "date_origin": _date_origin(period), "non_dispensed": False,
                        "old_pack_scope": None, "recheck_points": [], "allowed_references": [],
                        "basis_recorded": isinstance(period, dict)})
    unavailable = list(_ALWAYS_UNAVAILABLE)
    if registered is None:
        unavailable.append("registered_prescription")
    if periods is None:
        unavailable.append("period_origins")
    uses = _use_rows(db, patient, prescription)
    for use in uses:
        if use.get("prescription_version") != rx.get("version"):
            use.update(line_no=None, unavailable=True)
    evidence = {"residual_uses": uses,
                "inquiries": _inquiry_rows(db, patient, prescription),
                "targets": targets, "unavailable_sources": unavailable}
    return evidence, registered


def review_detail(db, params, ctx):
    """既存の調剤指図詳細を読み、権限内の常駐薬剤師にだけ record.pharmacist_diff を足す。

    一般の record 自体は既存どおり返し、薬剤師でない・範囲外・不整合な要求にはキーも理由も足さない。
    """
    base = dispensing.detail(db, params, ctx)
    if params.get("part") != "pharmacist-diff":
        return base
    order, rx = base["record"], base["prescription"]
    v = viewer(db, ctx)
    if not _pharmacist_candidate(v) or ("actor" in params and record_id(params["actor"]) != v["staff_id"]):
        return base
    kwargs = {"requested_order_id": order["order_id"]}
    for source, name in (("patient", "requested_patient_id"), ("prescription", "requested_prescription_id"),
                         ("prescription_version", "requested_prescription_version")):
        if params.get(source) not in (None, ""):
            kwargs[name] = record_id(params.get(source))
    if any(kwargs.get(name, value) != value for name, value in (
            ("requested_patient_id", order["patient_id"]), ("requested_prescription_id", order["prescription_id"]),
            ("requested_prescription_version", rx["version"]))):
        return base
    evidence, registered = assemble_evidence(db, order, rx, ctx=ctx)
    diff = diff_view.build_pharmacist_diff_view(order, rx, viewer=v, evidence=evidence,
                                               registered_prescription=registered, **kwargs)
    if diff is not None:
        base["record"] = {**order, "pharmacist_diff": diff}
    return base
