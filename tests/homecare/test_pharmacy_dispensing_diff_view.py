"""#1818 登録済み調剤指図の3版状態・薬剤師向け確認差分・一般応答非漏洩投影の合成単体試験。"""
from __future__ import annotations

import copy

from homecare_records import InvalidFields
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view
from pharmacy_staff import PHARMACIST


def _rx(version=1, *, patient_id=10, prescription_id=100, dose="1錠", note="", voided_at=None, superseded_by=None, source_id=501):
    return {
        "prescription_id": prescription_id, "patient_id": patient_id, "version": version,
        "issued_on": "2026-12-29", "prescription_kind": "regular", "institution": "合成クリニック",
        "department": "内科", "prescriber": "合成医師", "note": note,
        "lines": [{"drug_name": "合成薬A", "dose": dose, "days": 14, "rp_no": 1}],
        "prep_groups": [], "mixes": [], "voided_at": voided_at, "superseded_by": superseded_by, "source_id": source_id,
    }


def _order(*, version=2, patient_id=10, prescription_id=100, step="packaging", status="open",
           content_version=None, content_digest=None, blocked_reasons=None, changed=False, **extra):
    return {
        "order_id": 200, "patient_id": patient_id, "prescription_id": prescription_id, "episode_id": None,
        "kind": "regular", "priority": "normal", "due_on": None, "step": step, "status": status, "version": version,
        "created_by": 2, "created_at": 1700000000.0, "updated_at": 1700000100.0,
        "content_version": content_version, "content_digest": content_digest, "current_version": 1, "current_digest": None,
        "changed": changed, "stale": False, "blocked_reasons": blocked_reasons or [],
        "required_detail_sections": ["instruction"], "ready": False, "started": False, "assignee": None, "voided": False,
        **extra,
    }


def _viewer(role=PHARMACIST, *, auth_method="session", staff_id=1, allowed_patients=(10,), **extra):
    return {"auth_method": auth_method, "staff_id": staff_id, "active": True,
            "qualifications": [role] if role else [], "allowed_patient_ids": set(allowed_patients), **extra}


def test_three_version_states_and_anomalies_never_synthesize_old_instructions():
    rx_v1, rx_v2_same, rx_v2_diff = _rx(1, dose="1錠"), _rx(2, dose="1錠", note="メモ変更"), _rx(2, dose="2錠")
    d1 = dispensing.content_digest(rx_v1)
    assert dispensing.content_digest(rx_v2_same) == d1 and dispensing.content_digest(rx_v2_diff) != d1

    # 1) 登録直後の未固定（着手前訂正）→ 空欄で失効させず現行追随
    st1 = diff_view.evaluate_version_state(_order(), rx_v2_diff, registered_prescription=rx_v1)
    assert st1["versions"]["work_started"]["lock_status"] == "unfixed_at_registration"
    assert st1["transition_mode"] == "pre_start_follow_current" and st1["follow_current"] is True
    assert st1["changed"] is False and st1["rework_required"] is False and st1["current_reference"]["prescription_version"] == 2

    # 2) 作業開始後の実質変更 → changed=True・差戻し/再開対象
    locked = _order(content_version=1, content_digest=d1)
    st2 = diff_view.evaluate_version_state(locked, rx_v2_diff, registered_prescription=rx_v1)
    assert st2["transition_mode"] == "post_start_substantive_change" and st2["changed"] is True
    assert st2["rework_required"] is True and st2["action_required"] == "remand_or_restart"

    # 3) 調剤内容不変の版増加 → やり直し 0
    st3 = diff_view.evaluate_version_state(locked, rx_v2_same, registered_prescription=rx_v1)
    assert st3["transition_mode"] == "content_unchanged_version_bump" and st3["changed"] is False and st3["rework_required"] is False

    # 4) 指図取消・処方取消・処方差替え・旧版・取得不能では旧指示を合成しない
    old_ev = {"targets": [{"target_key": "line:1", "prescription_version": 1, "effective_instruction": "旧指示",
                           "packaging_origin": "一包化", "date_origin": "前回継続"}]}
    for ord_case, rx_case, kw, flag in [
        (_order(status="cancelled"), rx_v1, {}, "order_cancelled"),
        (locked, _rx(2, voided_at="2026-12-29T12:00"), {}, "prescription_voided"),
        (locked, _rx(2, superseded_by=101), {}, "prescription_superseded"),
        (locked, rx_v2_same, {"expected_order_version": 1}, "stale_order_version"),
        (locked, None, {}, "unavailable"),
    ]:
        view = diff_view.build_pharmacist_diff_view(ord_case, rx_case, viewer=_viewer(), evidence=old_ev, **kw)
        assert view is not None and flag in view["status_flags"] and view["synthesize_old_instructions"] is False
        assert all(t["effective_instruction"] is None for t in view["targets"])


def test_inquiries_dedup_unofficial_exclusion_and_unconfirmed_separation():
    rx, order = _rx(1), _order(blocked_reasons=[{"reason": "unconfirmed_instruction"}])
    evidence = {
        "residual_uses": [
            {"use_id": 11, "patient_id": 10, "prescription_id": 100, "item_key": "drugA", "line_no": 1, "inquiry_id": 501, "cancelled_at": None, "removed": 0},
            {"use_id": 12, "patient_id": 10, "prescription_id": 100, "item_key": "drugB", "line_no": 2, "inquiry_id": 502, "cancelled_at": "2026-12-29T10:00", "removed": 0},
        ],
        "inquiries": [
            {"inquiry_id": 501, "patient_id": 10, "prescription_id": 100, "status": "sent", "target_key": "drugA"},
            {"inquiry_id": 502, "patient_id": 10, "prescription_id": 100, "status": "sent", "answered_at": "2026-12-29T10:30", "target_key": "drugB"},
            {"inquiry_id": 503, "patient_id": 10, "prescription_id": 100, "status": "sent", "target_key": "drugC"},
            {"inquiry_id": 504, "patient_id": 10, "prescription_id": 100, "status": "partial", "target_key": "drugC"},
            {"inquiry_id": 505, "patient_id": 10, "prescription_id": 100, "status": "withdrawn", "target_key": "drugC"},
            {"inquiry_id": 506, "patient_id": 10, "prescription_id": 100, "status": "draft", "target_key": "drugC"},
        ],
        "targets": [{
            "target_key": "drugA", "patient_id": 10, "prescription_id": 100, "prescription_version": 1, "line_no": 1,
            "effective_instruction": {"text": "朝1錠", "clerk_draft": "下書き", "qr_body": "QR生本文", "memo": "メモ", "old_approval": "旧承認"},
            "packaging_origin": {"source_kind": "clerk_draft", "text": "下書き由来"}, "date_origin": None,
            "non_dispensed": False, "old_pack_scope": {"packs": 3}, "recheck_points": ["残薬使用取消を再確認"],
            "allowed_references": [{"patient_id": 10, "prescription_id": 100, "source_id": 501, "kind": "official"},
                                   {"patient_id": 99, "prescription_id": 999, "kind": "foreign"}],
        }],
        "late_evidence": True,
    }
    snap = copy.deepcopy((order, rx, evidence))
    r1 = diff_view.build_pharmacist_diff_view(order, rx, viewer=_viewer(), evidence=evidence)
    r2 = diff_view.build_pharmacist_diff_view(order, rx, viewer=_viewer(), evidence=evidence)
    assert r1 == r2 and (order, rx, evidence) == snap  # 副作用 0・再読冪等
    assert r1["deduplicated_inquiry_ids"] == [501]  # 有効残薬使用先と同一照会を二重提示しない
    assert {r["inquiry_id"]: r["status_kind"] for r in r1["inquiries"]} == {
        502: "answered_pending_decision", 503: "unanswered", 504: "partially_reflected", 505: "withdrawn"}
    tgt = r1["targets"][0]
    assert tgt["basis_state"] == diff_view.BASIS_UNRECORDED and tgt["effective_instruction"] == {"text": "朝1錠"}
    assert tgt["packaging_origin"] == diff_view.BASIS_UNRECORDED and tgt["date_origin"] == diff_view.BASIS_UNRECORDED
    assert len(tgt["allowed_references"]) == 1 and r1["blocked_reasons"] == [{"reason": "unconfirmed_instruction"}]
    assert {"residual_use_cancelled", "late_evidence"} <= set(r1["status_flags"])

    clean = diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={})
    partial = diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={"unavailable_sources": ["old_pack"]})
    assert clean["review_status"] == "no_review_needed" and partial["review_status"] == "partial_unavailable"


def test_authorization_boundary_and_general_non_leakage():
    rx = _rx(1, source_id=501)
    order = _order(has_pharmacist_diff=True, inquiry_count=3, clerk_draft="漏洩禁止")
    rich_ev = {"inquiries": [{"inquiry_id": 601, "patient_id": 10, "prescription_id": 100, "status": "sent"}], "unavailable_sources": ["remote"]}
    expected_general = diff_view.project_general_order(order)
    assert not ({"pharmacist_diff", "has_pharmacist_diff", "inquiry_count", "clerk_draft"} & expected_general.keys())

    # 事務・権限変更・紐付かない処方/版・処方元範囲外: 差分有無によらず一般応答は完全一致・限定情報 0
    for viewer, kw in [
        (_viewer("core.clerk"), {}),
        (_viewer(PHARMACIST, permission_changed=True), {}),
        (_viewer(PHARMACIST), {"requested_prescription_id": 999}),
        (_viewer(PHARMACIST), {"requested_prescription_version": 99}),
        (_viewer(PHARMACIST), {"allowed_origins": {777}}),
    ]:
        r_rich = diff_view.project_order_response(order, rx, viewer=viewer, evidence=rich_ev, **kw)
        r_empty = diff_view.project_order_response(order, rx, viewer=viewer, evidence={}, **kw)
        assert r_rich == expected_general and r_empty == expected_general and "pharmacist_diff" not in r_rich

    # 未認証・患者違い・同一患者の別指図: 完全に None（有無・件数・理由非漏洩）
    for viewer, kw in [
        (None, {}), (_viewer(PHARMACIST, auth_method="token"), {}),
        (_viewer(PHARMACIST, allowed_patients=(20,)), {}),
        (_viewer(PHARMACIST), {"requested_patient_id": 20}),
        (_viewer(PHARMACIST), {"requested_order_id": 201}),
    ]:
        assert diff_view.project_order_response(order, rx, viewer=viewer, evidence=rich_ev, **kw) is None
        assert diff_view.build_pharmacist_diff_view(order, rx, viewer=viewer, evidence=rich_ev, **kw) is None

    ok = diff_view.project_order_response(order, rx, viewer=_viewer(PHARMACIST), evidence=rich_ev, allowed_origins={501})
    assert ok is not None and ok["pharmacist_diff"]["review_status"] == "partial_unavailable"
    try:
        diff_view.project_general_order({"order_id": True})
    except InvalidFields:
        pass
    else:
        raise AssertionError("expected InvalidFields")
