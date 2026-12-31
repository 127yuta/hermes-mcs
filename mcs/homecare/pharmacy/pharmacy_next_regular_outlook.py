"""今回の未保存案と有効履歴から、次回定期の見通し4区分と持ち越し禁止境界を純粋読取で算出する。"""
from copy import deepcopy
from homecare_records import calendar_date
from mcs_util import canonical, positive, search_fold
from pharmacy_carryover_registration import from_paper
import pharmacy_instructions as instructions
import pharmacy_medication_changes as medication
import pharmacy_onetime_packaging as onetime
import pharmacy_onetime_store as onetime_store
import pharmacy_period_confirmation_guard as period_guard
from pharmacy_prescriptions import FIELDS, LINE_FIELDS
from pharmacy_rx_products import product_key
import pharmacy_zero_dispense_followups as zero_dispense

CANDIDATE, ENDS_THIS_TIME, NEEDS_RECHECK, INSUFFICIENT_BASIS = "candidate_if_same_composition", "ends_this_time", "needs_recheck_next", "insufficient_basis"
CLASSIFICATIONS = (CANDIDATE, ENDS_THIS_TIME, NEEDS_RECHECK, INSUFFICIENT_BASIS)
_NARCOTIC = ("narcotic_concentration", "narcotic_device", "narcotic_rate", "narcotic_rescue")
_LEFTOVER, _NARCOTIC_KEYS = ("days", "leftover_adjustment", "quantity", "reduction"), ("concentration", "rate", "device", "pump", "rescue", "pca")
_MOVES = (medication.CARE_TRANSFER, "transfer")  # 根拠は前者だけ
_ORIGINS = frozenset(("auto", "manual_retype_auto", "batch_reference", "manual", "cleared"))
_BLOCKS = {"approval": ("approval", "confirmed_by", "confirmed_at", "period_confirmed_by", "period_confirmed_at", "pharmacist_confirmation", "confirmation"),
           "actuals": ("actuals", "dispensed_at", "delivered_at", "dispensing_link", "deliveries", "dispensed_quantity", "dispensed_days", "filled_at"),
           "inquiry_result": ("inquiry_id", "inquiry_version", "inquiry_result", "inquiries", "answer", "answered_at", "inquiry_status"),
           "reduction": ("reduced_days", "reduction_days", "leftover_days", "residual_days", "on_hand_days", "reduction", "use_id")}
_GUARD_VALUES = frozenset((*FIELDS, *medication.INPUTS, "copied_from", "copy_row_ids", "instructions", "paper_origin"))
_GUARD_LINE = frozenset((*LINE_FIELDS, "selection_digest", "portion_codes"))

def _is_voided(rx):
    return rx.get("voided_at") is not None or rx.get("voided") is True or rx.get("status") == "cancelled" or rx.get("void_kind") == "wrong_patient"
def _empty(status, *, disabled=False, reason=None):
    return {"status": status, "disabled": disabled, "reason": reason, "items": [], "summary": {
        "counts": {k: 0 for k in CLASSIFICATIONS}, "packaging_plan": {"action": "none", "prep_groups": [], "one_pack": [], "reasons": []},
        "period_guard": None, "zero_dispense_status": "not_requested", "generated_future_dates": 0, "next_additions_from_temporary_or_zero_dispense": 0}}
def _pkg(action, scope="none", reverts=False, groups=(), reasons=()):
    return {"action": action, "scope": scope, "reverts_to_previous": reverts, "prep_groups": list(groups), "reasons": sorted(set(reasons))}
def _period_axis(status, *, confirmed=False, origin=None, has_cand=False, can_confirm=False, init=False, checked=False, reasons=()):
    return {"status": status, "confirmed": confirmed, "origin": origin, "has_start_candidate": has_cand, "can_confirm": can_confirm,
            "initial_checked": init, "confirm_checked": checked, "generated_start_on": None, "generated_end_on": None, "reasons": sorted(set(reasons))}
def _item(source, pos, ref, name, prod, cls, reasons, basis, allow_add, confirm_only, pkg, period, ot_kind, ot_proh, ot_rsn, blocked, proh):
    return {"source": source, "position": pos, "source_ref": ref, "drug_name": name, "product_key": prod, "classification": cls, "reasons": sorted(set(reasons)), "basis": basis,
            "next_addition_allowed": allow_add, "confirmation_only": confirm_only, "axes": {"packaging": pkg, "period_basis": period,
            "onetime_adjustment": {"kind": ot_kind, "carry_over_allowed": False, "prohibited_carryovers": list(ot_proh), "reasons": list(ot_rsn)},
            "approval_and_actuals": {"carry_over_allowed": False, "duplicated": False, "blocked_items": sorted(set(blocked)), "prohibited_carryovers": sorted(set(proh))}}}
def _unset(rsn, st, mk):
    return {"action": "unset", "prep_groups": [], "one_pack": [], "reasons": [rsn], "state": st, "marked": mk}
def _product(line):
    try:
        return product_key(line.get("code_system"), line.get("drug_code")) if isinstance(line, dict) else None
    except ValueError:
        return None
def _code(row):
    return str(row.get("drug_code") or "").strip()
def _name(row):
    return search_fold(row.get("drug_name")) or ""
def _patient_wide(ev):
    """患者全体に効くイベント。転院は薬も今回の行番号も指さなければ全体とみなす。"""
    return ev.get("scope") == "patient" or ev.get("kind") == "transfer" and not (ev.get("position") is not None or _code(ev) or _name(ev))

def _latest(rows, field, patient_id):
    if not isinstance(rows, (list, tuple)):
        return None
    editions = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("authorized") is False or row.get("patient_id") != patient_id:
            continue
        ident, ver = row.get(field), row.get("version")
        if not positive(ident) or not positive(ver):
            return None
        by_ver = editions.setdefault(ident, {})
        if (other := by_ver.get(ver)) and canonical(dict(row, via=None)) != canonical(dict(other, via=None)):
            return None
        by_ver[ver] = row
    return {ident: vers[max(vers)] for ident, vers in editions.items()}

def _collect_events(events, patient_id):
    if not isinstance(events, (list, tuple)):
        return None
    vis = [ev for ev in events if isinstance(ev, dict) and ev.get("authorized") is not False and ev.get("patient_id") == patient_id]
    if (latest := _latest([ev for ev in vis if "event_id" in ev], "event_id", patient_id)) is None:
        return None
    active = [ev for ev in (*latest.values(), *(ev for ev in vis if "event_id" not in ev)) if ev.get("cancelled_at") is None]
    defs = [v for ev in active if ev.get("kind") == "defaults_revision"
            for v in (next((ev.get(k) for k in ("defaults_revision", "revision") if type(ev.get(k)) is int and ev.get(k) >= 0), None),) if v is not None]
    voids = [ev.get("prescription_id") for ev in active if ev.get("kind") == "void"]
    # 権限外の患者全体中止・転院（対象を指定しない転院を含む）は、内容を読まず「要再確認」の根拠にだけ使う。
    hidden = any(isinstance(ev, dict) and ev.get("authorized") is False and ev.get("patient_id") == patient_id and ev.get("cancelled_at") is None
                 and ev.get("kind") in ("stop", "transfer") and _patient_wide(ev) for ev in events)
    return {"void_ids": {v for v in voids if positive(v)},
            "unverified": [rsn for rsn, hit in (("latest_event_unverified", hidden), ("latest_void_unscoped", not all(map(positive, voids)))) if hit],
            "defaults": defs, "targeted": [ev for ev in active if ev.get("kind") in ("stop", "strength_change")]}

def _match_zd_event(ev, *, prod=None, name_fold="", ref=None):
    if _patient_wide(ev):
        return True
    if ref and ev.get("source_position") == ref.get("source_position") and ev.get("source_prescription_id") in (None, ref.get("source_prescription_id")):
        return True
    return bool((prod and ev.get("code_system") and ev.get("drug_code") and _product(ev) == prod) or (name_fold and _name(ev) == name_fold))

def _source_line(rows, patient_id, prescription_id, position, version=None):
    """別処方の指す行を引く。閲覧できない行や範囲外は None（呼出側は安全側へ倒す）。"""
    for rx in rows:
        if not isinstance(rx, dict) or rx.get("authorized") is False or rx.get("patient_id") != patient_id:
            continue
        if rx.get("prescription_id") != prescription_id or version not in (None, rx.get("version")):
            continue
        lines = rx.get("lines")
        if isinstance(lines, list) and positive(position) and position <= len(lines) and isinstance(lines[position - 1], dict):
            return lines[position - 1]
    return None

def _same_drug(lines, ref):
    """コード体系を問わず、コードか薬名が一致する今回行。どちらも無ければ None。"""
    code, name = _code(ref), _name(ref)
    if not (code or name):
        return None
    return [p for p, ln in enumerate(lines, 1) if isinstance(ln, dict) and (
        code and _code(ln) == code or name and _name(ln) == name)]

def _referred_lines(draft, sources, prescription_id, position, version=None, ref=None):
    """別処方が指す薬と同じ今回行。薬を特定できなければ None、該当行がなければ空。"""
    if ref is None and positive(prescription_id):
        ref = _source_line(sources, draft["patient_id"], prescription_id, position, version)
    return _same_drug(draft["lines"], ref or {})

def _event_effects(events, draft, prods, name_folds, sources):
    lines, n = draft["lines"], len(draft["lines"])
    all_p = range(1, n + 1)
    kinds, rechecks = {i: set() for i in all_p}, {i: set() for i in all_p}
    def add(bag, targets, val):
        for p in targets:
            bag[p].add(val)
    for reason in events["unverified"]:
        add(rechecks, all_p, reason)
    for ev in events["targeted"]:
        kind, has_pos = ev["kind"], ev.get("position") is not None
        has_code, has_sys, has_name = bool(_code(ev)), bool(ev.get("code_system")), bool(_name(ev))
        unscoped = not (has_pos or has_code or has_name)
        # 行番号しか手掛かりがないイベントは、source_position と対の処方IDから薬を引いて照合する。
        source_only = unscoped and ev.get("source_position") is not None
        # position は今回処方の行番号なので、持つイベントでは source_prescription_id を別処方の指定にしない。
        own = ev.get("prescription_id")
        pid = ev.get("source_prescription_id") if source_only or own is None and not has_pos else own
        # 患者全体の中止・転院は、付いている処方IDに関係なく全行へ効く。
        if _patient_wide(ev):
            add(kinds, all_p, kind)
        elif source_only or pid not in (None, draft.get("prescription_id")):
            position = ev["position"] if has_pos else ev.get("source_position")
            targets = _referred_lines(draft, sources, pid, position, ref=ev if has_code or has_name else None)
            add(rechecks, all_p if targets is None else targets, f"latest_{kind}_other_prescription")
        elif unscoped:
            add(rechecks, all_p, f"latest_{kind}_unscoped")
        else:
            if has_pos:
                ok = positive(ev["position"]) and ev["position"] <= n
                add(kinds if ok else rechecks, (ev["position"],) if ok else all_p, kind if ok else f"latest_{kind}_position_out_of_range")
            if has_code and not has_sys:
                add(rechecks, _same_drug(lines, {"drug_code": ev["drug_code"]}) or all_p, f"latest_{kind}_code_system_missing")
            elif has_code and has_sys:
                ep = _product(ev)
                add(rechecks if ep is None else kinds, all_p if ep is None else [p for p in all_p if prods[p - 1] == ep], f"latest_{kind}_invalid_code" if ep is None else kind)
            if has_name:
                add(kinds, [p for p in all_p if name_folds[p - 1] == _name(ev)], kind)
    return kinds, rechecks
def _without_moves(rx):
    """包装の照合へ渡す写し。読み取り専用の発効日は真正な印の照合に入れず、転院の指定でほかの薬の包装を変えない。"""
    if not isinstance(rx, dict):
        return rx
    result = rx.copy()
    if isinstance(lines := rx.get("lines"), list):
        result["lines"] = [{k: v for k, v in ln.items() if k != "care_transfer_on"} if isinstance(ln, dict) else ln for ln in lines]
    if isinstance(changes := rx.get("medication_changes"), (list, tuple)):
        result["medication_changes"] = [c for c in changes if not (isinstance(c, dict) and c.get("relation") in _MOVES)]
    return result
def _care_transfer_date(line, stated):
    """今回の明示を優先し、重複や不備があれば発効日を決めない。"""
    if stated:
        return (stated[0]["starts_on"], False) if len(stated) == 1 and medication.valid_transfer(stated[0]) else (None, True)
    carried = line.get("care_transfer_on")
    return (carried, False) if carried is None or calendar_date(carried) else (None, True)
def _collect_changes(draft, sources):
    """今回行を指す変更と、別処方の中止・保留で要再確認となる今回行を返す。形が読めなければ None。"""
    raw = draft.get("medication_changes")
    if raw is None:
        raw = ()
    if not isinstance(raw, (list, tuple)):
        return None
    n = len(draft["lines"])
    cur, prev_map, care = ({i: [] for i in range(1, n + 1)} for _ in range(3))
    external, oob = set(), False
    for c in raw:
        if not isinstance(c, dict):
            return None
        if c.get("relation") in _MOVES:
            if c["relation"] == medication.CARE_TRANSFER and positive(p := c.get("position")) and p <= n:
                care[p].append(c)
            continue
        prev = c.get("previous")
        if prev is not None and not (isinstance(prev, dict) and "position" in prev):
            return None
        if (p := c.get("position")) is not None:
            cur[p].append(c) if positive(p) and p <= n else (oob := True)
        if prev is None:
            continue
        pid, pp = prev.get("prescription_id"), prev["position"]
        same = positive(draft.get("prescription_id")) and pid == draft["prescription_id"] and prev.get("version") in (None, draft.get("version") or 1)
        if pid is None or same:
            prev_map[pp].append(c) if positive(pp) and pp <= n else (oob := True)
        elif onetime.blocks_previous(c, restoring=True):
            targets = _referred_lines(draft, sources, pid, pp, prev.get("version"))
            if targets is None:
                oob = True
            else:
                external.update(targets)
    return cur, prev_map, external, oob, care

def _line_orders(draft, pos):
    out = []
    for item in (x for x in (draft.get("instructions") or ()) if isinstance(x, dict) and x.get("targets")):
        try:
            if pos in instructions.positions(item["targets"], draft["lines"], draft.get("prep_groups") or ()):
                out.append(item)
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return out

def _blocked(draft, line, adj, orders):
    found = {"reduction"} if isinstance(adj, dict) and (adj.get("kind") == "leftover" or adj.get("category") == "residual") else set()
    for src in (s for s in (draft, line, adj or {}, *(orders or ())) if isinstance(s, dict)):
        for bag in (src, src.get("value") if isinstance(src.get("value"), dict) else {}):
            found.update(tag for tag, keys in _BLOCKS.items() if any(bag.get(k) not in (None, False, "", [], {}) for k in keys))
    return sorted(found)

def _eval_period(draft, origins, context, checked, source):
    if type(checked) is not bool or (origins is not None and (not isinstance(origins, list) or len(origins) != len(draft["lines"]))):
        return "invalid", None, None
    if origins is None:
        return None, None, None
    if context is None:
        return "origins_only", [period_guard.Period(ln.get("rp_no") or i, ln.get("started_on"), ln.get("ended_on"), s.get("origin") if isinstance(s, dict) and s.get("origin") in _ORIGINS else "unknown_draft", s.get("previous_end") if isinstance(s, dict) else None, s.get("basis") if isinstance(s, dict) else None) for i, (ln, s) in enumerate(zip(draft["lines"], origins, strict=True), 1)], None
    values = {"prep_groups": [], "mixes": [], "instructions": [], "prescription_kind": "regular", **{k: deepcopy(v) for k, v in draft.items() if k in _GUARD_VALUES}, "lines": [{k: deepcopy(v) for k, v in row.items() if k in _GUARD_LINE} for row in draft["lines"]]}
    try:
        reviewed = period_guard.review({"values": values, "expected_patient_version": draft.get("expected_patient_version", 1)}, origins, context, source=source)
        return "guard", reviewed, period_guard.decide(reviewed, reviewed, checked=checked)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return "invalid", None, None

def _restore_block(draft, work, normal, history_latest, eff_defaults, void_ids, draft_stopped):
    """今回限りの包装を復元してはいけない理由。無ければ None。"""
    cur_h = history_latest.get(draft.get("prescription_id")) if positive(draft.get("prescription_id")) else None
    if draft_stopped or cur_h is not None and (cur_h["version"] != (draft.get("version") or 1) or cur_h.get("stopped") is True):
        return "draft_superseded_or_stopped"
    if normal is None or normal.get("authorized") is False or onetime.classify(normal) != "normal":
        return "consecutive_or_missing_normal"
    nid = normal.get("prescription_id")
    latest_n = history_latest.get(nid)
    if nid in void_ids or _is_voided(normal) or normal.get("stopped") is True:
        return "normal_superseded_or_voided"
    if latest_n is not None and (latest_n["version"] != normal.get("version") or _is_voided(latest_n) or latest_n.get("stopped") is True
                                 or onetime.classify(latest_n) != "normal"):
        return "normal_superseded_or_voided"
    if eff_defaults is not None and eff_defaults != work.get("defaults_revision"):
        return "defaults_revision_changed"
    return None

def _protected_packaging(rx, rows):
    """保存時に原本や確認の対象になる行は、同包相手でも自動で戻さない。"""
    if from_paper(rx) or rx.get("entry_method", "manual") not in ("manual", "copy"):
        return True
    for p in rows:
        line = rx["lines"][p - 1]
        if line.get("original_specified") or line.get("pharmacist_confirmation") or line.get("unreadable_direction"):
            return True
        if any(s["kind"] in ("2", "4") for s in (line.get("direction") or {}).get("supplements", ())):
            return True
        if any(((order.get("value") or {}).get("confirmation") or {}).get("confirmed_by") for order in _line_orders(rx, p)):
            return True
    return False


def _history_blocks_restore(history, void_ids, work, normal, rows):
    """有効な処方で今回または通常版の対象薬に中止・休薬・切替・置換や未確認の参照がないか。"""
    affected = {normal["prescription_id"]: (normal["version"], {work["copy_row_ids"][p - 1] for p in rows})}
    if positive(work.get("prescription_id")):
        affected[work["prescription_id"]] = (work["version"], rows)
    for owner, rx in ((normal["prescription_id"], normal), *history.items()):
        if owner in void_ids or _is_voided(rx):
            continue
        changes = rx.get("medication_changes") or ()
        if not isinstance(changes, (list, tuple)):
            return True
        for change in changes:
            if not isinstance(change, dict):
                return True
            if not onetime.blocks_previous(change, restoring=True):
                continue
            prev = change.get("previous")
            if not isinstance(prev, dict):
                return True
            source = prev.get("prescription_id", owner)
            if not positive(source):
                return True
            if source in affected:
                version, positions = affected[source]
                p = prev.get("position")
                if prev.get("version", version) != version or not positive(p) or p > len(work["lines"]) or p in positions:
                    return True
    return False


def _eval_packaging(draft, normal, history_latest, eff_defaults, void_ids, excluded_pos, draft_stopped=False):
    work = {"prep_groups": [], "mixes": [], "instructions": [], **deepcopy(draft)}
    selection = {key: work["onetime_" + key] for key in ("group_nos", "exclusion_positions") if work.get("onetime_" + key) is not None}
    if selection == {"group_nos": []}:
        selection = {}  # 既存の試算は群の選択をすべて外すと空配列を渡せる。
    if work.get("onetime") is None and selection:
        if isinstance(normal, dict) and normal.get("authorized") is False:
            normal = None
        if work.get("copy_row_ids") is None and isinstance(normal, dict):
            try:
                work["copy_row_ids"] = onetime_store._row_ids(normal, work)
            except (KeyError, TypeError):
                return _unset("invalid_packaging", "onetime", set())
        if not positive(work.get("prescription_id")):
            work["prescription_id"] = max((0, *history_latest, *(({normal["prescription_id"]} if isinstance(normal, dict) and positive(normal.get("prescription_id")) else ())))) + 1
        work.setdefault("version", 1)
        try:
            work["onetime"] = onetime.mark(work, **selection, normal=normal)
        except ValueError as err:
            nos = selection.get("group_nos", [])
            rows = selection.get("exclusion_positions", [])
            mk = {p for p in rows if positive(p)} if isinstance(rows, list) else set()
            if isinstance(nos, list):
                mk.update(p for g in work["prep_groups"] if g.get("group_no") in nos for p in g.get("positions", ()))
            return _unset(str(err) or "onetime_rejected", "onetime", mk)
    elif isinstance(work.get("onetime"), dict) and work.get("copy_row_ids") is None:
        reference = work["onetime"].get("normal")
        if isinstance(reference, dict):
            work["copy_row_ids"] = reference.get("positions")
    if (state := onetime.classify(work)) == "normal":
        return {"action": "carry", "prep_groups": [], "one_pack": [], "reasons": [], "state": "normal", "marked": set()}
    if state == "expired":
        return _unset("onetime_expired", "expired", set(range(1, len(work["lines"]) + 1)))
    marker = work["onetime"]
    mk = onetime_store._targets(marker)
    reason = _restore_block(draft, work, normal, history_latest, eff_defaults, void_ids, draft_stopped)
    if reason:
        return _unset(reason, "onetime", mk)
    # 前回Doは追加指示を解除しない。仮の明細にも残し、共通判定が残存指示の競合を見るようにする。
    exclusions = marker.get("exclusions", ())
    probe = {**deepcopy(work), "prescription_id": None, "copied_from": work["prescription_id"],
             "copy_origin": {"kind": "previous_do", "source_version": work["version"]},
             "copy_row_ids": list(range(1, len(work["lines"]) + 1)), "onetime": None}
    res = onetime.carry_over(work, probe, normal=normal, supported=True, draft=True)
    blocked = _unset("onetime_restore_blocked", "onetime", mk)
    if res["action"] != "restore":
        return blocked
    cells = {(e["position"], t) for e in exclusions for t in e["timings"]}
    peers = {p for g in res["prep_groups"] if g["kind"] == "one_pack"
             and any((q, t) in cells for q in g["positions"] for t in g["timings"]) for p in g["positions"]}
    rows = mk | peers
    if (rows & excluded_pos or _protected_packaging(work, rows)
            or _protected_packaging(normal, {work["copy_row_ids"][p - 1] for p in rows})
            or _history_blocks_restore(history_latest, void_ids, work, normal, rows)):
        return blocked
    # 復元する組とは別の組で離脱があっても、その組を次回の候補に含めない。
    groups = [g for g in res["prep_groups"] if excluded_pos.isdisjoint(g["positions"])]
    packed = {p for g in groups if g["kind"] == "one_pack" for p in g["positions"]}
    return {**res, "prep_groups": groups, "one_pack": [True if p in packed else None for p in range(1, len(work["lines"]) + 1)],
            "reasons": ["onetime_restore_if_same_composition"], "state": "onetime", "marked": mk, "restored": rows}

def _eval_zero_dispense(draft, history, zd_inputs):
    if zd_inputs is None or not isinstance(zd_inputs, dict):
        return ("not_requested" if zd_inputs is None else "failed"), None, {}
    raw_rx = zd_inputs.get("prescriptions", history)
    kw = {key: zd_inputs.get(key, ()) for key in ("adjustments", "decisions", "confirmations", "inquiries")}

    def failed():
        return "failed", zero_dispense.evaluate(draft["patient_id"], 1, prescriptions=None, **kw), {}

    if raw_rx is None:
        return failed()
    rx_list = [deepcopy(r) for r in raw_rx]
    used = {r.get("prescription_id") for r in rx_list if isinstance(r, dict) and positive(r.get("prescription_id"))}
    cur_id = draft.get("prescription_id") if positive(draft.get("prescription_id")) else max((0, *used)) + 1
    draft_version = draft.get("version") if positive(draft.get("version")) else 1
    same, seen = [], {}
    for row in rx_list:
        if not isinstance(row, dict) or row.get("prescription_id") != cur_id:
            continue
        version = row.get("version")
        if not positive(version):
            return failed()
        key = (cur_id, version)
        if key in seen and canonical(dict(row, via=None)) != canonical(dict(seen[key], via=None)):
            return failed()
        seen[key] = row
        same.append(row)
    # 入力にDBへ保存済みの同じ処方が残っていても、今回の評価対象は正規化済みの編集案である。
    # ただし編集案より新しい保存版や矛盾した同版が見えるときは、古い案で安全側の0件へ置き換えない。
    if any(row["version"] > draft_version for row in same):
        return failed()
    rx_list = [row for row in rx_list if not isinstance(row, dict) or row.get("prescription_id") != cur_id]
    rx_list.append({**deepcopy(draft), "prescription_id": cur_id, "version": draft_version,
                    "authorized": True, "original_read": draft.get("original_read", True), "voided_at": None})
    res = zero_dispense.evaluate(draft["patient_id"], cur_id, prescriptions=rx_list, **kw)
    return res["status"], res, {(rx["prescription_id"], rx["version"], i): ln for rx in rx_list if isinstance(rx, dict) and positive(rx.get("prescription_id")) and positive(rx.get("version")) for i, ln in enumerate(rx.get("lines") or (), 1)}

def evaluate(draft, *, history=(), normal=None, previous=None, period_origins=None, period_context=None,
             period_checked=False, period_source=None, line_adjustments=None, zero_dispense_inputs=None,
             latest_events=(), latest_defaults_revision=None, next_issued_on=None, disabled=False, recovery=False):
    """今回の未保存案と有効履歴から次回定期の見通し4区分と独立軸を純粋読取で算出する。"""
    if type(disabled) is not bool or type(recovery) is not bool:
        return _empty("failed", reason="invalid_flag")
    if disabled or recovery:
        return _empty("disabled", disabled=True, reason="recovery_disabled")
    if not isinstance(draft, dict) or not positive(draft.get("patient_id")) or not isinstance(draft.get("lines"), list) or _is_voided(draft):
        return _empty("failed", reason="invalid_draft")
    if next_issued_on is not None and not calendar_date(next_issued_on):
        return _empty("failed", reason="invalid_next_issued_on")
    pid = draft["patient_id"]
    hist, events = _latest(history, "prescription_id", pid), _collect_events(latest_events, pid)
    if hist is None or events is None:
        return _empty("failed", reason="history_conflict")
    sources = (*hist.values(), normal, previous, *history)
    if (chg_info := _collect_changes(draft, sources)) is None:
        return _empty("failed", reason="invalid_medication_changes")
    cur_h = hist.get(draft["prescription_id"]) if positive(draft.get("prescription_id")) else None
    if positive(draft.get("prescription_id")) and (draft["prescription_id"] in events["void_ids"] or (cur_h is not None and _is_voided(cur_h))):
        return _empty("failed", reason="draft_voided")
    pmode, reviewed, decision = _eval_period(draft, period_origins, period_context, period_checked, period_source)
    if pmode == "invalid" or (latest_defaults_revision is not None and (type(latest_defaults_revision) is not int or latest_defaults_revision < 0)):
        return _empty("failed", reason="invalid_period_inputs" if pmode == "invalid" else "invalid_defaults_revision")
    revs = [*events["defaults"], *(() if latest_defaults_revision is None else (latest_defaults_revision,))]
    eff_def, adjs, (cur_chgs, prev_chgs, external_chgs, chg_oob, care_chgs) = (max(revs) if revs else None), (line_adjustments if isinstance(line_adjustments, dict) else {}), chg_info
    draft_stopped = draft.get("stopped") is True or bool(cur_h and cur_h.get("stopped") is True)
    names = [((ln.get("drug_name") or "").strip() if isinstance(ln, dict) else "") for ln in draft["lines"]]
    prods, name_folds = [_product(ln) for ln in draft["lines"]], [search_fold(nm) for nm in names]
    ev_kinds, ev_rechecks = _event_effects(events, draft, prods, name_folds, sources)
    issued_ok, pre, excluded = calendar_date(draft.get("issued_on")), [], set()
    for pos, (line, name, prod) in enumerate(zip(draft["lines"], names, prods, strict=True), 1):
        orders, ev_k, ev_rc, cur_c, prev_c = _line_orders(draft, pos), ev_kinds[pos], ev_rechecks[pos], cur_chgs[pos], prev_chgs[pos]
        temp = onetime.temporary_line(draft, line, cur_c)
        transfer_on, move_unverified = _care_transfer_date(line, care_chgs[pos])
        transfer_on = None if next_issued_on and transfer_on and next_issued_on < transfer_on else transfer_on  # 発効前は適用しない。
        chg_ends = any(c.get("relation") == "stop" for c in (*cur_c, *prev_c)) or any(c.get("relation") == "switch" and c.get("confirmation") not in ("pending", "conflict") for c in prev_c)
        chg_recheck = (line.get("later_change_recheck") is True or chg_oob or pos in external_chgs or any(map(onetime.needs_change_review, cur_c))
                       or any(c.get("confirmation") in ("pending", "conflict") or c.get("relation") in ("hold", "replace", "total", "none", "unknown") for c in prev_c))
        ends = "stop" in ev_k or draft_stopped or line.get("stopped") is True or temp or chg_ends
        crush = draft.get("crush_restricted") is True or line.get("crush_restricted") is True or any(line.get(k) is not None for k in ("crush_feasible", "crush_confirmed", "crush_judgment")) or any(g.get("kind") == "crush" and pos in (g.get("positions") or ()) for g in draft.get("prep_groups") or ()) or any(o.get("kind") == "processing" for o in orders)
        narc = any(o.get("kind") in ("narcotic_pca", "continuous_infusion") for o in orders) or bool(line.get("narcotic") or line.get("narcotic_pca") or line.get("continuous_infusion")) or line.get("route") == "continuous_sc" or any(line.get(k) is not None for k in _NARCOTIC_KEYS)
        bad = not issued_ok or draft.get("original_read") is False or bool(draft.get("unreadable_targets")) or bool(line.get("unreadable_direction")) or not name or not prod or line.get("role") == "unknown"
        if ends or bad or "strength_change" in ev_k or bool(ev_rc) or crush or narc or chg_recheck:
            excluded.add(pos)
        pre.append((pos, line, orders, name, prod, ev_k, ev_rc, temp, chg_ends, chg_recheck, ends, crush, narc, bad, None if ends else transfer_on, move_unverified and not ends))
    pkg_plan = _eval_packaging(_without_moves(draft), _without_moves(normal), {k: _without_moves(v) for k, v in hist.items()}, eff_def, events["void_ids"], excluded, draft_stopped=draft_stopped)
    zd_status, zd_res, zd_sources = _eval_zero_dispense(draft, history, zero_dispense_inputs)
    zd_refs = {r["position"]: r for r in (zd_res or {}).get("references", ())}
    broken = {p for g in draft.get("prep_groups") or () if g.get("kind") == "one_pack" and set(g.get("positions") or ()) & excluded for p in g.get("positions") or ()}
    items = []
    for pos, line, orders, name, prod, ev_k, ev_rc, temp, chg_ends, chg_recheck, ends, crush, narc, bad, transfer_on, move_unverified in pre:
        adj = adjs.get(pos)
        leftover = (isinstance(adj, dict) and (adj.get("kind") == "leftover" or adj.get("category") == "residual" or any(adj.get(k) not in (None, 0, False, "") for k in _BLOCKS["reduction"]))
                    or any(line.get(k) not in (None, 0, False, "") for k in _BLOCKS["reduction"]) or isinstance(line.get("residual_adjustment"), dict) and bool(line["residual_adjustment"]))
        start, end = line.get("started_on"), line.get("ended_on")
        date_bad = (start not in (None, "") and not calendar_date(start)) or (end not in (None, "") and not calendar_date(end)) or bool(start and end and calendar_date(start) and calendar_date(end) and end < start)
        p_obj = reviewed.periods[pos - 1] if pmode == "guard" else (reviewed[pos - 1] if pmode == "origins_only" else None)
        origin = raw if (raw := (p_obj.origin if p_obj else line.get("period_origin"))) in _ORIGINS else "unknown_draft"
        confirm_checked, can_confirm = bool(decision and decision.confirm_periods), bool(reviewed.can_confirm) if pmode == "guard" else False
        saved_flag = line["confirmed_period_saved"] if "confirmed_period_saved" in line else draft.get("confirmed_period_saved")
        saved_confirmed = saved_flag is True and bool(start) and not date_bad and origin != "cleared" and line.get("period_confirmed") is not False and not (p_obj is not None and p_obj.basis == "unconfirmed")
        unconf = not saved_confirmed and (not start or line.get("period_confirmed") is False or (p_obj is not None and p_obj.basis == "unconfirmed") or origin in ("auto", "manual_retype_auto", "batch_reference", "cleared") or (pmode is not None and origin == "unknown_draft"))
        p_status = "insufficient" if bad or date_bad else "ends_this_time" if ends else "confirmed" if saved_confirmed else "unknown" if origin == "unknown_draft" and (pmode is not None or not unconf) else "unconfirmed"
        p_reasons = () if bad or date_bad or ends or saved_confirmed else ("period_origin_unknown",) if p_status == "unknown" and not unconf else ("period_unconfirmed",)
        reasons = ([*(["invalid_date" if date_bad else "insufficient_basis"] if bad or date_bad else ()), *(["latest_stop"] if "stop" in ev_k or draft_stopped else ()),
                    *(["medication_change_stop"] if chg_ends and not temp else ()), *(["temporary_addition"] if temp else ()), *(["latest_strength_change"] if "strength_change" in ev_k else ()), *sorted(ev_rc),
                    *(["crush_recheck_required"] if crush else ()), *(["narcotic_continuous_sc_recheck_required"] if narc else ()), *(["period_unconfirmed"] if not ends and not (bad or date_bad) and unconf else ()), *(["medication_change_recheck"] if not ends and chg_recheck else ())])
        if ends:
            pkg = _pkg("none", reasons=["ends_this_time"])
        elif bad or date_bad or "strength_change" in ev_k or bool(ev_rc) or crush or narc or line.get("original_specified") is True or (line.get("pack_exclusion") and pos not in pkg_plan.get("clear_exclusion_positions", ())):
            pkg = _pkg("unset", reasons=["packaging_blocked"])
        elif line.get("later_change_recheck") and pkg_plan["action"] != "unset":
            pkg = _pkg("unset", reasons=["medication_change_recheck"])
        elif pos in broken:
            # 同包薬の離脱と、印がある薬を通常の包装に戻せない理由は両方残す。
            blocked = pkg_plan["reasons"] if pkg_plan["action"] == "unset" and pos in pkg_plan["marked"] else []
            pkg = _pkg("unset", reasons=["copack_member_departed", *blocked])
        elif pkg_plan["action"] == "restore" and pos in pkg_plan["restored"]:
            pkg = _pkg("restore", "packaging_only" if leftover else "normal", pos in pkg_plan["marked"], [deepcopy(g) for g in pkg_plan["prep_groups"] if pos in g["positions"]], pkg_plan["reasons"])
        elif pkg_plan["action"] == "unset" and (pos in pkg_plan["marked"] or pkg_plan["state"] in ("expired", "onetime")):
            pkg = _pkg("unset", reasons=pkg_plan["reasons"])
        else:
            pkg = _pkg("carry", "packaging_only" if leftover else "normal", False, (), ["packaging_only_with_leftover" if leftover else "ordinary_carry"])
        if pkg["action"] == "unset" and not ends and not (bad or date_bad):
            reasons.extend(pkg["reasons"])
        reasons += [r for r, on in (("care_transfer", transfer_on), ("medication_change_recheck", move_unverified)) if on and r not in reasons]
        cls = INSUFFICIENT_BASIS if bad or date_bad else ENDS_THIS_TIME if ends else NEEDS_RECHECK if ("strength_change" in ev_k or bool(ev_rc) or crush or narc or unconf or pkg["action"] == "unset" or chg_recheck or transfer_on or move_unverified) else CANDIDATE
        ot_kind = "temporary_addition" if temp else "leftover_adjustment" if leftover else "onetime_packaging" if pos in pkg_plan["marked"] else "none"
        items.append(_item("draft_line", pos, None, name, prod, cls, reasons or ["same_composition_candidate"], {"previous_ref": bool(previous), "zero_dispense_ref": zd_refs.get(pos)}, cls == CANDIDATE, False, pkg,
                           _period_axis(p_status, confirmed=bool(saved_confirmed and not (bad or date_bad or ends)), origin=origin, has_cand=bool(start), can_confirm=can_confirm, init=bool(reviewed.initial_checked) if pmode == "guard" else False, checked=confirm_checked, reasons=p_reasons),
                           ot_kind, _LEFTOVER if leftover else (), [ot_kind] if ot_kind != "none" else (), _blocked(draft, line, adj, orders), [*(_LEFTOVER if leftover else ()), *(["crush_feasibility"] if crush else ()), *(_NARCOTIC if narc else ())]))
        if transfer_on:
            items[-1].update(transfer_on=transfer_on, transfer_evidence="pharmacist")
    zd_pkg, zd_per = _pkg("none", reasons=["confirmation_only"]), _period_axis("not_applicable", reasons=["confirmation_only"])
    if zd_status == "failed":
        items.append(_item("zero_dispense_followup", None, None, "", None, INSUFFICIENT_BASIS, ["zero_dispense_failed"], {}, False, True, zd_pkg, _period_axis("insufficient", reasons=["zero_dispense_failed"]), "zero_dispense_followup", ["auto_addition"], ["zero_dispense_failed"], (), ()))
    elif zd_res:
        for bucket, dcls in (("candidates", NEEDS_RECHECK), ("unresolved", INSUFFICIENT_BASIS), ("excluded", ENDS_THIS_TIME)):
            for entry in zd_res[bucket]:
                if bucket == "excluded" and entry.get("reason") not in ("stop", "transfer", "replace", "switch", "ended"):
                    continue
                ref = {k: entry[k] for k in ("source_prescription_id", "source_prescription_version", "source_position", "revision") if k in entry}
                src = zd_sources.get((entry.get("source_prescription_id"), entry.get("source_prescription_version"), entry.get("source_position")), {})
                sname, sprod = (src.get("drug_name") or "").strip(), _product(src)
                ev_k = {ev["kind"] for ev in events["targeted"] if _match_zd_event(ev, ref=ref, prod=sprod, name_fold=search_fold(sname))}
                blk = {k for e in entry.get("evidence") or () for k in (("inquiry_result",) if e.get("inquiry_id") else ()) + ("reduction",)}
                items.append(_item("zero_dispense_followup", None, ref, sname, sprod, ENDS_THIS_TIME if "stop" in ev_k else dcls,
                                   [f"latest_{k}" for k in sorted(ev_k & {"stop", "strength_change"})] + [entry.get("reason", "zero_dispense_previous_not_dispensed")], {"evidence_count": len(entry.get("evidence") or ())},
                                   False, True, zd_pkg, zd_per, "zero_dispense_followup", ["auto_addition", "days", "quantity", "reduction"], ["previous_zero_dispense"], blk, ["actuals", "approval", "inquiry_result", "reduction"]))
    pg = ({"can_register": reviewed.can_register, "can_confirm": reviewed.can_confirm, "initial_checked": reviewed.initial_checked, "confirm_checked": bool(decision and decision.confirm_periods),
           "verb": decision.verb if decision else None, "previous_rps": reviewed.previous_rps, "individual_rps": reviewed.individual_rps} if pmode == "guard" else None)
    return {"status": "ok", "disabled": False, "reason": None, "items": items, "summary": {
        "counts": {k: sum(1 for it in items if it["classification"] == k) for k in CLASSIFICATIONS}, "packaging_plan": {k: pkg_plan[k] for k in ("action", "prep_groups", "one_pack", "reasons", "clear_exclusion_positions") if k in pkg_plan},
        "period_guard": pg, "zero_dispense_status": zd_status, "generated_future_dates": 0,
        "next_additions_from_temporary_or_zero_dispense": sum(1 for it in items if it["next_addition_allowed"] and (it["source"] == "zero_dispense_followup" or it["classification"] == ENDS_THIS_TIME))}}
