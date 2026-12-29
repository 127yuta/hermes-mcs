"""処方入力画面の調剤・服用2行要約を排他集計・開始日別グループ・逆引き参照付きで純粋算出する（#1875）。

DB・現在時刻・タイムゾーンに依存せず入力を変更しない純粋読取モジュール。未取得・読込中・取得失敗・
比較相手なしを変更0件へ丸めず、4区分排他集計・前回のみ薬重複排除・逆引き参照・disabled を提供する。"""
from __future__ import annotations

from homecare_records import InvalidFields, calendar_date
from pharmacy_medication_changes import SLOTS
from pharmacy_usage import TIMING_WORDS

_SLOT_RANK = {slot: i for i, slot in enumerate(SLOTS)}
_WORD_TO_SLOT = {w: k for k, w in TIMING_WORDS.items()}
_EMPTY_TIMING = frozenset({"", "（空）", "なし"})
_FETCH = {"not_fetched": "not_fetched", "pending_read": "not_fetched", "loading": "loading", "reading": "loading",
          "failed": "failed", "unavailable": "failed"}
_OMIT = {"first": "new_patient", "temporary": "temporary_only", "unlinked": "no_comparison",
         "no_same_source": "no_comparison"}
_MARK_STATES = frozenset({"same", "changed", "added", "uncertain"})
_GLOBAL_UNCOMP = frozenset({"unreadable_direction", "unreadable_targets", "ambiguous"})
_METHOD_FIELDS = frozenset({"pack_exclusion", "one_pack", "separate_pack", "mixing", "mix_no", "crush", "processing",
                            "packaging", "prep_group", "method", "dispensing_method"})
_DAYS_FIELDS = frozenset({"days", "times", "total"})
_RES_FIELDS = frozenset({"residual_adjustment", "residual", "on_hand_days", "dispensed_days"})
_METHOD_IX = frozenset({"packing", "processing", "mixing", "topical_mix", "powder_liquid_mix", "injection_mix"})
_RES_IX = frozenset({"residual_adjustment", "residual"})
_CARRY_UNCOMP = frozenset({"history_unchecked", "packing_unconfirmed", "composition_changed", "shared_packing",
                           "limited_packing", "no_source", "processing_review", "mix_unknown", "packing_conflict"})
_CARRY_BENIGN = frozenset({"packing_unspecified", "current_packing"})
_EXCL_KINDS = frozenset({"prn", "topical", "injection", "2", "3", "5"})
_EXCL_REASONS = frozenset({"prn_not_eligible", "topical_not_eligible", "injection_not_eligible"})
_TEMP_ROLES = frozenset({"temporary", "bridge"})
_TEMP_REASONS = frozenset({"temporary_prescription", "non_continuable_role"})
_NEW_ROLES = frozenset({"new", "added"})
_MANUAL = frozenset({"existing_start_preserved", "existing_end_preserved", "individual_edit_preserved", "current_period"})
_UNDECIDED = frozenset({"period_unconfirmed", "previous_period_missing", "previous_period_unknown", "period_unknown",
                        "history_unchecked", "issued_on_missing", "invalid_current_days", "unreadable_direction",
                        "role_unconfirmed", "match_unconfirmed", "prescription_kind_not_regular"})
_REFS = ("dispensing_same", "dispensing_changed", "new_only", "dispensing_uncomparable", "residual_adjustment",
         "previous_only_omitted", "previous_only_uncertain", "missing_inputs", "reconfirm", "admin_continuable",
         "admin_individual", "admin_temporary", "admin_undecided", "admin_excluded")

def _pos(v):
    return type(v) is int and v > 0

def _vid(v):
    return _pos(v) or (isinstance(v, str) and bool(v.strip()))

def _chk(cond, field, val=None):
    if not cond:
        raise InvalidFields([field])
    return val

def _dict_opt(v, field):
    return {} if v is None else _chk(isinstance(v, dict), field, v)

def _seq(v, field, kind=dict):
    return () if v is None else _chk(isinstance(v, (list, tuple)) and (kind is None or all(isinstance(x, kind) for x in v)), field, v)

def _pos_opt(v, field):
    return None if v is None else _chk(_pos(v), field, v)

def _pos_seq(v, field):
    items = _seq(v, field, None)
    return _chk(all(_pos(x) for x in items), field, list(items))

def _str_opt(v, field):
    return None if v is None else _chk(isinstance(v, str), field, v)

def _str_set(v, field):
    if v is None:
        return set()
    _chk(isinstance(v, (list, tuple, set, frozenset)) and all(isinstance(x, str) for x in v), field)
    return set(v)

def _timings(raw):
    seq = (raw,) if isinstance(raw, str) else (raw if isinstance(raw, (list, tuple, set, frozenset)) else ())
    words = (p.strip() for s in seq if isinstance(s, str) for p in s.replace("、", "・").replace(",", "・").split("・"))
    toks = {_WORD_TO_SLOT.get(t, t) for t in words if t and t not in _EMPTY_TIMING}
    return sorted(toks, key=lambda t: (_SLOT_RANK.get(t, 99), t))

def _mark_meta(m):
    fs, vals = set(), [m.get("timings")]
    for f in _seq(m.get("fields"), "marks", None):
        if isinstance(f, str):
            fs.add(f)
        elif isinstance(f, dict):
            if (k := _str_opt(f.get("key"), "marks")) is not None:
                fs.add(k)
            if k == "timings":
                vals.extend((f.get("before"), f.get("after"), f.get("value")))
        else:
            raise InvalidFields(["marks"])
    return fs, [t for v in vals for t in _timings(v)]

def _ref(bucket, *, pos=None, rp_no=None, row_key=None, drug_name=None, timings=(), bases=(), source=None, **extra):
    return {"bucket": bucket, "position": pos, "rp_no": rp_no, "row_key": row_key, "drug_name": drug_name,
            "timings": _timings(timings), "basis_kinds": sorted(set(bases)), "source": source, **extra}

def _row_ref(bucket, row, **kw):
    """内部の照合番号ではなく、行が持つ保存位置を参照へ出す。"""
    return _ref(bucket, pos=row["position"], rp_no=row["rp_no"], row_key=row["row_key"], drug_name=row["drug_name"], **kw)

def _add_res(res_map, by_pos, pos, basis, ts=()):
    if pos in by_pos:
        slot = res_map.setdefault(pos, {"bases": set(), "timings": set()})
        slot["bases"].add(basis)
        slot["timings"].update(_timings(ts))

def _mark_drug(info, flag, bases, timings=()):
    info[flag] = True
    info["bases"].update((bases,) if isinstance(bases, str) else bases)
    info["timings"].update(_timings(timings))

def _cmp_state(cmp_d):
    raw = [_str_opt(cmp_d.get(k), "comparison") for k in ("comparison_state", "status", "state")]
    vals = [v.strip() for v in raw if v and v.strip()]
    return next((v for v in vals if _FETCH.get(v) == "failed"), vals[0] if vals else "")

def _source(src, *, prev_rx=None):
    s, p = (src if isinstance(src, dict) else {}), (prev_rx if isinstance(prev_rx, dict) else {})
    pid = s.get("prescription_id", s.get("previous_prescription_id")) or p.get("prescription_id")
    pos = s.get("position", s.get("previous_position"))
    if not _vid(pid) or not _pos(pos):
        return None
    ver = s.get("version", s.get("previous_version"))
    if not _pos(ver):
        ver = p["version"] if p.get("prescription_id") == pid and _pos(p.get("version")) else None
    stored = s.get("stored_position", s.get("previous_stored_position"))
    return {"prescription_id": pid, "version": ver, "position": pos, "stored_position": stored if _pos(stored) else None}

def _active_lines(current):
    _str_opt(current.get("prescription_kind"), "current")
    _str_opt(current.get("issued_on"), "current")
    _chk(current.get("is_new_patient") is None or type(current.get("is_new_patient")) is bool, "current")
    by_pos, stored = {}, set()
    for raw_no, line in enumerate(_seq(current.get("lines"), "lines"), 1):
        name = _str_opt(line.get("drug_name"), "lines")
        for k in ("role", "line_kind", "form"):
            _str_opt(line.get(k), "lines")
        _str_opt(_dict_opt(line.get("direction"), "lines").get("form"), "lines")
        _pos_opt(line.get("mix_no"), "lines")
        if line.get("deleted") is True or (isinstance(name, str) and not name.strip()):
            continue
        p, rp_no = line.get("position", raw_no), _pos_opt(line.get("rp_no"), "lines")
        _chk(_pos(p) and p not in stored, "lines")
        stored.add(p)
        # idx は作る側（比較・引継ぎ・継続計画）の行番号、position は参照の出力用の保存位置。
        idx = len(by_pos) + 1
        by_pos[idx] = {"idx": idx, "position": p, "rp_no": rp_no, "row_key": line.get("row_key", p),
                       "drug_name": name.strip() if isinstance(name, str) else None, "line": line}
    return list(by_pos.values()), by_pos

def _line_pairs(cmp_d, active_pos):
    p2c, c2p, raw, pairs = {}, {}, [], cmp_d.get("line_pairs")
    if isinstance(pairs, dict):
        items = [(int(k) if isinstance(k, str) and k.isdigit() else k, v) for k, v in pairs.items()]
    else:
        items = _seq(pairs, "comparison", (list, tuple))
    for item in items:
        _chk(len(item) == 2 and _pos(item[0]) and _pos(item[1]), "comparison")
        raw.append(tuple(item))
    for m in _seq(_dict_opt(cmp_d.get("marks"), "marks").get("lines"), "marks"):
        pp, cp = _pos_opt(m.get("previous_position"), "marks"), _pos_opt(m.get("position"), "marks")
        if pp is not None and cp is not None:
            raw.append((pp, cp))
    for p, c in raw:
        p2c.setdefault(p, set()).add(c)
        c2p.setdefault(c, set()).add(p)
    unique = {p: c for p, cs in p2c.items() if len(cs) == 1 and (c := next(iter(cs))) in active_pos and len(c2p[c]) == 1}
    return unique, set(unique.values())

def _resolve_status(current, active, comparison, carryover):
    cmp_d, carry_d = _dict_opt(comparison, "comparison"), _dict_opt(carryover, "carryover")
    st, prev = _cmp_state(cmp_d), _dict_opt(cmp_d.get("previous"), "comparison")
    hist = _dict_opt(carry_d.get("history"), "carryover")
    _seq(carry_d.get("rows"), "carryover")
    if st in _FETCH:
        return _FETCH[st]
    if any(v == "failed" for v in hist.values()):
        return "failed"
    temp = active and all(r["line"].get("role") in _TEMP_ROLES or r["line"].get("line_kind") == "temporary" for r in active)
    if current.get("prescription_kind") == "temporary" or _OMIT.get(st) == "temporary_only" or temp:
        return "temporary_only"
    if current.get("is_new_patient") is True or _OMIT.get(st) == "new_patient":
        return "new_patient"
    if _OMIT.get(st) == "no_comparison":
        return "no_comparison"
    if comparison is None:
        return "ready" if carry_d.get("rows") is not None else "not_fetched"
    return "ready" if prev or st in _GLOBAL_UNCOMP else "no_comparison"

def _previous_only(comparison):
    cmp_d = _dict_opt(comparison, "comparison")
    prev_rx, marks = _dict_opt(cmp_d.get("previous"), "comparison"), _dict_opt(cmp_d.get("marks"), "marks")
    entries, by_base = {}, {}
    for raw_list, field, basis in ((cmp_d.get("omitted_candidates"), "omitted_candidates", "omitted_candidate"),
                                   (marks.get("missing"), "marks", "marks_missing")):
        for item in _seq(raw_list, field):
            st_raw = _str_opt(item.get("state"), field)
            name = _str_opt(item.get("drug_name"), field) or _str_opt(item.get("text"), field)
            for pk in ("position", "stored_position"):
                _pos_opt(item.get(pk), field)
            if not (src := _source(item, prev_rx=prev_rx)):
                continue
            st = "missing" if (st_raw or "missing") == "missing" else "uncertain"
            base = (str(src["prescription_id"]), src["version"], src["position"])
            hit = next((k for k in by_base.get(base, ())
                        if k[3] is None or src["stored_position"] is None or k[3] == src["stored_position"]), None)
            if hit is None:
                key = (*base, src["stored_position"])
                entries[key] = {"source": src, "state": st, "drug_name": name, "timings": set(_timings(item.get("timings"))), "bases": {basis}}
                by_base.setdefault(base, []).append(key)
                continue
            rec = entries[hit]
            if src["stored_position"] is not None and rec["source"]["stored_position"] is None:
                rec["source"]["stored_position"], new_k = src["stored_position"], (*base, src["stored_position"])
                entries[new_k], by_base[base] = entries.pop(hit), [new_k if k == hit else k for k in by_base[base]]
            rec["state"] = "uncertain" if st == "uncertain" else rec["state"]
            rec["drug_name"] = rec["drug_name"] or name
            rec["timings"].update(_timings(item.get("timings")))
            rec["bases"].add(basis)
    items, omitted, uncertain = [], [], []
    for k in sorted(entries, key=lambda x: (x[0], x[1] or 0, x[2], x[3] or 0)):
        rec, unc = entries[k], entries[k]["state"] == "uncertain"
        items.append({"source": rec["source"], "state": "uncertain_match" if unc else "not_in_current",
                      "drug_name": rec["drug_name"], "label": "前回との対応未確定" if unc else "今回処方に記載なし（前回のみ）"})
        (uncertain if unc else omitted).append(_ref(
            "previous_only_uncertain" if unc else "previous_only_omitted", drug_name=rec["drug_name"],
            timings=rec["timings"], bases=rec["bases"], source=rec["source"]))
    return {"total_count": len(items), "omitted_count": len(omitted), "uncertain_count": len(uncertain),
            "asserted_discontinued": False, "items": items}, omitted, uncertain

def _ix_positions(ix, by_pos, rp_pos, grp_pos, mix_pos):
    ps = [p for p in _pos_seq(ix.get("positions"), "instructions") if p in by_pos]
    if (p := _pos_opt(ix.get("position"), "instructions")) in by_pos:
        ps.append(p)
    if (rp := _pos_opt(ix.get("rp_no"), "instructions")) is not None:
        ps.extend(rp_pos.get(rp, ()))
    for t in _seq(ix.get("targets"), "instructions"):
        sc = _str_opt(t.get("scope"), "instructions")
        if sc == "prescription":
            ps.extend(by_pos)
        elif sc in ("line", "rp", "group", "mix"):
            num = _chk(_pos(n := t.get("number")), "instructions", n)
            ps.extend([num] if sc == "line" and num in by_pos else (rp_pos if sc == "rp" else grp_pos if sc == "group" else mix_pos).get(num, ()))
        else:
            raise InvalidFields(["instructions"])
    return sorted(set(ps))

def _collect_attention(current, active, by_pos, comparison, missing_inputs):
    _seq(missing_inputs, "missing_inputs", None)
    rp_pos, mix_pos, grp_pos, res_map, reconfirm, missing, seen = {}, {}, {}, {}, [], [], set()
    for r in active:
        if r["rp_no"] is not None:
            rp_pos.setdefault(r["rp_no"], []).append(r["idx"])
        if r["line"].get("mix_no") is not None:
            mix_pos.setdefault(r["line"]["mix_no"], []).append(r["idx"])
        if r["line"].get("residual_adjustment"):
            _add_res(res_map, by_pos, r["idx"], "residual_adjustment", r["line"].get("timings"))
        if r["line"].get("_needsReconfirm") is True or r["line"].get("needs_reconfirm") is True:
            reconfirm.append(_row_ref("reconfirm", r, timings=r["line"].get("timings"), bases=("needs_reconfirm",)))
    for g in _seq(current.get("prep_groups"), "prep_groups"):
        if (gno := _pos_opt(g.get("group_no"), "prep_groups")) is not None:
            grp_pos[gno] = [p for p in _pos_seq(g.get("positions"), "prep_groups") if p in by_pos]
    for it in [*_seq(current.get("residual_adjustments"), "residual_adjustments"),
               *_seq(_dict_opt(comparison, "comparison").get("residual_adjustments"), "comparison")]:
        if (pos := _pos_opt(it.get("position"), "residual_adjustments")) is not None:
            _add_res(res_map, by_pos, pos, _str_opt(it.get("basis"), "residual_adjustments") or "residual_adjustment", it.get("timings"))
    for idx, ix in enumerate(_seq(current.get("instructions"), "instructions"), 1):
        kind, ps = _str_opt(ix.get("kind"), "instructions"), _ix_positions(ix, by_pos, rp_pos, grp_pos, mix_pos)
        for p in (ps if kind in _RES_IX else ()):
            _add_res(res_map, by_pos, p, kind, ix.get("timings"))
        if ix.get("_needsReconfirm") is True or ix.get("needs_reconfirm") is True:
            f, bases = (by_pos[ps[0]] if ps else None), {"needs_reconfirm"} | ({kind} if kind else set())
            rp_fb = _pos_opt(ix.get("rp_no"), "instructions") or next(
                (t["number"] for t in _seq(ix.get("targets"), "instructions") if t.get("scope") == "rp"), None)
            extra = {"timings": ix.get("timings"), "bases": bases, "source": {"instruction_index": idx},
                     "positions": [by_pos[p]["position"] for p in ps], "drugs": [by_pos[p]["drug_name"] for p in ps],
                     "rp_nos": sorted({by_pos[p]["rp_no"] for p in ps if by_pos[p]["rp_no"] is not None})}
            reconfirm.append(_row_ref("reconfirm", f, **extra) if f else _ref("reconfirm", rp_no=rp_fb, **extra))
    for idx, raw in enumerate(missing_inputs or (), 1):
        it = ({"field": raw.strip()} if raw.strip() else None) if isinstance(raw, str) else _chk(isinstance(raw, dict), "missing_inputs", raw)
        if it is None:
            continue
        p, rp = _pos_opt(it.get("position"), "missing_inputs"), _pos_opt(it.get("rp_no"), "missing_inputs")
        pos, row = (p if p in by_pos else None), by_pos.get(p)
        field = (_str_opt(it.get("field"), "missing_inputs") or "").strip() or f"item_{idx}"
        reason = (_str_opt(it.get("reason"), "missing_inputs") or "").strip() or "missing_required"
        rp_no = row["rp_no"] if row else rp
        if (key := (pos, rp_no, field)) not in seen:
            seen.add(key)
            extra = {"timings": it.get("timings"), "bases": (reason, field)}
            missing.append(_row_ref("missing_inputs", row, **extra) if row else _ref("missing_inputs", rp_no=rp_no, **extra))
    return res_map, missing, reconfirm

def _targets(cur_l, prv_l, per, u_p2c, miss_prev):
    if cur_l:
        return [p for p in cur_l if p in per], False
    if not prv_l:
        return [], True
    return [u_p2c[p] for p in prv_l if p in u_p2c], any(p not in u_p2c and p not in miss_prev for p in prv_l)

def _dispensing(active, by_pos, comparison, carryover, status, res_map):
    cmp_d, carry_d = _dict_opt(comparison, "comparison"), _dict_opt(carryover, "carryover")
    prev_rx, marks = _dict_opt(cmp_d.get("previous"), "comparison"), _dict_opt(cmp_d.get("marks"), "marks")
    u_p2c, paired = _line_pairs(cmp_d, by_pos)
    carry_r = {pos: r for r in _seq(carry_d.get("rows"), "carryover") if (pos := _pos_opt(r.get("position"), "carryover")) is not None}
    sources = {p: _source(carry_r[p].get("source")) for p in by_pos if p in carry_r}
    for p, c in u_p2c.items():
        sources.setdefault(c, _source({"position": p}, prev_rx=prev_rx))
    same_r, chg_r, new_r, uncomp_r, days_only = [], [], [], [], 0
    if status == "ready":
        raw_st = _cmp_state(cmp_d)
        no_marks = not isinstance(_dict_opt(cmp_d.get("marks"), "marks").get("lines"), (list, tuple))
        g_uncomp = raw_st in _GLOBAL_UNCOMP or (bool(prev_rx) and (raw_st not in ("", "ok", "ready") or no_marks))
        per = {p: {"state": "", "fields": set(), "changed": False, "uncomp": g_uncomp, "added": False, "ix_diff": False,
                   "timings": set(), "bases": {"global_uncomparable"} if g_uncomp else set()} for p in by_pos}
        for m in _seq(marks.get("lines"), "marks"):
            st, (fs, ts) = _str_opt(m.get("state"), "marks") or "", _mark_meta(m)
            if (pos := m.get("position")) in per:
                info = per[pos]
                info["state"] = st
                info["fields"].update(fs)
                if fs & _RES_FIELDS:
                    _add_res(res_map, by_pos, pos, "residual_adjustment", ts)
                if st not in _MARK_STATES:
                    _mark_drug(info, "uncomp", "line_state_unknown", ts)
                if st in ("uncertain", "added"):
                    _mark_drug(info, "uncomp" if st == "uncertain" else "added", "line_uncertain" if st == "uncertain" else "added_no_previous", ts)
                if m.get("method_changed") is True or (fs & _METHOD_FIELDS):
                    _mark_drug(info, "changed", "line_method_change", ts)
                if _pos(m.get("previous_position")):
                    sources[pos] = _source({"position": m["previous_position"]}, prev_rx=prev_rx) or sources.get(pos)
        miss_prev = {m["position"] for m in _seq(marks.get("missing"), "marks")
                     if m.get("state") == "missing" and _pos(m.get("position"))}
        unres_prior = False
        for kind_name, key in (("group_change", "groups"), ("mix_change", "mixes")):
            for m in _seq(marks.get(key), "marks"):
                st, kind = _str_opt(m.get("state"), "marks") or "", _str_opt(m.get("kind"), "marks")
                cp, pp = _pos_seq(m.get("positions"), "marks"), _pos_seq(m.get("previous_positions"), "marks")
                m_ts = _mark_meta(m)[1]
                if st != "same":
                    ts, unres = _targets(cp, pp, per, u_p2c, miss_prev)
                    unres_prior, unc = unres_prior or unres, st == "uncertain"
                    for pos in ts:
                        basis = f"{kind_name}_uncertain" if unc else (kind or kind_name)
                        _mark_drug(per[pos], "uncomp" if unc else "changed", basis, m_ts)
        for item in _seq(_dict_opt(cmp_d.get("instruction_comparison"), "comparison").get("items"), "comparison"):
            st, kind = _str_opt(item.get("status"), "comparison") or "", _str_opt(item.get("kind"), "comparison") or ""
            cp, pp = _pos_seq(item.get("current_positions"), "comparison"), _pos_seq(item.get("previous_positions"), "comparison")
            if st != "same":
                ts, unres = _targets(cp, pp, per, u_p2c, miss_prev)
                if kind in _RES_IX:
                    for pos in ts:
                        _add_res(res_map, by_pos, pos, kind, item.get("timings"))
                elif kind in _METHOD_IX:
                    unres_prior, unc = unres_prior or unres, st != "different" or bool(item.get("uncomparable_axes"))
                    for pos in ts:
                        per[pos]["ix_diff"] = True
                        basis = f"{kind}_uncomparable" if unc else kind
                        _mark_drug(per[pos], "uncomp" if unc else "changed", basis, item.get("timings"))
        if comparison is None:
            hist_src = _str_opt(_dict_opt(carry_d.get("history"), "carryover").get("source"), "carryover")
            for pos, info in per.items():
                crow = carry_r.get(pos, {})
                segs = _seq(crow.get("packing"), "carryover")
                sourced = _source(crow.get("source")) or any(_source(s.get("source")) for s in segs)
                if hist_src != "present" or not segs or not sourced:
                    basis = ("carryover_history_uncomparable" if hist_src != "present"
                             else "carryover_missing_row" if not segs else "no_source")
                    _mark_drug(info, "uncomp", basis)
        for pos, crow in carry_r.items():
            for seg in (_seq(crow.get("packing"), "carryover") if pos in per else ()):
                rs = _str_set(seg.get("reasons"), "carryover")
                # 比較結果があれば照合不能の理由だけで上書きし、引継ぎ単独では無害と分かる理由以外を照合不能にする。
                if comparison is None:
                    uncomp_rs = rs - _CARRY_BENIGN
                else:
                    uncomp_rs = (rs & _CARRY_UNCOMP) - ({"no_source"} if per[pos]["added"] else set())
                if uncomp_rs:
                    _mark_drug(per[pos], "uncomp", uncomp_rs, seg.get("timing"))
                elif comparison is None:
                    cur_m = set(_seq(seg.get("current"), "carryover", str))
                    prev_m = set(_seq(seg.get("previous"), "carryover", str))
                    # current_packing は今回側の指定がある印。包装が空でも前回と比べる。
                    if (cur_m or "current_packing" in rs) and cur_m != prev_m:
                        _mark_drug(per[pos], "changed", "carryover_packing_change", seg.get("timing"))
        for r in active:
            pos, info = r["idx"], per[r["idx"]]
            if unres_prior and pos not in paired and not info["added"]:
                _mark_drug(info, "uncomp", "unresolved_prior_method")
            untouched = not any(info[k] for k in ("uncomp", "added", "changed", "ix_diff"))
            if (untouched and info["state"] == "changed" and info["fields"] <= (_DAYS_FIELDS | _RES_FIELDS)
                    and info["fields"] & _DAYS_FIELDS):
                days_only += 1
                info["bases"].add("days_only_diff")
            bucket, refs = (("dispensing_uncomparable", uncomp_r) if info["uncomp"] else ("new_only", new_r) if info["added"]
                            else ("dispensing_changed", chg_r) if info["changed"] else ("dispensing_same", same_r))
            if bucket == "dispensing_same" and not info["bases"]:
                info["bases"].add("same_method")
            refs.append(_row_ref(bucket, r, timings=info["timings"], bases=info["bases"], source=sources.get(pos)))
    rr = [_row_ref("residual_adjustment", by_pos[p], timings=v["timings"], bases=v["bases"], source=sources.get(p))
          for p, v in sorted(res_map.items())]
    ready = status == "ready"
    counts = {f"{k}_count": len(refs) if ready else None
              for k, refs in (("same", same_r), ("changed", chg_r), ("new_only", new_r), ("uncomparable", uncomp_r))}
    return ({"status": status, "show_comparison": ready, "total_drugs": len(active), **counts,
             "residual_adjustment_count": len(rr), "days_only_diff_count": days_only},
            same_r, chg_r, new_r, uncomp_r, rr, sources)

def _administration(current, active, continuation, carryover, fetch_status, sources, waiting):
    cont_d, carry_d = _dict_opt(continuation, "continuation"), _dict_opt(carryover, "carryover")
    cont_l = {pos: r for r in _seq(cont_d.get("lines"), "continuation") if (pos := _pos_opt(r.get("position"), "continuation")) is not None}
    cont_rp = {}
    for g in _seq(cont_d.get("rp_groups"), "continuation"):
        _chk(isinstance(g.get("decision"), str), "continuation")
        rp, ps = _pos_opt(g.get("rp_no"), "continuation"), _pos_seq(g.get("positions"), "continuation")
        cont_rp[(0, rp, 0) if rp is not None else (1, 0, ps[0] if ps else 0)] = g
    carry_r = {pos: r for r in _seq(carry_d.get("rows"), "carryover") if (pos := _pos_opt(r.get("position"), "carryover")) is not None}
    rp_map, buckets, s_groups = {}, {k: [] for k in _REFS[9:]}, {}
    for r in active:
        rp_map.setdefault((0, r["rp_no"], 0) if r["rp_no"] is not None else (1, 0, r["idx"]), []).append(r)
    rx_kind, issued = current.get("prescription_kind"), current.get("issued_on") or _str_opt(cont_d.get("issued_on"), "continuation")
    ref_yr = int(issued[:4]) if isinstance(issued, str) and calendar_date(issued) else (current.get("reference_year") if _pos(current.get("reference_year")) else None)
    evaluated = bool(cont_l or cont_rp or carry_r)
    adm_blocked = fetch_status == "failed" or (fetch_status in ("not_fetched", "loading") and (waiting or not evaluated))
    for key in sorted(rp_map):
        rows = rp_map[key]
        rp_no, positions, cg = rows[0]["rp_no"], [r["idx"] for r in rows], cont_rp.get(key)
        stored = [r["position"] for r in rows]
        roles, reasons, ts, rp_srcs, manual = set(), _str_set(_dict_opt(cg, "continuation").get("reasons"), "continuation"), set(), [], False
        for r in rows:
            line, cl = r["line"], _dict_opt(cont_l.get(r["idx"]), "continuation")
            cp = _dict_opt(_dict_opt(carry_r.get(r["idx"]), "carryover").get("period"), "carryover")
            lr = _str_set(cl.get("reasons"), "continuation") | _str_set(cp.get("reasons"), "carryover")
            reasons.update(lr)
            ts.update(_timings(line.get("timings")))
            if src := sources.get(r["idx"]) or _source(cl.get("basis")):
                rp_srcs.append(src)
            manual = manual or bool(line.get("manual_override") or line.get("individually_edited") or (lr & _MANUAL)
                                    or cp.get("origin") in ("manual", "cleared", "original"))
            form = line.get("form") or _dict_opt(line.get("direction"), "lines").get("form")
            temp = (rx_kind == "temporary" or line.get("role") in _TEMP_ROLES or line.get("line_kind") == "temporary"
                    or (lr & _TEMP_REASONS))
            roles.add("excluded" if line.get("line_kind") in _EXCL_KINDS or form in _EXCL_KINDS or (lr & _EXCL_REASONS)
                      else "temporary" if temp
                      else "new" if line.get("role") in _NEW_ROLES or "new_or_added_line" in lr else "continue")
        started_on = None
        if len(roles) > 1 or roles == {"new"} or manual:
            bucket = "admin_individual"
            reasons.add("rp_mixed_roles" if len(roles) > 1 else "new_or_added_line" if roles == {"new"} else "individual_specified")
        elif roles in ({"excluded"}, {"temporary"}):
            bucket = "admin_excluded" if roles == {"excluded"} else "admin_temporary"
            reasons.add("non_continuable_form" if roles == {"excluded"} else "temporary_rp")
        else:
            if cg and cg.get("decision") == "auto_initial":
                c_dates = {_str_opt(cg.get("auto_started_on"), "continuation")}
            else:
                c_dates = {_str_opt(cl.get("auto_started_on"), "continuation") for p in positions
                           if (cl := cont_l.get(p)) and cl.get("decision") == "auto_initial"}
            # 計画の剤が今回の剤の全行を評価していなければ、自動でも個別でもなく未決にする。
            partial = cg is not None and set(_pos_seq(cg.get("positions"), "continuation")) != set(positions)
            c_ok = (continuation is not None and not cont_d.get("provisional") and len(c_dates) == 1
                    and calendar_date(next(iter(c_dates)))
                    and (cg["decision"] == "auto_initial" if cg else
                         all(_dict_opt(cont_l.get(p), "continuation").get("decision") == "auto_initial" for p in positions)))
            k_ok = carryover is not None and all(
                _dict_opt(_dict_opt(carry_r.get(p), "carryover").get("period"), "carryover").get("eligible") is True
                for p in positions)
            k_dates = {_str_opt(carry_r[p]["period"].get("next_start"), "carryover") for p in positions} if k_ok else set()
            k_ok = k_ok and len(k_dates) == 1 and calendar_date(next(iter(k_dates)))
            has_eval = not partial and (cg is not None or any(p in cont_l or p in carry_r for p in positions))
            agree = c_dates == k_dates if continuation is not None and carryover is not None else True
            if (not adm_blocked and has_eval and agree and (c_ok if continuation is not None else True)
                    and (k_ok if carryover is not None else True)):
                bucket, started_on = "admin_continuable", next(iter(c_dates if continuation is not None else k_dates))
                reasons.add("continuable_next_day")
            elif (adm_blocked or not has_eval or cont_d.get("provisional") or not rx_kind
                  or (reasons and reasons <= _UNDECIDED)):
                bucket = "admin_undecided"
                reasons.add(fetch_status if adm_blocked else "evaluation_pending" if not has_eval
                            else "provisional" if (cont_d.get("provisional") or not rx_kind) else next(iter(reasons)))
            else:
                bucket = "admin_individual"
                if not reasons:
                    reasons.add("individual_review")
        if started_on:
            g = s_groups.setdefault(started_on, {"rp_nos": [], "positions": []})
            g["rp_nos"].append(rp_no)
            g["positions"].extend(stored)
        buckets[bucket].append(_row_ref(bucket, rows[0], timings=ts, bases=reasons, source=rp_srcs[0] if rp_srcs else None,
                                        positions=stored, drugs=[r["drug_name"] for r in rows], started_on=started_on,
                                        sources=rp_srcs))
    yrs = {int(d[:4]) for d in s_groups}
    cross = len(yrs) > 1 or (ref_yr is not None and any(y != ref_yr for y in yrs))
    groups = [{"started_on": d, "rp_count": len(g["rp_nos"]), "rp_nos": g["rp_nos"], "positions": sorted(g["positions"]),
               "show_year": cross} for d, g in sorted(s_groups.items())]
    counts = {f"{k[6:]}_count": len(v) for k, v in buckets.items()}
    return {"status": fetch_status if adm_blocked else "ready", "total_rps": len(rp_map), **counts,
            "crosses_year": cross, "start_date_groups": groups}, buckets

def summarize_entry(current, *, comparison=None, continuation=None, carryover=None, missing_inputs=None, disabled=False):
    """処方入力の調剤行・服用行の2行要約を排他集計・開始日別グループ・逆引き参照付きで純粋算出する。"""
    _chk(type(disabled) is bool, "disabled")
    if disabled:
        _chk(current is None or isinstance(current, dict), "current")
        return {"disabled": True, "status": "disabled", "dispensing": None, "administration": None, "previous_only": None, "attention": None, "references": {k: [] for k in _REFS}}
    bad = [k for k, v in (("comparison", comparison), ("continuation", continuation), ("carryover", carryover))
           if v is not None and not isinstance(v, dict)]
    if not isinstance(current, dict) or bad:
        raise InvalidFields(bad if isinstance(current, dict) else ["current", *bad])
    active, by_pos = _active_lines(current)
    status = _resolve_status(current, active, comparison, carryover)
    prev_only, omitted_r, uncertain_r = _previous_only(comparison)
    res_map, missing_r, reconfirm_r = _collect_attention(current, active, by_pos, comparison, missing_inputs)
    disp, same_r, chg_r, new_r, uncomp_r, res_r, sources = _dispensing(active, by_pos, comparison, carryover, status, res_map)
    admin, admin_r = _administration(current, active, continuation, carryover, status, sources, comparison is not None)
    references = {"dispensing_same": same_r, "dispensing_changed": chg_r, "new_only": new_r,
                  "dispensing_uncomparable": uncomp_r, "residual_adjustment": res_r, "previous_only_omitted": omitted_r,
                  "previous_only_uncertain": uncertain_r, "missing_inputs": missing_r, "reconfirm": reconfirm_r, **admin_r}
    return {"disabled": False, "status": status, "dispensing": disp, "administration": admin,
            "previous_only": prev_only, "references": references,
            "attention": {"missing_input_count": len(missing_r), "reconfirm_count": len(reconfirm_r)}}
