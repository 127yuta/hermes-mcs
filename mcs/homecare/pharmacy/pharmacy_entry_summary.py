"""処方入力画面の調剤・服用2行要約を排他集計・開始日別グループ・逆引き参照付きで純粋算出する（#1875）。

DB・現在時刻・タイムゾーンに依存せず入力を変更しない純粋読取モジュール。未取得・読込中・取得失敗を
変更0件へ丸めず、前回のみ薬の重複排除と入力不備・要再確認の分離、復旧フラグ disabled を提供する。"""
from __future__ import annotations

from homecare_records import InvalidFields, calendar_date
from pharmacy_medication_changes import SLOTS

_SLOT_RANK = {slot: i for i, slot in enumerate(SLOTS)}
_FETCH = {**dict.fromkeys(("not_fetched", "unfetched", "not_acquired", "pending_read"), "not_fetched"),
          **dict.fromkeys(("loading", "reading", "fetching"), "loading"), **dict.fromkeys(("failed", "error", "fetch_failed", "unavailable"), "failed")}
_OMIT = {**dict.fromkeys(("new_patient", "no_previous", "first_visit"), "new_patient"), **dict.fromkeys(("temporary", "temporary_only"), "temporary_only")}
_GLOBAL_UNCOMP = frozenset({"unreadable_direction", "unreadable_targets", "ambiguous"})
_METHOD_FIELDS = frozenset({"pack_exclusion", "one_pack", "separate_pack", "mixing", "mix_no", "crush", "processing", "packaging", "prep_group", "method", "dispensing_method"})
_DAYS_FIELDS, _RES_FIELDS = frozenset({"days", "times"}), frozenset({"residual_adjustment", "residual", "on_hand_days", "dispensed_days"})
_METHOD_IX, _RES_IX = frozenset({"packing", "processing", "mixing", "topical_mix", "powder_liquid_mix", "injection_mix"}), frozenset({"residual_adjustment", "residual"})
_CARRY_UNCOMP = frozenset({"history_unchecked", "packing_unconfirmed", "packing_unspecified", "composition_changed", "shared_packing", "limited_packing", "no_source"})
_EXCL_KINDS, _EXCL_REASONS = frozenset({"prn", "topical", "injection", "2", "3", "5"}), frozenset({"prn_not_eligible", "topical_not_eligible", "injection_not_eligible"})
_TEMP_ROLES, _TEMP_REASONS = frozenset({"temporary", "bridge"}), frozenset({"temporary_prescription", "non_continuable_role"})
_NEW_ROLES, _MANUAL = frozenset({"new", "added"}), frozenset({"existing_start_preserved", "existing_end_preserved", "individual_edit_preserved", "current_period"})
_UNDECIDED = frozenset({"period_unconfirmed", "previous_period_missing", "previous_period_unknown", "period_unknown", "history_unchecked", "issued_on_missing", "invalid_current_days", "unreadable_direction", "role_unconfirmed", "match_unconfirmed", "prescription_kind_not_regular"})
_REFS = ("dispensing_same", "dispensing_changed", "dispensing_uncomparable", "residual_adjustment", "previous_only_omitted", "previous_only_uncertain",
         "missing_inputs", "reconfirm", "admin_continuable", "admin_individual", "admin_temporary", "admin_undecided", "admin_excluded")


def _d(v):
    return v if isinstance(v, dict) else {}

def _pos(v):
    return type(v) is int and v > 0

def _vid(v):
    return _pos(v) or (isinstance(v, str) and bool(v.strip()))

def _timings(raw):
    seq = [raw] if isinstance(raw, str) else (raw if isinstance(raw, (list, tuple, set, frozenset)) else ())
    return sorted({t.strip() for t in seq if isinstance(t, str) and t.strip()}, key=lambda t: (_SLOT_RANK.get(t, 99), t))

def _ref(bucket, *, pos=None, rp_no=None, row_key=None, drug_name=None, timings=(), bases=(), source=None, **extra):
    return {"bucket": bucket, "position": pos, "rp_no": rp_no, "row_key": row_key, "drug_name": drug_name,
            "timings": _timings(timings), "basis_kinds": sorted(set(bases)), "source": source, **extra}

def _add_res(res_map, by_pos, pos, basis, ts=()):
    if pos in by_pos:
        slot = res_map.setdefault(pos, {"bases": set(), "timings": set()})
        slot["bases"].add(basis)
        slot["timings"].update(_timings(ts))

def _mark_drug(info, flag, bases, timings=()):
    info[flag] = True
    info["bases"].update((bases,) if isinstance(bases, str) else bases)
    info["timings"].update(_timings(timings))


def _source(src, *, prev_rx=None):
    s, p = _d(src), _d(prev_rx)
    pid = next((v for v in (s.get("prescription_id"), s.get("previous_prescription_id"), p.get("prescription_id")) if _vid(v)), None)
    pos = s.get("position") if _pos(s.get("position")) else s.get("previous_position")
    if not _vid(pid) or not _pos(pos):
        return None
    ver = next((v for v in (s.get("version"), s.get("prescription_version"), s.get("previous_version")) if _pos(v)), None)
    if ver is None and p.get("prescription_id") == pid and _pos(p.get("version")):
        ver = p["version"]
    stored = next((v for v in (s.get("stored_position"), s.get("previous_stored_position")) if _pos(v)), None)
    return {"prescription_id": pid, "version": ver, "position": pos, "stored_position": stored}


def _active_lines(current):
    raw = current.get("lines")
    if raw is None:
        return [], {}
    if not isinstance(raw, (list, tuple)):
        raise InvalidFields(["lines"])
    by_pos = {}
    for idx, line in enumerate(raw, 1):
        if not isinstance(line, dict):
            raise InvalidFields([f"lines.{idx}"])
        name = line.get("drug_name")
        if line.get("deleted") is True or (isinstance(name, str) and not name.strip()):
            continue
        pos, rp_no = line.get("position", idx), line.get("rp_no")
        if not _pos(pos) or (rp_no is not None and not _pos(rp_no)) or pos in by_pos:
            raise InvalidFields(["lines"])
        by_pos[pos] = {"position": pos, "rp_no": rp_no, "row_key": line.get("row_key", pos), "drug_name": name.strip() if isinstance(name, str) else None, "line": line}
    return [by_pos[p] for p in sorted(by_pos)], by_pos


def _line_pairs(comparison, active_pos):
    p2c, c2p, pairs = {}, {}, _d(comparison).get("line_pairs")
    raw = ([(int(k) if isinstance(k, str) and k.isdigit() else k, v) for k, v in pairs.items()] if isinstance(pairs, dict)
           else [(p[0], p[1]) if isinstance(p, (list, tuple)) and len(p) == 2 else (p.get("previous_position", p.get("prev")), p.get("position", p.get("curr")))
                 for p in (pairs or ()) if isinstance(p, (list, tuple, dict))])
    raw.extend((m.get("previous_position"), m.get("position")) for m in (_d(_d(comparison).get("marks")).get("lines") or ()) if isinstance(m, dict))
    for p, c in raw:
        if _pos(p) and _pos(c):
            p2c.setdefault(p, set()).add(c)
            c2p.setdefault(c, set()).add(p)
    unique = {p: c for p, cs in p2c.items() if len(cs) == 1 and (c := next(iter(cs))) in active_pos and len(c2p[c]) == 1}
    return unique, set(unique.values())


def _resolve_status(current, active, comparison, carryover):
    cmp_d = _d(comparison)
    raw = cmp_d.get("comparison_state") or cmp_d.get("status") or cmp_d.get("state") or ""
    st = raw.strip() if isinstance(raw, str) else ""
    if st in _FETCH:
        return _FETCH[st]
    if any(v == "failed" for v in _d(_d(carryover).get("history")).values()):
        return "failed"
    if current.get("prescription_kind") == "temporary" or _OMIT.get(st) == "temporary_only" or (active and all(r["line"].get("role") in _TEMP_ROLES or r["line"].get("line_kind") == "temporary" for r in active)):
        return "temporary_only"
    if current.get("is_new_patient") is True or _OMIT.get(st) == "new_patient":
        return "new_patient"
    if comparison is None:
        return "ready" if isinstance(_d(carryover).get("rows"), (list, tuple)) else "not_fetched"
    has_prev = bool(cmp_d.get("previous")) or cmp_d.get("has_previous") is True
    return "new_patient" if (not has_prev and st in ("", "ok", "ready") and not _d(cmp_d.get("marks")) and not cmp_d.get("omitted_candidates")) else "ready"


def _previous_only(comparison):
    cmp_d = _d(comparison)
    prev_rx, marks, entries, by_base = _d(cmp_d.get("previous")), _d(cmp_d.get("marks")), {}, {}
    for raw_list, basis in ((cmp_d.get("omitted_candidates"), "omitted_candidate"), (marks.get("missing"), "marks_missing")):
        for item in raw_list or ():
            if not isinstance(item, dict) or not (src := _source(item, prev_rx=prev_rx)):
                continue
            st, base, name = ("missing" if (item.get("state") or "missing") == "missing" else "uncertain"), (str(src["prescription_id"]), src["version"], src["position"]), (item.get("drug_name") or item.get("text") or None)
            hit = next((k for k in by_base.get(base, ()) if k[3] is None or src["stored_position"] is None or k[3] == src["stored_position"]), None)
            if hit is None:
                key = (*base, src["stored_position"])
                entries[key] = {"source": src, "state": st, "drug_name": name, "timings": set(_timings(item.get("timings"))), "bases": {basis}}
                by_base.setdefault(base, []).append(key)
                continue
            rec = entries[hit]
            if src["stored_position"] is not None and rec["source"]["stored_position"] is None:
                rec["source"]["stored_position"], new_k = src["stored_position"], (*base, src["stored_position"])
                entries[new_k], by_base[base] = entries.pop(hit), [new_k if k == hit else k for k in by_base[base]]
            rec["state"], rec["drug_name"] = ("uncertain" if st == "uncertain" else rec["state"]), (rec["drug_name"] or name)
            rec["timings"].update(_timings(item.get("timings")))
            rec["bases"].add(basis)
    items, omitted, uncertain = [], [], []
    for k in sorted(entries, key=lambda x: (x[0], x[1] or 0, x[2], x[3] or 0)):
        rec, unc = entries[k], entries[k]["state"] == "uncertain"
        items.append({"source": rec["source"], "state": "uncertain_match" if unc else "not_in_current", "drug_name": rec["drug_name"], "label": "前回との対応未確定" if unc else "今回処方に記載なし（前回のみ）"})
        (uncertain if unc else omitted).append(_ref("previous_only_uncertain" if unc else "previous_only_omitted", drug_name=rec["drug_name"], timings=rec["timings"], bases=rec["bases"], source=rec["source"]))
    return {"total_count": len(items), "omitted_count": len(omitted), "uncertain_count": len(uncertain), "asserted_discontinued": False, "items": items}, omitted, uncertain


def _collect_attention(current, active, by_pos, comparison, missing_inputs):
    if missing_inputs is not None and not isinstance(missing_inputs, (list, tuple)):
        raise InvalidFields(["missing_inputs"])
    rp_pos, res_map, reconfirm, missing, seen = {}, {}, [], [], set()
    for r in active:
        if r["rp_no"] is not None:
            rp_pos.setdefault(r["rp_no"], []).append(r["position"])
        if r["line"].get("residual_adjustment"):
            _add_res(res_map, by_pos, r["position"], "residual_adjustment", r["line"].get("timings"))
        if r["line"].get("_needsReconfirm") is True or r["line"].get("needs_reconfirm") is True:
            reconfirm.append(_ref("reconfirm", pos=r["position"], rp_no=r["rp_no"], row_key=r["row_key"], drug_name=r["drug_name"], timings=r["line"].get("timings"), bases=("needs_reconfirm",)))
    for it in [*(_d(current).get("residual_adjustments") or ()), *(_d(comparison).get("residual_adjustments") or ())]:
        if isinstance(it, dict) and _pos(it.get("position")):
            _add_res(res_map, by_pos, it["position"], it.get("basis") or "residual_adjustment", it.get("timings"))
    for idx, ix in enumerate(current.get("instructions") or (), 1):
        if not isinstance(ix, dict):
            continue
        ps = [p for p in (ix.get("positions") or ()) if p in by_pos] or ([ix["position"]] if _pos(ix.get("position")) and ix["position"] in by_pos else list(rp_pos.get(ix["rp_no"], ())) if _pos(ix.get("rp_no")) else [])
        for p in (ps if ix.get("kind") in _RES_IX else ()):
            _add_res(res_map, by_pos, p, ix["kind"], ix.get("timings"))
        if ix.get("_needsReconfirm") is True or ix.get("needs_reconfirm") is True:
            f, bases = (by_pos[ps[0]] if ps else None), {"needs_reconfirm"} | ({ix["kind"]} if isinstance(ix.get("kind"), str) and ix["kind"] else set())
            reconfirm.append(_ref("reconfirm", pos=f["position"] if f else None, rp_no=f["rp_no"] if f else (ix.get("rp_no") if _pos(ix.get("rp_no")) else None),
                                  row_key=f["row_key"] if f else None, drug_name=f["drug_name"] if f else None, timings=ix.get("timings"), bases=bases, source={"instruction_index": idx}, positions=sorted(set(ps))))
    for idx, it in enumerate(missing_inputs or (), 1):
        if not isinstance(it := ({"field": it.strip()} if isinstance(it, str) and it.strip() else it), dict):
            continue
        pos = it.get("position") if _pos(it.get("position")) and it.get("position") in by_pos else None
        row, field = by_pos.get(pos), (it.get("field").strip() if isinstance(it.get("field"), str) and it.get("field").strip() else f"item_{idx}")
        rp_no, reason = (row["rp_no"] if row else (it.get("rp_no") if _pos(it.get("rp_no")) else None)), (it.get("reason").strip() if isinstance(it.get("reason"), str) and it.get("reason").strip() else "missing_required")
        if (key := (pos, rp_no, field)) not in seen:
            seen.add(key)
            missing.append(_ref("missing_inputs", pos=pos, rp_no=rp_no, row_key=row["row_key"] if row else None, drug_name=row["drug_name"] if row else None, timings=it.get("timings"), bases=(reason, field)))
    return res_map, missing, reconfirm


def _targets(cur_l, prv_l, per, u_p2c, miss_prev):
    if cur_l:
        return [p for p in cur_l if p in per], False
    return ([], True) if not prv_l else ([u_p2c[p] for p in prv_l if p in u_p2c], any(p not in u_p2c and p not in miss_prev for p in prv_l))


def _dispensing(active, by_pos, comparison, carryover, status, res_map):
    carry_r = {r["position"]: r for r in (_d(carryover).get("rows") or ()) if isinstance(r, dict) and _pos(r.get("position"))}
    cmp_d, prev_rx = _d(comparison), _d(_d(comparison).get("previous"))
    u_p2c, paired = _line_pairs(comparison, by_pos)
    sources = {p: _source(carry_r[p].get("source")) for p in by_pos if p in carry_r}
    for p, c in u_p2c.items():
        sources.setdefault(c, _source({"position": p}, prev_rx=prev_rx))
    same_r, chg_r, uncomp_r, days_only = [], [], [], 0
    if status == "ready":
        marks, raw_st = _d(cmp_d.get("marks")), cmp_d.get("comparison_state")
        g_uncomp = raw_st in _GLOBAL_UNCOMP or (bool(cmp_d.get("previous")) and ((isinstance(raw_st, str) and raw_st not in ("", "ok", "ready")) or not isinstance(cmp_d.get("marks"), dict)))
        per = {p: {"state": "", "fields": set(), "changed": False, "uncomp": g_uncomp, "added": False, "ix_diff": False, "timings": set(), "bases": {"global_uncomparable"} if g_uncomp else set()} for p in by_pos}
        for m in marks.get("lines") or ():
            if isinstance(m, dict) and (pos := m.get("position")) in per:
                info, st = per[pos], m.get("state") or ""
                fs = {f["key"] if isinstance(f, dict) and isinstance(f.get("key"), str) else f for f in (m.get("fields") or ()) if isinstance(f, str) or (isinstance(f, dict) and isinstance(f.get("key"), str))}
                info["state"] = st
                info["fields"].update(fs)
                if fs & _RES_FIELDS:
                    _add_res(res_map, by_pos, pos, "residual_adjustment")
                if st in ("uncertain", "added"):
                    info["added"] = info["added"] or (st == "added")
                    _mark_drug(info, "uncomp", "added_no_previous" if st == "added" else "line_uncertain")
                if m.get("method_changed") is True or (fs & _METHOD_FIELDS):
                    _mark_drug(info, "changed", "line_method_change", m.get("timings"))
                if _pos(m.get("previous_position")):
                    sources[pos] = _source({"position": m["previous_position"]}, prev_rx=prev_rx) or sources.get(pos)
        miss_prev, unres_prior = {m["position"] for m in (marks.get("missing") or ()) if isinstance(m, dict) and m.get("state") == "missing" and _pos(m.get("position"))}, False
        for kind_name, rows in (("group_change", marks.get("groups")), ("mix_change", marks.get("mixes"))):
            for m in rows or ():
                if isinstance(m, dict) and m.get("state") != "same":
                    ts, unres = _targets(m.get("positions"), m.get("previous_positions"), per, u_p2c, miss_prev)
                    unres_prior, unc = unres_prior or unres, m.get("state") == "uncertain"
                    basis = f"{kind_name}_uncertain" if unc else (m["kind"] if isinstance(m.get("kind"), str) and m["kind"] else kind_name)
                    for pos in ts:
                        _mark_drug(per[pos], "uncomp" if unc else "changed", basis, m.get("timings"))
        for item in _d(cmp_d.get("instruction_comparison")).get("items") or ():
            if isinstance(item, dict) and item.get("status") != "same":
                kind, (ts, unres) = item.get("kind") or "", _targets(item.get("current_positions"), item.get("previous_positions"), per, u_p2c, miss_prev)
                if kind in _RES_IX:
                    for pos in ts:
                        _add_res(res_map, by_pos, pos, kind, item.get("timings"))
                elif kind in _METHOD_IX:
                    unres_prior, unc = unres_prior or unres, item.get("status") != "different" or bool(item.get("uncomparable_axes"))
                    for pos in ts:
                        per[pos]["ix_diff"] = True
                        _mark_drug(per[pos], "uncomp" if unc else "changed", f"{kind}_uncomparable" if unc else kind, item.get("timings"))
        for pos, crow in carry_r.items():
            for seg in (crow.get("packing") or () if pos in per else ()):
                if isinstance(seg, dict) and (rs := set(seg.get("reasons") or ())) & _CARRY_UNCOMP:
                    _mark_drug(per[pos], "uncomp", rs & _CARRY_UNCOMP, seg.get("timing"))
                elif isinstance(seg, dict) and comparison is None and seg.get("current") and seg.get("previous") and seg["current"] != seg["previous"]:
                    _mark_drug(per[pos], "changed", "carryover_packing_change", seg.get("timing"))
        for r in active:
            pos, info = r["position"], per[r["position"]]
            if unres_prior and pos not in paired and not info["added"]:
                _mark_drug(info, "uncomp", "unresolved_prior_method")
            if not info["uncomp"] and not info["changed"] and not info["ix_diff"] and info["state"] == "changed" and info["fields"] and info["fields"] <= (_DAYS_FIELDS | _RES_FIELDS) and (info["fields"] & _DAYS_FIELDS):
                days_only += 1
                info["bases"].add("days_only_diff")
            bucket = "dispensing_uncomparable" if info["uncomp"] else "dispensing_changed" if info["changed"] else "dispensing_same"
            if bucket == "dispensing_same" and not info["bases"]:
                info["bases"].add("same_method")
            (uncomp_r if bucket == "dispensing_uncomparable" else chg_r if bucket == "dispensing_changed" else same_r).append(_ref(bucket, pos=pos, rp_no=r["rp_no"], row_key=r["row_key"], drug_name=r["drug_name"], timings=info["timings"], bases=info["bases"], source=sources.get(pos)))
    rr = [_ref("residual_adjustment", pos=p, rp_no=by_pos[p]["rp_no"], row_key=by_pos[p]["row_key"], drug_name=by_pos[p]["drug_name"], timings=v["timings"], bases=v["bases"], source=sources.get(p)) for p, v in sorted(res_map.items())]
    ready = status == "ready"
    return {"status": status, "show_comparison": ready, "total_drugs": len(active), "same_count": len(same_r) if ready else None, "changed_count": len(chg_r) if ready else None, "uncomparable_count": len(uncomp_r) if ready else None, "residual_adjustment_count": len(rr), "days_only_diff_count": days_only}, same_r, chg_r, uncomp_r, rr, sources


def _administration(current, active, continuation, carryover, fetch_status, sources):
    cont_l = {r["position"]: r for r in (_d(continuation).get("lines") or ()) if isinstance(r, dict) and _pos(r.get("position"))}
    cont_rp = {((0, g["rp_no"], 0) if _pos(g.get("rp_no")) else (1, 0, (g.get("positions") or [0])[0])): g for g in (_d(continuation).get("rp_groups") or ()) if isinstance(g, dict)}
    carry_r = {r["position"]: r for r in (_d(carryover).get("rows") or ()) if isinstance(r, dict) and _pos(r.get("position"))}
    rp_map, buckets, s_groups = {}, {k: [] for k in _REFS[8:]}, {}
    for r in active:
        rp_map.setdefault((0, r["rp_no"], 0) if r["rp_no"] is not None else (1, 0, r["position"]), []).append(r)
    rx_kind, issued = current.get("prescription_kind"), current.get("issued_on") or _d(continuation).get("issued_on")
    ref_yr = int(issued[:4]) if isinstance(issued, str) and calendar_date(issued) else (current.get("reference_year") if _pos(current.get("reference_year")) else None)
    for key in sorted(rp_map):
        rows = rp_map[key]
        rp_no, positions, cg = rows[0]["rp_no"], [r["position"] for r in rows], cont_rp.get(key)
        roles, reasons, ts, rp_srcs, manual = set(), set(_d(cg).get("reasons") or ()), set(), [], False
        for r in rows:
            line, cl, cp = r["line"], _d(cont_l.get(r["position"])), _d(_d(carry_r.get(r["position"])).get("period"))
            lr = set(cl.get("reasons") or ()) | set(cp.get("reasons") or ())
            reasons.update(lr)
            ts.update(_timings(line.get("timings")))
            if src := sources.get(r["position"]) or _source(cl.get("basis")):
                rp_srcs.append(src)
            manual = manual or bool(line.get("manual_override") or line.get("individually_edited") or (lr & _MANUAL) or cp.get("origin") in ("manual", "cleared", "original"))
            form = line.get("form") or _d(line.get("direction")).get("form")
            roles.add("excluded" if line.get("line_kind") in _EXCL_KINDS or form in _EXCL_KINDS or (lr & _EXCL_REASONS)
                      else "temporary" if rx_kind == "temporary" or line.get("role") in _TEMP_ROLES or line.get("line_kind") == "temporary" or (lr & _TEMP_REASONS)
                      else "new" if line.get("role") in _NEW_ROLES or "new_or_added_line" in lr else "continue")
        started_on = None
        if len(roles) > 1 or roles == {"new"} or manual:
            bucket, tag = "admin_individual", ("rp_mixed_roles" if len(roles) > 1 else "new_or_added_line" if roles == {"new"} else "individual_specified")
            reasons.add(tag)
        elif roles in ({"excluded"}, {"temporary"}):
            bucket, tag = ("admin_excluded", "non_continuable_form") if roles == {"excluded"} else ("admin_temporary", "temporary_rp")
            reasons.add(tag)
        else:
            c_dates = ({cg.get("auto_started_on")} if cg and cg.get("decision") == "auto_initial" else {cl.get("auto_started_on") for p in positions if (cl := cont_l.get(p)) and cl.get("decision") == "auto_initial"})
            c_ok = continuation is not None and not continuation.get("provisional") and (cg["decision"] == "auto_initial" if cg else all(_d(cont_l.get(p)).get("decision") == "auto_initial" for p in positions)) and len(c_dates) == 1 and calendar_date(next(iter(c_dates)))
            k_ok = carryover is not None and all(_d(_d(carry_r.get(p)).get("period")).get("eligible") is True for p in positions)
            k_dates = {carry_r[p]["period"].get("next_start") for p in positions} if k_ok else set()
            k_ok, has_eval = k_ok and len(k_dates) == 1 and calendar_date(next(iter(k_dates))), cg is not None or any(p in cont_l or p in carry_r for p in positions)
            if fetch_status not in ("not_fetched", "loading", "failed") and has_eval and (c_dates == k_dates if continuation is not None and carryover is not None else True) and (c_ok if continuation is not None else True) and (k_ok if carryover is not None else True):
                bucket, started_on = "admin_continuable", next(iter(c_dates if continuation is not None else k_dates))
                reasons.add("continuable_next_day")
            elif fetch_status in ("not_fetched", "loading", "failed") or not has_eval or _d(continuation).get("provisional") or not rx_kind or (reasons and reasons <= _UNDECIDED):
                bucket = "admin_undecided"
                reasons.add(fetch_status if fetch_status in ("not_fetched", "loading", "failed") else "evaluation_pending" if not has_eval else "provisional" if (_d(continuation).get("provisional") or not rx_kind) else next(iter(reasons)))
            else:
                bucket = "admin_individual"
                if not reasons:
                    reasons.add("individual_review")
        if started_on:
            g = s_groups.setdefault(started_on, {"rp_nos": [], "positions": []})
            g["rp_nos"].append(rp_no)
            g["positions"].extend(positions)
        buckets[bucket].append(_ref(bucket, pos=positions[0], rp_no=rp_no, row_key=rows[0]["row_key"], drug_name=rows[0]["drug_name"], timings=ts, bases=reasons, source=rp_srcs[0] if rp_srcs else None, positions=positions, drugs=[r["drug_name"] for r in rows], started_on=started_on, sources=rp_srcs))
    yrs = {int(d[:4]) for d in s_groups}
    cross = len(yrs) > 1 or (ref_yr is not None and any(y != ref_yr for y in yrs))
    groups = [{"started_on": d, "rp_count": len(g["rp_nos"]), "rp_nos": g["rp_nos"], "positions": sorted(g["positions"]), "show_year": cross} for d, g in sorted(s_groups.items())]
    adm_st = fetch_status if fetch_status in ("not_fetched", "loading", "failed") and (fetch_status == "failed" or (continuation is None and carryover is None)) else "ready"
    return {"status": adm_st, "total_rps": len(rp_map), "continuable_count": len(buckets["admin_continuable"]), "individual_count": len(buckets["admin_individual"]), "temporary_count": len(buckets["admin_temporary"]), "undecided_count": len(buckets["admin_undecided"]), "excluded_count": len(buckets["admin_excluded"]), "crosses_year": cross, "start_date_groups": groups}, buckets


def summarize_entry(current, *, comparison=None, continuation=None, carryover=None, missing_inputs=None, disabled=False):
    """処方入力の調剤行・服用行の2行要約を排他集計・開始日別グループ・逆引き参照付きで純粋算出する。"""
    if type(disabled) is not bool:
        raise InvalidFields(["disabled"])
    if disabled:
        if current is not None and not isinstance(current, dict):
            raise InvalidFields(["current"])
        return {"disabled": True, "status": "disabled", "dispensing": None, "administration": None, "previous_only": None, "attention": None, "references": {k: [] for k in _REFS}}
    if not isinstance(current, dict) or any(v is not None and not isinstance(v, dict) for v in (comparison, continuation, carryover)):
        raise InvalidFields([k for k, v in (("current", current), ("comparison", comparison), ("continuation", continuation), ("carryover", carryover)) if (k == "current" and not isinstance(v, dict)) or (k != "current" and v is not None and not isinstance(v, dict))])
    active, by_pos = _active_lines(current)
    status = _resolve_status(current, active, comparison, carryover)
    prev_only, omitted_r, uncertain_r = _previous_only(comparison)
    res_map, missing_r, reconfirm_r = _collect_attention(current, active, by_pos, comparison, missing_inputs)
    disp, same_r, chg_r, uncomp_r, res_r, sources = _dispensing(active, by_pos, comparison, carryover, status, res_map)
    admin, admin_r = _administration(current, active, continuation, carryover, status, sources)
    return {"disabled": False, "status": status, "dispensing": disp, "administration": admin, "previous_only": prev_only, "attention": {"missing_input_count": len(missing_r), "reconfirm_count": len(reconfirm_r)},
            "references": {"dispensing_same": same_r, "dispensing_changed": chg_r, "dispensing_uncomparable": uncomp_r, "residual_adjustment": res_r, "previous_only_omitted": omitted_r, "previous_only_uncertain": uncertain_r, "missing_inputs": missing_r, "reconfirm": reconfirm_r, **admin_r}}
