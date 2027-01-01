"""#1818 登録済み調剤指図の3版状態・薬剤師向け確認差分・一般応答非漏洩投影の合成単体試験。"""
from __future__ import annotations

import copy

from homecare_records import InvalidFields
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view
from pharmacy_staff import PHARMACIST


def _rx(version=1, *, patient_id=10, prescription_id=100, dose="1錠", note="", voided_at=None, superseded_by=None, source_id=501):
    return {"prescription_id": prescription_id, "patient_id": patient_id, "version": version, "issued_on": "2026-12-29", "prescription_kind": "regular",
            "institution": "合成クリニック", "department": "内科", "prescriber": "合成医師", "note": note, "lines": [{"drug_name": "合成薬A", "dose": dose, "days": 14, "rp_no": 1}],
            "prep_groups": [], "mixes": [], "voided_at": voided_at, "superseded_by": superseded_by, "source_id": source_id}


def _order(*, order_id=200, version=2, patient_id=10, prescription_id=100, step="packaging", status="open", content_version=None, content_digest=None, blocked_reasons=None, changed=False, **extra):
    return {"order_id": order_id, "patient_id": patient_id, "prescription_id": prescription_id, "episode_id": None, "kind": "regular", "priority": "normal", "due_on": None,
            "step": step, "status": status, "version": version, "created_by": 2, "created_at": 1700000000.0, "updated_at": 1700000100.0, "content_version": content_version,
            "content_digest": content_digest, "current_version": 1, "current_digest": None, "changed": changed, "stale": False, "blocked_reasons": blocked_reasons or [],
            "required_detail_sections": ["instruction"], "ready": False, "started": False, "assignee": None, "voided": False, **extra}


def _viewer(role=PHARMACIST, *, auth_method="session", staff_id=1, allowed_patients=(10,), **extra):
    return {"auth_method": auth_method, "staff_id": staff_id, "active": True, "qualifications": [role] if role else [], "allowed_patient_ids": set(allowed_patients), **extra}


def test_three_version_states_and_anomalies_never_synthesize_old_instructions():
    rx_v1, rx_v2_same, rx_v2_diff = _rx(1, dose="1錠"), _rx(2, dose="1錠", note="メモ変更"), _rx(2, dose="2錠")
    d1 = dispensing.content_digest(rx_v1)
    assert dispensing.content_digest(rx_v2_same) == d1 and dispensing.content_digest(rx_v2_diff) != d1
    st1 = diff_view.evaluate_version_state(_order(), rx_v2_diff, registered_prescription=rx_v1)
    assert (st1["versions"]["work_started"]["lock_status"], st1["transition_mode"], st1["follow_current"],
            st1["changed"], st1["rework_required"], st1["current_reference"]["prescription_version"]) == (
        "unfixed_at_registration", "pre_start_follow_current", True, False, False, 2)
    locked = _order(content_version=1, content_digest=d1)
    st2 = diff_view.evaluate_version_state(locked, rx_v2_diff, registered_prescription=rx_v1)
    assert (st2["transition_mode"], st2["changed"], st2["rework_required"], st2["action_required"]) == (
        "post_start_substantive_change", True, True, "remand_or_restart")
    st3 = diff_view.evaluate_version_state(locked, rx_v2_same, registered_prescription=rx_v1)
    assert (st3["transition_mode"], st3["changed"], st3["rework_required"]) == ("content_unchanged_version_bump", False, False)
    rx_paper = {**rx_v2_same, "paper_origin": {"work_digest": "a" * 64}}
    d_paper = dispensing.content_digest(rx_paper)
    assert d_paper != d1
    st_leg = diff_view.evaluate_version_state(_order(content_version=1, content_digest=d1, current_digest=d_paper, changed=False), rx_paper, registered_prescription=rx_v1)
    assert (st_leg["transition_mode"], st_leg["changed"], st_leg["rework_required"]) == ("content_unchanged_version_bump", False, False)
    st_stale_cd = diff_view.evaluate_version_state(_order(content_version=1, content_digest=d1, current_digest="b" * 64, changed=False), rx_paper, registered_prescription=rx_v1)
    assert (st_stale_cd["transition_mode"], st_stale_cd["changed"], st_stale_cd["rework_required"]) == ("post_start_substantive_change", True, True)
    for ord_c, rx_c, kw, flag in [(_order(status=" cancelled "), rx_v1, {}, "order_cancelled"),
                                  (locked, _rx(2, voided_at="2026-12-29T12:00"), {}, "prescription_voided"),
                                  (locked, _rx(2, superseded_by=101), {}, "prescription_superseded"),
                                  (locked, rx_v2_same, {"expected_order_version": 1}, "stale_order_version"),
                                  (locked, rx_v2_same, {"expected_prescription_version": 3}, "stale_prescription_version"),
                                  (locked, None, {}, "unavailable"),
                                  (locked, {**rx_v1, "paper_origin": "bad"}, {}, "unavailable"),
                                  (locked, {**rx_v1, "lines": {1, 2}}, {}, "unavailable")]:
        ev_c = {"targets": [{"target_key": "line:1", "patient_id": 10, "prescription_version": rx_c["version"] if isinstance(rx_c, dict) else 1,
                             "effective_instruction": "旧指示", "packaging_origin": "一包化", "date_origin": "前回継続"}]}
        view = diff_view.build_pharmacist_diff_view(ord_c, rx_c, viewer=_viewer(), evidence=ev_c, **kw)
        assert view is not None and flag in view["status_flags"] and view["synthesize_old_instructions"] is False
        assert len(view["targets"]) == 1 and view["targets"][0]["effective_instruction"] is None


def test_inquiries_dedup_unofficial_exclusion_and_unconfirmed_separation():
    rx, order = _rx(1), _order(blocked_reasons=[{"reason": "unconfirmed_instruction"}])
    evidence = {
        "residual_uses": [
            {"use_id": 11, "patient_id": 10, "prescription_id": 100, "item_key": "drugA", "line_no": 1, "inquiry_id": 501, "cancelled_at": None, "removed": 0},
            {"use_id": 12, "patient_id": 10, "prescription_id": 100, "item_key": "drugB", "line_no": 2, "inquiry_id": 502, "cancelled_at": "2026-12-29T10:00", "removed": 0},
            {"use_id": 13, "patient_id": 10, "prescription_id": 100, "item_key": None, "line_no": None, "inquiry_id": 507, "cancelled_at": None, "removed": None},
        ],
        "inquiries": [
            {"inquiry_id": 501, "patient_id": 10, "prescription_id": 100, "status": "sent", "target_key": "drugA"},
            {"inquiry_id": 502, "patient_id": 10, "prescription_id": 100, "status": "sent", "answered_at": "2026-12-29T10:30", "target_key": "drugB"},
            {"inquiry_id": 503, "patient_id": 10, "prescription_id": 100, "status": "sent", "target_key": "drugC"},
            {"inquiry_id": 504, "patient_id": 10, "prescription_id": 100, "status": "partial", "target_key": "drugC"},
            {"inquiry_id": 505, "patient_id": 10, "prescription_id": 100, "status": "withdrawn", "target_key": "drugC"},
            {"inquiry_id": 506, "patient_id": 10, "prescription_id": 100, "status": "draft", "target_key": "drugC"},
            {"inquiry_id": 507, "patient_id": 10, "prescription_id": 100, "status": "sent", "target_key": None},
            {"inquiry_id": 508, "patient_id": 10, "prescription_id": 100, "status": ["sent"], "target_key": "drugC"},
        ],
        "targets": [{
            "target_key": "drugA", "patient_id": 10, "prescription_id": 100, "prescription_version": 1, "line_no": 1,
            "effective_instruction": {"text": "朝1錠", "clerk_draft": "下書き", "qr_body": "QR生本文", "memo": "メモ", "old_approval": "旧承認"},
            "packaging_origin": {"detail": {"source_kind": "clerk_draft", "text": "下書き由来"}},
            "date_origin": {"detail": {"qr_body": "QR生本文"}}, "non_dispensed": False, "old_pack_scope": {"packs": 3},
            "recheck_points": ["残薬使用取消を再確認"],
            "allowed_references": [{"patient_id": 10, "prescription_id": 100, "source_id": 501, "kind": "official"},
                                   {"patient_id": 99, "prescription_id": 999, "kind": "foreign"}],
        }, {"target_key": None, "patient_id": 10, "prescription_id": 100, "prescription_version": 1, "line_no": None, "allowed_references": 123}],
        "late_evidence": True,
    }
    snap = copy.deepcopy((order, rx, evidence))
    r1 = diff_view.build_pharmacist_diff_view(order, rx, viewer=_viewer(), evidence=evidence)
    r2 = diff_view.build_pharmacist_diff_view(order, rx, viewer=_viewer(), evidence=evidence)
    assert r1 == r2 and (order, rx, evidence) == snap and r1["deduplicated_inquiry_ids"] == [501]
    assert (r1["residual_uses"][0]["status_kind"], r1["residual_uses"][0]["unresolved"], r1["residual_uses"][0]["needs_recheck"]) == ("unanswered", True, True)
    assert {r["inquiry_id"]: r["status_kind"] for r in r1["inquiries"]} == {
        502: "answered_pending_decision", 503: "unanswered", 504: "partially_reflected", 505: "withdrawn", 507: "unanswered"}
    tgt, none_tgt = r1["targets"][0], r1["targets"][1]
    assert (tgt["basis_state"], tgt["packaging_origin"], tgt["date_origin"], tgt["effective_instruction"]) == (
        diff_view.BASIS_UNRECORDED, diff_view.BASIS_UNRECORDED, diff_view.BASIS_UNRECORDED, {"text": "朝1錠"})
    assert none_tgt["residual_links"] == [] and none_tgt["unresolved_inquiries"] == [] and none_tgt["allowed_references"] == []
    assert {"residual_use:13", "inquiry_status:508", "target_refs:None"} <= set(r1["unavailable_sources"])
    for inq_row, kind, unres, rev in [({"status": "sent"}, "unanswered", True, "review_required"),
                                      ({"status": "sent", "answered_at": "2026-12-29T10:30"}, "answered_pending_decision", True, "review_required"),
                                      ({"status": "partial"}, "partially_reflected", True, "review_required"),
                                      ({"status": "reflected"}, "resolved", False, "no_review_needed")]:
        dv = diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={
            "residual_uses": [{"use_id": 11, "patient_id": 10, "prescription_id": 100, "item_key": "drugA", "line_no": 1, "inquiry_id": 501, "cancelled_at": None, "removed": 0}],
            "inquiries": [{"inquiry_id": 501, "patient_id": 10, "prescription_id": 100, "target_key": "drugA", **inq_row}]})
        assert dv["inquiries"] == [] and dv["deduplicated_inquiry_ids"] == [501] and dv["review_status"] == rev
        assert (dv["residual_uses"][0]["status_kind"], dv["residual_uses"][0]["unresolved"], dv["residual_uses"][0]["needs_recheck"]) == (kind, unres, unres)
    no_ver = diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={
        "targets": [{"target_key": "drugA", "patient_id": 10, "prescription_id": 100, "effective_instruction": "朝1錠", "packaging_origin": "一包化", "date_origin": "前回継続"},
                    {"target_key": "no_pid", "prescription_id": 100, "prescription_version": 1, "effective_instruction": "漏洩"}],
        "inquiries": [{"inquiry_id": 601, "prescription_id": 100, "status": "sent"}],
        "residual_uses": [{"use_id": 99, "prescription_id": 100, "removed": 0}]})
    assert len(no_ver["targets"]) == 1 and no_ver["inquiries"] == [] and no_ver["residual_uses"] == [] and no_ver["review_status"] == "review_required"
    assert (no_ver["targets"][0]["effective_instruction"], no_ver["targets"][0]["basis_state"]) == (None, diff_view.BASIS_UNRECORDED)
    omitted = diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer())
    assert omitted["review_status"] == "partial_unavailable" and "evidence" in omitted["unavailable_sources"]
    assert (diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={})["review_status"],
            diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={"unavailable_sources": ["old_pack"]})["review_status"]) == ("no_review_needed", "partial_unavailable")
    assert diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={"targets": [None, "x"]})["targets"] == []
    for bad_inqs in ([], [{"inquiry_id": 501, "prescription_id": 100, "status": "sent"}], [{"inquiry_id": 501, "patient_id": 10, "prescription_id": 100, "status": "draft"}]):
        mv = diff_view.build_pharmacist_diff_view(_order(), rx, viewer=_viewer(), evidence={"residual_uses": [{"use_id": 11, "patient_id": 10, "prescription_id": 100, "inquiry_id": 501, "removed": 0}], "inquiries": bad_inqs})
        assert mv["review_status"] == "partial_unavailable" and "inquiry:501" in mv["unavailable_sources"] and mv["residual_uses"][0]["needs_recheck"] is True


def test_authorization_boundary_and_general_non_leakage():
    rx1, order1 = _rx(1, patient_id=1, prescription_id=1, source_id=1), _order(order_id=1, patient_id=1, prescription_id=1, has_pharmacist_diff=True, clerk_draft="漏洩禁止")
    rich_ev = {"inquiries": [{"inquiry_id": 601, "patient_id": 1, "prescription_id": 1, "status": "sent"}], "unavailable_sources": ["remote"]}
    expected = diff_view.project_general_order(order1)
    assert not ({"pharmacist_diff", "has_pharmacist_diff", "clerk_draft"} & expected.keys())
    for viewer, kw in [(_viewer("core.clerk", allowed_patients=(1,)), {}), (_viewer(PHARMACIST, allowed_patients=(1,), permission_changed=1), {}),
                       (_viewer(PHARMACIST, allowed_patients=(1,), revoked_qualifications=False), {}), (_viewer(PHARMACIST, allowed_patients=(1,), qualifications=[{}]), {}),
                       (_viewer(PHARMACIST, allowed_patients=(1,), allowed_origins={999}), {"allowed_origins": {1}}),
                       (_viewer(PHARMACIST, allowed_patients=(1,)), {"requested_prescription_id": True}),
                       (_viewer(PHARMACIST, allowed_patients=(1,)), {"requested_prescription_version": 99}),
                       (_viewer(PHARMACIST, allowed_patients=(1,)), {"allowed_origins": {True}}), (_viewer(PHARMACIST, allowed_patients=(1,), allowed_origins=[{}]), {})]:
        assert diff_view.project_order_response(order1, rx1, viewer=viewer, evidence=rich_ev, **kw) == expected
        assert diff_view.project_order_response(order1, rx1, viewer=viewer, evidence={}, **kw) == expected
    for viewer, kw in [(None, {}), (_viewer(PHARMACIST, auth_method="token", allowed_patients=(1,)), {}), (_viewer(PHARMACIST, allowed_patients=(2,)), {}),
                       (_viewer(PHARMACIST, allowed_patients=(True,)), {}), (_viewer(PHARMACIST, allowed_patients=(1,)), {"requested_patient_id": 2}),
                       (_viewer(PHARMACIST, allowed_patients=(1,)), {"requested_patient_id": True}), (_viewer(PHARMACIST, allowed_patients=(1,)), {"requested_order_id": 999}),
                       (_viewer(PHARMACIST, allowed_patients=(1,)), {"requested_order_id": True})]:
        assert diff_view.project_order_response(order1, rx1, viewer=viewer, evidence=rich_ev, **kw) is None
        assert diff_view.build_pharmacist_diff_view(order1, rx1, viewer=viewer, evidence=rich_ev, **kw) is None
    assert diff_view.build_pharmacist_diff_view(order1, {**rx1, "source_id": [1]}, viewer=_viewer(PHARMACIST, allowed_patients=(1,)), allowed_origins={1}) is None
    ok = diff_view.project_order_response(order1, rx1, viewer=_viewer(PHARMACIST, allowed_patients=(1,), allowed_origins={1}), evidence=rich_ev, allowed_origins={1})
    assert ok is not None and ok["pharmacist_diff"]["review_status"] == "partial_unavailable"
    try:
        diff_view.project_general_order({"order_id": True})
    except InvalidFields:
        pass
    else:
        raise AssertionError("expected InvalidFields")


def test_restricted_origin_does_not_disclose_packet_stock_or_non_delivery_evidence():
    target = dict(target_key="line:1", patient_id=10, prescription_id=100, prescription_version=1,
                  non_dispensed=True, recheck_points=["zero_delivery", "packaging_source_unavailable"],
                  old_pack_scope={"slots": [{"evidence": {"state": "confirmed", "linked_stock": [{"item_key": 123}]}}]})
    evidence = {"targets": [target]}
    limited, = diff_view.build_pharmacist_diff_view(
        _order(), _rx(), viewer=_viewer(allowed_origins={501}), evidence=evidence)["targets"]
    assert limited["old_pack_scope"]["slots"][0]["evidence"] == {"state": "confirmed"}
    assert limited["recheck_points"] == ["packaging_source_unavailable"] and not limited["non_dispensed"]
    full, = diff_view.build_pharmacist_diff_view(_order(), _rx(), viewer=_viewer(), evidence=evidence)["targets"]
    assert full["old_pack_scope"] == target["old_pack_scope"] and full["non_dispensed"]
