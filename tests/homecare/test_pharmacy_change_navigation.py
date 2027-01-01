"""合成処方で変更理由と要入力の移動計画を検証する。"""

from copy import deepcopy

import pharmacy_change_grouping as cg
import pharmacy_change_navigation as nav
import pharmacy_entry_summary as es
import pharmacy_zero_dispense_followups as zdf

QR, PREV, OPT = nav.PANELS

def _ctx(*keys):
    lines = [dict(row_key=k, line_id=f"ln-{i}", drug_name="同名の合成薬") for i, k in enumerate(keys, 1)]
    return dict(patient_id=101, prescription_id=500, version=1, lines=lines)

def _plan(ctx, keys, required=()):
    reason = dict(panel=PREV, reason_key="pack", label="別包", targets=[dict(row_key=k) for k in keys])
    return nav.build_navigation_plan(ctx, open_panel=PREV, reasons=[reason],
                                     required_inputs=[dict(row_key=k) for k in required])

def test_round_trip():
    ctx = _ctx(*range(1, 13))
    ctx["lines"][1].update(page=2, filtered_out=True, view_axis="timing", editing=True)
    ctx.update(dirty=False, confirmed=[], resolved=[], payload={"days": 3})
    before = deepcopy(ctx)
    view = dict(page=1, view_axis="rx", filter_state={"changed": True}, scroll_top=120, focus_target={"row_key": 5})
    refs = [dict(row_key=i, timings=["夕", "朝"] if i == 3 else ["夕"]) for i in range(12, 0, -1)]
    plan = nav.build_navigation_plan(ctx, open_panel=PREV, reasons=[dict(panel=PREV, reason_key="別包", targets=refs)])
    state, first = nav.open_comparison_panel(nav.create_navigation_state(ctx, origin_view=view), plan, PREV)
    assert first["announcement"] == "別包 1/13" and first["show_prev_next"]
    state, second = nav.step_comparison(state, plan)
    assert second["preserve_editing"] and second["target"]["row_key"] == 2
    assert second["temp_expansion"] == dict(active=True, expand_filter=True, target_page=2, expand_axis="timing")
    state, back = nav.step_comparison(state, plan, "prev")
    assert back["target"]["row_key"] == 1 and not back["temp_expansion"]["active"]
    seen = []
    for _ in range(13):
        state, move = nav.step_comparison(state, plan)
        assert not any(move["mutations"].values())
        seen.append(move["target"]["target_id"])
    assert seen[1:3] == ["line:3:morning", "line:3:evening"] and len(set(seen)) == 13
    state, restore = nav.return_to_origin(state, ctx)
    assert view.items() <= restore["restore_view"].items() and state["origin_snapshot"] is None
    assert ctx == before and not _plan(ctx, [])["has_persistent_controls"]
    single = _plan(ctx, [1])
    state, only = nav.open_comparison_panel(state, single, PREV, reason_key="pack")
    assert not only["show_prev_next"] and not nav.step_comparison(state, single)[1]["focus_changed"]

def test_access():
    ctx = _ctx("A")
    for denied in (dict(authorized=False), dict(patient_id=202), dict(version=True), dict(permitted=False),
                   dict(prescription_id=501, version=None), dict(prescription_id=None, version=2)):
        item = dict(after_ref=dict(denied, position=1), differences={"input_required": True})
        groups = dict(groups=[dict(group_key="g", current_edition=_change(1)["current_edition"], items=[item])])
        plan = nav.build_navigation_plan(ctx, open_panel=PREV, grouped_changes=groups)
        assert not plan["active_reasons"] and not plan["required_targets"]
    denied = _plan(dict(ctx, authorized=False), "A", "A")
    assert not denied["active_reasons"] and not denied["required_targets"]

def test_removed_and_recounted():
    ctx = _ctx("A", "B")
    plan = _plan(ctx, "AB", "BA")
    initial = nav.create_navigation_state(ctx, origin_view={"focus_target": {"position": 1}})
    compare, _ = nav.open_comparison_panel(initial, plan, PREV)
    required, _ = nav.step_required(compare, plan)
    assert not nav.reconcile_navigation(required, plan, redraw_only=True)[1]["focus_changed"]
    remaining = _plan(_ctx("B"), "AB", "AB")
    for state, move in (nav.open_comparison_panel(compare, remaining, PREV), nav.step_comparison(compare, remaining),
                        nav.step_required(required, remaining), nav.reconcile_navigation(compare, remaining),
                        nav.return_to_origin(compare, _ctx("B"))):
        assert move["focus_target"] == "summary" and state["compare_cursor"] is None
    required, _ = nav.step_required(required, plan, "prev")
    assert required["required_cursor"]["target_id"] == "line:B:*"
    for fn in (nav.reconcile_navigation, nav.step_required):
        state, move = fn(required, _plan(ctx, "AB", "A"))
        assert move["focus_target"] == "summary" and state["required_cursor"] is None
        assert state["compare_cursor"] == compare["compare_cursor"]
    kept, move = nav.reconcile_navigation(required, remaining)
    assert not move["focus_changed"] and kept["compare_cursor"] is None and not kept["panel_cursors"]
    assert move["target"]["row_key"] == "B"
    for change in (dict(version=2), dict(patient_id=202), dict(authorized=False)):
        state, move = nav.reconcile_navigation(required, _plan(dict(ctx, **change), "AB"))
        assert move["focus_target"] == "summary" and not state["panel_cursors"] and not state["origin_snapshot"]

def test_escape():
    ui = dict(ime_composing=True, candidate_open=True, modal_open=True, detail_open=True)
    for key, action in zip(list(ui), ("commit_ime", "close_candidate", "close_modal", "close_detail")):
        assert nav.resolve_escape(ui) == dict(action=action, handled=True, discard_draft=False)
        del ui[key]
    assert not nav.resolve_escape(ui)["handled"]

def _rx(pid, issued, code, name):
    return dict(prescription_id=pid, version=1, patient_id=101, authorized=True, voided_at=None, issued_on=issued,
                source_key=1, institution="合成院", department="内科", original_read=True,
                lines=[dict(code_system="yj", drug_code=code, drug_name=name)])

def _change(n):
    before = dict(prescription_id=499, version=1, line_id=f"ln-{n}", position=n)
    return dict(patient_id=101, source_key=1, department="内科", base_edition=dict(prescription_id=499, version=1),
                current_edition=dict(prescription_id=500, version=1), instruction_id="i1", origin_kind="inquiry",
                instruction_version=1, change_kind="timing", starts_on="2027-01-10", ends_on="2027-01-23",
                timings=["evening"], drug_code=f"1111001F000{n}", drug_name=f"合成薬{n}",
                before_ref=before, after_ref=dict(before, prescription_id=500),
                differences=dict(timing=dict(before=["morning"], after=["evening"])))

def test_stored_positions_and_fields():
    ctx = _ctx("A", "B")
    ctx["lines"][0]["position"], ctx["lines"][1]["position"] = 2, 3
    change = dict(_change(2), input_required=["days", "dose"])
    change["after_ref"].update(line_id=None, stored_position=3)
    missing = [dict(position=2, field=f, timings=["evening"]) for f in change["input_required"]]
    summary = es.summarize_entry(ctx, missing_inputs=missing)
    for ref, entry in ((change["after_ref"], None), (change["after_ref"], summary), (dict(line_id="ln-2"), None)):
        grouped = cg.group_change_records(101, [dict(change, after_ref=ref)])
        plan = nav.build_navigation_plan(ctx, grouped_changes=grouped, entry_summary=entry)
        assert [t["row_key"] for r in plan["reasons"].values() for t in r["targets"]] == ["B"]
        assert [t["target_id"] for t in plan["required_targets"]] == ["line:B:evening:days", "line:B:evening:dose"]
    change["after_ref"]["stored_position"] = 2
    plan = nav.build_navigation_plan(ctx, open_panel=PREV, grouped_changes=cg.group_change_records(101, [change]))
    assert not plan["active_reasons"] and not plan["required_targets"]

def test_contracts():
    ctx = _ctx("rk-1", "rk-2", "rk-3")
    grouped = cg.group_change_records(101, [_change(1), _change(2)])
    missing = [dict(position=3, field=f, timings=["morning"]) for f in ("days", "dose")]
    summary = es.summarize_entry(ctx, missing_inputs=missing[:1])
    rx = [_rx(498, "2026-12-01", "9999001F0001", "非交付F"), _rx(499, "2026-12-15", "1111001F0001", "合成薬1"),
          _rx(500, "2027-01-10", "1111001F0001", "合成薬1")]
    adjustment = dict(adjustment_id=1, version=1, patient_id=101, authorized=True, cancelled_at=None,
                      category="residual", outcome="not_dispensed", scope="linked", role="continue",
                      prescription_id=499, prescription_version=1, source_prescription_id=498,
                      source_prescription_version=1, source_position=1)
    zdf_out = zdf.evaluate(101, 500, prescriptions=rx, adjustments=[adjustment], decisions=[], confirmations=[])
    reasons = [dict(panel=QR, reason_key="qr1", label="QR原本差", targets=[dict(row_key=k) for k in ("rk-1", "rk-3")]),
               dict(panel=OPT, reason_key="opt1", label="任意比較", targets=[dict(row_key=k) for k in ("rk-2", "rk-3")])]
    plan = nav.build_navigation_plan(ctx, open_panel=QR, grouped_changes=grouped, entry_summary=summary,
                                     zero_dispense=zdf_out, reasons=reasons)
    assert len(plan["required_targets"]) == 1 and len(plan["active_reasons"]) == 1
    assert next(r for k, r in plan["reasons"].items() if k.startswith("previous_diff:inst:"))["count"] == 2
    state, move = nav.open_comparison_panel(nav.create_navigation_state(ctx), plan, PREV)
    assert move["announcement"] == "服用時点の変更 1/2"
    state, _ = nav.open_comparison_panel(state, plan, QR)
    state, _ = nav.step_comparison(state, plan)
    state, _ = nav.open_comparison_panel(state, plan, PREV, reason_key="previous_diff:zero_dispense")
    state, f8 = nav.step_required(state, plan)
    assert f8["announcement"] == "要入力 1/1"
    state, _ = nav.open_comparison_panel(state, plan, OPT)
    state, _ = nav.step_required(state, plan, "prev")
    state, detail = nav.open_comparison_panel(state, plan, PREV)
    assert detail["target"]["explain_ref"]["source_prescription_id"] == 498
    state, qr = nav.open_comparison_panel(state, plan, QR)
    assert qr["target"]["row_key"] == "rk-3" and state["required_cursor"]["target_id"] == "line:rk-3:morning:days"
    both = nav.build_navigation_plan(ctx, reasons=reasons, entry_summary=es.summarize_entry(ctx, missing_inputs=missing))
    second, dose = nav.step_required(state, both)
    first, days = nav.step_required(second, both, "prev")
    assert [m["target"]["field"] for m in (days, dose)] == ["days", "dose"]
    assert first["compare_cursor"] == second["compare_cursor"] == state["compare_cursor"]
    assert nav.step_required(second, plan)[1]["focus_target"] == "summary"
