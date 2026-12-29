"""残薬調整の原処方版・原本指示・疑義照会と照会後有効版を読み取り専用で分離照合する。"""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from decimal import Decimal
import hashlib
import json
import re

import homecare_links
from homecare_records import record_id
from homecare_store import read_snapshot
import pharmacy_directions as directions
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_dosage as dosage_mod
import pharmacy_expected as expected_mod
import pharmacy_inquiries as inquiries_mod
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_regimen as regimen

_POS_TOKEN_RE = re.compile(r"(?:pos(?:ition)?\s*[:=]\s*|行\s*)([1-9][0-9]*)(?:のみ|だけ)?")
_SUFFIX_RE = re.compile(r"(?:のみ|だけ)$")
_INQ_SELECT = (
    "SELECT i.*, t.version AS target_current_version, t.voided_at AS target_voided_at, "
    "t.void_kind IS 'wrong_patient' AS target_wrong_patient, r.void_kind IS 'wrong_patient' AS reflected_wrong_patient, "
    "r.voided_at AS reflected_voided_at, r.version AS current_version FROM pharmacy_inquiries i "
    "LEFT JOIN pharmacy_prescriptions t ON t.prescription_id=i.prescription_id AND t.patient_id=i.patient_id "
    "LEFT JOIN pharmacy_prescriptions r ON r.prescription_id=i.reflected_prescription_id AND r.patient_id=i.patient_id ")
_INQ_SQL = _INQ_SELECT + "WHERE i.patient_id=? AND (i.prescription_id=? OR i.reflected_prescription_id=?) ORDER BY i.inquiry_id ASC"


def _same_drug(a, b):
    ac, bc = a.get("drug_code") or "", b.get("drug_code") or ""
    if ac or bc:
        return bool(ac and bc and ac == bc) and not ((a.get("code_system") or "") and (b.get("code_system") or "") and a["code_system"] != b["code_system"])
    return bool(a.get("drug_name")) and a.get("drug_name") == b.get("drug_name")


def _potency(raw):
    return "2" if (raw is True or raw == "2") else ("1" if (raw is False or raw == "1") else None)


def _norm_num(value):
    if value in (None, ""):
        return ""
    text = str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else (value if isinstance(value, str) else str(value))
    return dosage_mod._number(text) or text.strip()


def _normalized_dose(line, amount, unit, potency):
    d = line.get("dosage")
    if isinstance(d, dict):
        single = dosage_mod._number(d.get("single") or "", single=True) or (d.get("single") or "").strip()
        portions = tuple(_norm_num(p) for p in (d.get("portions") or ()))
        return ("dosage", _norm_num(d.get("amount")), dosage_mod._unit(d.get("unit") or "") or (d.get("unit") or "").strip(),
                _potency(d.get("potency")), dosage_mod._unit(d.get("standard_unit") or "") or (d.get("standard_unit") or "").strip(),
                dosage_mod._number(d.get("conversion") or "", coefficient=True) or (d.get("conversion") or "").strip(),
                single, portions, (line.get("dose") or "").strip())
    return ("legacy", _norm_num(amount), dosage_mod._unit(unit or "") or (unit or "").strip(), potency, (line.get("dose") or "").strip())


def _effective_start(before, after):
    """The same pair has the same start, whichever prescription is open."""
    return after["started_on"] or before["started_on"]


def _effective_end(raw_line, started_on):
    row = {**raw_line, "started_on": started_on, "ended_on": raw_line.get("ended_on"),
           "days": raw_line.get("days"), "line_kind": raw_line.get("line_kind") or ""}
    if row["line_kind"] not in expected_mod._COUNTED_KINDS or row.get("unreadable_direction") or row.get("unreadable_targets"):
        return row["ended_on"]
    period = expected_mod.line_period(row, None)
    if period["mark"] == "period":
        return period["end"].isoformat()
    if period["mark"] == "unknown" and period.get("recorded_end"):
        return period["recorded_end"].isoformat()
    return None


def _eff_shared_key(raw_line, days, started_on):
    eff = {**raw_line, "days": days, "started_on": started_on}
    return json.dumps({f: eff.get(f) for f in prescriptions.rp.RP_SHARED}, sort_keys=True, ensure_ascii=False)


def _schedule_sig(raw_line):
    return tuple(sorted(
        json.dumps({k: inst.get(k) for k in ("status", "starts_on", "ends_on", "timings", "value")}, sort_keys=True, ensure_ascii=False)
        for inst in (raw_line.get("schedule_instructions") or ()) if isinstance(inst, dict) and inst.get("status") not in ("none", "not_applicable")))


def _total_quantity(line):
    """Use the prescribed multiplier, never the number of calendar days spanned by a schedule."""
    if line.get("unreadable_direction"):
        return None
    if line.get("dosage") and line.get("direction"):
        count = directions.dispensing_quantity(line)
        if count and (amount := dosage_mod._number(line["dosage"].get("amount"))):
            return str(Decimal(amount) * count)
    if line.get("total_quantity") and line.get("total_unit"):
        return str(line["total_quantity"])
    if line.get("daily_quantity") and line.get("quantity_unit") and line.get("days"):
        return str(Decimal(str(line["daily_quantity"])) * line["days"])
    return None


def _scheduled_lines(rx):
    """Instruction targets use ordered rows, even when stored positions have gaps."""
    rps = rx.get("rp_numbers") or prescriptions.rp.rp_numbers(rx["lines"])
    readable = regimen.readable_schedules(rx)
    for idx, (line, rp_no) in enumerate(zip(rx["lines"], rps, strict=True), 1):
        raw = expected_mod.scheduled_line({**line, "rp_no": line.get("rp_no") or rp_no}, rx.get("instructions"), position=idx)
        yield raw if readable else {**raw, "unreadable_targets": True}


def _rx_rows(rx, *, positions):
    clean = {**rx, "lines": [{k: v for k, v in ln.items() if k != "position"} for ln in rx["lines"]]} if positions else rx
    rows, meta = [], {}
    for idx, (ln, cl, raw) in enumerate(zip(rx["lines"], clean["lines"], _scheduled_lines(clean), strict=True), 1):
        pos = ln["position"] if positions else None
        key = f"rx:{rx['prescription_id']}:pos:{pos}" if positions else f"rx:{rx['prescription_id']}:ord:{idx}"
        d = cl.get("dosage") if isinstance(cl.get("dosage"), dict) else None
        amount = (d.get("amount") or None) if d is not None else (cl.get("daily_quantity") if cl.get("daily_quantity") is not None else cl.get("total_quantity"))
        unit = (d.get("unit") or None) if d is not None else (cl.get("quantity_unit") or cl.get("total_unit") or None)
        potency = _potency(d.get("potency")) if d is not None else None
        rows.append({"line_key": key, "position": pos, "ordinal": idx,
                     "line_digest": dispensing_sources.line_digest(cl), "rp_no": raw["rp_no"],
                     "drug_name": cl.get("drug_name") or "", "drug_code": cl.get("drug_code") or "", "code_system": cl.get("code_system") or "",
                     "line_kind": cl.get("line_kind") or "", "amount": amount, "unit": unit, "potency": potency,
                     "days": cl.get("days"), "times": cl.get("times"), "timings": list(cl.get("timings") or ()),
                     "started_on": cl.get("started_on"), "ended_on": cl.get("ended_on")})
        meta[key] = {"raw_line": raw, "course": regimen.dosing_course(cl), "dose": _normalized_dose(cl, amount, unit, potency)}
    return rows, clean, meta


def _match_paper(rx_lines, origin):
    plines = list((origin or {}).get("lines") or ())
    if not plines:
        return [(None, "none")] * len(rx_lines)

    def pack(e, basis):
        return ({"origin_key": e.get("origin_key"), "origin_position": e.get("origin_position"), "rp_no": e.get("rp_no"),
                 "drug_name": e.get("drug_name") or "", "drug_code": e.get("drug_code") or "", "code_system": e.get("code_system") or "",
                 "amount": e.get("amount") or None, "unit": e.get("unit") or None, "potency": _potency(e.get("potency")),
                 "days": e.get("days"), "times": e.get("times"), "match_basis": basis}, basis)

    trace = (origin or {}).get("trace")
    if isinstance(trace, dict) and isinstance(trace.get("row_ids"), list) and len(trace["row_ids"]) == len(rx_lines):
        return [pack(plines[p - 1], "trace") if type(p) is int and 1 <= p <= len(plines) else (None, "trace_unmapped") for p in trace["row_ids"]]
    used, out = set(), [(None, "unmatched")] * len(rx_lines)
    by_pos = {(p.get("origin_position") or p.get("position")): i for i, p in enumerate(plines)}
    for i, r in enumerate(rx_lines):
        if (pi := by_pos.get(r["position"])) is not None and pi not in used and _same_drug(r, plines[pi]):
            used.add(pi)
            out[i] = pack(plines[pi], "position")
    for i, r in enumerate(rx_lines):
        if out[i][0] is None and len(pc := [k for k, p in enumerate(plines) if k not in used and _same_drug(r, p)]) == 1:
            if len([j for j, x in enumerate(rx_lines) if out[j][0] is None and _same_drug(r, x)]) == 1:
                used.add(pc[0])
                out[i] = pack(plines[pc[0]], "unique_drug")
    return out


def _instructions(db, patient, pid, origin, paper_src, techo_parsed, techo_drafts):
    def norm(v):
        return "unspecified" if v in (None, "", "none") else (v if v in ("inquiry", "reduce_inform", "inform") else "unknown")

    p62 = [{"source": "paper_origin", "raw": origin["residual_instruction"], "instruction": norm(origin["residual_instruction"])}] if isinstance(origin, dict) and origin.get("residual_instruction") is not None else []
    if isinstance(paper_src, dict):
        items = paper_src["prescriptions"] if (paper_src.get("format") == "rx" and isinstance(paper_src.get("prescriptions"), list)) else [paper_src]
        p62.extend({"source": f"paper_qr:{i}", "raw": it["residual_instruction"], "instruction": norm(it["residual_instruction"])}
                   for i, it in enumerate(items, 1) if isinstance(it, dict) and it.get("residual_instruction") is not None)
    rcs = [{"receipt_id": r["receipt_id"], "received_at": r["received_at"], "channel": r["channel"],
            "raw": r["residual_instruction"], "instruction": norm(r["residual_instruction"])}
           for r in db.execute("SELECT receipt_id,received_at,channel,residual_instruction FROM pharmacy_rx_receipts "
                               "WHERE patient_id=? AND prescription_id=? AND cancelled_at IS NULL ORDER BY received_at,receipt_id", (patient, pid))]
    vals = sorted({x["instruction"] for x in (*p62, *rcs) if x["instruction"] != "unspecified"})
    status = "unspecified" if not vals else ("conflict" if len(vals) > 1 else vals[0])
    if techo_parsed is not None:
        by_d = {}
        for i, it in enumerate((techo_parsed["prescriptions"] if isinstance(techo_parsed.get("prescriptions"), list) else [techo_parsed]) if isinstance(techo_parsed, dict) else ()):
            if isinstance(it, dict):
                k = it.get("dispensing_no") if it.get("dispensing_no") is not None else f"i:{i}"
                by_d[k] = max(by_d.get(k, 0), int((it.get("omitted") or {}).get("421") or 0))
        c421 = sum(by_d.values())
    else:
        drs = techo_drafts.get("drafts", []) if isinstance(techo_drafts, dict) else (techo_drafts or ())
        by_d = {}
        for i, dr in enumerate(drs):
            if not isinstance(dr, dict):
                continue
            k = dr.get("dispensing_no") if dr.get("dispensing_no") is not None else f"i:{i}"
            cnt = sum(int(c.get("count") or 0) for c in (dr.get("checks") or ())
                      if isinstance(c, dict) and c.get("kind") == "not_transcribed" and str(c.get("record")) == "421")
            by_d[k] = max(by_d.get(k, 0), cnt)
        c421 = sum(by_d.values())
    return {"status": status, "style": "new" if status == "reduce_inform" else ("legacy" if status == "inform" else None),
            "conflict": status == "conflict", "applied_reduction": False, "paper_62": p62, "receipts": rcs,
            "techo_421": {"present": c421 > 0, "count": c421, "converted_to_measured": False}}


def _is_receipt_reception_update(db, patient, pid, ev):
    try:
        before = json.loads(ev["before_json"] or "")
        after = json.loads(ev["after_json"] or "")
    except ValueError:
        return False
    if not (isinstance(before, dict) and isinstance(after, dict)):
        return False
    if (before.get("patient_id") != patient or after.get("patient_id") != patient
            or before.get("prescription_id") != pid or after.get("prescription_id") != pid):
        return False
    if before.get("received_at") == after.get("received_at") or before.get("note") != after.get("note"):
        return False
    b_lines, a_lines = before.get("lines"), after.get("lines")
    if not (isinstance(b_lines, list) and isinstance(a_lines, list)):
        return False
    if [dispensing_sources.line_digest(ln) for ln in b_lines] != [dispensing_sources.line_digest(ln) for ln in a_lines]:
        return False
    try:
        if dispensing.content_digest({**before, "paper_origin": None}) != dispensing.content_digest({**after, "paper_origin": None}):
            return False
    except KeyError:
        return False
    updated_at = after.get("updated_at")
    if updated_at is None:
        return False
    return db.execute(
        "SELECT 1 FROM audit_events WHERE event_id>? AND actor_staff_id IS ? "
        "AND kind IN ('pharmacy.receipt.link','pharmacy.receipt.unlink','pharmacy.receipt.cancel') "
        "AND CASE WHEN json_valid(after_json) AND json_valid(before_json) THEN "
        "json_extract(after_json,'$.patient_id')=? AND json_extract(after_json,'$.updated_at')=? AND ("
        "(kind='pharmacy.receipt.link' AND json_extract(after_json,'$.prescription_id')=? "
        "AND json_extract(after_json,'$.reception_source')=1 AND json_extract(after_json,'$.received_at') IS ?) "
        "OR (kind IN ('pharmacy.receipt.unlink','pharmacy.receipt.cancel') "
        "AND json_extract(before_json,'$.prescription_id')=? AND json_extract(before_json,'$.reception_source')=1)"
        ") END LIMIT 1",
        (ev["event_id"], ev["actor_staff_id"], patient, updated_at, pid, after.get("received_at"), pid)).fetchone() is not None


def _has_line_update_between(db, patient, pid, v_from, v_to):
    if v_from >= v_to:
        return False
    events = db.execute(
        "SELECT event_id,actor_staff_id,before_json,after_json FROM audit_events "
        "WHERE entity_id=? AND kind='pharmacy.prescription.update' "
        "AND CASE WHEN json_valid(after_json) THEN "
        "json_extract(after_json,'$.version')>? AND json_extract(after_json,'$.version')<=? END ORDER BY event_id ASC",
        (pid, v_from, v_to)).fetchall()
    return any(not _is_receipt_reception_update(db, patient, pid, ev) for ev in events)


def _sent_rows(db, patient, rx_id, sent_rx, sent_version, current_rx, current_rows, current_meta):
    # Audited editions omit an empty instruction list. Live reads explicitly request it.
    sent_rx = {"instructions": [], **sent_rx}
    if all(type(ln.get("position")) is int and ln["position"] > 0 for ln in sent_rx["lines"]):
        rows, _, meta = _rx_rows(sent_rx, positions=True)
        return rows, meta, True
    if (not _has_line_update_between(db, patient, rx_id, sent_version, current_rx["version"])
            and len(sent_rx["lines"]) == len(current_rows)
            and [dispensing_sources.line_digest(ln) for ln in sent_rx["lines"]] == [r["line_digest"] for r in current_rows]):
        return current_rows, current_meta, True
    rows, _, meta = _rx_rows(sent_rx, positions=False)
    return rows, meta, False


def _resolve_scope(row, before_rows, *, has_stored_positions):
    scope = (row.get("reflected_scope") or "").strip()
    by_pos = {r["position"]: r for r in before_rows if r["position"] is not None}
    if scope:
        if scope.startswith("{"):
            try:
                obj = json.loads(scope)
            except ValueError:
                return None, "invalid_scope"
            raw_pos = obj.get("positions") if isinstance(obj, dict) else None
            if not isinstance(raw_pos, list) or not raw_pos or not all(type(x) is int and x > 0 for x in raw_pos):
                return None, "invalid_scope"
            if not has_stored_positions:
                return None, "invalid_scope"
            return ([by_pos[p] for p in sorted(set(raw_pos))], None) if all(p in by_pos for p in raw_pos) else (None, "invalid_scope")
        if not (parts := [t.strip() for t in re.split(r"[,、/]", scope) if t.strip()]):
            return None, "unspecific_scope"
        if all(_POS_TOKEN_RE.fullmatch(t) for t in parts):
            if not has_stored_positions:
                return None, "invalid_scope"
            pos = sorted({int(_POS_TOKEN_RE.fullmatch(t).group(1)) for t in parts})
            return ([by_pos[p] for p in pos], None) if all(p in by_pos for p in pos) else (None, "invalid_scope")
        matched, error = {}, None
        for tok in (_SUFFIX_RE.sub("", t) for t in parts):
            hits = [r for r in before_rows if r["drug_name"] == tok]
            if len(hits) != 1:
                error = error or ("ambiguous_target" if hits else "unspecific_scope")
            matched.update((r["line_key"], r) for r in hits)
        return list(matched.values()), error
    if row["status"] == "partial" or not (target := (row.get("target_drug") or "").strip()):
        return None, "unspecific_scope"
    hits = [r for r in before_rows if r["drug_name"] == target]
    return (hits, None) if len(hits) == 1 else (hits, "drug_mismatch" if not hits else "ambiguous_target")


def _pair_after(b, before_rows, after_rows, before_meta, after_meta):
    if len(before_rows) == 1 and len(after_rows) == 1:
        return after_rows[0], None
    same_b, same_a = [x for x in before_rows if _same_drug(b, x)], [a for a in after_rows if _same_drug(b, a)]
    if not same_a or len(same_b) != len(same_a):
        return None, "drug_mismatch" if not same_a else "ambiguous_target"
    if len(same_a) == 1:
        return same_a[0], None

    def signature(row, meta, match):
        detail = meta[row["line_key"]]
        if match == "timing":
            return set(expected_mod.line_timings(detail["raw_line"]))
        course = prescriptions._period_course(detail["raw_line"]) if match == "exact" else detail["course"]
        return course, detail["dose"]

    # Prefer exact matches, then ignore packaging. After a dose correction
    # require a distinct, known time on both editions, never just row order.
    for match in ("exact", "dose", "timing"):
        sig = signature(b, before_meta, match)
        if not sig or sum(signature(x, before_meta, match) == sig for x in same_b) != 1:
            continue
        hits = [a for a in same_a if signature(a, after_meta, match) == sig]
        if len(hits) == 1:
            return hits[0], None
    return None, "ambiguous_target"


def _comparison_error(before, after):
    if not before["unit"] or not after["unit"] or before["unit"] != after["unit"]:
        return "unit_mismatch"
    if before["potency"] is None or after["potency"] is None or before["potency"] != after["potency"]:
        return "potency_mismatch"
    days = after["days"]
    if (before["days"] is not None or days is not None) and (type(days) is not int or days <= 0):
        return "invalid_quantity"
    return None


def _current(db, pid):
    return prescriptions.prescription(db, pid, for_review=True, positions=True, include_empty_instructions=True)


def _evaluate(db, patient, rx, row, cache):
    st, pid = row["status"], rx["prescription_id"]
    rel = "both" if row["prescription_id"] == pid == row["reflected_prescription_id"] else ("reflected" if row["reflected_prescription_id"] == pid else "source")
    base = {k: row[k] for k in ("inquiry_id", "prescription_id", "reflected_prescription_id", "sent_prescription_version",
                                "reflected_version", "target_drug", "reflected_scope", "rationale", "answered_at")}
    base.update(status=st, relation=rel, display_state="answered" if st == "sent" and row["answered_at"] else st, resolution="not_applicable", reason=None, updates=[])
    if st not in ("reflected", "partial") or not row["reflected_prescription_id"]:
        return base
    if rx["voided_at"] is not None or rx.get("unreadable_targets") or row["target_wrong_patient"] or row["reflected_wrong_patient"] or row["target_voided_at"] is not None or row["reflected_voided_at"] is not None:
        return {**base, "resolution": "source_stale", "reason": "voided_or_wrong_patient"}
    if not (row["reflected_version"] and row["prescription_digest"] and row["prescription_id"] and row["sent_prescription_version"]):
        return {**base, "resolution": "source_version_unknown", "reason": "missing_version_or_digest"}
    if row["current_version"] is None or row["target_current_version"] is None:
        return {**base, "resolution": "source_stale", "reason": "reflected_unavailable"}
    if (sent_rx := inquiries_mod._sent_prescription(db, row)) is None:
        return {**base, "resolution": "source_version_unknown", "reason": "sent_edition_unavailable"}
    ref_id = row["reflected_prescription_id"]
    ref_rx = cache[ref_id] if ref_id in cache else cache.setdefault(ref_id, _current(db, ref_id))
    if ref_rx["patient_id"] != patient or ref_rx["void_kind"] == "wrong_patient" or ref_rx["voided_at"] is not None or ref_rx.get("unreadable_targets") or row["reflected_version"] > ref_rx["version"]:
        return {**base, "resolution": "source_stale", "reason": "reflected_unavailable"}
    ref_rows, ref_clean, ref_meta = _rx_rows(ref_rx, positions=True)
    if (ref_id, row["reflected_version"], row["prescription_digest"]) in dispensing.compare_work(db, {ref_id: ref_clean}, [(ref_id, row["reflected_version"], row["prescription_digest"])])[1]:
        return {**base, "resolution": "source_stale", "reason": "reflected_content_changed"}
    source_target_keys = {}
    if row["prescription_id"] != ref_id:
        src_id = row["prescription_id"]
        src_rx = cache[src_id] if src_id in cache else cache.setdefault(src_id, _current(db, src_id))
        src_rows, src_clean, src_meta = _rx_rows(src_rx, positions=True)
        sent_dig = dispensing.content_digest(sent_rx)
        if src_rx.get("unreadable_targets") or (src_id, row["sent_prescription_version"], sent_dig) in dispensing.compare_work(db, {src_id: src_clean}, [(src_id, row["sent_prescription_version"], sent_dig)])[1]:
            return {**base, "resolution": "source_stale", "reason": "source_content_changed"}
        before_rows, before_meta, has_stored_positions = _sent_rows(db, patient, src_id, sent_rx, row["sent_prescription_version"], src_rx, src_rows, src_meta)
        source_target_keys = {b["line_key"]: src_rows[b["ordinal"] - 1]["line_key"] for b in before_rows}
    else:
        before_rows, before_meta, has_stored_positions = _sent_rows(db, patient, ref_id, sent_rx, row["sent_prescription_version"], ref_rx, ref_rows, ref_meta)
    scoped, err = _resolve_scope(row, before_rows, has_stored_positions=has_stored_positions)
    if not scoped:
        return {**base, "resolution": "unapplied", "reason": err or "invalid_scope"}
    names = Counter(b["drug_name"] for b in scoped) if err else Counter()
    uncertain = set()
    updates = []
    for b in scoped:
        a, perr = _pair_after(b, before_rows, ref_rows, before_meta, ref_meta)
        if names[b["drug_name"]] > 1 or perr == "ambiguous_target":
            err = err or "ambiguous_target"
            if ref_id == pid:
                uncertain.update(r["line_key"] for r in ref_rows if _same_drug(b, r))
            elif row["prescription_id"] == pid:
                uncertain.add(source_target_keys[b["line_key"]])
            continue
        if perr or not _same_drug(b, a):
            err = err or perr or "drug_mismatch"
            continue
        # A failed comparison prevents applying the entire inquiry. Keep each identified
        # pair so its change or uncertainty still prevents use of the previous daily dose.
        error = _comparison_error(b, a)
        err = err or error
        sent_period = regimen.confirmed_period(sent_rx, b)
        confirmed = sent_period
        if row["prescription_id"] != ref_id:
            confirmed = confirmed or regimen.confirmed_period(src_rx, b)
        confirmed = confirmed or regimen.confirmed_period(ref_rx, a)
        period = confirmed or {"started_on": _effective_start(b, a)}
        changed = None if error else (regimen.signature(before_meta[b["line_key"]], period)
                                      != regimen.signature(ref_meta[a["line_key"]], period))
        source_key = source_target_keys[b["line_key"]] if row["prescription_id"] != ref_id else a["line_key"]
        target_key = a["line_key"] if ref_id == pid else (source_key if row["prescription_id"] == pid else None)
        updates.append({"target_key": target_key, "source_key": source_key, "reflected_key": a["line_key"],
                        "regimen_changed": changed, "sent_period": sent_period, "confirmed": confirmed,
                        "before": b, "after": a, "inquiry": row, "before_rows": before_rows, "after_rows": ref_rows,
                        "before_meta": before_meta, "after_meta": ref_meta, "source_target_keys": source_target_keys})
    return {**base, "resolution": "unapplied" if err else "candidate", "reason": err,
            "updates": updates, "uncertain": uncertain}


def _competing_evals(db, patient, rx, rows, evals, cache):
    direct_ids = {r["inquiry_id"] for r in rows}
    shared_ids = sorted({x for ev in evals if ev["resolution"] == "candidate"
                         for x in (ev["prescription_id"], ev["reflected_prescription_id"]) if x})
    if not shared_ids:
        return []
    marks = ",".join("?" for _ in shared_ids)
    extra = db.execute(
        f"{_INQ_SELECT}WHERE i.patient_id=? AND i.status IN ('reflected','partial') "
        f"AND (i.prescription_id IN ({marks}) OR i.reflected_prescription_id IN ({marks})) "
        "ORDER BY i.inquiry_id ASC",
        (patient, *shared_ids, *shared_ids)).fetchall()
    return [_evaluate(db, patient, rx, dict(r), cache) for r in extra if r["inquiry_id"] not in direct_ids]


def _build_effective(original, evals, queried_id, orig_meta, cache, competing=()):
    direct_ids = {ev["inquiry_id"] for ev in evals}
    by_target, by_claim, conflicts, conflicted, applied = {}, {}, [], set(), set()
    for ev in (*evals, *competing):
        if ev["resolution"] != "candidate":
            continue
        for u in ev["updates"]:
            by_claim.setdefault(u["source_key"], set()).add(ev["inquiry_id"])
            by_claim.setdefault(u["reflected_key"], set()).add(ev["inquiry_id"])
            if u["target_key"] is not None and ev["inquiry_id"] in direct_ids:
                by_target.setdefault(u["target_key"], []).append((ev, u))
    for orig in original["lines"]:
        line_cands = by_target.get(orig["line_key"], [])
        c_ids = set()
        if len(line_cands) > 1:
            c_ids.update(ev["inquiry_id"] for ev, _ in line_cands)
        for _, u in line_cands:
            for ck in (u["source_key"], u["reflected_key"]):
                if len(by_claim.get(ck, ())) > 1:
                    c_ids.update(by_claim[ck])
        if c_ids:
            ids = sorted(c_ids)
            conflicted.update(ids)
            for ev, _ in line_cands:
                ev.update(resolution="conflict", reason="multiple_inquiries")
            conflicts.append({"line_key": orig["line_key"], "inquiry_ids": ids})
    for ev in evals:
        if ev["resolution"] == "candidate" and any(
                len(by_claim.get(ck, ())) > 1 for u in ev["updates"] for ck in (u["source_key"], u["reflected_key"])):
            ev.update(resolution="conflict", reason="multiple_inquiries")
            conflicted.add(ev["inquiry_id"])
        elif ev["resolution"] == "candidate" and ev["updates"] and ev["inquiry_id"] not in conflicted:
            ev["resolution"] = "applied"
            applied.add(ev["inquiry_id"])
    # An inquiry is applied atomically. Its individually matched rows still
    # identify where to check confirmed dates, holds and additional instructions.
    links, unconfirmed = {}, set()
    for ev in evals:
        unconfirmed.update(ev.pop("uncertain", ()))
        for u in ev["updates"]:
            key = u["target_key"]
            links.setdefault(key, []).append(u)
            if ev["resolution"] != "applied" and u["regimen_changed"] is not False:
                unconfirmed.add(key)
    unapplied_orig, applied_gks = {}, {}
    for ev in evals:
        if ev["resolution"] != "applied" or not ev["updates"]:
            continue
        u0, touched_rps = ev["updates"][0], {u["before"]["rp_no"] for u in ev["updates"]}
        src_pid, ref_pid = u0["inquiry"]["prescription_id"], u0["inquiry"]["reflected_prescription_id"]
        for m in u0["before_rows"]:
            if m["rp_no"] not in touched_rps:
                continue
            p = _pair_after(m, u0["before_rows"], u0["after_rows"], u0["before_meta"], u0["after_meta"])[0]
            lk = (p["line_key"] if p is not None else None) if ref_pid == queried_id else u0["source_target_keys"].get(m["line_key"])
            if lk is not None:
                pr = None
                if ref_pid != queried_id and p is not None:
                    p_st = _effective_start(m, p)
                    p_raw = u0["after_meta"][p["line_key"]]["raw_line"]
                    pr = (ref_pid, p["rp_no"], _effective_end(p_raw, p_st), _schedule_sig(p_raw))
                unapplied_orig.setdefault(lk, []).append(((src_pid, m["rp_no"]), m["rp_no"], pr))
    lines, courses, memberships, orig_groups = [], [], [], {}
    for idx, orig in enumerate(original["lines"]):
        c_ids = next((c["inquiry_ids"] for c in conflicts if c["line_key"] == orig["line_key"]), ())
        matches = links.get(orig["line_key"], ())
        orig_raw = orig_meta[orig["line_key"]]["raw_line"]
        rp_no, orig_rp, dy, orig_dy, st, en, inq_id, reason = (
            orig["rp_no"], orig["rp_no"], orig["days"], orig["days"], orig["started_on"],
            _effective_end(orig_raw, orig["started_on"]), None, None)
        eff_raw, group_key, line_ogs, paired_refs = orig_raw, ("orig", queried_id, orig["rp_no"]), [], []
        before_raw, effective_id, effective_ordinal = orig_raw, queried_id, orig["ordinal"]
        source_id, source_ordinal = queried_id, orig["ordinal"]
        changed, sent_period = False, None
        confirmed, course_lines = regimen.confirmed_period(cache[queried_id], orig), (orig_raw,)
        if len(matches) > 1 and not c_ids:
            unconfirmed.add(orig["line_key"])
            matches = [u for u in matches if u["inquiry"]["inquiry_id"] in applied]
        if len(matches) == 1 and not c_ids:
            u = matches[0]
            b, a, inq = u["before"], u["after"], u["inquiry"]
            confirmed, sent_period = u["confirmed"], u["sent_period"]
            course_lines = (u["before_meta"][b["line_key"]]["raw_line"], u["after_meta"][a["line_key"]]["raw_line"])
            effective_id, effective_ordinal = inq["reflected_prescription_id"], a["ordinal"]
            # Only a separate source still has its sent row order. An in-place
            # correction is addressed by the current row on both sides.
            source_id = inq["prescription_id"]
            source_ordinal = b["ordinal"] if source_id != effective_id else effective_ordinal
            if inq["inquiry_id"] in applied:
                changed = u["regimen_changed"]
                st = _effective_start(b, a)
                orig_rp, dy, orig_dy = b["rp_no"], a["days"], b["days"]
                before_raw, eff_raw = course_lines
                en, inq_id = _effective_end(eff_raw, st), inq["inquiry_id"]
                reason = inq["rationale"] or inq["answer"] or inq["reflected_scope"] or None
                line_ogs = [(source_id, b["rp_no"])]
                if effective_id != queried_id:
                    group_key = ("ref", effective_id, a["rp_no"], _eff_shared_key(eff_raw, dy, st))
                    applied_gks.setdefault(line_ogs[0], set()).add(group_key)
        if hits := unapplied_orig.get(orig["line_key"]):
            if inq_id is None:
                orig_rp = hits[0][1]
            line_ogs = list(dict.fromkeys([*line_ogs, *(og for og, _, _ in hits)]))
            if group_key[0] == "orig":
                paired_refs = [pr for _, _, pr in hits if pr is not None]
        lines.append({"line_key": orig["line_key"], "position": orig["position"], "drug_name": orig["drug_name"],
                      "rp_no": rp_no, "original_rp_no": orig_rp, "split_from_original_rp": None,
                      "days": dy, "original_days": orig_dy, "started_on": st, "ended_on": en,
                      "source_prescription_id": source_id, "source_ordinal": source_ordinal,
                      "effective_prescription_id": effective_id, "effective_ordinal": effective_ordinal,
                      "original_times": before_raw.get("times"), "times": eff_raw.get("times"),
                      "original_total_quantity": _total_quantity(before_raw), "total_quantity": _total_quantity(eff_raw),
                      "regimen_changed": changed, "regimen_unconfirmed": orig["line_key"] in unconfirmed,
                      "sent_period": sent_period,
                      "applied_inquiry_id": inq_id, "reason": reason, "conflict": bool(c_ids), "conflicting_inquiry_ids": list(c_ids)})
        refs = {(source_id, source_ordinal): cache[source_id]["issued_on"],
                (effective_id, effective_ordinal): cache[effective_id]["issued_on"]}
        courses.append(regimen.Course(refs, course_lines, lines[-1], confirmed))
        memberships.append([group_key, (orig["rp_no"], idx), line_ogs, paired_refs,
                            _eff_shared_key(eff_raw, dy, st) if group_key[0] == "orig" and paired_refs else None, en, _schedule_sig(eff_raw)])
    for item in memberships:
        gk, _, ogs, prs, shared, line_en, line_sch = item
        if shared is not None and len(set(prs)) == 1 and prs[0][2] == line_en and prs[0][3] == line_sch:
            cand_gk = ("ref", prs[0][0], prs[0][1], shared)
            if any(cand_gk in applied_gks.get(og, ()) for og in ogs):
                item[0] = gk = cand_gk
        for og in ogs:
            orig_groups.setdefault(og, set()).add(gk)
    split_groups = {og for og, gks in orig_groups.items() if len(gks) > 1}
    if split_groups:
        group_orders = {}
        for ln, (gk, ok, ogs, *_) in zip(lines, memberships, strict=True):
            if split_og := next((og for og in ogs if og in split_groups), None):
                ln["split_from_original_rp"] = split_og[1]
            if gk not in group_orders or ok < group_orders[gk]:
                group_orders[gk] = ok
        rp_map = {gk: idx for idx, (gk, _) in enumerate(sorted(group_orders.items(), key=lambda it: it[1]), 1)}
        for ln, (gk, *_) in zip(lines, memberships, strict=True):
            ln["rp_no"] = rp_map[gk]
    for ev in evals:
        ev.pop("updates", None)
    return {"prescription_id": queried_id, "applied_inquiry_ids": sorted(applied), "conflicts": conflicts, "lines": lines}, courses


def _inquiry_rows(db, patient, pid):
    return [dict(r) for r in db.execute(_INQ_SQL, (patient, pid, pid))]


def _evaluated_prescription(db, patient, pid, rows):
    """Resolve the same editions, scopes and competing inquiries for reading and recording a use."""
    rx = _current(db, pid)
    orig_rows, clean_rx, orig_meta = _rx_rows(rx, positions=True)
    original = {"prescription_id": pid, "version": rx["version"], "issued_on": rx["issued_on"],
                "prescription_kind": rx.get("prescription_kind") or "", "voided": rx["voided_at"] is not None,
                "content_digest": dispensing.content_digest(clean_rx), "lines": orig_rows}
    cache = {pid: rx}
    evals = [_evaluate(db, patient, rx, r, cache) for r in rows]
    competing = _competing_evals(db, patient, rx, rows, evals, cache)
    effective, courses = _build_effective(original, evals, pid, orig_meta, cache, competing)
    return rx, original, evals, effective, courses


def conversion_courses(db, rx):
    """Resolve applied and competing inquiries for a scoped candidate, preview or use."""
    patient, pid = rx["patient_id"], rx["prescription_id"]
    rows = _inquiry_rows(db, patient, pid) if rx.get("inquiry_count") != 0 else ()
    if any(row["status"] in ("reflected", "partial") for row in rows):
        _, original, _, effective, courses = _evaluated_prescription(db, patient, pid, rows)
        regimen.check_regimen(courses, original["lines"], effective["lines"])
        return courses
    # No reflected edition to compare. Use the scoped page's already loaded instructions.
    courses = []
    for ordinal, line in enumerate(_scheduled_lines(rx), 1):
        effective = {**line, "ended_on": _effective_end(line, line["started_on"])}
        courses.append(regimen.Course({(pid, ordinal): rx["issued_on"]}, (line,), effective, regimen.confirmed_period(rx, line)))
    return courses


def read(db, patient_id, prescription_id, *, allowed=None, paper_source=None, techo_parsed=None, techo_drafts=None):
    """原処方版・原本指示・疑義照会・照会後有効版を読み取り専用で分離返却する。"""
    return read_with_courses(db, patient_id, prescription_id, allowed=allowed, paper_source=paper_source,
                             techo_parsed=techo_parsed, techo_drafts=techo_drafts)[0]


def read_with_courses(db, patient_id, prescription_id, *, allowed, paper_source, techo_parsed, techo_drafts):
    """Keep the two matching rows for internal checks without exposing the raw instructions."""
    patient, pid = record_id(patient_id), record_id(prescription_id)
    with nullcontext() if db.in_transaction else read_snapshot(db):
        homecare_links.require_patient_scope(db, patient, allowed)
        meta = db.execute("SELECT patient_id,void_kind FROM pharmacy_prescriptions WHERE prescription_id=?", (pid,)).fetchone()
        if meta is None or meta["patient_id"] != patient or meta["void_kind"] == "wrong_patient":
            raise ValueError("not_found")
        rows = _inquiry_rows(db, patient, pid)
        rx, original, evals, effective, courses = _evaluated_prescription(db, patient, pid, rows)
        origin = rx.get("paper_origin") or paper_lifecycle.original_paper_origin(db, pid)
        for r, (pl, basis) in zip(original["lines"], _match_paper(original["lines"], origin), strict=True):
            r["paper_origin_line"], r["paper_match_basis"] = pl, basis
        data = {"patient_id": patient, "prescription_id": pid, "original_prescription": original,
                "original_instructions": _instructions(db, patient, pid, origin, paper_source, techo_parsed, techo_drafts),
                "inquiries": {"unanswered_count": sum(1 for r in rows if r["status"] == "sent" and r["answered_at"] is None and r["target_voided_at"] is None),
                              "undecided_count": sum(1 for r in rows if r["status"] == "sent" and r["answered_at"] is not None and r["target_voided_at"] is None),
                              "items": evals},
                "effective_prescription": effective}
        data["revision"] = hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return data, courses
