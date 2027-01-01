"""処方の変更理由と要入力欄を独立にたどる。画面操作や処方の更新は行わない。"""

from copy import deepcopy
import math

from mcs_util import positive
from pharmacy_entry_summary import _SLOT_RANK, _chk, _timings

PANELS = ("origin_diff", "previous_diff", "optional_candidate")
_SCOPE = ("patient_id", "prescription_id", "version")
_SOURCE = ("source_prescription_id", "source_prescription_version", "source_position")
_LABELS = dict(別包="別包", timing="服用時点の変更", dose="用量の変更", date="期間の変更", period="期間の変更", days="日数の変更")
_IDLE = dict(active=False, expand_filter=False, target_page=None, expand_axis=None)

def _id(value):
    return positive(value) or (isinstance(value, str) and bool(value.strip()))

def _allowed(scope, obj):
    return (isinstance(obj, dict) and obj.get("void_kind") != "wrong_patient"
            and obj.get("scope") not in ("forbidden", "unauthorized", "denied")
            and obj.get("authorized", True) is True and obj.get("permitted", True) is True
            and all(type(obj[k]) is type(scope[k]) and obj[k] == scope[k] for k in _SCOPE if k in obj))

def _context(context):
    _chk(isinstance(context, dict) and _id(context.get("patient_id")) and _id(context.get("prescription_id"))
         and positive(context.get("version")) and isinstance(context.get("lines"), (list, tuple)), "context")
    scope = {k: context[k] for k in _SCOPE}
    indexes = {k: {} for k in ("row_key", "line_id", "position", "order")}
    _chk(positive(context.get("current_page", 1)), "current_page")
    keys = set()
    for i, raw in enumerate(context["lines"], 1):
        if not _allowed(scope, context) or not _allowed(scope, raw):
            continue
        key = raw.get("row_key")
        _chk(_id(key) and str(key) not in keys and positive(raw.get("page", 1)), "lines")
        keys.add(str(key))
        row = {k: raw.get(k) for k in ("row_key", "rp_no", "drug_key", "drug_name", "view_axis")}
        row.update(order=i, position=raw.get("position", i), page=raw.get("page", 1), editing=raw.get("editing", False),
                   visible=raw.get("visible", True), filtered_out=raw.get("filtered_out", False))
        _chk(positive(row["position"]), "lines")
        for k, index in indexes.items():
            value = raw.get(k) if k == "line_id" else row[k]
            if value is not None:
                _chk(_id(value) and value not in index, "lines")
                index[value] = row
    return dict(scope, authorized=_allowed(scope, context), current_page=context.get("current_page", 1),
                view_axis=context.get("view_axis"), indexes=indexes)

def _match(ctx, ref, *, comparison=False):
    if not _allowed(ctx, ref):
        return
    row = None
    for key in ("row_key", "line_id", "position", "stored_position"):
        if (value := ref.get(key)) is None:
            continue
        index = "order" if comparison and key == "position" else key.removeprefix("stored_")
        found = ctx["indexes"][index].get(value) if _id(value) else None
        if not found or (row and found is not row):
            return
        row = found
    return row

def _zero_ref(item):
    return {k: item.get(k) for k in (*_SOURCE, "revision")}


def zero_dispense_destinations(zero, previous_only):
    """照合済みの編集案を元行ごとに数える。今回の行番号や仮の処方版は付けない。"""
    ready = zero["status"] == "ok"
    targets = [_zero_ref(item) for item in zero["candidates"]] if ready else []
    keys = {(str(r["source_prescription_id"]), r["source_prescription_version"], r["source_position"])
            for r in targets}
    prior = previous_only or {}
    separate = None
    if ready and prior.get("total_count") is not None:
        separate = sum((str(src["prescription_id"]), src["version"], src["position"]) not in keys
                       for src in (item["source"] for item in prior["items"]))
    return dict(status=zero["status"], revision=zero.get("revision"), targets=targets,
                count=len(targets) if ready else None, held_count=len(zero["unresolved"]) if ready else None,
                previous_only_count=separate)


def _targets(ctx, item, group=None):
    if not _allowed(ctx, item):
        return
    if "source_prescription_id" in item and "after_ref" not in item:
        source = tuple(item.get(k) for k in _SOURCE)
        if not all(map(positive, source)):
            return
        base = dict(target_kind="zero_dispense", row_key=None, drug_key=item.get("drug_key"),
                    drug_name=item.get("drug_name"), explain_ref=_zero_ref(item))
        prefix = "zero_dispense:" + ":".join(map(str, source))
    else:
        ref, edition = item.get("after_ref", item), group and group.get("current_edition")
        if isinstance(ref, dict) and "after_ref" in item and edition and all(k in edition for k in _SCOPE[1:]):
            ref = dict(ref, **{k: edition[k] for k in _SCOPE[1:] if ref.get(k) is None})
        if not (row := _match(ctx, ref, comparison="after_ref" in item)):
            return
        bases = set(item.get("basis_kinds", ())) - {"missing_required"}
        fields = bases if len(bases) == 1 else bases & {"days", "dose"}
        field = item.get("field") or (fields.pop() if len(fields) == 1 else None)
        base = dict(row, target_kind="line", field=field)
        prefix = f"line:{row['row_key']}"
    slots = item.get("timings") or item.get("timing") or (group and group.get("timings"))
    for timing in _timings(slots) or (None,):
        yield dict(base, timing=timing, target_id=f"{prefix}:{timing or '*'}")

def _required(target, need):
    if target["target_kind"] != "line" or not need:
        return
    fields = need.get("fields") if isinstance(need, dict) else None
    if not fields and not target["field"]:
        yield target
    elif isinstance(fields := fields or [target["field"]], (list, tuple)):
        for field in fields:
            if isinstance(field, str) and (name := field.strip()):
                yield dict(target, field=name, target_id=f"{target['target_id']}:{name}")

def _ordered(items):
    def order(t):
        source = t.get("explain_ref", {})
        return (t.get("order", math.inf), *(source.get(k) for k in _SOURCE),
                _SLOT_RANK.get(t["timing"], 99), t["target_id"])
    return sorted({t["target_id"]: t for t in items}.values(), key=order)

def comparison_destinations(references):
    """#1805 が同じ比較で照合した今回行を処方順・時点順に返す。未保存の処方に版や行IDは作らない。"""
    reasons = {}
    for ref in references:
        key = ref["group_key"]
        if not key or ref["match_status"] != "current_line" or ref["unit_kind"] == "uncomparable":
            continue
        number, position = ref["current_comparison_position"], ref["current_position"]
        if not positive(number) or not positive(position):
            continue
        targets = reasons.setdefault(key, {})
        for slot in _timings(ref["timings"]) or [None]:
            ids = targets.setdefault((number, position, slot), [])
            if ref["reference_id"] not in ids:
                ids.append(ref["reference_id"])

    def order(item):
        number, _, slot = item
        return number, _SLOT_RANK.get(slot, 99), slot or ""

    result = []
    for key, targets in reasons.items():
        ordered = [{"current_comparison_position": n, "current_position": pos,
                    "timing": slot, "reference_ids": targets[n, pos, slot]}
                   for n, pos, slot in sorted(targets, key=order)]
        result.append({"group_key": key, "targets": ordered})
    return {"reasons": result}


def _groups(ctx, grouped, zero):
    for result in ([grouped] if isinstance(grouped, dict) else grouped or ()):
        if not _allowed(ctx, result) or result.get("status") not in (None, "ok", "ready", "partial", "no_change"):
            continue
        panel = result.get("panel", "previous_diff")
        for group in result.get("groups", ()):
            if _allowed(ctx, group) and _allowed(ctx, group.get("current_edition", {})):
                key = group.get("group_key") or group["change_kind"]
                yield dict(group, panel=panel, reason_key=f"{panel}:{key}", targets=group["items"])
    rx = ctx["prescription_id"]
    if (not _allowed(ctx, zero) or zero.get("status") not in (None, "ok")
            or not _id(current := zero.get("current_id", rx)) or current != rx):
        return
    if "issue_versions" in zero and not any(_id(p) and p == rx and positive(v) and v == ctx["version"]
                                            for p, v in zero["issue_versions"]):
        return
    panel = zero.get("panel", "previous_diff")
    yield dict(panel=panel, reason_key=f"{panel}:zero_dispense", label="今回にない薬", targets=zero["candidates"])

def build_navigation_plan(context, *, open_panel=None, grouped_changes=None, entry_summary=None,
                          zero_dispense=None, reasons=None, required_inputs=None):
    """比較の種類別に対象をまとめ、要入力だけを別に集める。"""
    ctx = _context(context)
    _chk(open_panel is None or open_panel in PANELS, "open_panel")
    groups, required = {}, []
    if ctx["authorized"]:
        inputs = list(required_inputs or ())
        if _allowed(ctx, entry_summary):
            _chk(type(entry_summary.get("disabled", False)) is bool, "entry_summary")
            if not entry_summary.get("disabled"):
                inputs.extend(entry_summary.get("references", {}).get("missing_inputs", ()))
        required.extend(t for ref in inputs for line in _targets(ctx, ref) for t in _required(line, ref))
        for group in (*_groups(ctx, grouped_changes, zero_dispense), *(reasons or ())):
            if not _allowed(ctx, group) or not _allowed(ctx, group.get("current_edition", {})):
                continue
            key, panel = group["reason_key"], group["panel"]
            label = group.get("label") or _LABELS.get(group.get("change_kind", key), "処方の変更")
            reason = groups.setdefault(key, dict(panel=panel, reason_key=key, label=label, targets=[]))
            _chk(panel in PANELS and reason["panel"] == panel, "reasons")
            for item in group["targets"]:
                for target in _targets(ctx, item, group):
                    reason["targets"].append(target)
                    required.extend(_required(target, item.get("differences", {}).get("input_required")))
    for reason in groups.values():
        targets = _ordered(reason["targets"])
        enabled = reason["panel"] == open_panel and bool(targets)
        reason.update(targets=targets, count=len(targets), active=enabled, show_navigation=enabled,
                      show_prev_next=enabled and len(targets) > 1, show_return=enabled)
    active = [r for r in groups.values() if r["active"]]
    return dict(ctx, line_keys=tuple(ctx["indexes"]["row_key"]), open_panel=open_panel, reasons=groups,
                active_reasons=active, has_persistent_controls=bool(active), required_targets=_ordered(required))

def _snapshot(ctx, view):
    _chk(_allowed(ctx, view), "origin_view")
    page, scroll = view.get("page", ctx["current_page"]), view.get("scroll_top", 0)
    _chk(positive(page) and type(scroll) in (int, float) and math.isfinite(scroll) and scroll >= 0, "origin_view")
    focus = deepcopy(view.get("focus_target"))
    if isinstance(focus, dict):
        focus = dict(focus, row_key=row["row_key"]) if (row := _match(ctx, focus)) else None
    return dict({k: ctx[k] for k in _SCOPE}, page=page, scroll_top=scroll, focus_target=focus,
                view_axis=view.get("view_axis", ctx["view_axis"]), filter_state=deepcopy(view.get("filter_state")))

def create_navigation_state(context, *, origin_view=None):
    """比較パネルごとの位置と要入力の位置を別に記憶する。"""
    ctx = _context(context)
    snap = _snapshot(ctx, origin_view) if origin_view is not None and ctx["authorized"] else None
    return dict({k: ctx[k] for k in _SCOPE}, open_panel=None, active_cursor=None, compare_cursor=None,
                panel_cursors={}, required_cursor=None, origin_snapshot=snap, temp_expansion=_IDLE.copy())

def _result(state, action="none", *, move=False, **details):
    mutations = dict(recompare=False, mark_dirty=False, mark_confirmed=False, mark_resolved=False)
    return state, dict(action=action, focus_changed=move, mutations=mutations, **deepcopy(details))

def _fallback(state, reason):
    state.update(active_cursor=None, temp_expansion=_IDLE.copy())
    return _result(state, "fallback_summary", move=True, focus_target="summary", fallback_reason=reason)

def _boundary(state, ctx):
    if not ctx["authorized"]:
        return "unauthorized"
    if state.get("patient_id") != ctx["patient_id"]:
        return "patient_changed"
    if state.get("prescription_id") != ctx["prescription_id"] or not positive(state.get("version")) or not _allowed(ctx, state):
        return "version_updated"

def _find(plan, cursor):
    targets = plan["required_targets"]
    if "panel" in cursor:
        reason = plan["reasons"].get(cursor["reason_key"], {})
        targets = reason["targets"] if reason.get("panel") == cursor["panel"] else ()
    for i, target in enumerate(targets):
        if target["target_id"] == cursor["target_id"]:
            cursor.update(index=i, total=len(targets))
            return target

def reconcile_navigation(state, new_plan, *, redraw_only=False):
    """再集計後も同じ対象を保つ。操作中の対象が消えたときだけ要約に戻す。"""
    _chk(type(redraw_only) is bool, "redraw_only")
    if reason := _boundary(state, new_plan):
        return _fallback(create_navigation_state(dict(new_plan, lines=[])), reason)
    nxt = deepcopy(state)
    current = {}
    for kind in ("compare", "required"):
        key = kind + "_cursor"
        if cursor := nxt[key]:
            if not (target := _find(new_plan, cursor)):
                nxt[key] = None
                if kind == "compare":
                    nxt["panel_cursors"].pop(cursor["panel"], None)
            elif kind == nxt["active_cursor"]:
                current = dict(target=target, position_text=f"{cursor['index'] + 1}/{cursor['total']}")
    if nxt["active_cursor"] and not current:
        return _fallback(nxt, "target_removed")
    return _result(nxt, "keep", **current)

def _focus(state, plan, targets, index, reason=None):
    target = targets[index]
    cursor = dict(index=index, total=len(targets), target_id=target["target_id"])
    if reason:
        cursor.update(panel=reason["panel"], reason_key=reason["reason_key"])
        state["panel_cursors"][reason["panel"]] = cursor
        state.update(compare_cursor=cursor, active_cursor="compare")
    else:
        state.update(required_cursor=cursor, active_cursor="required")
    origin = state["origin_snapshot"] or plan
    page, axis = target.get("page"), target.get("view_axis")
    hidden = target.get("filtered_out", False) or not target.get("visible", True)
    page = None if page == origin.get("page", plan["current_page"]) else page
    axis = None if axis == origin["view_axis"] else axis
    expansion = dict(active=bool(hidden or page or axis), expand_filter=hidden, target_page=page, expand_axis=axis)
    state["temp_expansion"] = expansion
    position = f"{index + 1}/{len(targets)}"
    label = reason["label"] if reason else "要入力"
    return _result(state, "focus_target" if reason else "focus_required", move=True, target=target,
                   position_text=position, announcement=f"{label} {position}", show_prev_next=len(targets) > 1,
                   temp_expansion=expansion, preserve_editing=target.get("editing", False))

def open_comparison_panel(state, plan, panel, *, reason_key=None, origin_view=None):
    """初回は先頭、再開時は記憶した対象に移る。"""
    _chk(panel in PANELS and (reason_key is None or isinstance(reason_key, str)), "panel")
    nxt, result = reconcile_navigation(state, plan)
    if result["action"] != "keep":
        return nxt, result
    nxt["open_panel"] = panel
    prev, index = state["panel_cursors"].get(panel, {}).copy(), 0
    if prev and reason_key in (None, prev["reason_key"]):
        if not _find(plan, prev):
            nxt["panel_cursors"].pop(panel, None)
            return _fallback(nxt, "target_removed")
        reason_key, index = prev["reason_key"], prev["index"]
    for reason in plan["reasons"].values():
        if reason["panel"] == panel and reason["count"] and reason_key in (None, reason["reason_key"]):
            if origin_view is not None and not nxt["origin_snapshot"]:
                nxt["origin_snapshot"] = _snapshot(plan, origin_view)
            return _focus(nxt, plan, reason["targets"], index, reason)
    if nxt["active_cursor"] == "compare":
        nxt.update(compare_cursor=None, active_cursor=None, temp_expansion=_IDLE.copy())
    return _result(nxt)

def _step(state, plan, kind, direction):
    _chk(direction in ("next", "prev"), "direction")
    nxt, result = reconcile_navigation(state, plan)
    if result["action"] != "keep":
        return nxt, result
    cursor = nxt[kind + "_cursor"]
    if state[kind + "_cursor"] and not cursor:
        return _fallback(nxt, "target_removed")
    reason = None
    if kind == "compare":
        if not cursor or cursor["panel"] != nxt["open_panel"]:
            return _result(nxt)
        reason = plan["reasons"][cursor["reason_key"]]
        if reason["count"] == 1:
            return _result(nxt, "suppressed", show_prev_next=False)
    targets = reason["targets"] if reason else plan["required_targets"]
    if not targets:
        return _result(nxt)
    delta = 1 if direction == "next" else -1
    start = cursor["index"] + delta if cursor else (0 if delta > 0 else -1)
    return _focus(nxt, plan, targets, start % len(targets), reason)

def step_comparison(state, plan, direction="next"):
    """開いた理由の中で前後に移動する。"""
    return _step(state, plan, "compare", direction)

def step_required(state, plan, direction="next"):
    """F8 または Shift+F8 で要入力欄を巡回する。"""
    return _step(state, plan, "required", direction)

def return_to_origin(state, current_context):
    """戻り先を確認して一時展開を解く。"""
    ctx = _context(current_context)
    nxt = deepcopy(state)
    snap = nxt.get("origin_snapshot")
    _chk(snap is None or isinstance(snap, dict), "origin_snapshot")
    if reason := _boundary(state, ctx) or (snap and _boundary(snap, ctx)):
        return _fallback(create_navigation_state(current_context), reason)
    nxt.update(origin_snapshot=None, active_cursor=None, compare_cursor=None, temp_expansion=_IDLE.copy())
    focus = snap and snap["focus_target"]
    if isinstance(focus, dict):
        focus = focus.get("row_key") if _allowed(ctx, focus) else None
    if not snap or (focus != "summary" and (not _id(focus) or focus not in ctx["indexes"]["row_key"])):
        return _fallback(nxt, "origin_missing")
    return _result(nxt, "restore_origin", move=True, restore_view=snap, temp_expansion=_IDLE)

def resolve_escape(ui_state):
    """Esc は最も内側で処理し、下書きを残す。"""
    for key, action in (("ime_composing", "commit_ime"), ("candidate_open", "close_candidate"),
                        ("modal_open", "close_modal"), ("detail_open", "close_detail")):
        _chk(type(ui_state.get(key, False)) is bool, key)
        if ui_state.get(key):
            return dict(action=action, handled=True, discard_draft=False)
    return dict(action="none", handled=False, discard_draft=False)
