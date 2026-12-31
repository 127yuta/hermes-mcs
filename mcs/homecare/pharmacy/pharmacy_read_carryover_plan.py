"""処方せんQR・電子お薬手帳QR・手入力の未指示調剤案に対し、前回調剤構成照合と未解決81/181/281保護を純粋計算で返す（#1873 / #1752-1）。"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import re
import unicodedata

from homecare_records import InvalidFields, calendar_date
from mcs_util import positive
import pharmacy_dosage as dosage
import pharmacy_onetime_packaging as onetime
from pharmacy_read_draft import drug_name_conflict
import pharmacy_regular_history as history
import pharmacy_rp as rp
from pharmacy_usage_master import DUMMY_CODE

ENTRY_ROUTES = frozenset({"previous_do", "manual", "paper_qr", "techo_qr"})
_PROTECTIONS = frozenset({"original", "manual", "cleared"})
_NON_CONT_ROLES = frozenset({"temporary", "bridge", "new", "added"})
_EXCLUDED_KINDS = frozenset({"prn", "topical", "injection", "other"})
_PROC_KINDS = frozenset({"crush", "split", "simple_suspension"})
_KATAKANA = str.maketrans({i: i - 0x60 for i in range(0x30A1, 0x30F7)})
_DASHES = str.maketrans({c: "-" for c in "ー－‐‑‒–—―−ｰ"})
_MAKER_RE = re.compile(r"「[^「」]+」\Z")
_STRENGTH_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:万単位|単位|mg|μg|ug|mcg|g|ml|l|%|iu|meq|mmol|cm|mm)?", re.I)

def _req(cond, field):
    if not cond:
        raise InvalidFields([field])
def _norm(text):
    return unicodedata.normalize("NFKC", text).strip() if isinstance(text, str) else ""
def _frac(v):
    if type(v) is bool or v is None:
        return None
    try:
        return Fraction(v) if isinstance(v, (int, Fraction)) else Fraction(v.strip()) if isinstance(v, str) and v.strip() else None
    except (ValueError, ZeroDivisionError):
        return None
def _timings(raw, field):
    _req(isinstance(raw, list), field)
    cleaned = rp.clean_timings(raw, bad := [])
    _req(not bad and len(cleaned) == len(raw), field)
    return cleaned
def _dosage(line):
    _req((d := line.get("dosage")) is None or isinstance(d, dict), "dosage")
    if not isinstance(d, dict):
        amt, unit = _frac(line.get("daily_quantity")), _norm(line.get("quantity_unit"))
        return (amt, unit, "", (), None, "", None) if amt is not None and amt > 0 and unit else None
    errors, direction = [], line.get("direction") if isinstance(line.get("direction"), dict) else {}
    values = dosage.clean(d, form=_norm(direction.get("form")) or _norm(line.get("form")), daily_count=line.get("per_day"), errors=errors)
    return None if errors else (_frac(values["amount"]), values["unit"], values["potency"], tuple(map(_frac, values["portions"])), _frac(values["single"]) if values["single"] else None, values["standard_unit"], _frac(values["conversion"]) if values["conversion"] else None)
def _usage_sig(line):
    _req((d := line.get("direction")) is None or isinstance(d, dict), "direction")
    raw_s = d.get("supplements") if isinstance(d, dict) else None
    _req(not isinstance(d, dict) or raw_s is None or (isinstance(raw_s, list) and all(isinstance(s, dict) for s in raw_s)), "direction.supplements")
    code, form, supps = ((_norm(d.get("code")), _norm(d.get("form")), tuple(sorted((_norm(s.get("kind")), _norm(s.get("text"))) for s in (raw_s or ())))) if isinstance(d, dict) else ("", _norm(line.get("form")), ()))
    text, key, timings = _norm(line.get("usage")), code if code and code != DUMMY_CODE else "", tuple(_timings(line["timings"], "timings")) if line.get("timings") is not None else None
    edition = _norm(d.get("edition")) if key else ""
    return (text, key, edition, form, timings, line.get("per_day") if positive(line.get("per_day")) else None, line.get("interval_days") if positive(line.get("interval_days")) else None, supps) if key or text else None
def _pkey(line):
    cs, code = _norm(line.get("code_system")), _norm(line.get("drug_code"))
    return (cs, code) if cs and code else None
def _mix_shape(mix):
    return isinstance(mix, dict) and all(mix.get(k) is None or positive(mix.get(k)) for k in ("mix_no", "rp_no")) and (mix.get("positions") is None or (isinstance(mix.get("positions"), list) and all(positive(p) for p in mix["positions"])))
def _line_shape(row, field, seen):
    enums = isinstance(row, dict) and row.get("line_kind") in (None, "", "regular", *_EXCLUDED_KINDS) and (row.get("role") is None or isinstance(row.get("role"), str))
    refs = isinstance(row, dict) and all(row.get(k) is None or positive(row.get(k)) for k in ("rp_no", "mix_no")) and all(row.get(k) in (None, "") or (isinstance(row.get(k), str) and row[k] in vals) for k, vals in (("pack_exclusion", rp.PACK_EXCLUSIONS), ("route", rp.ROUTES)))
    _req(isinstance(row, dict) and positive(row.get("position")) and row["position"] not in seen and enums and refs, field)
    (_timings(row["timings"], f"{field}.{row['position']}.timings") if row.get("timings") is not None else None)
def _diff_strength(a, b):
    na, nb = _norm(a), _norm(b)
    if not (na and nb) or drug_name_conflict(na, nb) != "strength":
        return False
    ba, bb = ("".join(_MAKER_RE.sub("", x.translate(_DASHES)).translate(_KATAKANA).split()).casefold() for x in (na, nb))
    return bool(sa := _STRENGTH_RE.sub("", ba)) and sa == _STRENGTH_RE.sub("", bb) and _STRENGTH_RE.findall(ba) != _STRENGTH_RE.findall(bb)
def _excluded_line_reason(line, rx):
    d, pos, rp_no = line.get("direction"), line.get("position"), line.get("rp_no")
    injection = line.get("line_kind") == "injection" or (_norm(d.get("form")) if isinstance(d, dict) else _norm(line.get("form"))) == "5" or _norm(line.get("route")) in rp.ROUTES or line.get("narcotic_pca") or line.get("continuous_infusion")
    mixed = line.get("mixing") or positive(line.get("mix_no")) or any(isinstance(m, dict) and ((positive(rp_no) and m.get("rp_no") == rp_no) or (isinstance(m.get("positions"), list) and pos in m["positions"])) for m in (rx.get("mixes") or ()))
    return ("injection_or_pca_excluded" if injection else "mixing_ratio_excluded" if mixed else f"{line['line_kind']}_excluded" if line.get("line_kind") in _EXCLUDED_KINDS else "temporary_role_excluded" if _norm(line.get("role")) in ("temporary", "bridge") else None)
def _is_unread(line, route):
    _req((st := line.get("field_states")) is None or isinstance(st, dict), "field_states")
    return bool(line.get("unreadable_direction") or line.get("read_state") == "unread_or_unknown" or (isinstance(st, dict) and any(v == "unread_or_unknown" for v in st.values()))
                or (route in ("paper_qr", "techo_qr") and ((not _norm(line.get("drug_name")) and not _pkey(line)) or _usage_sig(line) is None or _dosage(line) is None or (line.get("line_kind") == "regular" and not positive(line.get("days"))))))
def _validate_protected(protected):
    _req(protected is None or isinstance(protected, dict), "protected")
    _req(all(positive(pos) and isinstance(entry, dict) and all(cat in ("packing", "processing", "pack_exclusion") and (val is None or (isinstance(val, str) and val in _PROTECTIONS) or (cat == "packing" and isinstance(val, dict) and (not val or rp.clean_timings(list(val), [])) and all(isinstance(v, str) and v in _PROTECTIONS for v in val.values()))) for cat, val in entry.items()) for pos, entry in (protected or {}).items()), "protected")
    return protected or {}
def _prot(protected, pos, cat, timing=None):
    val = (protected.get(pos) or {}).get(cat)
    return val if isinstance(val, str) else ((next(iter(val.values()), None) if timing == "*" else (val.get(timing) if timing is not None else None)) if isinstance(val, dict) else None)
def _conflict(scope, pos, cat, cur_org, cur_val, prev_val, **extra):
    return {"scope": scope, "position": pos, "category": cat, "current_origin": cur_org, "current_value": cur_val, "previous_origin": "previous_prescription", "previous_value": prev_val, "resolution": "keep_current", **extra}

def _collect_unresolved(current, by_pos, by_rp):
    """未解決の紙81/181/281・手帳281/311・分割調剤今回量不明・#1765元行対応不能を引継ぎで消さず保持する。"""
    unresolved, resolved, rx_blocks, blocked_rps, blocked_lines = [], [], set(), {}, {}
    def _add(src, code, scope, rp_no, pos, kind, reason, target="auto"):
        unresolved.append({"source": src, "record": code, "scope": scope, "rp_no": rp_no, "position": pos, "kind": kind, "reason": reason, "cleared_by_carryover": False})
        (blocked_lines.setdefault(pos, set()).add(reason) if (target == "line" or (target == "auto" and positive(pos)))
         else blocked_rps.setdefault(rp_no, set()).add(reason) if (target == "rp" or (target == "auto" and positive(rp_no))) else rx_blocks.add("all"))
    _req((raw_recs := current.get("unresolved_records")) is None or isinstance(raw_recs, list), "unresolved_records")
    for rec in raw_recs or ():
        _req(isinstance(rec, dict) and all(rec.get(k) is None or positive(rec.get(k)) for k in ("rp_no", "position")) and all(rec.get(k) is None or isinstance(rec.get(k), str) for k in ("scope", "kind")), "unresolved_records")
        if rec.get("resolved") is True and rec.get("resolution_kind") in ("inquiry_confirmed", "staff_resolved") and _norm(rec.get("resolved_by")):
            resolved.append(deepcopy(rec))
            continue
        src, code, scope, rp_no, pos, kind = str(rec.get("source") or "unknown"), str(rec.get("record") or ""), rec.get("scope"), rec.get("rp_no"), rec.get("position"), rec.get("kind") or ""
        if src == "paper" and code == "81":
            unk = scope in (None, "prescription", "unknown") or (not positive(rp_no) and not positive(pos))
            _add("paper", "81", scope or "unknown", rp_no, pos, kind, "paper_81_target_unknown" if unk else "paper_81_unresolved", "all" if unk else "auto")
        elif src == "paper" and code == "63":
            _add(src, code, scope, rp_no, pos, kind, "split_dispensing_quantity_unknown")
        elif src == "paper" and code == "181":
            # セッションで元の剤を行に展開した場合は、現在の剤の分割・統合で対象を変えない。
            target = "rp" if positive(rp_no) else "line" if scope == "line" and positive(pos) else "all"
            if target == "line":
                _req(pos in by_pos, "unresolved_records")
            rows = [by_pos[pos]] if target == "line" else by_rp.get(rp_no, ())
            excl = any(_norm(r.get("pack_exclusion")) for r in rows) or rec.get("conflicts_pack_exclusion")
            reason = "paper_181_pack_exclusion_conflict" if kind == "one_pack" and excl else "paper_181_unresolved"
            _add(src, code, "rp" if target == "rp" else (scope or "unknown"), rp_no, pos, kind, reason, target)
        elif src == "paper" and code == "281":
            _add("paper", "281", "line" if positive(pos) else (scope or "unknown"), rp_no, pos, kind, "paper_281_drug_unresolved")
        elif src == "techo" and code in ("281", "311"):
            _add("techo", code, scope or ("line" if code == "281" else "rp"), rp_no, pos, kind, f"techo_{code}_unresolved")
        else:
            _add(src, code, scope or "unknown", rp_no, pos, kind, f"{src}_{code or 'unknown'}_unresolved", "all")
    (_add("paper", "63", "prescription", None, None, "split_dispensing", "split_dispensing_quantity_unknown", "all") if current.get("split_dispensing_unknown") is True else None)
    for pos, row in by_pos.items():
        (_add("paper", "63", "line", row.get("rp_no"), pos, "split_dispensing", "split_dispensing_quantity_unknown", "line") if row.get("split_dispensing_unknown") is True else None)
        (_add("split_trace", "1765", "line", row.get("rp_no"), pos, "origin_trace", "split_origin_ambiguous", "line") if row.get("split_origin_ambiguous") is True or row.get("original_line_unresolved") is True else None)
    _req((raw_trace := current.get("split_trace")) is None or isinstance(raw_trace, list), "split_trace")
    for it in raw_trace or ():
        _req(isinstance(it, dict) and positive(it.get("line_no")) and (it.get("original_line") in (None, "") or positive(it.get("original_line"))), "split_trace")
        (_add("split_trace", "1765", "line", by_pos.get(it["line_no"], {}).get("rp_no"), it["line_no"], "origin_trace", "split_origin_ambiguous", "line") if not positive(it.get("original_line")) and "split_origin_ambiguous" not in blocked_lines.get(it["line_no"], ()) else None)
    return unresolved, resolved, rx_blocks, blocked_rps, blocked_lines

def _reconcile_days(lines):
    out = []
    for row in lines:
        pdays, inq, disp, techo = (row.get(k) for k in ("paper_days", "inquiry_change", "dispense_event", "techo_arrival"))
        _req(all(x is None or isinstance(x, dict) for x in (inq, disp, techo)), "day_reconciliation")
        if pdays is None and inq is None and disp is None and techo is None:
            continue
        base = pdays if positive(pdays) else (row.get("days") if positive(row.get("days")) else None)
        tdays = techo.get("dispensed_days") if isinstance(techo, dict) and positive(techo.get("dispensed_days")) else None
        if isinstance(inq, dict) and inq.get("status") == "confirmed" and inq.get("prescriber_confirmed") is True and positive(inq.get("effective_days")):
            eff = inq["effective_days"]
            out.append({"position": row["position"], "case_kind": "inquiry_adjusted_days", "paper_days": base, "prescribed_days": eff, "dispensed_days": tdays or eff, "days_rewrite_blocked": False, "techo_matches_effective_days": tdays in (None, eff), "inquiry_id": inq.get("inquiry_id")})
        elif (isinstance(disp, dict) and positive(disp.get("dispensed_days")) and base is not None and disp["dispensed_days"] != base) or (tdays is not None and base is not None and tdays != base):
            out.append({"position": row["position"], "case_kind": "dispense_only_shortened", "paper_days": base, "prescribed_days": base, "dispensed_days": tdays or disp["dispensed_days"], "days_rewrite_blocked": True, "techo_matches_effective_days": False, "reason": "inquiry_unconfirmed_days_preserved" if inq is not None else "dispense_result_does_not_rewrite_prescribed_days"})
    return out

def _parse_matches(explicit):
    _req(explicit is None or isinstance(explicit, (dict, list)), "line_matches")
    exp_map = {}
    raw = explicit.items() if isinstance(explicit, dict) else ((it.get("position") if isinstance(it, dict) else None, it) for it in explicit or ())
    for pos, val in raw:
        it = {"previous_position": val, "status": "unique"} if isinstance(explicit, dict) and positive(val) else val
        _req(positive(pos) and isinstance(it, dict) and pos not in exp_map and (it.get("previous_position") is None or positive(it["previous_position"])), "line_matches")
        exp_map[pos] = it
    return exp_map

def _match_lines(cur_lines, prev_lines, explicit, route, current, previous, rx_blocks, blocked_rps, blocked_lines):
    prev_by_pos, prev_by_key, cur_by_key, exp_map = {r["position"]: r for r in prev_lines}, {}, {}, _parse_matches(explicit)
    for src, rx, bucket in ((prev_lines, previous, prev_by_key), (cur_lines, current, cur_by_key)):
        for r in src:
            if _excluded_line_reason(r, rx) is None and (k := _pkey(r)) is not None:
                bucket.setdefault(k, []).append(r["position"])
    # 同一製品でも複数行あれば、以前の別包で今回の全行を説明することはできない。
    unique_previous = {positions[0]: prev_by_key[key][0] for key, positions in cur_by_key.items()
                       if len(positions) == 1 and len(prev_by_key.get(key, ())) == 1 and positions[0] not in exp_map}
    matched, cur_to_prev, comps, holds, used_prev = {}, {}, [], [], set()
    for r in cur_lines:
        pos, rp_no = r["position"], r.get("rp_no")
        if pre := (_excluded_line_reason(r, current) or ("unread_or_unknown" if _is_unread(r, route) else None)):
            holds.append({"position": pos, "reason": pre})
            continue
        if "all" in rx_blocks or rp_no in blocked_rps or pos in blocked_lines:
            reasons = sorted(blocked_lines.get(pos, set()) | blocked_rps.get(rp_no, set()) | ({"prescription_unresolved_blocked"} if "all" in rx_blocks else set()))
            holds.append({"position": pos, "reason": reasons[0], "reasons": reasons})
            continue
        exp, key = exp_map.get(pos), _pkey(r)
        if exp is not None:
            if (st := exp.get("status", "unique")) != "unique" or not positive(exp.get("previous_position")):
                holds.append({"position": pos, "reason": "split_origin_ambiguous" if st == "split_origin_ambiguous" else f"match_{st}"})
                continue
            prev_pos = exp["previous_position"]
        elif pos in unique_previous:
            prev_pos = unique_previous[pos]
        elif key and (len(prev_by_key.get(key, ())) > 1 or (len(prev_by_key.get(key, ())) == 1 and len(cur_by_key.get(key, ())) > 1)):
            holds.append({"position": pos, "reason": "ambiguous_previous_match"})
            continue
        else:
            hits = [pl["position"] for pl in prev_lines if _excluded_line_reason(pl, previous) is None and _diff_strength(r.get("drug_name"), pl.get("drug_name"))]
            (comps.append({"scope": "line", "position": pos, "previous_positions": hits, "reason": "same_name_different_strength"}) if hits else holds.append({"position": pos, "reason": "initial_no_previous"}))
            continue
        pl = prev_by_pos.get(prev_pos)
        if pl is None or prev_pos in used_prev or (pl_ex := _excluded_line_reason(pl, previous)) is not None:
            holds.append({"position": pos, "previous_position": prev_pos, "reason": "ambiguous_previous_match" if (pl is None or prev_pos in used_prev) else pl_ex})
            continue
        if None in (cur_d := _dosage(r), prev_d := _dosage(pl), cur_u := _usage_sig(r), prev_u := _usage_sig(pl)):
            holds.append({"position": pos, "previous_position": prev_pos, "reason": "unread_or_unknown"})
            continue
        cn, pn, pk = _norm(r.get("drug_name")), _norm(pl.get("drug_name")), _pkey(pl)
        if bad := ("same_name_different_strength" if _diff_strength(cn, pn) or (r.get("strength") and pl.get("strength") and r["strength"] != pl["strength"])
                   else "product_mismatch" if (key and pk and key != pk) or (cn and pn and drug_name_conflict(cn, pn) == "name")
                   else "dosage_changed" if cur_d != prev_d else "usage_changed" if cur_u != prev_u else None):
            comps.append({"scope": "line", "position": pos, "previous_position": prev_pos, "reason": bad})
        else:
            used_prev.add(prev_pos)
            matched[prev_pos], cur_to_prev[pos] = pos, prev_pos
    return matched, cur_to_prev, comps, holds, unique_previous

def _onetime_exclusions(previous, prev_lines):
    groups, lines = set(), set()
    # 表示用に補った通し番号と役割は、印を作った明細の照合に含めない。
    saved = dict(previous, lines=[{k: v for k, v in row.items() if k not in ("position", "role")} for row in prev_lines])
    state = onetime.classify(saved)
    if state == "expired":
        return {"all"}, set()
    if state == "onetime":
        # classify は群だけ、包外だけ、両方の印を検証する。包外の印も通常の案にしない。
        groups.update(t["group_no"] for t in previous["onetime"]["targets"])
        lines.update(t["position"] for t in previous["onetime"].get("exclusions", ()))
    groups.update(g["group_no"] for g in (previous.get("prep_groups") or ()) if any(g.get(k) for k in ("onetime", "temporary", "starts_on", "ends_on")))
    _req((insts := previous.get("instructions")) is None or isinstance(insts, list), "previous.instructions")
    for inst in insts or ():
        _req(isinstance(inst, dict), "previous.instructions")
        if inst.get("kind") in ("packing", "processing") and any(inst.get(k) for k in ("starts_on", "ends_on", "temporary")):
            _req(isinstance(refs := inst.get("targets"), list) and bool(refs) and all(isinstance(ref, dict) and ref.get("scope") in ("prescription", "line", "group", "mix", "rp") and (ref["scope"] == "prescription" or positive(ref.get("number"))) for ref in refs), "previous.instructions")
            for ref in refs:
                sc, num = ref["scope"], ref.get("number")
                if sc == "group" and positive(num):
                    groups.add(num)
                elif sc == "line" and positive(num):
                    lines.add(num)
                elif sc == "rp" and positive(num):
                    lines.update(pl["position"] for pl in prev_lines if pl.get("rp_no") == num)
                else:
                    return {"all"}, set()
    return groups, lines

def _continuation(current, cur_lines, cur_to_prev):
    kind = _norm(current.get("prescription_kind"))
    return [{"position": r["position"], "eligible": reason is None, "reason": reason, **({"previous_position": cur_to_prev[r["position"]]} if reason is None else {})}
            for r in cur_lines for reason in (
                "prescription_kind_unspecified" if not kind else "prescription_kind_not_regular" if kind != "regular"
                else "same_ingredient_prn_excluded" if r.get("line_kind") == "prn" else "temporary_in_regular_excluded" if _norm(r.get("role")) in _NON_CONT_ROLES
                else "non_regular_line_excluded" if r.get("line_kind") != "regular" else "no_confirmed_previous_line" if r["position"] not in cur_to_prev else None,)]

def plan_read_carryover(current, previous, *, entry_route, protected=None, line_matches=None, disabled=False, read=None):
    """処方せんQR・電子お薬手帳QR・手入力・前回Doの未指示調剤案を副作用なしで算出する。"""
    _req(isinstance(current, dict) and isinstance(current.get("lines"), list) and (current.get("mixes") is None or isinstance(current.get("mixes"), list)) and current.get("prescription_kind") in (None, "", "regular", "temporary") and all(current.get(k) is None or positive(current.get(k)) for k in ("patient_id", "source_key")) and all(current.get(k) is None or isinstance(current.get(k), str) for k in ("institution", "department")) and all(_mix_shape(m) for m in (current.get("mixes") or ())), "current")
    _req((previous is None or isinstance(previous, dict)) and isinstance(entry_route, str) and entry_route in ENTRY_ROUTES and type(disabled) is bool, "entry_route")
    protected, cur_lines, by_pos, by_rp = _validate_protected(protected), current["lines"], {}, {}
    for row in cur_lines:
        _line_shape(row, "lines", by_pos)
        by_pos[row["position"]] = row
        (by_rp.setdefault(row["rp_no"], []).append(row) if positive(row.get("rp_no")) else None)
    issued_on, disp_on, pkind = (current.get("issued_on") if calendar_date(current.get("issued_on")) else None), (current.get("dispensed_on") if calendar_date(current.get("dispensed_on")) else None), _norm(current.get("prescription_kind"))
    if read is not None:
        terms = read["terms"]
        _req((read["source_kind"], entry_route) in (("rx", "paper_qr"), ("techo", "techo_qr"))
             and list(by_pos) == list(range(1, len(terms["row_ids"]) + 1)), "read")
        # 登録時と同じ原本だけを採用し、画面からの解決済み指定では解除しない。
        current = {**current, "unresolved_records": terms["unresolved_records"]}
    unresolved, resolved, rx_blocks, blocked_rps, blocked_lines = _collect_unresolved(current, by_pos, by_rp)
    result = {"disabled": disabled, "header": {"entry_route": entry_route, "issued_on": issued_on, "dispensed_on": disp_on, "dispensed_on_not_used_as_issued_on": bool(disp_on and issued_on is None), "prescription_kind": pkind, "prescription_kind_unspecified": pkind == ""},
              "proposals": {"prep_groups": [], "pack_exclusions": [], "processing_candidates": []}, "comparisons": [], "conflicts": [], "holds": [], "unresolved_checks": unresolved, "resolved_records": resolved, "day_reconciliations": _reconcile_days(cur_lines), "continuation": _continuation(current, cur_lines, {})}
    if disabled:
        return result
    if previous is None or previous.get("voided_at") is not None or previous.get("status") == "cancelled":
        result["holds"].append({"scope": "prescription", "reason": "no_effective_previous"})
        return result
    _req(isinstance(prev_lines := previous.get("lines"), list) and (previous.get("mixes") is None or isinstance(previous.get("mixes"), list)) and previous.get("prescription_kind") in (None, "", "regular", "temporary") and all(previous.get(k) is None or positive(previous.get(k)) for k in ("patient_id", "source_key")) and all(previous.get(k) is None or isinstance(previous.get(k), str) for k in ("institution", "department")) and all(_mix_shape(m) for m in (previous.get("mixes") or ())), "previous.lines")
    reason = ("patient_mismatch" if not all(positive(rx.get("patient_id")) for rx in (current, previous)) or current.get("patient_id") != previous.get("patient_id") else "source_unknown" if any(rx.get("source_key") is None and not _norm(rx.get("institution")) for rx in (current, previous)) else "source_mismatch" if history.series_key(current.get("source_key"), current.get("institution"), current.get("department")) != history.series_key(previous.get("source_key"), previous.get("institution"), previous.get("department")) else None)
    if reason:
        result["holds"].append({"scope": "prescription", "reason": reason})
        return result
    prev_by_pos = {}
    for pl in prev_lines:
        _line_shape(pl, "previous.lines", prev_by_pos)
        prev_by_pos[pl["position"]] = history.comparison_line(pl)
    _req((raw_pg := previous.get("prep_groups")) is None or (isinstance(raw_pg, list) and all(not isinstance(g, dict) or positive(g.get("group_no")) for g in raw_pg) and len({g.get("group_no") for g in raw_pg if isinstance(g, dict)}) == len(raw_pg)), "previous.prep_groups")
    prev_groups = raw_pg or []
    occupied, processing_positions = set(), set()
    for g in prev_groups:
        _req(isinstance(g, dict) and positive(g.get("group_no")) and g.get("kind") in ("one_pack", "separate", *_PROC_KINDS) and isinstance(g.get("positions"), list) and bool(g["positions"]) and all(positive(p) and p in prev_by_pos for p in g["positions"]) and len(set(g["positions"])) == len(g["positions"]), "previous.prep_groups")
        if g.get("timings") is not None:
            _timings(g["timings"], f"previous.prep_groups.{g['group_no']}.timings")
        packing = g["kind"] in ("one_pack", "separate")
        cells = {(p, t) for p in g["positions"] for t in (g.get("timings") or prev_by_pos[p].get("timings") or ())} if packing else set()
        _req((packing and not occupied.intersection(cells) and all(not _norm(prev_by_pos[p].get("pack_exclusion")) for p in g["positions"])) or (not packing and not processing_positions.intersection(g["positions"])), "previous.prep_groups")
        (occupied if packing else processing_positions).update(cells if packing else g["positions"])
    prev_excl = {_pkey(pl) for pl in prev_lines if _norm(pl.get("pack_exclusion")) and _pkey(pl)}
    for it in unresolved:
        if (it["source"], it["record"], it["kind"]) != ("paper", "181", "one_pack"):
            continue
        if positive(it["rp_no"]):
            rows, reasons = by_rp.get(it["rp_no"], ()), blocked_rps[it["rp_no"]]
        elif it["scope"] == "line" and positive(it["position"]):
            rows, reasons = [by_pos[it["position"]]], blocked_lines[it["position"]]
        else:
            continue
        if any(_pkey(r) in prev_excl for r in rows):
            it["reason"] = "paper_181_pack_exclusion_conflict"
            reasons.add(it["reason"])
    # 原本の未解決行と今回だけの印は、時点を補っていない記録を根拠にする。
    by_pos = {n: history.comparison_line(row) for n, row in by_pos.items()}
    cur_lines = list(by_pos.values())
    matched, cur_to_prev, comps, holds, unique_previous = _match_lines(
        cur_lines, list(prev_by_pos.values()), line_matches, entry_route, current, previous, rx_blocks, blocked_rps, blocked_lines)
    result["continuation"] = _continuation(current, cur_lines, cur_to_prev)
    onetime_nos, onetime_lines = _onetime_exclusions(previous, prev_lines)
    prep_out, excl_out, proc_out, conflicts = [], [], [], []

    def _is_added(row, timing, members):
        pos = row["position"]
        if (pos in members or _excluded_line_reason(row, current) is not None
                or _norm(row.get("pack_exclusion")) or _prot(protected, pos, "packing", timing)):
            return False
        if not row.get("timings"):
            # 新しい薬の時点が不明なら、同じ包に加わらないとは決められない。
            return pos not in cur_to_prev
        if timing not in row["timings"]:
            return False
        if pos in cur_to_prev:
            pp = cur_to_prev[pos]
            return (pp, timing) not in occupied and timing not in (prev_by_pos[pp].get("timings") or ())
        return (unique_previous.get(pos), timing) not in occupied
    for g in prev_groups:
        gno, gkind, g_pos = g["group_no"], g.get("kind"), g["positions"]
        if "all" in onetime_nos or gno in onetime_nos or any(p in onetime_lines for p in g_pos):
            holds.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "reason": "onetime_or_period_limited_excluded"})
        elif gkind in _PROC_KINDS:
            for pp in g_pos:
                if (pc := matched.get(pp)) is not None:
                    (conflicts.append(_conflict("line", pc, "processing", org, by_pos[pc].get("original_prep") or org, gkind)) if (org := _prot(protected, pc, "processing"))
                     else proc_out.append({"position": pc, "kind": gkind, "previous_group_no": gno, "previous_position": pp, "requires_existing_approval": True, "approved": False}))
        elif gkind in ("one_pack", "separate"):
            for t in (g["timings"] if g.get("timings") else sorted(set.intersection(*(set(prev_by_pos[p].get("timings") or ()) for p in g_pos)))):
                members, missing, prots = [], [], []
                for pp in g_pos:
                    if (pc := matched.get(pp)) is None or t not in (by_pos[pc].get("timings") or ()):
                        missing.append(pp)
                    elif _norm(by_pos[pc].get("pack_exclusion")):
                        prots.append((pc, "original", {"pack_exclusion": by_pos[pc]["pack_exclusion"]}))
                    elif org := _prot(protected, pc, "packing", t):
                        prots.append((pc, org, by_pos[pc].get("original_prep") or org))
                    else:
                        members.append(pc)
                if prots:
                    conflicts.extend(_conflict("group", pc, "packing", org, val, gkind, previous_group_no=gno, timing=t) for pc, org, val in prots)
                elif missing:
                    comps.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "timing": t, "reason": "group_member_missing", "previous_positions": sorted(g_pos), "matched_positions": sorted(members), "missing_previous_positions": sorted(missing)})
                elif gkind == "one_pack" and len({by_pos[pc].get("days") for pc in members if positive(by_pos[pc].get("days"))}) > 1:
                    comps.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "timing": t, "reason": "group_days_mismatch", "previous_positions": sorted(g_pos), "matched_positions": sorted(members)})
                elif gkind == "one_pack" and (added := [r["position"] for r in cur_lines if _is_added(r, t, members)]):
                    comps.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "timing": t, "reason": "group_member_added", "previous_positions": sorted(g_pos), "matched_positions": sorted(members), "added_positions": sorted(added)})
                else:
                    prep_out.append({"kind": gkind, "positions": sorted(members), "timings": [t], "previous_group_no": gno, "origin": "previous_carryover_proposal"})
    for pp, pc in sorted(matched.items()):
        if not (pexcl := _norm(prev_by_pos[pp].get("pack_exclusion"))) or pexcl == "prn" or pexcl not in rp.PACK_EXCLUSIONS:
            continue
        pnote, cexcl, cnote = _norm(prev_by_pos[pp].get("pack_exclusion_note")), _norm(by_pos[pc].get("pack_exclusion")), _norm(by_pos[pc].get("pack_exclusion_note"))
        org = _prot(protected, pc, "pack_exclusion") or _prot(protected, pc, "packing", "*")
        if org or (cexcl and (cexcl != pexcl or (cnote and cnote != pnote))):
            conflicts.append(_conflict("line", pc, "pack_exclusion", org or "original", {"pack_exclusion": cexcl, "note": cnote} if cexcl else org, {"pack_exclusion": pexcl, "note": pnote}))
        elif pp in onetime_lines:
            holds.append({"position": pc, "previous_position": pp, "reason": "onetime_or_period_limited_excluded"})
        elif "all" not in onetime_nos and not (cexcl == pexcl and cnote == pnote):
            excl_out.append({"position": pc, "pack_exclusion": pexcl, "pack_exclusion_note": pnote, "previous_position": pp, "origin": "previous_carryover_proposal"})
    result.update(proposals={"prep_groups": prep_out, "pack_exclusions": excl_out, "processing_candidates": proc_out}, comparisons=comps, conflicts=conflicts, holds=holds)
    return result
