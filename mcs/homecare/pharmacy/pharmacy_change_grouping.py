"""元の指示と発効範囲が証明できる薬の変更を1件に束ね、指示数と影響薬集合を読取専用で集計する。"""
from __future__ import annotations

from copy import deepcopy

from homecare_records import InvalidFields, calendar_date
from mcs_util import canonical, payload_hash, positive, search_fold
from pharmacy_medication_changes import SLOTS

UNIT_INSTRUCTION, UNIT_DIFF = "instruction", "diff"
STATUS_READY, STATUS_PARTIAL, STATUS_UNCOMPARABLE, STATUS_NO_CHANGE = "ready", "partial", "uncomparable", "no_change"
UNCOMPARABLE_REASONS = ("delayed", "cancelled", "evidence_mismatch", "unavailable", "undecidable")

_REASON_MAP = {k: r for r, ks in (
    ("delayed", ("delayed", "stale", "stale_response", "timeout")),
    ("cancelled", ("cancelled", "voided", "withdrawn")),
    ("evidence_mismatch", ("evidence_mismatch", "reason_mismatch", "version_mismatch",
                           "basis_mismatch", "reason_unavailable", "previous_changed")),
    ("unavailable", ("unavailable", "fetch_failed", "missing_source", "missing_edition", "missing_row")),
    ("undecidable", ("undecidable", "uncomparable", "conflict", "unreadable_direction", "ambiguous")),
) for k in ks}
_COMPARABLE_STATUSES = frozenset({"ok", "ready", "comparable", "changed", "unchanged", "no_change"})
_UNCHANGED_KINDS = frozenset({"", "none", "unchanged"})
_FORBIDDEN_SCOPES = frozenset({"forbidden", "unauthorized", "denied"})
_REF_FIELDS = (("prescription_id", "rx"), ("version", "v"), ("line_id", "id"),
               ("origin_position", "op"), ("stored_position", "sp"), ("position", "p"))


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _ident(value):
    return value if positive(value) else _text(value)


def _edition(raw, rx_key=None, ver_key=None, record=None):
    if isinstance(raw, dict):
        rx_id, ver = _ident(raw.get("prescription_id")), raw.get("version")
    elif isinstance(raw, (list, tuple)) and len(raw) == 2:
        rx_id, ver = _ident(raw[0]), raw[1]
    elif record is not None and rx_key and ver_key:
        rx_id, ver = _ident(record.get(rx_key)), record.get(ver_key)
    else:
        return None
    return {"prescription_id": rx_id, "version": ver} if rx_id is not None and positive(ver) else None


def _line_ref(raw):
    if not isinstance(raw, dict):
        return None
    ref = {"prescription_id": _ident(raw.get("prescription_id")), "line_id": _ident(raw.get("line_id")),
           **{k: raw.get(k) if positive(raw.get(k)) else None
              for k in ("version", "position", "stored_position", "origin_position", "rp_no")}}
    return ref if any(v is not None for v in ref.values()) else None


def _ref_tag(ref):
    return "none" if ref is None else (":".join(f"{tag}={ref[k]}" for k, tag in _REF_FIELDS if ref[k] is not None) or "none")


def _instruction_ref(record):
    raw = record.get("instruction") or record.get("instruction_ref")
    if isinstance(raw, dict):
        inst_id = _ident(raw.get("instruction_id") or raw.get("id"))
        inst_ver = raw.get("instruction_version") if "instruction_version" in raw else raw.get("version")
        kind = _text(raw.get("origin_kind") or raw.get("kind")) or ""
    else:
        inst_id = _ident(record.get("instruction_id") or record.get("origin_instruction_id"))
        inst_ver, kind = record.get("instruction_version"), _text(record.get("origin_kind") or record.get("instruction_kind")) or ""
    if inst_id is None or record.get("origin_proven") is False or (inst_ver is not None and _ident(inst_ver) is None):
        return None
    return {"origin_kind": kind, "instruction_id": inst_id, "instruction_version": inst_ver}


def _drug_info(record, before_ref, after_ref):
    raw = record.get("drug") if isinstance(record.get("drug"), dict) else {}
    vals = {k: _text(record.get(k) or raw.get(k)) for k in ("code_system", "drug_code", "drug_name", "strength")}
    explicit = _text(record.get("drug_key") or raw.get("drug_key"))
    if explicit:
        drug_key = explicit
    elif vals["code_system"] and vals["drug_code"]:
        drug_key = f"{vals['code_system']}:{vals['drug_code']}"
    else:
        # 薬名や行番号だけでは同一薬とみなさず、規格と元行・今回行の参照を含めて区別する。
        drug_key = "unkeyed:" + payload_hash([vals["strength"], _ref_tag(before_ref), _ref_tag(after_ref), vals["drug_name"]])[:16]
    return drug_key, {"drug_key": drug_key, **vals}


def _period(record, change_kind):
    src = record.get("effective_period") or record.get("period")
    src = src if isinstance(src, dict) else record
    start, end = _text(src.get("starts_on")), _text(src.get("ends_on"))
    first, last = _text(src.get("first_timing")), _text(src.get("last_timing"))
    info = {"starts_on": start, "first_timing": first, "ends_on": end, "last_timing": last}
    ok = (record.get("period_proven", True) is True and calendar_date(start)
          and (end is None or (calendar_date(end) and end >= start))
          and (first is None or first in SLOTS) and (last is None or (end is not None and last in SLOTS))
          and not (first and last and start == end and SLOTS.index(first) > SLOTS.index(last))
          and not (change_kind == "replace" and end is None))
    return info, ok


def _timings(record):
    raw = record.get("timings")
    if not isinstance(raw, (list, tuple)) or not raw:
        return [], False
    valid = [t for t in raw if isinstance(t, str) and t in SLOTS]
    return sorted(set(valid), key=SLOTS.index), len(valid) == len(raw) and record.get("timings_proven", True) is True


def _differences(record):
    src = record.get("differences") if isinstance(record.get("differences"), dict) else {}
    diffs = {}
    for axis, d_keys, b_key, a_key in (
        ("dose", ("dose", "dose_diff"), "before_dose", "after_dose"),
        ("timing", ("timing", "timing_diff"), "before_timings", "after_timings"),
        ("date", ("date", "period", "date_diff", "period_diff"), "before_period", "after_period"),
    ):
        val = next((src[k] for k in d_keys if k in src), None)
        if val is None:
            val = next((record[k] for k in d_keys if k in record and record[k] is not None), None)
        if val is None and (b_key in record or a_key in record) and record.get(b_key) != record.get(a_key):
            val = {"before": record.get(b_key), "after": record.get(a_key)}
        diffs[axis] = deepcopy(val)
    raw_in = src.get("input_required") if "input_required" in src else record.get("input_required")
    if isinstance(raw_in, (list, tuple, set, frozenset)):
        fields = sorted({f.strip() for f in raw_in if isinstance(f, str) and f.strip()})
        diffs["input_required"] = {"fields": fields, "reasons": []} if fields else None
    elif isinstance(raw_in, dict) and raw_in:
        diffs["input_required"] = deepcopy(raw_in)
    else:
        diffs["input_required"] = {"fields": [], "reasons": ["input_required"]} if raw_in is True else None
    return diffs, sorted(k for k, v in diffs.items() if v is not None)


def _is_visible(record, patient_id, allowed_patients, allowed_sources):
    if not isinstance(record, dict) or record.get("void_kind") == "wrong_patient":
        return False
    rec_patient = _ident(record.get("patient_id"))
    if (rec_patient != patient_id or (allowed_patients is not None and rec_patient not in allowed_patients)
            or ("authorized" in record and record["authorized"] is not True)
            or ("permitted" in record and record["permitted"] is not True)
            or record.get("scope") in _FORBIDDEN_SCOPES):
        return False
    return allowed_sources is None or _ident(record.get("source_key")) in allowed_sources


def _uncomparable_reason(record, base_ed, cur_ed, expected_seq, exp_base, exp_cur):
    raw_status = _text(record.get("status"))
    if raw_status in _REASON_MAP:
        return _REASON_MAP[raw_status], raw_status
    if raw_status is not None and raw_status not in _COMPARABLE_STATUSES:
        return "undecidable", raw_status
    if record.get("cancelled_at") is not None or record.get("voided_at") is not None or record.get("withdrawn") is True:
        return "cancelled", "cancelled"
    if record.get("delayed") is True or record.get("stale") is True:
        return "delayed", "stale_response" if record.get("stale") is True else "delayed"
    if expected_seq is not None and (seq := record.get("response_seq")) is not None:
        if not positive(seq) or seq < expected_seq:
            return "delayed", "stale_response"
        if seq > expected_seq:
            return "evidence_mismatch", "sequence_mismatch"
    if exp_cur is not None and cur_ed is not None and cur_ed != exp_cur:
        stale = cur_ed["prescription_id"] == exp_cur["prescription_id"] and cur_ed["version"] < exp_cur["version"]
        return ("delayed", "stale_edition") if stale else ("evidence_mismatch", "edition_mismatch")
    if record.get("evidence_matched") is False or (exp_base is not None and base_ed is not None and base_ed != exp_base):
        return "evidence_mismatch", "evidence_mismatch" if record.get("evidence_matched") is False else "base_edition_mismatch"
    if record.get("unreadable_direction") is True:
        return "undecidable", "unreadable_direction"
    if record.get("confirmation") == "conflict" or record.get("comparable") is False:
        return "undecidable", "conflict" if record.get("confirmation") == "conflict" else "uncomparable"
    return None


def _uncomparable_entry(reason, detail, *, drug_key=None, rp_no=None, source_key=None,
                        base_ed=None, cur_ed=None, inst_ref=None, before_ref=None, after_ref=None):
    return {"reason": reason, "detail_reason": detail, "drug_key": drug_key, "rp_no": rp_no,
            "source_key": source_key, "base_edition": base_ed, "current_edition": cur_ed,
            "instruction_ref": inst_ref, "before_ref": before_ref, "after_ref": after_ref}


def _build_group(group_key, unit_kind, unproved, meta, items):
    ordered = sorted(items, key=lambda x: (x["rp_no"] or 0, x["drug_key"], x["stable_key"], canonical(x["differences"])))
    drugs = sorted({x["drug_key"] for x in ordered})
    return {"group_key": group_key, "unit_kind": unit_kind, "proved": unit_kind == UNIT_INSTRUCTION,
            "unproved_reasons": sorted(set(unproved)), **meta, "drug_count": len(drugs), "drug_keys": drugs,
            "rp_numbers": sorted({x["rp_no"] for x in ordered if x["rp_no"] is not None}),
            "diff_axes": sorted({ax for x in ordered for ax in x["diff_axes"]}), "items": ordered}


def _result(patient_id, groups, uncomparable, fetch_count=0):
    ordered_g = sorted(groups, key=lambda g: (
        0 if g["unit_kind"] == UNIT_INSTRUCTION else 1, g["effective_period"]["starts_on"] or "",
        g["effective_period"]["ends_on"] or "", g["timings"], g["change_kind"] or "",
        g["group_key"], g["items"][0]["stable_key"]))
    ordered_u = sorted(uncomparable, key=lambda u: (
        u["reason"], u["detail_reason"], u["drug_key"] or "", u["rp_no"] or 0,
        canonical(u["before_ref"]), canonical(u["after_ref"]), canonical(u["instruction_ref"])))
    affected = sorted({it["drug_key"] for g in ordered_g for it in g["items"]})
    inst_count = sum(1 for g in ordered_g if g["unit_kind"] == UNIT_INSTRUCTION)
    status = (STATUS_PARTIAL if ordered_g and ordered_u else STATUS_READY if ordered_g
              else STATUS_UNCOMPARABLE if ordered_u else STATUS_NO_CHANGE)
    return {"patient_id": patient_id, "status": status, "no_change_confirmed": status == STATUS_NO_CHANGE,
            "has_uncertainty": bool(ordered_u),
            "summary": {"instruction_count": inst_count, "diff_count": len(ordered_g) - inst_count,
                        "total_change_units": len(ordered_g), "affected_drug_count": len(affected),
                        "affected_drug_keys": affected, "uncomparable_count": len(ordered_u),
                        "uncomparable_reasons": sorted({u["reason"] for u in ordered_u}),
                        "comparison_fetch_count": fetch_count},
            "groups": ordered_g, "uncomparable": ordered_u}


def group_change_records(patient_id, records, *, allowed_patients=None, allowed_sources=None,
                         expected_seq=None, expected_base_edition=None, expected_current_edition=None,
                         comparison_status=STATUS_READY, comparison_reason=None):
    """証明一致する複数薬の変更だけを1指示へ束ね、指示数と影響薬集合を副作用なしで集計する。"""
    pid = _ident(patient_id)
    if pid is None or not isinstance(records, (list, tuple)):
        raise InvalidFields([k for k, ok in (("patient_id", pid is not None), ("records", isinstance(records, (list, tuple)))) if not ok])
    if allowed_patients is not None and pid not in allowed_patients:
        return _result(pid, [], [])
    exp_base = _edition(expected_base_edition) if expected_base_edition is not None else None
    exp_cur = _edition(expected_current_edition) if expected_current_edition is not None else None
    uncomparable, proved_buckets, diff_groups = [], {}, []
    if comparison_status not in (STATUS_READY, "ok", STATUS_NO_CHANGE):
        uncomparable.append(_uncomparable_entry(_REASON_MAP.get(comparison_status, "undecidable"),
                                                _text(comparison_reason) or str(comparison_status), base_ed=exp_base, cur_ed=exp_cur))
    for raw in records:
        if not _is_visible(raw, pid, allowed_patients, allowed_sources):
            continue
        before_ref, after_ref = _line_ref(raw.get("before_ref") or raw.get("origin_ref")), _line_ref(raw.get("after_ref") or raw.get("current_ref"))
        source_key, dept = _ident(raw.get("source_key")), _text(raw.get("department")) or ""
        base_ed = _edition(raw.get("base_edition") or raw.get("previous_edition"), "base_prescription_id", "base_version", raw) or _edition(before_ref)
        cur_ed = _edition(raw.get("current_edition"), "current_prescription_id", "current_version", raw) or _edition(after_ref)
        inst_ref = _instruction_ref(raw)
        drug_key, drug_info = _drug_info(raw, before_ref, after_ref)
        rp_no = raw.get("rp_no") if positive(raw.get("rp_no")) else ((after_ref or {}).get("rp_no") or (before_ref or {}).get("rp_no"))
        if bad := _uncomparable_reason(raw, base_ed, cur_ed, expected_seq, exp_base, exp_cur):
            uncomparable.append(_uncomparable_entry(bad[0], bad[1], drug_key=drug_key, rp_no=rp_no, source_key=source_key,
                                                    base_ed=base_ed, cur_ed=cur_ed, inst_ref=inst_ref, before_ref=before_ref, after_ref=after_ref))
            continue
        change_kind = _text(raw.get("change_kind") or raw.get("relation"))
        diffs, diff_axes = _differences(raw)
        if not diff_axes and (change_kind is None or change_kind in _UNCHANGED_KINDS) and raw.get("status") in (None, "ok", "ready", "unchanged", "no_change"):
            continue
        period_info, period_ok = _period(raw, change_kind)
        slots, timings_ok = _timings(raw)
        recreated = raw.get("recreated") is True
        stable_key = f"{drug_key}|origin:{_ref_tag(before_ref)}|current:{_ref_tag(after_ref)}" + ("|recreated" if recreated else "")
        item = {"stable_key": stable_key, "drug_key": drug_key, "rp_no": rp_no, "drug": drug_info,
                "effective_period": period_info, "timings": slots, "before_ref": before_ref, "after_ref": after_ref,
                "instruction_ref": inst_ref, "differences": diffs, "diff_axes": diff_axes, "recreated": recreated}
        unproved = [name for name, ok in (
            ("missing_source", source_key is not None), ("missing_base_edition", base_ed is not None),
            ("missing_current_edition", cur_ed is not None), ("missing_instruction_id", inst_ref is not None),
            ("unknown_change_kind", change_kind is not None and change_kind not in ("unknown", *_UNCHANGED_KINDS)),
            ("unproved_period", period_ok), ("unproved_timings", timings_ok), ("recreated_line", not recreated)) if not ok]
        meta = {"source_key": source_key, "department": dept, "base_edition": base_ed, "current_edition": cur_ed,
                "instruction_ref": inst_ref, "change_kind": change_kind, "effective_period": period_info, "timings": slots}
        if not unproved:
            gkey = "inst:" + payload_hash([source_key, search_fold(dept), base_ed, cur_ed, inst_ref, change_kind, period_info, slots])
            proved_buckets.setdefault(gkey, (meta, []))[1].append(item)
        else:
            dkey = "diff:" + payload_hash([stable_key, change_kind, inst_ref, period_info, slots, diffs, unproved])
            diff_groups.append(_build_group(dkey, UNIT_DIFF, unproved, meta, [item]))
    return _result(pid, [_build_group(k, UNIT_INSTRUCTION, (), m, it) for k, (m, it) in proved_buckets.items()] + diff_groups, uncomparable)


def collect_grouped_changes(patient_id, line_requests, fetch_comparison, *,
                            allowed_patients=None, allowed_sources=None, expected_seq=None):
    """同一処方ペアの比較を1回だけ取得し、許可範囲内の変更指示と影響薬集合を集計する。"""
    pid = _ident(patient_id)
    if pid is None or not isinstance(line_requests, (list, tuple)) or not callable(fetch_comparison):
        raise InvalidFields([k for k, ok in (("patient_id", pid is not None), ("line_requests", isinstance(line_requests, (list, tuple))), ("fetch_comparison", callable(fetch_comparison))) if not ok])
    if allowed_patients is not None and pid not in allowed_patients:
        return _result(pid, [], [], fetch_count=0)
    unique_specs, collected = {}, []
    for req in line_requests:
        if not _is_visible(req, pid, allowed_patients, allowed_sources):
            continue
        source_key = _ident(req.get("source_key"))
        base_ed = _edition(req.get("base_edition"), "base_prescription_id", "base_version", req)
        cur_ed = _edition(req.get("current_edition"), "current_prescription_id", "current_version", req)
        if source_key is None or base_ed is None or cur_ed is None:
            collected.append({"patient_id": pid, "source_key": source_key, "base_edition": base_ed,
                              "current_edition": cur_ed, "drug_key": _text(req.get("drug_key")), "status": "missing_edition"})
            continue
        unique_specs.setdefault(canonical([pid, source_key, base_ed, cur_ed]),
                                {"patient_id": pid, "source_key": source_key, "base_edition": base_ed, "current_edition": cur_ed})
    for ckey in sorted(unique_specs):
        spec = unique_specs[ckey]
        try:
            payload = fetch_comparison(dict(spec))
        except TimeoutError:
            collected.append({**spec, "status": "timeout"})
        except (OSError, LookupError):
            collected.append({**spec, "status": "fetch_failed"})
        else:
            if isinstance(payload, (list, tuple)):
                collected.extend(payload)
            elif isinstance(payload, dict):
                resp_seq = payload.get("response_seq")
                if expected_seq is not None and resp_seq is not None and (not positive(resp_seq) or resp_seq < expected_seq):
                    collected.append({**spec, "status": "stale_response"})
                    continue
                if (status := _text(payload.get("status"))) and status not in _COMPARABLE_STATUSES:
                    collected.append({**spec, "status": status})
                if isinstance(payload.get("records"), (list, tuple)):
                    collected.extend(payload["records"])
            else:
                collected.append({**spec, "status": "unavailable" if payload is None else "undecidable"})
    result = group_change_records(pid, collected, allowed_patients=allowed_patients,
                                  allowed_sources=allowed_sources, expected_seq=expected_seq)
    result["summary"]["comparison_fetch_count"] = len(unique_specs)
    return result
