"""元の指示と発効範囲が証明できる薬の変更を1件に束ね、指示数と影響薬集合を読取専用で集計する。"""
from __future__ import annotations

from copy import deepcopy

from homecare_records import InvalidFields, calendar_date
from mcs_util import canonical, payload_hash, positive, search_fold
from pharmacy_drug_links import drug_key as canonical_drug_key
from pharmacy_medication_changes import _RELATIONS, _STOP, SLOTS

UNIT_INSTRUCTION, UNIT_DIFF = "instruction", "diff"
STATUS_READY, STATUS_PARTIAL, STATUS_UNCOMPARABLE, STATUS_NO_CHANGE = "ready", "partial", "uncomparable", "no_change"
UNCOMPARABLE_REASONS = ("delayed", "cancelled", "evidence_mismatch", "unavailable", "undecidable")
_REASON_MAP = {k: r for r, ks in (
    ("delayed", ("delayed", "stale", "stale_response", "stale_edition", "timeout")),
    ("cancelled", ("cancelled", "voided", "withdrawn")),
    ("evidence_mismatch", ("evidence_mismatch", "reason_mismatch", "version_mismatch", "basis_mismatch",
                           "reason_unavailable", "previous_changed", "sequence_mismatch", "source_mismatch",
                           "edition_mismatch", "base_edition_mismatch", "ref_edition_mismatch")),
    ("unavailable", ("unavailable", "fetch_failed", "missing_source", "missing_edition", "missing_row")),
    ("undecidable", ("undecidable", "uncomparable", "conflict", "unreadable_direction", "ambiguous")),
) for k in ks}
# change_kind（変更理由の種別）と relation（薬ごとの扱い）は作る側で別の語彙。互いの別名にしない
_NO_CHANGE_STATUSES, _UNCHANGED_KINDS = frozenset({"unchanged", "no_change"}), frozenset({"", "none", "unchanged"})
_COMPARABLE_STATUSES = frozenset({"ok", "ready", "comparable", "changed", *_NO_CHANGE_STATUSES})
_ADD_KINDS = frozenset({"add", "added", "new", "start"})
_STOP_KINDS = frozenset({"stop", "stopped", "discontinue", "delete", "removed"})
_FORBIDDEN_SCOPES = frozenset({"forbidden", "unauthorized", "denied"})
_LOCATOR_KEYS = ("line_id", "position", "stored_position", "origin_position")
_REF_FIELDS = (("prescription_id", "rx"), ("version", "v"), ("line_id", "id"), ("origin_position", "op"),
               ("stored_position", "sp"), ("position", "p"), ("rp_no", "rp"))
_BASE_ED_SPEC = (("base_edition", "origin_edition", "previous_edition"),
                 (("base_prescription_id", "base_version"), ("origin_prescription_id", "origin_version"),
                  ("previous_prescription_id", "previous_version")))
_CUR_ED_SPEC = (("current_edition",), (("current_prescription_id", "current_version"),))
_AXES = (("dose", ("dose", "dose_diff"), "before_dose", "after_dose"),
         ("timing", ("timing", "timing_diff"), "before_timings", "after_timings"),
         ("date", ("date", "period", "date_diff", "period_diff"), "before_period", "after_period"))
_DIFF_KEYS = frozenset({"input_required", *(k for axis in _AXES for k in axis[1])})
_PERIOD_KEYS = ("starts_on", "first_timing", "ends_on", "last_timing")

# 「変更なし」の確定は許可リスト方式。ここに無いキーや値を持つ応答・明細では確定しない
_UNCHANGED_STATUSES = (None, "ok", "ready", "comparable", *sorted(_NO_CHANGE_STATUSES))
_CONTEXT_KEYS = frozenset({
    "patient_id", "source_key", "source_id", "authorized", "permitted", "scope", "void_kind", "status", "response_seq",
    "cancelled_at", "voided_at", "withdrawn", "delayed", "stale", "evidence_matched", "comparable",
    "unreadable_direction", "confirmation",
    *(k for spec in (_BASE_ED_SPEC, _CUR_ED_SPEC) for k in (*spec[0], *(x for pair in spec[1] for x in pair)))})
_RESPONSE_KEYS = _CONTEXT_KEYS | {"records"}
_RECORD_KEYS = _CONTEXT_KEYS | _DIFF_KEYS | frozenset(_LOCATOR_KEYS) | frozenset(_PERIOD_KEYS) | frozenset(
    k for axis in _AXES for k in axis[2:]) | {
    "differences", "change_kind", "relation", "role", "instruction_id", "instruction_version", "origin_kind",
    "department", "origin_proven", "continuity_proven", "period_proven", "timings_proven", "recreated",
    "effective_period", "timings",
    "rp_no", "before_ref", "after_ref", "code_system", "drug_code", "drug_name", "strength", "drug_key"}


def _text(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def _ident(v):
    return v if positive(v) else _text(v)


def _flag(obj, key):
    """打ち消し側の旗。False/None と明示されない値はすべて立っているとみなす。"""
    value = obj.get(key)
    return value is not None and value is not False


def _unproven(obj, key):
    """証明側の旗。指定があるのに True でなければ未証明とする。"""
    return key in obj and obj[key] is not True


def _require(*checks):
    if bad := [name for name, ok in checks if not ok]:
        raise InvalidFields(bad)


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
    numbers = ("version", "position", "stored_position", "origin_position", "rp_no")
    ref = {"prescription_id": _ident(raw.get("prescription_id")), "line_id": _ident(raw.get("line_id")),
           **{k: raw.get(k) if positive(raw.get(k)) else None for k in numbers}}
    return ref if any(v is not None for v in ref.values()) else None


def _ref_tag(ref):
    return "none" if ref is None else (":".join(f"{t}={ref[k]}" for k, t in _REF_FIELDS if ref[k] is not None)
                                       or "none")


def _ref_mismatch(raw_ref, ref, ed):
    return isinstance(raw_ref, dict) and ed is not None and any(
        raw_ref.get(k) is not None and (ref is None or ref[k] != ed[k]) for k in ("prescription_id", "version"))


def _instruction_ref(record):
    inst_id, inst_ver = _ident(record.get("instruction_id")), _ident(record.get("instruction_version"))
    kind = _text(record.get("origin_kind"))
    proven = not _unproven(record, "origin_proven")
    missing = [n for n, ok in (("missing_instruction_id", inst_id is not None and proven),
                               ("missing_instruction_kind", kind is not None),
                               ("missing_instruction_version", inst_ver is not None)) if not ok]
    if missing:
        return None, missing
    return {"origin_kind": kind, "instruction_id": inst_id, "instruction_version": inst_ver}, []


def _has_locator(*refs):
    """処方IDと版を持つ行参照だけを行の特定に使う。"""
    return any(r is not None and r["prescription_id"] is not None and r["version"] is not None
               and any(r[k] is not None for k in _LOCATOR_KEYS) for r in refs)


def _drug_info(record, before_ref, after_ref, *, rp_no, source_key, dept, base_ed, cur_ed, inst_ref, kinds,
               period_info, slots, diffs, unkeyed_seen):
    vals = {k: _text(record.get(k)) for k in ("code_system", "drug_code", "drug_name", "strength")}
    explicit, dkey = _text(record.get("drug_key")), None
    if vals["drug_code"]:
        dkey = canonical_drug_key({"code_system": vals["code_system"] or "", "drug_code": vals["drug_code"]})
    elif explicit and explicit.startswith("code:"):
        sys_name, sep, code = explicit[5:].partition(":")
        if sep and code.strip():
            dkey = canonical_drug_key({"code_system": sys_name.strip(), "drug_code": code.strip()})
    if dkey is None:
        name = vals["drug_name"] or (explicit[5:].strip() if explicit and explicit.startswith("name:") else explicit)
        identity = [vals["strength"], name, rp_no, _ref_tag(before_ref), _ref_tag(after_ref),
                    [record.get(k) for k in _LOCATOR_KEYS], source_key, dept, base_ed, cur_ed]
        located = (base_ed or cur_ed) and any(record.get(k) is not None for k in _LOCATOR_KEYS)
        if located or _has_locator(before_ref, after_ref):
            dkey = f"unkeyed:{payload_hash(identity)[:16]}"  # 同じ行の複数の理由は1薬
        else:  # 行を特定できない明細は1件ずつ分ける（多く数えても、別の薬は統合しない）
            base_h = payload_hash([*identity, inst_ref, *kinds, period_info, slots, diffs])
            unkeyed_seen[base_h] = unkeyed_seen.get(base_h, 0) + 1
            dkey = f"unkeyed:{payload_hash([base_h, unkeyed_seen[base_h]])[:16]}"
    return dkey, {"drug_key": dkey, **vals}


def _differences(record):
    src = record.get("differences") if isinstance(record.get("differences"), dict) else {}
    diffs = {}
    for axis, d_keys, b_key, a_key in _AXES:
        val = next((d[k] for d in (src, record) for k in d_keys if d.get(k) is not None), None)
        if val is None and (b_key in record or a_key in record) and record.get(b_key) != record.get(a_key):
            val = {"before": record.get(b_key), "after": record.get(a_key)}
        diffs[axis] = deepcopy(val)
    required = (src.get("input_required"), record.get("input_required"))
    raw_in = required[0] or required[1]
    if isinstance(raw_in, (list, tuple, set, frozenset)):
        fields = sorted({f.strip() for f in raw_in if isinstance(f, str) and f.strip()})
        diffs["input_required"] = {"fields": fields, "reasons": []} if fields else None
    else:
        default = {"fields": [], "reasons": ["input_required"]} if raw_in else None
        diffs["input_required"] = deepcopy(raw_in) if isinstance(raw_in, dict) and raw_in else default
    # 空でないのに読み取れない要入力は、差分なしと数えない
    empty = all(v is None or v is False or v in ([], (), {}) for v in required)
    unread = not empty and diffs["input_required"] is None or any(
        isinstance(v, (list, tuple, set, frozenset)) and not all(_text(f) for f in v) for v in required)
    return diffs, sorted(k for k, v in diffs.items() if v is not None), unread


def _continuity_ok(raw, change_kind, relation, before_ref, after_ref):
    b_ok, a_ok = _has_locator(before_ref), _has_locator(after_ref)
    if _unproven(raw, "continuity_proven") or (not b_ok and not a_ok):
        return False
    # relation の add（併用追加）は旧行を指定するため、新規行（after だけ）には含めない
    added, stopped = change_kind in _ADD_KINDS, change_kind in _STOP_KINDS or relation in _STOP
    if added or stopped:
        return not (added and stopped) and (a_ok if added else b_ok)
    if not (b_ok and a_ok):
        return False
    if before_ref["line_id"] is not None and before_ref["line_id"] == after_ref["line_id"]:
        return True
    origin = after_ref["origin_position"]
    return origin is not None and origin in (before_ref[k] for k in ("origin_position", "position", "stored_position"))


def _readable(raw):
    """差分と種別の形が読めるか。読めない形は差分の有無にかかわらず比較不能にする。"""
    diffs = raw.get("differences")
    if diffs is not None and not (isinstance(diffs, dict) and all(k in _DIFF_KEYS for k in diffs)):
        return False
    if any(raw.get(k) is not None and not isinstance(raw[k], str) for k in ("change_kind", "relation", "status")):
        return False
    return raw.get("relation") is None or raw["relation"] in _RELATIONS


def _response_allows_unchanged(payload):
    """辞書の応答全体が「変更なし」と両立するか。"""
    return (payload.keys() <= _RESPONSE_KEYS and payload.get("status") in _UNCHANGED_STATUSES
            and payload.get("confirmation") in (None, "confirmed"))


def _proves_unchanged(raw, *, source_key, base_ed, cur_ed, before_ref, after_ref, diff_axes):
    """明細1件を「変更なし」と数える条件。全部を満たすときだけ真。"""
    period = raw.get("effective_period")
    return all((
        raw.keys() <= _RECORD_KEYS,
        period is None or (isinstance(period, dict) and all(k in _PERIOD_KEYS for k in period)),
        # 明示の信号。relation の none は「指定なし」なので根拠にしない
        raw.get("status") in _NO_CHANGE_STATUSES or raw.get("change_kind") in ("none", "unchanged"),
        raw.get("status") in _UNCHANGED_STATUSES,
        raw.get("change_kind") in (None, *sorted(_UNCHANGED_KINDS)),
        raw.get("relation") in (None, "none"),
        raw.get("role") in (None, "continue"),
        raw.get("confirmation") in (None, "confirmed"),
        not diff_axes,
        source_key is not None and base_ed is not None and cur_ed is not None,
        _has_locator(before_ref) and _has_locator(after_ref),
        _continuity_ok(raw, raw.get("change_kind"), None, before_ref, after_ref),
        not _flag(raw, "recreated"),
        not any(_unproven(raw, k) for k in ("origin_proven", "period_proven", "timings_proven")),
    ))


def _is_visible(record, pid, allowed_patients, allowed_sources, *, require_patient=True, require_source=True):
    if not isinstance(record, dict) or record.get("void_kind") == "wrong_patient":
        return False
    if require_patient or "patient_id" in record:
        rec_p = _ident(record.get("patient_id"))
        if rec_p != pid or (allowed_patients is not None and rec_p not in allowed_patients):
            return False
    if (("authorized" in record and record["authorized"] is not True)
            or ("permitted" in record and record["permitted"] is not True)
            or record.get("scope") in _FORBIDDEN_SCOPES):
        return False
    if allowed_sources is None or _src_key(record) in allowed_sources:
        return True
    return not require_source and not any(k in record for k in ("source_key", "source_id"))


def _seq_mismatch(seq, expected_seq):
    if expected_seq is None or (positive(seq) and seq == expected_seq):
        return None
    return ("delayed" if positive(seq) and seq < expected_seq else "evidence_mismatch", "sequence_mismatch")


def _status_reason(record):
    status = _text(record.get("status"))
    if status in _REASON_MAP or (status is not None and status not in _COMPARABLE_STATUSES):
        return _REASON_MAP.get(status, "undecidable"), status
    return None


def _context_reason(record, source_key, base_ed, cur_ed, expected_seq, exp_source, exp_base, exp_cur, *,
                    inherited_seq=None, mismatch=None):
    """状態以外（取消・遅延・順序・版・根拠）から比較できない理由を返す。"""
    if record.get("cancelled_at") is not None or record.get("voided_at") is not None or _flag(record, "withdrawn"):
        return "cancelled", "cancelled"
    if _flag(record, "delayed") or _flag(record, "stale"):
        return "delayed", "stale_response" if _flag(record, "stale") else "delayed"
    if bad := _seq_mismatch(record.get("response_seq") if "response_seq" in record else inherited_seq, expected_seq):
        return bad
    if exp_source is not None and source_key != exp_source:
        return "evidence_mismatch", "source_mismatch"
    if exp_cur is not None and cur_ed != exp_cur:
        older = (cur_ed is not None and cur_ed["prescription_id"] == exp_cur["prescription_id"]
                 and cur_ed["version"] < exp_cur["version"])
        return ("delayed", "stale_edition") if older else ("evidence_mismatch", "edition_mismatch")
    unmatched = _unproven(record, "evidence_matched")
    if unmatched or (exp_base is not None and base_ed != exp_base):
        return "evidence_mismatch", "evidence_mismatch" if unmatched else "base_edition_mismatch"
    if mismatch:
        return "evidence_mismatch", mismatch
    if _flag(record, "unreadable_direction"):
        return "undecidable", "unreadable_direction"
    if record.get("confirmation") == "conflict":
        return "undecidable", "conflict"
    return ("undecidable", "uncomparable") if _unproven(record, "comparable") else None


def _u_entry(reason, detail, *, drug_key=None, rp_no=None, source_key=None, base_ed=None, cur_ed=None, inst_ref=None,
             before_ref=None, after_ref=None, comparison=None):
    return {"reason": reason, "detail_reason": detail, "drug_key": drug_key, "rp_no": rp_no, "source_key": source_key,
            "base_edition": base_ed, "current_edition": cur_ed, "instruction_ref": inst_ref,
            "before_ref": before_ref, "after_ref": after_ref, **(comparison or {})}


def _build_group(group_key, unit_kind, unproved, meta, items):
    ordered = sorted(items, key=lambda x: (x["rp_no"] or 0, x["drug_key"], x["stable_key"],
                                           canonical(x["differences"])))
    drugs = sorted({x["drug_key"] for x in ordered})
    return {"group_key": group_key, "unit_kind": unit_kind, "proved": unit_kind == UNIT_INSTRUCTION,
            "unproved_reasons": sorted(set(unproved)), **meta, "drug_count": len(drugs), "drug_keys": drugs,
            "rp_numbers": sorted({x["rp_no"] for x in ordered if x["rp_no"] is not None}),
            "diff_axes": sorted({ax for x in ordered for ax in x["diff_axes"]}), "items": ordered}


def _result(pid, buckets=None, diffs_out=(), uncomparable=(), *, fetch_count=0, no_change_ok=True):
    groups = [_build_group(k, UNIT_INSTRUCTION, (), m, it) for k, (m, it) in (buckets or {}).items()] + list(diffs_out)

    def group_order(g):
        period = g["effective_period"]
        return (0 if g["unit_kind"] == UNIT_INSTRUCTION else 1, period["starts_on"] or "", period["ends_on"] or "",
                g["timings"], g["change_kind"] or "", g["relation"] or "", g["group_key"], g["items"][0]["stable_key"])

    def uncomparable_order(u):
        return (u["reason"], u["detail_reason"], u["drug_key"] or "", u["rp_no"] or 0, canonical(u["before_ref"]),
                canonical(u["after_ref"]), canonical(u["instruction_ref"]))

    ordered_g, ordered_u = sorted(groups, key=group_order), sorted(uncomparable, key=uncomparable_order)
    affected = sorted({it["drug_key"] for g in ordered_g for it in g["items"]})
    inst_count = sum(1 for g in ordered_g if g["unit_kind"] == UNIT_INSTRUCTION)
    if ordered_g:
        status = STATUS_PARTIAL if ordered_u else STATUS_READY
    else:
        status = STATUS_UNCOMPARABLE if ordered_u or not no_change_ok else STATUS_NO_CHANGE
    summary = {"instruction_count": inst_count, "diff_count": len(ordered_g) - inst_count,
               "total_change_units": len(ordered_g), "affected_drug_count": len(affected),
               "affected_drug_keys": affected, "uncomparable_count": len(ordered_u),
               "uncomparable_reasons": sorted({u["reason"] for u in ordered_u}), "comparison_fetch_count": fetch_count}
    return {"patient_id": pid, "status": status, "no_change_confirmed": status == STATUS_NO_CHANGE,
            "has_uncertainty": bool(ordered_u) or status == STATUS_UNCOMPARABLE,
            "summary": summary, "groups": ordered_g, "uncomparable": ordered_u}


def _ingest_records(pid, records, buckets, diffs_out, uncomparable, unkeyed_seen, *, allowed_patients, allowed_sources,
                    expected_seq, exp_source, exp_base, exp_cur, inherited_seq=None, draft_comparison=False):
    visible, by_detail = 0, {}
    for raw in records:
        if not isinstance(raw, dict):
            uncomparable.append(_u_entry("undecidable", "invalid_record", source_key=exp_source, base_ed=exp_base,
                                         cur_ed=exp_cur))
            continue
        if not _is_visible(raw, pid, allowed_patients, allowed_sources):
            continue
        visible += 1
        raw_b, raw_a = raw.get("before_ref"), raw.get("after_ref")
        before_ref, after_ref = _line_ref(raw_b), _line_ref(raw_a)
        source_key, dept = _src_key(raw), _text(raw.get("department")) or ""
        base_ed = _extract_ed(raw, _BASE_ED_SPEC, _edition(before_ref))
        cur_ed = _extract_ed(raw, _CUR_ED_SPEC, _edition(after_ref))
        inst_ref, inst_missing = _instruction_ref(raw)
        change_kind, relation = _text(raw.get("change_kind")), _text(raw.get("relation"))
        diffs, diff_axes, unread_input = _differences(raw)
        p_src = raw.get("effective_period")
        p_src = p_src if isinstance(p_src, dict) else raw
        period_info = {k: _text(p_src.get(k)) for k in _PERIOD_KEYS}
        start, first, end, last = period_info.values()
        changes = relation in _RELATIONS and relation not in ("none", "unknown")
        alias_bad = (changes and change_kind in ("none", "unchanged")
                     or any(raw.get(k) is not None and _text(raw[k]) != v for k, v in period_info.items()))
        raw_t = raw.get("timings")
        listed = raw_t if isinstance(raw_t, (list, tuple)) else []
        valid_t = [t for t in listed if isinstance(t, str) and t in SLOTS]
        slots = sorted(set(valid_t), key=SLOTS.index)
        timings_ok = bool(valid_t) and len(valid_t) == len(raw_t) and not _unproven(raw, "timings_proven")
        refs_rp = (after_ref or {}).get("rp_no") or (before_ref or {}).get("rp_no")
        rp_no = raw.get("rp_no") if positive(raw.get("rp_no")) else refs_rp
        drug_key, drug_info = _drug_info(
            raw, before_ref, after_ref, rp_no=rp_no, source_key=source_key, dept=dept, base_ed=base_ed, cur_ed=cur_ed,
            inst_ref=inst_ref, kinds=[change_kind, relation], period_info=period_info, slots=slots, diffs=diffs,
            unkeyed_seen=unkeyed_seen)
        refs = {"source_key": source_key, "base_ed": base_ed, "cur_ed": cur_ed,
                "before_ref": before_ref, "after_ref": after_ref}
        ctx = {"drug_key": drug_key, "rp_no": rp_no, "inst_ref": inst_ref, **refs}
        ref = raw.get("comparison_item")
        detail = None
        if (isinstance(ref, tuple) and len(ref) == 2 and positive(ref[1])
                and ref[0] in ("groups", "mixes", "instruction_comparison", "standalone_preparation_comparison")):
            detail = {"collection": ref[0], "number": ref[1]}
            if draft_comparison:
                ctx["comparison"] = {"comparison_item": detail, "change_kind": change_kind, "timings": slots}
        ref_bad = _ref_mismatch(raw_b, before_ref, base_ed) or _ref_mismatch(raw_a, after_ref, cur_ed)
        mismatch = "ref_edition_mismatch" if ref_bad else ("alias_mismatch" if alias_bad else None)
        if bad := _status_reason(raw) or _context_reason(
                raw, source_key, base_ed, cur_ed, expected_seq, exp_source, exp_base, exp_cur,
                inherited_seq=inherited_seq, mismatch=mismatch):
            uncomparable.append(_u_entry(bad[0], bad[1], **ctx))
            continue
        if unread_input or not _readable(raw):
            uncomparable.append(_u_entry("undecidable", "incomplete_record", **ctx))
            continue
        if not diff_axes and relation in (None, "none") and (change_kind is None or change_kind in _UNCHANGED_KINDS):
            if not _proves_unchanged(raw, **refs, diff_axes=diff_axes):
                uncomparable.append(_u_entry("undecidable", "incomplete_record", **ctx))
            continue
        period_ok = (not _unproven(raw, "period_proven") and calendar_date(start)
                     and (end is None or (calendar_date(end) and end >= start))
                     and (first is None or first in SLOTS) and (last is None or (end is not None and last in SLOTS))
                     and not (first and last and start == end and SLOTS.index(first) > SLOTS.index(last))
                     and not (relation == "replace" and end is None))
        known_kind = "unknown" not in (change_kind, relation) and (
            changes or (change_kind is not None and change_kind not in _UNCHANGED_KINDS))
        recreated, has_ref = _flag(raw, "recreated"), _has_locator(before_ref, after_ref)
        stable_key = f"{drug_key}|origin:{_ref_tag(before_ref)}|current:{_ref_tag(after_ref)}"
        stable_key += "|recreated" if recreated else ""
        item = {"stable_key": stable_key, "drug_key": drug_key, "rp_no": rp_no, "drug": drug_info,
                "effective_period": period_info, "timings": slots, "before_ref": before_ref, "after_ref": after_ref,
                "instruction_ref": inst_ref, "differences": diffs, "diff_axes": diff_axes, "recreated": recreated}
        continuity = not has_ref or _continuity_ok(raw, change_kind, relation, before_ref, after_ref)
        unproved = inst_missing + [n for n, ok in (
            ("missing_source", source_key is not None), ("missing_base_edition", base_ed is not None),
            ("missing_current_edition", cur_ed is not None), ("missing_line_ref", has_ref),
            ("unknown_change_kind", known_kind), ("unproved_period", period_ok), ("unproved_timings", timings_ok),
            ("recreated_line", not recreated), ("unproved_continuity", continuity)) if not ok]
        meta = {"source_key": source_key, "department": dept, "base_edition": base_ed, "current_edition": cur_ed,
                "instruction_ref": inst_ref, "change_kind": change_kind, "relation": relation,
                "effective_period": period_info, "timings": slots}
        if not unproved:
            key = [source_key, search_fold(dept), base_ed, cur_ed, inst_ref, change_kind, relation, period_info, slots]
            buckets.setdefault("inst:" + payload_hash(key), (meta, []))[1].append(item)
        else:
            key = [stable_key, change_kind, relation, inst_ref, period_info, slots, diffs, unproved]
            # 同じ画面の比較明細を区別する。保存された指示とみなす根拠にはしない。
            if detail:
                meta["comparison_item"] = detail
                if draft_comparison:
                    # 同じ下書きの同じ比較明細だけを束ねる。保存版や指示の根拠は補わない。
                    scope = payload_hash([meta, unproved, diffs])
                    by_detail.setdefault(scope, (meta, unproved, []))[2].append(item)
                    continue
                key.append(ref)
            diffs_out.append(_build_group("diff:" + payload_hash(key), UNIT_DIFF, unproved, meta, [item]))
    for scope, (meta, unproved, items) in by_detail.items():
        key = [scope, sorted(item["stable_key"] for item in items)]
        diffs_out.append(_build_group("diff:" + payload_hash(key), UNIT_DIFF, unproved, meta, items))
    return visible


def group_change_records(patient_id, records, *, allowed_patients=None, allowed_sources=None, expected_seq=None,
                         expected_base_edition=None, expected_origin_edition=None, expected_current_edition=None,
                         expected_source_key=None, comparison_status=STATUS_READY, comparison_reason=None,
                         draft_comparison=False):
    """証明一致する複数薬の変更だけを1指示へ束ね、指示数と影響薬集合を副作用なしで集計する。"""
    pid, exp_base, exp_origin, exp_cur, exp_source = (
        _ident(patient_id), _edition(expected_base_edition) if expected_base_edition is not None else None,
        _edition(expected_origin_edition) if expected_origin_edition is not None else None,
        _edition(expected_current_edition) if expected_current_edition is not None else None,
        _ident(expected_source_key) if expected_source_key is not None else None)
    _require(("patient_id", pid is not None), ("records", isinstance(records, (list, tuple))),
             ("expected_seq", expected_seq is None or positive(expected_seq)),
             ("expected_base_edition", expected_base_edition is None or exp_base is not None),
             ("expected_origin_edition", expected_origin_edition is None or exp_origin is not None),
             ("expected_current_edition", expected_current_edition is None or exp_cur is not None),
             ("expected_source_key", expected_source_key is None or exp_source is not None))
    if exp_base is not None and exp_origin is not None and exp_base != exp_origin:
        raise InvalidFields(["expected_base_edition", "expected_origin_edition"])
    if allowed_patients is not None and pid not in allowed_patients:
        return _result(pid, no_change_ok=False)
    exp_base, uncomparable, buckets, diffs_out = exp_origin or exp_base, [], {}, []
    if (comparison_status == "changed" and not records) or comparison_status not in _COMPARABLE_STATUSES:
        changed = comparison_status == "changed"
        reason = "undecidable" if changed else _REASON_MAP.get(comparison_status, "undecidable")
        detail = _text(comparison_reason) or ("missing_changed_records" if changed else str(comparison_status))
        uncomparable.append(_u_entry(reason, detail, source_key=exp_source, base_ed=exp_base, cur_ed=exp_cur))
    vis = _ingest_records(pid, records, buckets, diffs_out, uncomparable, {}, allowed_patients=allowed_patients,
                          allowed_sources=allowed_sources, expected_seq=expected_seq, exp_source=exp_source,
                          exp_base=exp_base, exp_cur=exp_cur, draft_comparison=draft_comparison)
    confirmed = comparison_status in _UNCHANGED_STATUSES and not uncomparable and vis == len(records)
    return _result(pid, buckets, diffs_out, uncomparable, no_change_ok=confirmed)


def collect_grouped_changes(patient_id, line_requests, fetch_comparison, *, allowed_patients=None,
                            allowed_sources=None, expected_seq=None):
    """同一処方ペアの比較を1回だけ取得し、許可範囲内の変更指示と影響薬集合を集計する。"""
    pid = _ident(patient_id)
    _require(("patient_id", pid is not None), ("line_requests", isinstance(line_requests, (list, tuple))),
             ("fetch_comparison", callable(fetch_comparison)),
             ("expected_seq", expected_seq is None or positive(expected_seq)))
    if allowed_patients is not None and pid not in allowed_patients:
        return _result(pid, no_change_ok=False)
    specs, uncomparable, buckets, diffs_out, unkeyed_seen = {}, [], {}, [], {}
    hidden = False  # 権限外・別患者を除いた集計は「変更なし」を確定しない
    for req in line_requests:
        if not isinstance(req, dict):
            uncomparable.append(_u_entry("undecidable", "invalid_request"))
        elif _is_visible(req, pid, allowed_patients, allowed_sources):
            source_key, base_ed, cur_ed = _src_key(req), _extract_ed(req, _BASE_ED_SPEC), _extract_ed(req, _CUR_ED_SPEC)
            if source_key is None or base_ed is None or cur_ed is None:
                uncomparable.append(_u_entry("unavailable", "missing_edition", drug_key=_text(req.get("drug_key")),
                                             source_key=source_key, base_ed=base_ed, cur_ed=cur_ed))
            else:
                specs.setdefault(canonical([pid, source_key, base_ed, cur_ed]), {
                    "patient_id": pid, "source_key": source_key, "base_edition": base_ed, "current_edition": cur_ed})
        else:
            hidden = True
    confirmed = bool(specs) and not uncomparable and not hidden
    for spec in (specs[k] for k in sorted(specs)):
        s_kw = {"source_key": spec["source_key"], "base_ed": spec["base_edition"], "cur_ed": spec["current_edition"]}
        ing_kw = {"allowed_patients": allowed_patients, "allowed_sources": allowed_sources,
                  "expected_seq": expected_seq, "exp_source": spec["source_key"],
                  "exp_base": spec["base_edition"], "exp_cur": spec["current_edition"]}
        err, payload = None, None
        try:
            payload = fetch_comparison(dict(spec))
        except (TimeoutError, OSError, LookupError) as exc:
            err = ("delayed", "timeout") if isinstance(exc, TimeoutError) else ("unavailable", "fetch_failed")
        if err is None and isinstance(payload, (list, tuple)) and payload:
            seen = _ingest_records(pid, payload, buckets, diffs_out, uncomparable, unkeyed_seen, **ing_kw)
            confirmed = seen == len(payload) and confirmed
        elif err is None and not isinstance(payload, dict):
            err = ("unavailable" if payload in (None, [], ()) else "undecidable", "invalid_response")
        elif err is None and not _is_visible(payload, pid, allowed_patients, allowed_sources,
                                             require_patient=False, require_source=False):
            confirmed = False
            continue
        elif err is None:
            status, recs = _text(payload.get("status")), payload.get("records")
            has_source = any(k in payload for k in ("source_key", "source_id"))
            p_src = _src_key(payload, strict=True) if has_source else spec["source_key"]
            p_base = _extract_ed(payload, _BASE_ED_SPEC, spec["base_edition"], strict=True)
            p_cur = _extract_ed(payload, _CUR_ED_SPEC, spec["current_edition"], strict=True)
            confirmed = _response_allows_unchanged(payload) and confirmed
            if status is None:
                err = ("unavailable", "missing_status")
            else:
                other = _context_reason(payload, p_src, p_base, p_cur, expected_seq, spec["source_key"],
                                        spec["base_edition"], spec["current_edition"])
                if err := _status_reason(payload) or other:
                    if not other and status == STATUS_PARTIAL and isinstance(recs, (list, tuple)) and recs:
                        _ingest_records(pid, recs, buckets, diffs_out, uncomparable, unkeyed_seen,
                                        inherited_seq=payload.get("response_seq"), **ing_kw)
                elif status in _NO_CHANGE_STATUSES and (recs is None or (isinstance(recs, (list, tuple)) and not recs)):
                    continue
                elif not isinstance(recs, (list, tuple)) or (status == "changed" and not recs):
                    err = ("undecidable" if status in ("changed", *_NO_CHANGE_STATUSES) else "unavailable",
                           "missing_changed_records" if status == "changed" and recs == [] else "missing_records")
                elif recs:
                    seen = _ingest_records(pid, recs, buckets, diffs_out, uncomparable, unkeyed_seen,
                                           inherited_seq=payload.get("response_seq"), **ing_kw)
                    confirmed = seen == len(recs) and confirmed
        if err is not None:
            uncomparable.append(_u_entry(err[0], err[1], **s_kw))
            confirmed = False
    return _result(pid, buckets, diffs_out, uncomparable, fetch_count=len(specs),
                   no_change_ok=confirmed and not uncomparable)
