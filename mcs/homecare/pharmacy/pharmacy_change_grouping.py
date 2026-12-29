"""元の指示と発効範囲が証明できる薬の変更を1件に束ね、指示数と影響薬集合を読取専用で集計する。"""
from __future__ import annotations

from copy import deepcopy

from homecare_records import InvalidFields, calendar_date
from mcs_util import canonical, payload_hash, positive, search_fold
from pharmacy_drug_links import drug_key as canonical_drug_key
from pharmacy_medication_changes import SLOTS

UNIT_INSTRUCTION, UNIT_DIFF = "instruction", "diff"
STATUS_READY, STATUS_PARTIAL, STATUS_UNCOMPARABLE, STATUS_NO_CHANGE = "ready", "partial", "uncomparable", "no_change"
UNCOMPARABLE_REASONS = ("delayed", "cancelled", "evidence_mismatch", "unavailable", "undecidable")
_REASON_MAP = {k: r for r, ks in (
    ("delayed", ("delayed", "stale", "stale_response", "stale_edition", "timeout")),
    ("cancelled", ("cancelled", "voided", "withdrawn")),
    ("evidence_mismatch", ("evidence_mismatch", "reason_mismatch", "version_mismatch", "basis_mismatch", "reason_unavailable",
                           "previous_changed", "sequence_mismatch", "source_mismatch", "edition_mismatch", "base_edition_mismatch", "ref_edition_mismatch")),
    ("unavailable", ("unavailable", "fetch_failed", "missing_source", "missing_edition", "missing_row")),
    ("undecidable", ("undecidable", "uncomparable", "conflict", "unreadable_direction", "ambiguous")),
) for k in ks}
_NO_CHANGE_STATUSES, _UNCHANGED_KINDS = frozenset({"unchanged", "no_change"}), frozenset({"", "none", "unchanged"})
_COMPARABLE_STATUSES = frozenset({"ok", "ready", "comparable", "changed", *_NO_CHANGE_STATUSES})
_ADD_KINDS, _STOP_KINDS = frozenset({"add", "added", "new", "start"}), frozenset({"stop", "stopped", "discontinue", "delete", "removed"})
_FORBIDDEN_SCOPES = frozenset({"forbidden", "unauthorized", "denied"})
_LOCATOR_KEYS = ("line_id", "position", "stored_position", "origin_position")
_REF_FIELDS = (("prescription_id", "rx"), ("version", "v"), ("line_id", "id"), ("origin_position", "op"), ("stored_position", "sp"), ("position", "p"), ("rp_no", "rp"))
_BASE_ED_SPEC = (("base_edition", "origin_edition", "previous_edition"),
                 (("base_prescription_id", "base_version"), ("origin_prescription_id", "origin_version"), ("previous_prescription_id", "previous_version")))
_CUR_ED_SPEC = (("current_edition",), (("current_prescription_id", "current_version"),))


def _text(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def _ident(v):
    return v if positive(v) else _text(v)


def _src_key(obj, *, strict=False):
    vals = [_ident(obj[k]) for k in ("source_key", "source_id") if k in obj and (strict or obj[k] is not None)]
    return vals[0] if vals and all(v is not None and v == vals[0] for v in vals) else None


def _edition(raw):
    if isinstance(raw, dict):
        rx_id, ver = _ident(raw.get("prescription_id")), raw.get("version")
    elif isinstance(raw, (list, tuple)) and len(raw) == 2:
        rx_id, ver = _ident(raw[0]), raw[1]
    else:
        return None
    return {"prescription_id": rx_id, "version": ver} if rx_id is not None and positive(ver) else None


def _extract_ed(obj, spec, fallback=None, *, strict=False):
    found = []
    for k in spec[0]:
        if k in obj and (strict or obj[k] is not None):
            if (ed := _edition(obj[k])) is None:
                return None
            found.append(ed)
    for rk, vk in spec[1]:
        has_r, has_v = rk in obj and (strict or obj[rk] is not None), vk in obj and (strict or obj[vk] is not None)
        if has_r or has_v:
            ref_ed = found[0] if found else (fallback if strict else None)
            rx = _ident(obj[rk]) if has_r else (ref_ed["prescription_id"] if ref_ed else None)
            ver = obj[vk] if has_v else (ref_ed["version"] if ref_ed else None)
            if rx is None or not positive(ver):
                return None
            found.append({"prescription_id": rx, "version": ver})
    return fallback if not found else (found[0] if all(e == found[0] for e in found) else None)


def _line_ref(raw):
    if not isinstance(raw, dict):
        return None
    ref = {"prescription_id": _ident(raw.get("prescription_id")), "line_id": _ident(raw.get("line_id")),
           **{k: raw.get(k) if positive(raw.get(k)) else None for k in ("version", "position", "stored_position", "origin_position", "rp_no")}}
    return ref if any(v is not None for v in ref.values()) else None


def _ref_tag(ref):
    return "none" if ref is None else (":".join(f"{t}={ref[k]}" for k, t in _REF_FIELDS if ref[k] is not None) or "none")


def _ref_mismatch(raw_ref, ref, ed):
    return isinstance(raw_ref, dict) and ed is not None and any(
        raw_ref.get(k) is not None and (ref is None or ref[k] != ed[k]) for k in ("prescription_id", "version"))


def _instruction_ref(record):
    raw = record.get("instruction") or record.get("instruction_ref")
    nested, src = isinstance(raw, dict), raw if isinstance(raw, dict) else record
    inst_id = _ident(src.get("instruction_id") or src.get("id" if nested else "origin_instruction_id"))
    inst_ver = _ident(src.get("instruction_version") if "instruction_version" in src else (src.get("version") if nested else None))
    kind = _text(src.get("origin_kind") or src.get("instruction_kind") or (src.get("kind") if nested else None))
    missing = [n for n, ok in (("missing_instruction_id", inst_id is not None and record.get("origin_proven") is not False),
                               ("missing_instruction_kind", kind is not None), ("missing_instruction_version", inst_ver is not None)) if not ok]
    return (None, missing) if missing else ({"origin_kind": kind, "instruction_id": inst_id, "instruction_version": inst_ver}, [])


def _has_locator(*refs):
    return any(r is not None and any(r[k] is not None for k in _LOCATOR_KEYS) for r in refs)


def _drug_info(record, before_ref, after_ref, *, rp_no, source_key, dept, base_ed, cur_ed, inst_ref, change_kind, period_info, slots, diffs, unkeyed_seen):
    raw = record.get("drug") if isinstance(record.get("drug"), dict) else {}
    vals = {k: _text(record.get(k) or raw.get(k)) for k in ("code_system", "drug_code", "drug_name", "strength")}
    explicit, dkey = _text(record.get("drug_key") or raw.get("drug_key")), None
    if vals["drug_code"]:
        dkey = canonical_drug_key({"code_system": vals["code_system"] or "", "drug_code": vals["drug_code"]})
    elif explicit:
        sys_name, sep, code = (explicit[5:] if explicit.startswith("code:") else explicit).partition(":")
        if sep and code.strip() and (explicit.startswith("code:") or (sys_name.strip() and sys_name.strip() not in ("name", "unkeyed"))):
            dkey = canonical_drug_key({"code_system": sys_name.strip(), "drug_code": code.strip()})
    if dkey is None:
        name = vals["drug_name"] or (explicit[5:].strip() if explicit and explicit.startswith("name:") else explicit)
        identity = [vals["strength"], name, rp_no, _ref_tag(before_ref), _ref_tag(after_ref),
                    [record.get(k) for k in _LOCATOR_KEYS], source_key, dept, base_ed, cur_ed]
        if any(record.get(k) is not None for k in _LOCATOR_KEYS) or _has_locator(before_ref, after_ref):
            dkey = f"unkeyed:{payload_hash(identity)[:16]}"  # 同じ行の複数の理由は1薬
        else:  # 行を特定できない明細は1件ずつ分ける（多く数えても、別の薬は統合しない）
            base_h = payload_hash([*identity, inst_ref, change_kind, period_info, slots, diffs])
            unkeyed_seen[base_h] = unkeyed_seen.get(base_h, 0) + 1
            dkey = f"unkeyed:{payload_hash([base_h, unkeyed_seen[base_h]])[:16]}"
    return dkey, {"drug_key": dkey, **vals}


def _differences(record):
    src = record.get("differences") if isinstance(record.get("differences"), dict) else {}
    diffs = {}
    for axis, d_keys, b_key, a_key in (("dose", ("dose", "dose_diff"), "before_dose", "after_dose"),
                                       ("timing", ("timing", "timing_diff"), "before_timings", "after_timings"),
                                       ("date", ("date", "period", "date_diff", "period_diff"), "before_period", "after_period")):
        val = next((src[k] for k in d_keys if k in src), next((record[k] for k in d_keys if record.get(k) is not None), None))
        if val is None and (b_key in record or a_key in record) and record.get(b_key) != record.get(a_key):
            val = {"before": record.get(b_key), "after": record.get(a_key)}
        diffs[axis] = deepcopy(val)
    raw_in = src.get("input_required") if "input_required" in src else record.get("input_required")
    if isinstance(raw_in, (list, tuple, set, frozenset)):
        fields = sorted({f.strip() for f in raw_in if isinstance(f, str) and f.strip()})
        diffs["input_required"] = {"fields": fields, "reasons": []} if fields else None
    else:
        diffs["input_required"] = deepcopy(raw_in) if isinstance(raw_in, dict) and raw_in else ({"fields": [], "reasons": ["input_required"]} if raw_in is True else None)
    return diffs, sorted(k for k, v in diffs.items() if v is not None)


def _continuity_ok(raw, change_kind, before_ref, after_ref):
    b_ok, a_ok = _has_locator(before_ref), _has_locator(after_ref)
    if raw.get("continuity_proven") is False or (not b_ok and not a_ok):
        return False
    if change_kind in _ADD_KINDS or change_kind in _STOP_KINDS:
        return a_ok if change_kind in _ADD_KINDS else b_ok
    return (b_ok and a_ok and ((before_ref["line_id"] is not None and before_ref["line_id"] == after_ref["line_id"])
            or (after_ref["origin_position"] is not None and after_ref["origin_position"] in (before_ref["origin_position"], before_ref["position"], before_ref["stored_position"]))))


def _is_visible(record, pid, allowed_patients, allowed_sources, *, require_patient=True, require_source=True):
    if not isinstance(record, dict) or record.get("void_kind") == "wrong_patient":
        return False
    if require_patient or "patient_id" in record:
        rec_p = _ident(record.get("patient_id"))
        if rec_p != pid or (allowed_patients is not None and rec_p not in allowed_patients):
            return False
    if (("authorized" in record and record["authorized"] is not True)
            or ("permitted" in record and record["permitted"] is not True) or record.get("scope") in _FORBIDDEN_SCOPES):
        return False
    return allowed_sources is None or (not require_source and not any(k in record for k in ("source_key", "source_id"))) or _src_key(record) in allowed_sources


def _seq_mismatch(seq, expected_seq):
    if expected_seq is None or (positive(seq) and seq == expected_seq):
        return None
    return ("delayed" if positive(seq) and seq < expected_seq else "evidence_mismatch", "sequence_mismatch")


def _uncomparable_reason(record, source_key, base_ed, cur_ed, expected_seq, exp_source, exp_base, exp_cur, *, inherited_seq=None, ref_bad=False):
    raw_status = _text(record.get("status"))
    if raw_status in _REASON_MAP or (raw_status is not None and raw_status not in _COMPARABLE_STATUSES):
        return _REASON_MAP.get(raw_status, "undecidable"), raw_status
    if record.get("cancelled_at") is not None or record.get("voided_at") is not None or record.get("withdrawn") is True:
        return "cancelled", "cancelled"
    if record.get("delayed") is True or record.get("stale") is True:
        return "delayed", "stale_response" if record.get("stale") is True else "delayed"
    if bad := _seq_mismatch(record.get("response_seq") if "response_seq" in record else inherited_seq, expected_seq):
        return bad
    if exp_source is not None and source_key != exp_source:
        return "evidence_mismatch", "source_mismatch"
    if exp_cur is not None and cur_ed != exp_cur:
        return ("delayed", "stale_edition") if cur_ed is not None and cur_ed["prescription_id"] == exp_cur["prescription_id"] and cur_ed["version"] < exp_cur["version"] else ("evidence_mismatch", "edition_mismatch")
    if record.get("evidence_matched") is False or (exp_base is not None and base_ed != exp_base):
        return "evidence_mismatch", "evidence_mismatch" if record.get("evidence_matched") is False else "base_edition_mismatch"
    if ref_bad:
        return "evidence_mismatch", "ref_edition_mismatch"
    if record.get("unreadable_direction") is True or record.get("confirmation") == "conflict" or record.get("comparable") is False:
        return "undecidable", "unreadable_direction" if record.get("unreadable_direction") is True else ("conflict" if record.get("confirmation") == "conflict" else "uncomparable")
    return None


def _u_entry(reason, detail, *, drug_key=None, rp_no=None, source_key=None, base_ed=None, cur_ed=None, inst_ref=None, before_ref=None, after_ref=None):
    return {"reason": reason, "detail_reason": detail, "drug_key": drug_key, "rp_no": rp_no, "source_key": source_key,
            "base_edition": base_ed, "current_edition": cur_ed, "instruction_ref": inst_ref, "before_ref": before_ref, "after_ref": after_ref}


def _build_group(group_key, unit_kind, unproved, meta, items):
    ordered = sorted(items, key=lambda x: (x["rp_no"] or 0, x["drug_key"], x["stable_key"], canonical(x["differences"])))
    drugs = sorted({x["drug_key"] for x in ordered})
    return {"group_key": group_key, "unit_kind": unit_kind, "proved": unit_kind == UNIT_INSTRUCTION, "unproved_reasons": sorted(set(unproved)),
            **meta, "drug_count": len(drugs), "drug_keys": drugs, "rp_numbers": sorted({x["rp_no"] for x in ordered if x["rp_no"] is not None}),
            "diff_axes": sorted({ax for x in ordered for ax in x["diff_axes"]}), "items": ordered}


def _result(pid, groups, uncomparable, fetch_count=0, no_change_ok=True):
    ordered_g = sorted(groups, key=lambda g: (0 if g["unit_kind"] == UNIT_INSTRUCTION else 1, g["effective_period"]["starts_on"] or "",
                                              g["effective_period"]["ends_on"] or "", g["timings"], g["change_kind"] or "", g["group_key"], g["items"][0]["stable_key"]))
    ordered_u = sorted(uncomparable, key=lambda u: (u["reason"], u["detail_reason"], u["drug_key"] or "", u["rp_no"] or 0,
                                                    canonical(u["before_ref"]), canonical(u["after_ref"]), canonical(u["instruction_ref"])))
    affected = sorted({it["drug_key"] for g in ordered_g for it in g["items"]})
    inst_count = sum(1 for g in ordered_g if g["unit_kind"] == UNIT_INSTRUCTION)
    status = STATUS_PARTIAL if ordered_g and ordered_u else (STATUS_READY if ordered_g else (STATUS_UNCOMPARABLE if (ordered_u or not no_change_ok) else STATUS_NO_CHANGE))
    return {"patient_id": pid, "status": status, "no_change_confirmed": status == STATUS_NO_CHANGE, "has_uncertainty": bool(ordered_u) or status == STATUS_UNCOMPARABLE,
            "summary": {"instruction_count": inst_count, "diff_count": len(ordered_g) - inst_count, "total_change_units": len(ordered_g),
                        "affected_drug_count": len(affected), "affected_drug_keys": affected, "uncomparable_count": len(ordered_u),
                        "uncomparable_reasons": sorted({u["reason"] for u in ordered_u}), "comparison_fetch_count": fetch_count},
            "groups": ordered_g, "uncomparable": ordered_u}


def _ingest_records(pid, records, buckets, diffs_out, uncomparable, unkeyed_seen, *, allowed_patients, allowed_sources,
                    expected_seq, exp_source, exp_base, exp_cur, inherited_seq=None):
    visible = 0
    for raw in records:
        if not isinstance(raw, dict):
            uncomparable.append(_u_entry("undecidable", "invalid_record", source_key=exp_source, base_ed=exp_base, cur_ed=exp_cur))
            continue
        if not _is_visible(raw, pid, allowed_patients, allowed_sources):
            continue
        visible += 1
        raw_b, raw_a = raw.get("before_ref") or raw.get("origin_ref"), raw.get("after_ref") or raw.get("current_ref")
        before_ref, after_ref = _line_ref(raw_b), _line_ref(raw_a)
        source_key, dept = _src_key(raw), _text(raw.get("department")) or ""
        base_ed = _extract_ed(raw, _BASE_ED_SPEC, _edition(before_ref))
        cur_ed = _extract_ed(raw, _CUR_ED_SPEC, _edition(after_ref))
        inst_ref, inst_missing = _instruction_ref(raw)
        change_kind, (diffs, diff_axes), raw_status = _text(raw.get("change_kind") or raw.get("relation")), _differences(raw), _text(raw.get("status"))
        p_src = raw.get("effective_period") or raw.get("period")
        p_src = p_src if isinstance(p_src, dict) else raw
        start, end, first, last = (_text(p_src.get(k)) for k in ("starts_on", "ends_on", "first_timing", "last_timing"))
        period_info = {"starts_on": start, "first_timing": first, "ends_on": end, "last_timing": last}
        raw_t = raw.get("timings")
        valid_t = [t for t in raw_t if isinstance(t, str) and t in SLOTS] if isinstance(raw_t, (list, tuple)) and raw_t else []
        slots, timings_ok = sorted(set(valid_t), key=SLOTS.index), bool(valid_t) and len(valid_t) == len(raw_t) and raw.get("timings_proven", True) is True
        rp_no = raw.get("rp_no") if positive(raw.get("rp_no")) else ((after_ref or {}).get("rp_no") or (before_ref or {}).get("rp_no"))
        drug_key, drug_info = _drug_info(raw, before_ref, after_ref, rp_no=rp_no, source_key=source_key, dept=dept, base_ed=base_ed, cur_ed=cur_ed,
                                         inst_ref=inst_ref, change_kind=change_kind, period_info=period_info, slots=slots, diffs=diffs, unkeyed_seen=unkeyed_seen)
        ctx = {"drug_key": drug_key, "rp_no": rp_no, "source_key": source_key, "base_ed": base_ed, "cur_ed": cur_ed, "inst_ref": inst_ref, "before_ref": before_ref, "after_ref": after_ref}
        ref_bad = _ref_mismatch(raw_b, before_ref, base_ed) or _ref_mismatch(raw_a, after_ref, cur_ed)
        if bad := _uncomparable_reason(raw, source_key, base_ed, cur_ed, expected_seq, exp_source, exp_base, exp_cur, inherited_seq=inherited_seq, ref_bad=ref_bad):
            uncomparable.append(_u_entry(bad[0], bad[1], **ctx))
            continue
        if not diff_axes and (change_kind is None or change_kind in _UNCHANGED_KINDS):
            if not (raw_status in _NO_CHANGE_STATUSES or (change_kind in ("none", "unchanged") and source_key is not None and base_ed is not None and cur_ed is not None and raw_status in (None, "ok", "ready", "comparable"))):
                uncomparable.append(_u_entry("undecidable", "incomplete_record", **ctx))
            continue
        period_ok = (raw.get("period_proven", True) is True and calendar_date(start) and (end is None or (calendar_date(end) and end >= start))
                     and (first is None or first in SLOTS) and (last is None or (end is not None and last in SLOTS))
                     and not (first and last and start == end and SLOTS.index(first) > SLOTS.index(last)) and not (change_kind == "replace" and end is None))
        recreated, has_ref = raw.get("recreated") is True, _has_locator(before_ref, after_ref)
        stable_key = f"{drug_key}|origin:{_ref_tag(before_ref)}|current:{_ref_tag(after_ref)}" + ("|recreated" if recreated else "")
        item = {"stable_key": stable_key, "drug_key": drug_key, "rp_no": rp_no, "drug": drug_info, "effective_period": period_info,
                "timings": slots, "before_ref": before_ref, "after_ref": after_ref, "instruction_ref": inst_ref, "differences": diffs, "diff_axes": diff_axes, "recreated": recreated}
        unproved = inst_missing + [n for n, ok in (("missing_source", source_key is not None), ("missing_base_edition", base_ed is not None),
                                                   ("missing_current_edition", cur_ed is not None), ("missing_line_ref", has_ref),
                                                   ("unknown_change_kind", change_kind is not None and change_kind not in ("unknown", *_UNCHANGED_KINDS)),
                                                   ("unproved_period", period_ok), ("unproved_timings", timings_ok), ("recreated_line", not recreated),
                                                   ("unproved_continuity", not has_ref or _continuity_ok(raw, change_kind, before_ref, after_ref))) if not ok]
        meta = {"source_key": source_key, "department": dept, "base_edition": base_ed, "current_edition": cur_ed,
                "instruction_ref": inst_ref, "change_kind": change_kind, "effective_period": period_info, "timings": slots}
        if not unproved:
            buckets.setdefault("inst:" + payload_hash([source_key, search_fold(dept), base_ed, cur_ed, inst_ref, change_kind, period_info, slots]), (meta, []))[1].append(item)
        else:
            diffs_out.append(_build_group("diff:" + payload_hash([stable_key, change_kind, inst_ref, period_info, slots, diffs, unproved]), UNIT_DIFF, unproved, meta, [item]))
    return visible


def group_change_records(patient_id, records, *, allowed_patients=None, allowed_sources=None, expected_seq=None, expected_base_edition=None,
                         expected_origin_edition=None, expected_current_edition=None, expected_source_key=None, comparison_status=STATUS_READY, comparison_reason=None):
    """証明一致する複数薬の変更だけを1指示へ束ね、指示数と影響薬集合を副作用なしで集計する。"""
    pid, exp_base, exp_origin, exp_cur, exp_source = (
        _ident(patient_id), _edition(expected_base_edition) if expected_base_edition is not None else None,
        _edition(expected_origin_edition) if expected_origin_edition is not None else None,
        _edition(expected_current_edition) if expected_current_edition is not None else None,
        _ident(expected_source_key) if expected_source_key is not None else None)
    bad = [k for k, ok in (("patient_id", pid is not None), ("records", isinstance(records, (list, tuple))),
                           ("expected_seq", expected_seq is None or positive(expected_seq)), ("expected_base_edition", expected_base_edition is None or exp_base is not None),
                           ("expected_origin_edition", expected_origin_edition is None or exp_origin is not None),
                           ("expected_current_edition", expected_current_edition is None or exp_cur is not None), ("expected_source_key", expected_source_key is None or exp_source is not None)) if not ok]
    if exp_base is not None and exp_origin is not None and exp_base != exp_origin:
        bad.extend(("expected_base_edition", "expected_origin_edition"))
    if bad:
        raise InvalidFields(bad)
    if allowed_patients is not None and pid not in allowed_patients:
        return _result(pid, [], [], no_change_ok=False)
    exp_base, uncomparable, buckets, diffs_out = exp_origin or exp_base, [], {}, []
    if (comparison_status == "changed" and not records) or comparison_status not in _COMPARABLE_STATUSES:
        uncomparable.append(_u_entry("undecidable" if comparison_status == "changed" else _REASON_MAP.get(comparison_status, "undecidable"),
                                     _text(comparison_reason) or ("missing_changed_records" if comparison_status == "changed" else str(comparison_status)), source_key=exp_source, base_ed=exp_base, cur_ed=exp_cur))
    vis = _ingest_records(pid, records, buckets, diffs_out, uncomparable, {}, allowed_patients=allowed_patients, allowed_sources=allowed_sources, expected_seq=expected_seq, exp_source=exp_source, exp_base=exp_base, exp_cur=exp_cur)
    return _result(pid, [_build_group(k, UNIT_INSTRUCTION, (), m, it) for k, (m, it) in buckets.items()] + diffs_out, uncomparable, no_change_ok=not uncomparable and vis == len(records))


def collect_grouped_changes(patient_id, line_requests, fetch_comparison, *, allowed_patients=None, allowed_sources=None, expected_seq=None):
    """同一処方ペアの比較を1回だけ取得し、許可範囲内の変更指示と影響薬集合を集計する。"""
    pid = _ident(patient_id)
    if bad := [k for k, ok in (("patient_id", pid is not None), ("line_requests", isinstance(line_requests, (list, tuple))),
                               ("fetch_comparison", callable(fetch_comparison)), ("expected_seq", expected_seq is None or positive(expected_seq))) if not ok]:
        raise InvalidFields(bad)
    if allowed_patients is not None and pid not in allowed_patients:
        return _result(pid, [], [], fetch_count=0, no_change_ok=False)
    specs, uncomparable, buckets, diffs_out, unkeyed_seen = {}, [], {}, [], {}
    hidden = False  # 権限外・別患者を除いた集計は「変更なし」を確定しない
    for req in line_requests:
        if not isinstance(req, dict):
            uncomparable.append(_u_entry("undecidable", "invalid_request"))
        elif _is_visible(req, pid, allowed_patients, allowed_sources):
            source_key, base_ed, cur_ed = _src_key(req), _extract_ed(req, _BASE_ED_SPEC), _extract_ed(req, _CUR_ED_SPEC)
            if source_key is None or base_ed is None or cur_ed is None:
                uncomparable.append(_u_entry("unavailable", "missing_edition", drug_key=_text(req.get("drug_key")), source_key=source_key, base_ed=base_ed, cur_ed=cur_ed))
            else:
                specs.setdefault(canonical([pid, source_key, base_ed, cur_ed]), {"patient_id": pid, "source_key": source_key, "base_edition": base_ed, "current_edition": cur_ed})
        else:
            hidden = True
    confirmed = bool(specs) and not uncomparable and not hidden
    for spec in (specs[k] for k in sorted(specs)):
        s_kw = {"source_key": spec["source_key"], "base_ed": spec["base_edition"], "cur_ed": spec["current_edition"]}
        ing_kw = {"allowed_patients": allowed_patients, "allowed_sources": allowed_sources, "expected_seq": expected_seq, "exp_source": spec["source_key"], "exp_base": spec["base_edition"], "exp_cur": spec["current_edition"]}
        err, payload = None, None
        try:
            payload = fetch_comparison(dict(spec))
        except (TimeoutError, OSError, LookupError) as exc:
            err = ("delayed", "timeout") if isinstance(exc, TimeoutError) else ("unavailable", "fetch_failed")
        if err is None and isinstance(payload, (list, tuple)) and payload:
            confirmed = _ingest_records(pid, payload, buckets, diffs_out, uncomparable, unkeyed_seen, **ing_kw) == len(payload) and confirmed
        elif err is None and not isinstance(payload, dict):
            err = ("unavailable" if payload in (None, [], ()) else "undecidable", "invalid_response")
        elif err is None and not _is_visible(payload, pid, allowed_patients, allowed_sources, require_patient=False, require_source=False):
            confirmed = False
            continue
        elif err is None:
            status, recs = _text(payload.get("status")), payload.get("records")
            p_src = _src_key(payload, strict=True) if any(k in payload for k in ("source_key", "source_id")) else spec["source_key"]
            p_base, p_cur = _extract_ed(payload, _BASE_ED_SPEC, spec["base_edition"], strict=True), _extract_ed(payload, _CUR_ED_SPEC, spec["current_edition"], strict=True)
            if status is None:
                err = ("unavailable", "missing_status")
            elif bad := _uncomparable_reason(payload, p_src, p_base, p_cur, expected_seq, spec["source_key"], spec["base_edition"], spec["current_edition"]):
                err = bad
                if status == STATUS_PARTIAL and isinstance(recs, (list, tuple)) and recs and not _uncomparable_reason(
                        {**payload, "status": STATUS_READY}, p_src, p_base, p_cur, expected_seq, spec["source_key"], spec["base_edition"], spec["current_edition"]):
                    _ingest_records(pid, recs, buckets, diffs_out, uncomparable, unkeyed_seen, inherited_seq=payload.get("response_seq"), **ing_kw)
            elif status in _NO_CHANGE_STATUSES and (recs is None or (isinstance(recs, (list, tuple)) and not recs)):
                continue
            elif not isinstance(recs, (list, tuple)) or (status == "changed" and not recs):
                err = ("undecidable" if status in ("changed", *_NO_CHANGE_STATUSES) else "unavailable", "missing_changed_records" if status == "changed" and recs == [] else "missing_records")
            elif recs and _ingest_records(pid, recs, buckets, diffs_out, uncomparable, unkeyed_seen, inherited_seq=payload.get("response_seq"), **ing_kw) != len(recs):
                confirmed = False
        if err is not None:
            uncomparable.append(_u_entry(err[0], err[1], **s_kw))
            confirmed = False
    return _result(pid, [_build_group(k, UNIT_INSTRUCTION, (), m, it) for k, (m, it) in buckets.items()] + diffs_out, uncomparable, fetch_count=len(specs), no_change_ok=confirmed and not uncomparable)
