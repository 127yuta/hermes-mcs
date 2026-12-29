"""紙QR・手帳QR・手入力の未指示調剤案に対し、前回調剤構成照合と未解決81/181/281保護を純粋計算で返す（#1873 / #1752-1）。"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import re
import unicodedata

from homecare_records import InvalidFields, calendar_date
from mcs_util import canonical, positive
import pharmacy_onetime_packaging as onetime
from pharmacy_read_draft import drug_name_conflict
import pharmacy_rp as rp

ENTRY_ROUTES = frozenset({"previous_do", "manual", "paper_qr", "techo_qr"})
_PROTECTIONS = frozenset({"original", "manual", "cleared"})
_NON_CONT_ROLES = frozenset({"temporary", "bridge", "new", "added"})
_EXCLUDED_KINDS = frozenset({"prn", "topical", "injection", "other"})
_PROC_KINDS = frozenset({"crush", "split", "simple_suspension"})
_STRENGTH_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:万単位|単位|mg|μg|ug|mcg|g|ml|l|%|iu|meq|mmol|cm|mm)?", re.I)

def _req(cond, field):
    if not cond:
        raise InvalidFields([field])

def _norm(text):
    return unicodedata.normalize("NFKC", text).strip() if isinstance(text, str) else ""

def _frac(v):
    if type(v) is bool or v is None:
        return None
    if isinstance(v, (int, Fraction)):
        return Fraction(v)
    try:
        return Fraction(v.strip()) if isinstance(v, str) and v.strip() else None
    except ValueError:
        return None

def _timings(raw, field):
    _req(isinstance(raw, list), field)
    bad = []
    cleaned = rp.clean_timings(raw, bad)
    _req(not bad and len(cleaned) == len(raw), field)
    return cleaned

def _dosage(line):
    d = line.get("dosage")
    amt, unit, pot = ((_frac(d.get("amount")), _norm(d.get("unit")), _norm(d.get("potency"))) if isinstance(d, dict) else (_frac(line.get("daily_quantity")), _norm(line.get("quantity_unit")), ""))
    return (amt, unit, pot) if amt is not None and unit else None

def _usage_sig(line):
    d = line.get("direction")
    code, form = (_norm(d.get("code")), _norm(d.get("form"))) if isinstance(d, dict) else ("", _norm(line.get("form")))
    supps = tuple(sorted((_norm(s.get("kind")), _norm(s.get("text"))) for s in (d.get("supplements") or ()) if isinstance(s, dict))) if isinstance(d, dict) else ()
    key = code or _norm(line.get("usage"))
    return (key, form, line.get("per_day") if positive(line.get("per_day")) else None, line.get("interval_days") if positive(line.get("interval_days")) else None, supps) if key else None

def _pkey(line):
    cs, code = _norm(line.get("code_system")), _norm(line.get("drug_code"))
    return (cs, code) if cs and code else None

def _diff_strength(a, b):
    na, nb = _norm(a), _norm(b)
    if not (na and nb) or drug_name_conflict(na, nb) != "strength":
        return False
    sa, sb = _STRENGTH_RE.sub("", na).casefold(), _STRENGTH_RE.sub("", nb).casefold()
    return bool(sa) and sa == sb and _STRENGTH_RE.findall(na) != _STRENGTH_RE.findall(nb)

def _is_inj_pca(line):
    d = line.get("direction")
    return bool(line.get("line_kind") == "injection" or (_norm(d.get("form")) if isinstance(d, dict) else _norm(line.get("form"))) == "5"
                or _norm(line.get("route")) in rp.ROUTES or line.get("narcotic_pca") or line.get("continuous_infusion"))

def _is_mixing(line, rx):
    pos, rp_no = line.get("position"), line.get("rp_no")
    return bool(line.get("mixing") or positive(line.get("mix_no")) or any(
        isinstance(m, dict) and (m.get("rp_no") == rp_no or (isinstance(m.get("positions"), list) and pos in m["positions"])) for m in (rx.get("mixes") or ())))

def _is_unread(line, route):
    st = line.get("field_states")
    return bool(line.get("unreadable_direction") or line.get("read_state") == "unread_or_unknown"
                or (isinstance(st, dict) and any(v == "unread_or_unknown" for v in st.values()))
                or (route in ("paper_qr", "techo_qr") and ((not _norm(line.get("drug_name")) and not _pkey(line)) or _usage_sig(line) is None
                                                           or _dosage(line) is None or (line.get("line_kind") == "regular" and not positive(line.get("days"))))))

def _prot(protected, pos, cat, timing=None):
    if (entry := protected.get(pos)) is None:
        return None
    _req(isinstance(entry, dict), "protected")
    if (val := entry.get(cat)) is None:
        return None
    if isinstance(val, str):
        _req(val in _PROTECTIONS, "protected")
        return val
    _req(isinstance(val, dict), "protected")
    tval = val.get(timing) if timing is not None else None
    _req(tval is None or (isinstance(tval, str) and tval in _PROTECTIONS), "protected")
    return tval

def _collect_unresolved(current, previous, by_pos, by_rp):
    """未解決の紙81/181/281・手帳281/311・分割調剤今回量不明・#1765元行対応不能を引継ぎで消さず保持する。"""
    unresolved, resolved, rx_blocks, blocked_rps, blocked_lines = [], [], set(), {}, {}

    def _add(src, code, scope, rp_no, pos, kind, reason, target="auto"):
        unresolved.append({"source": src, "record": code, "scope": scope, "rp_no": rp_no, "position": pos, "kind": kind, "reason": reason, "cleared_by_carryover": False})
        (blocked_lines.setdefault(pos, set()).add(reason) if (target == "line" or (target == "auto" and positive(pos)))
         else blocked_rps.setdefault(rp_no, set()).add(reason) if (target == "rp" or (target == "auto" and positive(rp_no))) else rx_blocks.add("all"))

    _req((raw_recs := current.get("unresolved_records")) is None or isinstance(raw_recs, list), "unresolved_records")
    for rec in raw_recs or ():
        _req(isinstance(rec, dict), "unresolved_records")
        if rec.get("resolved") is True and rec.get("resolution_kind") in ("inquiry_confirmed", "staff_resolved") and _norm(rec.get("resolved_by")):
            resolved.append(deepcopy(rec))
            continue
        src, code, scope, rp_no, pos, kind = str(rec.get("source") or "unknown"), str(rec.get("record") or ""), rec.get("scope"), rec.get("rp_no"), rec.get("position"), rec.get("kind") or ""
        if src == "paper" and code == "81":
            unk = scope in (None, "prescription", "unknown") or (not positive(rp_no) and not positive(pos))
            _add("paper", "81", scope or "unknown", rp_no, pos, kind, "paper_81_target_unknown" if unk else "paper_81_unresolved", "all" if unk else "auto")
        elif src == "paper" and code == "181":
            excl = any(_norm(r.get("pack_exclusion")) for r in (by_rp.get(rp_no, ()) if positive(rp_no) else ())) or bool(rec.get("conflicts_pack_exclusion"))
            _add("paper", "181", "rp" if positive(rp_no) else (scope or "unknown"), rp_no, pos, kind,
                 "paper_181_pack_exclusion_conflict" if (kind == "one_pack" and excl) else "paper_181_unresolved", "rp" if positive(rp_no) else "all")
        elif src == "paper" and code == "281":
            _add("paper", "281", "line" if positive(pos) else (scope or "unknown"), rp_no, pos, kind, "paper_281_drug_unresolved")
        elif src == "techo" and code in ("281", "311"):
            _add("techo", code, scope or ("line" if code == "281" else "rp"), rp_no, pos, kind, f"techo_{code}_unresolved")
        else:
            _add(src, code, scope or "unknown", rp_no, pos, kind, f"{src}_{code or 'unknown'}_unresolved", "all")

    if current.get("split_dispensing_unknown") is True:
        _add("paper", "63", "prescription", None, None, "split_dispensing", "split_dispensing_quantity_unknown", "all")
    for pos, row in by_pos.items():
        if row.get("split_dispensing_unknown") is True:
            _add("paper", "63", "line", row.get("rp_no"), pos, "split_dispensing", "split_dispensing_quantity_unknown", "line")
        if row.get("split_origin_ambiguous") is True or row.get("original_line_unresolved") is True:
            _add("split_trace", "1765", "line", row.get("rp_no"), pos, "origin_trace", "split_origin_ambiguous", "line")
    _req((raw_trace := current.get("split_trace")) is None or isinstance(raw_trace, list), "split_trace")
    for it in raw_trace or ():
        if isinstance(it, dict) and positive(it.get("line_no")) and it.get("original_line") is None and "split_origin_ambiguous" not in blocked_lines.get(it["line_no"], ()):
            _add("split_trace", "1765", "line", by_pos.get(it["line_no"], {}).get("rp_no"), it["line_no"], "origin_trace", "split_origin_ambiguous", "line")
    if isinstance(previous, dict):
        prev_excl = {_pkey(pl) for pl in (previous.get("lines") or ()) if isinstance(pl, dict) and _norm(pl.get("pack_exclusion")) and _pkey(pl)}
        for it in unresolved:
            if it["source"] == "paper" and it["record"] == "181" and it["kind"] == "one_pack" and positive(it["rp_no"]) and any(_pkey(r) in prev_excl for r in by_rp.get(it["rp_no"], ())):
                it["reason"] = "paper_181_pack_exclusion_conflict"
                blocked_rps.setdefault(it["rp_no"], set()).add("paper_181_pack_exclusion_conflict")
    return unresolved, resolved, rx_blocks, blocked_rps, blocked_lines

def _reconcile_days(lines):
    out = []
    for row in lines:
        pdays, inq, disp, techo = (row.get(k) for k in ("paper_days", "inquiry_change", "dispense_event", "techo_arrival"))
        if pdays is None and inq is None and disp is None and techo is None:
            continue
        base = pdays if positive(pdays) else (row.get("days") if positive(row.get("days")) else None)
        tdays = techo.get("dispensed_days") if isinstance(techo, dict) and positive(techo.get("dispensed_days")) else None
        if isinstance(inq, dict) and inq.get("status") == "confirmed" and inq.get("prescriber_confirmed") is True and positive(inq.get("effective_days")):
            eff = inq["effective_days"]
            out.append({"position": row["position"], "case_kind": "inquiry_adjusted_days", "paper_days": base, "prescribed_days": eff,
                        "dispensed_days": tdays or eff, "days_rewrite_blocked": False, "techo_matches_effective_days": tdays in (None, eff), "inquiry_id": inq.get("inquiry_id")})
        elif (isinstance(disp, dict) and positive(disp.get("dispensed_days")) and base is not None and disp["dispensed_days"] != base) or (tdays is not None and base is not None and tdays != base):
            out.append({"position": row["position"], "case_kind": "dispense_only_shortened", "paper_days": base, "prescribed_days": base,
                        "dispensed_days": tdays or disp["dispensed_days"], "days_rewrite_blocked": True, "techo_matches_effective_days": False,
                        "reason": "inquiry_unconfirmed_days_preserved" if inq is not None else "dispense_result_does_not_rewrite_prescribed_days"})
    return out

def _match_lines(cur_lines, prev_lines, explicit, route, current, previous, rx_blocks, blocked_rps, blocked_lines):
    prev_by_pos, prev_by_key, cur_by_key = {r["position"]: r for r in prev_lines}, {}, {}
    for r in prev_lines:
        if (k := _pkey(r)) is not None:
            prev_by_key.setdefault(k, []).append(r["position"])
    for r in cur_lines:
        if r.get("line_kind") not in _EXCLUDED_KINDS and _norm(r.get("role")) not in ("temporary", "bridge") and (k := _pkey(r)) is not None:
            cur_by_key.setdefault(k, []).append(r["position"])
    _req(explicit is None or isinstance(explicit, (dict, list)), "line_matches")
    exp_map = ({k: ({"previous_position": v, "status": "unique"} if positive(v) else (v if isinstance(v, dict) else {"status": "invalid"})) for k, v in explicit.items() if positive(k)}
               if isinstance(explicit, dict) else {it["position"]: it for it in (explicit or ()) if isinstance(it, dict) and positive(it.get("position"))})
    matched, cur_to_prev, comps, holds, used_prev = {}, {}, [], [], set()
    for r in cur_lines:
        pos, rp_no = r["position"], r.get("rp_no")
        if pre := ("injection_or_pca_excluded" if _is_inj_pca(r) else "mixing_ratio_excluded" if _is_mixing(r, current)
                   else f"{r['line_kind']}_excluded" if r.get("line_kind") in _EXCLUDED_KINDS
                   else "temporary_role_excluded" if _norm(r.get("role")) in ("temporary", "bridge")
                   else "unread_or_unknown" if _is_unread(r, route) else None):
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
        elif key and len(prev_by_key.get(key, ())) == 1 and len(cur_by_key.get(key, ())) == 1:
            prev_pos = prev_by_key[key][0]
        elif key and len(prev_by_key.get(key, ())) > 1:
            holds.append({"position": pos, "reason": "ambiguous_previous_match"})
            continue
        else:
            hits = [pl["position"] for pl in prev_lines if _diff_strength(r.get("drug_name"), pl.get("drug_name"))]
            (comps.append({"scope": "line", "position": pos, "previous_positions": hits, "reason": "same_name_different_strength"})
             if hits else holds.append({"position": pos, "reason": "initial_no_previous"}))
            continue
        pl = prev_by_pos.get(prev_pos)
        if pl is None or prev_pos in used_prev or _is_inj_pca(pl) or _is_mixing(pl, previous):
            holds.append({"position": pos, "previous_position": prev_pos, "reason": "ambiguous_previous_match" if (pl is None or prev_pos in used_prev)
                          else "injection_or_pca_excluded" if _is_inj_pca(pl) else "mixing_ratio_excluded"})
            continue
        cn, pn, pk = _norm(r.get("drug_name")), _norm(pl.get("drug_name")), _pkey(pl)
        if bad := ("same_name_different_strength" if _diff_strength(cn, pn) or (r.get("strength") and pl.get("strength") and r["strength"] != pl["strength"])
                   else "product_mismatch" if (key and pk and key != pk) or (cn and pn and drug_name_conflict(cn, pn) == "name")
                   else "dosage_changed" if _dosage(r) != _dosage(pl) else "usage_changed" if _usage_sig(r) != _usage_sig(pl) else None):
            comps.append({"scope": "line", "position": pos, "previous_position": prev_pos, "reason": bad})
        else:
            used_prev.add(prev_pos)
            matched[prev_pos], cur_to_prev[pos] = pos, prev_pos
    return matched, cur_to_prev, comps, holds, prev_by_key

def _onetime_nos(previous):
    excluded = set()
    if previous.get("onetime") is not None and onetime.classify(previous) in ("onetime", "expired"):
        targets = previous["onetime"].get("targets") if isinstance(previous["onetime"], dict) else None
        if not isinstance(targets, list) or not targets:
            return {"all"}
        excluded.update(t["group_no"] for t in targets if isinstance(t, dict) and positive(t.get("group_no")))
    excluded.update(g["group_no"] for g in (previous.get("prep_groups") or ()) if isinstance(g, dict) and positive(g.get("group_no")) and any(g.get(k) for k in ("onetime", "temporary", "starts_on", "ends_on")))
    excluded.update(ref["number"] for inst in (previous.get("instructions") or ())
                    if isinstance(inst, dict) and inst.get("kind") in ("packing", "processing") and any(inst.get(k) for k in ("starts_on", "ends_on", "temporary"))
                    for ref in (inst.get("targets") or ()) if isinstance(ref, dict) and ref.get("scope") == "group" and positive(ref.get("number")))
    return excluded

def _continuation(current, cur_lines, cur_to_prev):
    kind = _norm(current.get("prescription_kind"))
    return [{"position": r["position"], "eligible": reason is None, "reason": reason, **({"previous_position": cur_to_prev[r["position"]]} if reason is None else {})}
            for r in cur_lines for reason in (
                "prescription_kind_unspecified" if not kind else "prescription_kind_not_regular" if kind != "regular"
                else "same_ingredient_prn_excluded" if r.get("line_kind") == "prn" else "temporary_in_regular_excluded" if _norm(r.get("role")) in _NON_CONT_ROLES
                else "non_regular_line_excluded" if r.get("line_kind") != "regular" else "no_confirmed_previous_line" if r["position"] not in cur_to_prev else None,)]

def plan_read_carryover(current, previous, *, entry_route, protected=None, line_matches=None, disabled=False):
    """紙QR・手帳QR・手入力・前回Doの未指示調剤案を副作用なしで算出する。"""
    _req(isinstance(current, dict) and isinstance(current.get("lines"), list), "current")
    _req(isinstance(entry_route, str) and entry_route in ENTRY_ROUTES and type(disabled) is bool, "entry_route")
    _req((protected is None or isinstance(protected, dict)) and (current.get("mixes") is None or isinstance(current.get("mixes"), list)), "protected")
    protected, cur_lines, by_pos, by_rp = protected or {}, current["lines"], {}, {}
    for row in cur_lines:
        _req(isinstance(row, dict) and positive(row.get("position")) and row["position"] not in by_pos, "lines")
        if row.get("timings") is not None:
            _timings(row["timings"], f"lines.{row['position']}.timings")
        by_pos[row["position"]] = row
        if positive(row.get("rp_no")):
            by_rp.setdefault(row["rp_no"], []).append(row)

    issued_on = current.get("issued_on") if calendar_date(current.get("issued_on")) else None
    disp_on = current.get("dispensed_on") if calendar_date(current.get("dispensed_on")) else None
    pkind = _norm(current.get("prescription_kind"))
    unresolved, resolved, rx_blocks, blocked_rps, blocked_lines = _collect_unresolved(current, previous, by_pos, by_rp)
    result = {"disabled": disabled, "header": {"entry_route": entry_route, "issued_on": issued_on, "dispensed_on": disp_on,
              "dispensed_on_not_used_as_issued_on": bool(disp_on and issued_on is None), "prescription_kind": pkind, "prescription_kind_unspecified": pkind == ""},
              "proposals": {"prep_groups": [], "pack_exclusions": [], "processing_candidates": []}, "comparisons": [], "conflicts": [], "holds": [],
              "unresolved_checks": unresolved, "resolved_records": resolved, "day_reconciliations": _reconcile_days(cur_lines),
              "continuation": _continuation(current, cur_lines, {})}
    if disabled:
        return result
    if not isinstance(previous, dict) or previous.get("voided_at") is not None or previous.get("status") == "cancelled":
        result["holds"].append({"scope": "prescription", "reason": "no_effective_previous"})
        return result
    for key, reason in (("patient_id", "patient_mismatch"), ("source_key", "source_mismatch")):
        if current.get(key) is not None and previous.get(key) is not None and canonical(current[key]) != canonical(previous[key]):
            result["holds"].append({"scope": "prescription", "reason": reason})
            return result
    _req(isinstance(prev_lines := previous.get("lines"), list), "previous.lines")
    prev_by_pos = {}
    for pl in prev_lines:
        _req(isinstance(pl, dict) and positive(pl.get("position")) and pl["position"] not in prev_by_pos, "previous.lines")
        prev_by_pos[pl["position"]] = pl
    matched, cur_to_prev, comps, holds, prev_by_key = _match_lines(cur_lines, prev_lines, line_matches, entry_route, current, previous, rx_blocks, blocked_rps, blocked_lines)
    result["continuation"] = _continuation(current, cur_lines, cur_to_prev)
    onetime_nos, prep_out, excl_out, proc_out, conflicts = _onetime_nos(previous), [], [], [], []
    _req(isinstance(prev_groups := previous.get("prep_groups") or (), (list, tuple)), "previous.prep_groups")
    prev_grouped = {(p, t) for g in prev_groups if isinstance(g, dict) and g.get("kind") in ("one_pack", "separate")
                    for p in (g.get("positions") or ()) for t in (g.get("timings") or prev_by_pos.get(p, {}).get("timings") or ())}

    def _is_added(row, timing, members):
        pos = row["position"]
        if (pos in members or row.get("line_kind") != "regular" or _is_inj_pca(row) or _is_mixing(row, current) or _norm(row.get("pack_exclusion"))
                or _norm(row.get("role")) in ("temporary", "bridge") or timing not in (row.get("timings") or ()) or _prot(protected, pos, "packing", timing)):
            return False
        if pos in cur_to_prev:
            return (cur_to_prev[pos], timing) not in prev_grouped and timing not in (prev_by_pos[cur_to_prev[pos]].get("timings") or ())
        return not ((key := _pkey(row)) and any((pp, timing) in prev_grouped for pp in prev_by_key.get(key, ())))

    for g in prev_groups:
        if not isinstance(g, dict) or not positive(g.get("group_no")) or not (g_pos := [p for p in (g.get("positions") or ()) if positive(p) and p in prev_by_pos]):
            continue
        gno, gkind = g["group_no"], g.get("kind")
        if "all" in onetime_nos or gno in onetime_nos:
            holds.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "reason": "onetime_or_period_limited_excluded"})
        elif gkind in _PROC_KINDS:
            for pp in g_pos:
                if (pc := matched.get(pp)) is not None:
                    (conflicts.append({"scope": "line", "position": pc, "category": "processing", "current_origin": org, "previous_value": gkind, "resolution": "keep_current"})
                     if (org := _prot(protected, pc, "processing")) else proc_out.append({"position": pc, "kind": gkind, "previous_group_no": gno, "previous_position": pp, "requires_existing_approval": True, "approved": False}))
        elif gkind in ("one_pack", "separate"):
            g_timings = _timings(g["timings"], f"previous.prep_groups.{gno}.timings") if g.get("timings") else sorted(set.intersection(*(set(prev_by_pos[p].get("timings") or ()) for p in g_pos)))
            for t in g_timings:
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
                    conflicts.extend({"scope": "group", "previous_group_no": gno, "position": pc, "timing": t, "category": "packing", "current_origin": org, "current_value": val, "previous_origin": "previous_prescription", "previous_value": gkind, "resolution": "keep_current"} for pc, org, val in prots)
                elif missing:
                    comps.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "timing": t, "reason": "group_member_missing", "previous_positions": sorted(g_pos), "matched_positions": sorted(members), "missing_previous_positions": sorted(missing)})
                elif gkind == "one_pack" and (added := [r["position"] for r in cur_lines if _is_added(r, t, members)]):
                    comps.append({"scope": "group", "previous_group_no": gno, "kind": gkind, "timing": t, "reason": "group_member_added", "previous_positions": sorted(g_pos), "matched_positions": sorted(members), "added_positions": sorted(added)})
                else:
                    prep_out.append({"kind": gkind, "positions": sorted(members), "timings": [t], "previous_group_no": gno, "origin": "previous_carryover_proposal"})

    for pp, pc in sorted(matched.items()):
        if not (pexcl := _norm(prev_by_pos[pp].get("pack_exclusion"))) or pexcl == "prn" or pexcl not in rp.PACK_EXCLUSIONS:
            continue
        org, cexcl = _prot(protected, pc, "pack_exclusion"), _norm(by_pos[pc].get("pack_exclusion"))
        (conflicts.append({"scope": "line", "position": pc, "category": "pack_exclusion", "current_origin": org or "original", "current_value": cexcl or org, "previous_origin": "previous_prescription", "previous_value": pexcl, "resolution": "keep_current"})
         if (org or (cexcl and cexcl != pexcl)) else excl_out.append({"position": pc, "pack_exclusion": pexcl, "pack_exclusion_note": _norm(prev_by_pos[pp].get("pack_exclusion_note")), "previous_position": pp, "origin": "previous_carryover_proposal"}))
    result.update(proposals={"prep_groups": prep_out, "pack_exclusions": excl_out, "processing_candidates": proc_out}, comparisons=comps, conflicts=conflicts, holds=holds)
    return result
