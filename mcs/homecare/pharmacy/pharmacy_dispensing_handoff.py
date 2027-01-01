"""登録後の指図解決・職種別の確認先リンク・表示の世代ガード（純粋読取。画面と DB には触れない）。"""
from __future__ import annotations

from homecare_records import InvalidFields, calendar_date
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view

# 確認先の種類 → 行へ移れないときの戻り先。A=手持ちと交付、B=変更初回、E=同包、F=前回非交付、D=期間未確定。
_DESTINATIONS = {"on_hand": "residual", "change_first": "change_history", "same_pack": "pack_review",
                 "not_dispensed": "followup", "period_unknown": "period_confirmation", "inquiry": "inquiry"}
# これ以外の状態フラグがある指図では、現行の行へのリンクを作らない。
_LINE_SAFE_FLAGS = frozenset({"remand", "late_evidence", "evidence_corrected", "residual_use_cancelled"})
_CANDIDATE_FIELDS = ("order_id", "patient_id", "prescription_id", "kind", "status", "step", "voided", "due_on",
                     "visit_id", "visit_date", "visit_status", "issued_on", "version")
_ORDER_FIELDS = ("order_id", "patient_id", "prescription_id", "status", "step", "voided")
_STAMP_KEYS = frozenset("generation viewer patient_id order_id order_version status voided prescription_id "
                        "prescription_version digest instruction_version evidence_version".split())
UNKNOWN = object()  # 指示版を読めていない。None は「追加指示を持たない処方」。


def _positive(value) -> bool:
    return type(value) is int and value > 0


def _require(**values) -> None:
    if bad := [name for name, value in values.items() if not _positive(value)]:
        raise InvalidFields(bad)


def _items(page, name) -> list:
    if not isinstance(page, dict) or not isinstance(page.get("items"), list) or type(page.get("more")) is not bool \
            or not all(isinstance(row, dict) for row in page["items"]):
        raise InvalidFields([name])
    return page["items"]


def _sees(viewer, patient_id) -> bool:
    return diff_view._in_general_scope({"patient_id": patient_id}, viewer, None, None)


def _receipt_guidance(receipts, prescription, patient_id, prescription_id) -> dict | None:
    """処方は登録済みで受取だけ結ばれていないときの任意の案内。自動では結ばない。

    receipts は患者だけで絞った受取一覧の先頭ページ。結付は受取の行で判定し、処方の received_at は見ない。
    """
    if receipts is None or not isinstance(prescription, dict) or prescription.get("voided_at") is not None \
            or any(not _positive(prescription.get(key)) or prescription[key] != value for key, value in
                   (("patient_id", patient_id), ("prescription_id", prescription_id))):
        return None
    rows = _items(receipts, "receipts")
    # 続きのページに、この処方へ結んだ受取があるかもしれない。
    if receipts["more"] or any(row.get("prescription_id") == prescription_id and row.get("cancelled_at") is None
                               for row in rows):
        return None
    pending = [row["receipt_id"] for row in rows
               if _positive(row.get("patient_id")) and row["patient_id"] == patient_id and _positive(row.get("receipt_id"))
               and all(key in row and row[key] is None for key in ("prescription_id", "cancelled_at"))]
    return {"action": "link_receipt", "optional": True, "patient_id": patient_id,
            "prescription_id": prescription_id, "receipt_ids": pending} if pending else None


def resolve_instruction(page, *, patient_id, prescription_id, viewer, order_id=None, prescription=None, receipts=None) -> dict | None:
    """調剤ボードの応答から登録した処方の指図を解決する。権限外は None。

    focus_order_id は表示の優先順なので読まない。どの状態でも新規作成は勧めない（create_new は常に False）。
    page は患者と処方だけで絞った先頭ページ。status・step・due_on・active で絞った応答は渡さない
    （応答から絞り込みは分からず、隠れた指図があっても1件に特定してしまう）。
    """
    _require(patient_id=patient_id, prescription_id=prescription_id)
    if order_id is not None:
        _require(order_id=order_id)
    if not _sees(viewer, patient_id):
        return None
    result = {"state": "read_failed", "target": None, "candidates": [], "create_new": False, "receipt_guidance": None}
    if page is None:
        return result
    rows = []
    for row in _items(page, "page"):
        if (row.get("patient_id"), row.get("prescription_id")) != (patient_id, prescription_id) \
                or not _positive(row.get("patient_id")) or not _positive(row.get("prescription_id")):
            continue
        diff_view.project_general_order(row)
        rows.append({key: row[key] for key in _CANDIDATE_FIELDS if key in row})
    live = [row for row in rows if diff_view._text(row["status"]) != "cancelled"]
    named = [row for row in rows if row["order_id"] == order_id]
    # 続きのページがあるうちは「1件だけ」とも「該当なし」とも決められない。
    found = named if order_id is not None else ([] if page["more"] else live)
    if len(found) == 1:
        row = found[0]
        state = "cancelled" if diff_view._text(row["status"]) == "cancelled" else "voided" if row.get("voided") else "resolved"
        result.update(state=state, target=None if state == "cancelled" else row)
    elif page["more"]:
        result.update(state="incomplete", candidates=live)
    elif order_id is None and live:
        result.update(state="choose", candidates=live)
    else:
        result["state"] = "cancelled" if rows and order_id is None else "not_found"
    result["receipt_guidance"] = _receipt_guidance(receipts, prescription, patient_id, prescription_id)
    return result


def _line_number(key, rows, shown_keys, prescription) -> int | None:
    """残った明細キーの根拠行が全体で1つ（差分ビューが落とした行も数える）で現行版のときだけ行番号を返す。"""
    if not isinstance(key, str) or not key or shown_keys.count(key) != 1:
        return None
    matched = [row for row in rows if isinstance(row, dict) and row.get("target_key") == key]
    # 反映先として範囲内に入った別の処方の行からは、行番号を借りない。
    current = len(matched) == 1 and _positive(matched[0].get("prescription_version")) \
        and matched[0].get("prescription_id") in (None, prescription.get("prescription_id")) \
        and matched[0]["prescription_version"] == prescription.get("version")
    number = matched[0].get("line_no") if current else None
    lines = prescription.get("lines")
    return number if _positive(number) and isinstance(lines, list) and number <= len(lines) else None


def _links(order, prescription, diff, evidence, instruction_version, restricted) -> tuple[list, str]:
    references = evidence.get("references") if isinstance(evidence, dict) else None
    if references is None:
        return [], "not_provided"
    if not isinstance(references, (list, tuple)) or not all(isinstance(ref, dict) for ref in references):
        raise InvalidFields(["evidence.references"])
    shown = [target["target_key"] for target in diff["targets"]]
    inquiries = {row["inquiry_id"] for row in (*diff["inquiries"], *diff["residual_uses"]) if row["inquiry_id"]}
    by_revision = {row["revision"]: row for row in diff["followups"] if isinstance(row.get("revision"), str)}
    use_ids = {row["use_id"] for row in diff["residual_uses"] if _positive(row["use_id"]) and not row["cancelled"]}
    current = diff["versions"]["current"]
    # record が指す処方の版・内容と違う処方を渡された場合は、行へ移らない。
    line_allowed = not set(diff["status_flags"]) - _LINE_SAFE_FLAGS and all(
        key not in order or (type(order[key]) is type(current[name]) and order[key] == current[name])
        for key, name in (("current_version", "prescription_version"), ("current_digest", "digest")))
    links, complete = [], True
    for ref in references:
        if not diff_view._in_scope(ref, order):
            continue
        kind, source = ref.get("kind"), ref.get("source_prescription_id", order["prescription_id"])
        if not isinstance(kind, str) or kind not in _DESTINATIONS or not _positive(source):
            complete = False
            continue
        other = source != order["prescription_id"]
        if other and restricted:  # 別の処方の処方元範囲はここでは確かめられない。
            continue
        inquiry_id = ref.get("inquiry_id") if kind == "inquiry" else None
        if kind == "inquiry" and (not _positive(inquiry_id) or inquiry_id not in inquiries):
            complete = False
            continue
        extra = {}
        if kind == "not_dispensed" and other:
            revision = ref.get("revision")
            item = by_revision.get(revision) if isinstance(revision, str) else None
            if not item or any(not diff_view._same_id(item.get(k), ref.get(k)) for k in (
                    "source_prescription_id", "source_prescription_version", "source_position", "prescription_version")):
                complete = False
                continue
            extra = {k: item[k] for k in ("revision", "source_position", "state", "evidence")}
        elif kind == "same_pack" and isinstance(ref.get("packet"), dict):
            extra["packet"] = diff_view._strip_forbidden(ref["packet"])
        elif kind == "on_hand" and _positive(ref.get("use_id")) and ref["use_id"] in use_ids:
            extra["use_id"] = ref["use_id"]
        # 参照行の版は、その行の処方がこの指図の処方と確かめられる場合だけ使う。
        bound = _positive(ref.get("prescription_id")) and ref["prescription_id"] == order["prescription_id"]
        version = ref.get("source_prescription_version" if other else "prescription_version")
        version = version if bound and _positive(version) else None
        dated = ref.get("dated_on") if calendar_date(ref.get("dated_on")) else None
        key, line = ref.get("target_key"), None
        if kind not in ("same_pack", "not_dispensed") and line_allowed and not other and version is not None and version == prescription.get("version") \
                and instruction_version is not UNKNOWN and "instruction_version" in ref \
                and type(ref["instruction_version"]) is type(instruction_version) \
                and ref["instruction_version"] == instruction_version:
            line = _line_number(key, evidence.get("targets") or (), shown, prescription)
        complete = complete and version is not None
        target = None if version is None else {
            "patient": order["patient_id"], "prescription": source, "prescriptionVersion": version}
        links.append({
            "kind": kind, "destination": "line" if line else _DESTINATIONS[kind], "line": line, "target": target,
            "inquiry_id": inquiry_id, "dated_on": dated, **extra,
            "target_key": key if isinstance(key, str) and key in shown else None})
    return links, "verified" if complete else "partial_unavailable"


def instruction_detail(order, prescription, *, viewer, evidence=None, instruction_version=UNKNOWN, **kwargs) -> dict | None:
    """指図詳細。薬剤師の判定は差分ビューに任せ、それ以外には指図の有無と状態だけを返す。権限外は None。"""
    if instruction_version is not UNKNOWN and instruction_version is not None:
        _require(instruction_version=instruction_version)
    response = diff_view.project_order_response(order, prescription, viewer=viewer, evidence=evidence, **kwargs)
    if response is None:
        return None
    summary = {key: response[key] for key in _ORDER_FIELDS if key in response}
    diff = response.get("pharmacist_diff")
    if diff is None:
        return {"role": "general", "has_order": True, "order": summary}
    restricted = viewer.get("allowed_origins") is not None or kwargs.get("allowed_origins") is not None
    links, reference_state = _links(order, prescription or {}, diff, evidence, instruction_version, restricted)
    return {"role": "pharmacist", "has_order": True, "order": summary, "diff": diff, "links": links, "reference_state": reference_state}


def _viewer_key(viewer, session_key, patient_id) -> tuple | None:
    """職員・ログイン・資格・閲覧範囲が同じかを比べる値。患者を見られないときは None。"""
    if not isinstance(session_key, str) or not session_key or not _sees(viewer, patient_id) \
            or any(viewer.get(key) not in (None, False) for key in ("permission_changed", "role_changed")):
        return None
    values = []
    for key in ("qualifications", "revoked_qualifications", "allowed_patient_ids", "allowed_origins"):
        value = viewer.get(key)
        if value is not None and not (isinstance(value, (list, tuple, set, frozenset))
                                      and all(type(item) in (str, int) for item in value)):
            return None
        values.append(None if value is None else frozenset(value))
    return (viewer["staff_id"], session_key, *values)


def display_stamp(response, *, viewer, session_key, generation, instruction_version, evidence_version) -> dict | None:
    """指図詳細の応答（record と prescription の組）を表示世代の印にする。

    版が混ざった応答や、見られない患者の応答は None（表示しない）。
    """
    _require(generation=generation, evidence_version=evidence_version)
    if instruction_version is not None:
        _require(instruction_version=instruction_version)
    if not isinstance(response, dict):
        return None
    record, rx = response.get("record"), response.get("prescription")
    if not isinstance(record, dict) or not isinstance(rx, dict):
        return None
    diff_view.project_general_order(record)
    key = _viewer_key(viewer, session_key, record["patient_id"])
    try:
        digest = dispensing.content_digest(rx)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if key is None or any(type(rx.get(name)) is not int or rx[name] != record[name]
                          for name in ("patient_id", "prescription_id")) \
            or not _positive(rx.get("version")) or record.get("current_version") != rx["version"] \
            or record.get("current_digest") != digest:
        return None
    return {"generation": generation, "viewer": key, "patient_id": record["patient_id"],
            "order_id": record["order_id"], "order_version": record["version"], "status": record["status"],
            "voided": bool(record.get("voided")), "prescription_id": record["prescription_id"],
            "prescription_version": rx["version"], "digest": digest, "instruction_version": instruction_version,
            "evidence_version": evidence_version}


def check_display(shown, *, latest, generation, order_id, viewer, session_key, read_failed=False) -> dict:
    """shown を画面に残してよいかを返す。latest は最新の読取りの印（初回表示は shown 自身）。

    generation・order_id・viewer はいまの画面の選択。比べられないものは破棄する。
    """
    _require(generation=generation, order_id=order_id)
    if read_failed:
        return {"state": "read_failed", "discard": True, "reasons": ["read_failed"]}
    if not all(isinstance(stamp, dict) and stamp.keys() == _STAMP_KEYS for stamp in (shown, latest)):
        return {"state": "discarded", "discard": True, "reasons": ["unverifiable"]}
    def differs(left, right):
        return type(left) is not type(right) or left != right

    reasons = []
    if differs(shown["generation"], generation):
        reasons.append("superseded")
    if differs(shown["order_id"], order_id):
        reasons.append("order_switched")
    if shown["viewer"] is None or _viewer_key(viewer, session_key, shown["patient_id"]) != shown["viewer"]:
        reasons.append("viewer_changed")
    reasons += sorted(f"{key}_changed" for key in _STAMP_KEYS - {"generation", "viewer"}
                      if differs(shown[key], latest[key]))
    return {"state": "discarded" if reasons else "current", "discard": bool(reasons), "reasons": reasons}
