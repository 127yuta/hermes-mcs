"""残薬調整の原処方版・原本指示・疑義照会と照会後有効版を読み取り専用で分離照合する。"""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import re

import homecare_links
from homecare_records import InvalidFields, record_id
from homecare_store import read_snapshot
from mcs_util import loads_dict
from pharmacy_change_impact import audited_prescriptions
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_dosage as dosage_mod
import pharmacy_expected as expected_mod
import pharmacy_inquiries as inquiries_mod
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_prescriptions as prescriptions
from pharmacy_read_draft import drug_name_conflict, drug_name_key

_POS_TOKEN_RE = re.compile(r"(?:pos(?:ition)?\s*[:=]\s*|行\s*)([1-9][0-9]*)(?:のみ|だけ)?")
_SCOPE_SEPARATOR = re.compile(r"[,、/]")
_INQ_SELECT = (
    "SELECT i.*, t.version AS target_current_version, t.voided_at AS target_voided_at, "
    "t.void_kind IS 'wrong_patient' AS target_wrong_patient, r.void_kind IS 'wrong_patient' AS reflected_wrong_patient, "
    "r.voided_at AS reflected_voided_at, r.version AS current_version FROM pharmacy_inquiries i "
    "LEFT JOIN pharmacy_prescriptions t ON t.prescription_id=i.prescription_id AND t.patient_id=i.patient_id "
    "LEFT JOIN pharmacy_prescriptions r ON r.prescription_id=i.reflected_prescription_id AND r.patient_id=i.patient_id ")
_INQ_SQL = _INQ_SELECT + "WHERE i.patient_id=? AND (i.prescription_id=? OR i.reflected_prescription_id=?) ORDER BY i.inquiry_id ASC"


def _same_drug(line, other, *, paper=False):
    """薬品コードと薬名・規格を照合する。旧い紙の原行だけ、コード体系や屋号の省略を許す。"""
    system, code = paper_lifecycle._line_product(other)
    if (line.get("drug_code") or "") != (code or ""):
        return False
    if (system or not paper) and (line.get("code_system") or "") != (system or ""):
        return False
    name, listed = line.get("drug_name"), other.get("drug_name")
    if paper:
        return drug_name_conflict(name, listed) is None if listed else bool(system)
    key = drug_name_key(name)
    return bool(key[0]) and key == drug_name_key(listed)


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


def _active_schedules(line):
    return [inst for inst in line.get("schedule_instructions") or ()
            if isinstance(inst, dict) and inst.get("status") not in ("none", "not_applicable")]


def _period_rule(row, rule):
    """一部の時点だけの段階から、指示全体の開始・終了を補わない。"""
    value = rule.get("value") or {}
    if value.get("pattern") != "titration":
        return rule
    scopes = [step["timings"] for step in value.get("steps", ()) if step.get("timings")]
    if scopes:
        slots = set(expected_mod.line_timings(row))
        if rule.get("timings"):
            slots.intersection_update(rule["timings"])
        if not slots or any(not slots.issubset(scope) for scope in scopes):
            # 日付を求めるときだけ段階を外す。薬品行・指示の明示日と元の照合内容は保つ。
            return {**rule, "value": {**value, "steps": []}}
    return rule


def _effective_period(raw_line):
    """服用開始・終了は同じ期間判定から得る。開始不明の指示に薬品行の日付を補わない。"""
    row = {**raw_line, "started_on": raw_line.get("started_on"), "ended_on": raw_line.get("ended_on"),
           "days": raw_line.get("days"), "line_kind": raw_line.get("line_kind") or ""}
    if row["line_kind"] not in expected_mod._COUNTED_KINDS or row.get("unreadable_direction") or row.get("unreadable_targets"):
        return row["started_on"], row["ended_on"]
    rules = _active_schedules(row)
    if any(rule.get("timings") for rule in rules) and not expected_mod.line_timings(row):
        # 一部の時点の指示から薬全体の終了日は決められない。開始も薬品行の記録と両立するときだけ残す。
        start = row["started_on"]
        if any((rule.get("value") or {}).get("start_basis") == "unknown"
               or rule.get("starts_on") not in (None, start) for rule in rules):
            start = None
        return start, None
    if rules:
        row["schedule_instructions"] = [_period_rule(row, rule) for rule in rules]
    period = expected_mod.line_period(row, None)
    if period["mark"] == "unknown" and not rules:
        return row["started_on"], None
    end = period.get("end") or period.get("recorded_end")
    return period.get("start"), end.isoformat() if end else None


def _schedule_sig(raw_line):
    return tuple(sorted(
        json.dumps({k: inst.get(k) for k in ("status", "starts_on", "ends_on", "timings", "value")}, sort_keys=True, ensure_ascii=False)
        for inst in _active_schedules(raw_line)))


def _rx_rows(rx, *, positions):
    clean = {**rx, "lines": [{k: v for k, v in ln.items() if k != "position"} for ln in rx["lines"]]} if positions else rx
    rps = rx.get("rp_numbers") or prescriptions.rp.rp_numbers(clean["lines"])
    rows, meta = [], {}
    for idx, (ln, cl, rp_no) in enumerate(zip(rx["lines"], clean["lines"], rps, strict=True), 1):
        pos = ln["position"] if positions else None
        key = f"rx:{rx['prescription_id']}:pos:{pos}" if positions else f"rx:{rx['prescription_id']}:ord:{idx}"
        d = cl.get("dosage") if isinstance(cl.get("dosage"), dict) else None
        amount = (d.get("amount") or None) if d is not None else (cl.get("daily_quantity") if cl.get("daily_quantity") is not None else cl.get("total_quantity"))
        unit = (d.get("unit") or None) if d is not None else (cl.get("quantity_unit") or cl.get("total_unit") or None)
        potency = _potency(d.get("potency")) if d is not None else None
        eff_rp = cl.get("rp_no") if cl.get("rp_no") is not None else rp_no
        rows.append({"line_key": key, "position": pos, "ordinal": idx,
                     "line_digest": dispensing_sources.line_digest(cl), "rp_no": eff_rp,
                     "drug_name": cl.get("drug_name") or "", "drug_code": cl.get("drug_code") or "", "code_system": cl.get("code_system") or "",
                     "line_kind": cl.get("line_kind") or "", "amount": amount, "unit": unit, "potency": potency,
                     "days": cl.get("days"), "times": cl.get("times"), "timings": list(cl.get("timings") or ()),
                     "started_on": cl.get("started_on"), "ended_on": cl.get("ended_on")})
        raw = expected_mod.scheduled_line({**cl, "rp_no": eff_rp}, rx.get("instructions"), position=idx)
        if rx.get("unreadable_targets"):
            raw = {**raw, "unreadable_targets": True}
        meta[key] = {"raw_line": raw, "course": prescriptions._period_course(cl), "dose": _normalized_dose(cl, amount, unit, potency)}
    return rows, clean, meta


def _same_legacy_name(line, other):
    listed = other.get("drug_name")
    return bool(listed) and drug_name_conflict(line.get("drug_name"), listed) is None


def _legacy_paper_targets(rx_lines, plines):
    """対応表のない旧い紙処方で、コード体系欠落や別コードの同名行も含め用法・用量で一意に絞る。"""
    candidates = []
    for r in rx_lines:
        rkey = paper_lifecycle.product_key(*paper_lifecycle._line_product(r))

        def comparable(other):
            return paper_lifecycle._product_code_relation(r, other) is not False

        matches = [p for p in plines if comparable(p) and (_same_drug(r, p, paper=True) or _same_legacy_name(r, p)
                   or (rkey and paper_lifecycle._line_product(p) == rkey))]
        position = r.get("origin_position", r.get("source_position"))
        origin = r.get("origin_key")
        if origin or position is not None:
            matches = [p for p in matches if (not origin or p.get("origin_key") == origin)
                       and (position is None or type(position) is int and p.get("origin_position") == position)]
        else:
            reg_count = sum(1 for other in rx_lines if comparable(other) and (_same_drug(r, other) or _same_legacy_name(r, other)
                            or (rkey and paper_lifecycle._line_product(other) == rkey)))
            repeated = len(matches) > 1 or reg_count > 1
            if repeated and not r.get("usage"):
                matches = []
            elif repeated or (r.get("dosage") or {}).get("portions"):
                matches = [p for p in matches if paper_lifecycle._same_legacy_dose(p, r)]
        candidates.append(matches)
    return paper_lifecycle._unique_targets(candidates)


def _match_paper(rx_lines, current, original):
    """現行版で原行を特定し、同じ行の第1版から紙の指示を読む。"""
    plines = (current or {}).get("lines")
    if not plines:
        return [(None, "none")] * len(rx_lines)
    traced = "trace" in current
    try:
        targets = paper_lifecycle._paper_targets(current, rx_lines) if traced else _legacy_paper_targets(rx_lines, plines)
    except InvalidFields:
        return [(None, "trace_unmapped")] * len(rx_lines)
    originals = {}
    for line in (original or {}).get("lines", ()):
        row_id = paper_lifecycle._paper_row_id(line)
        originals[row_id] = line if row_id not in originals else None
    out = []
    for r, target in zip(rx_lines, targets, strict=True):
        p = originals.get(paper_lifecycle._paper_row_id(target))
        if p and not traced and (not _same_drug(r, target, paper=True)
                                 or (p is not target and not _same_drug(r, p, paper=True))):
            p = None
        if p is None:
            out.append((None, "trace_unmapped" if traced else "unmatched"))
            continue
        same_position = r["position"] == (p.get("origin_position") or p.get("position"))
        basis = "trace" if traced else "position" if same_position else "unique_drug"
        out.append(({"origin_key": p.get("origin_key"), "origin_position": p.get("origin_position"), "rp_no": p.get("rp_no"),
                     "drug_name": p.get("drug_name") or "", "drug_code": p.get("drug_code") or "", "code_system": p.get("code_system") or "",
                     "amount": p.get("amount") or None, "unit": p.get("unit") or None, "potency": _potency(p.get("potency")),
                     "days": p.get("days"), "times": p.get("times"), "match_basis": basis}, basis))
    return out


def _techo_421_count(parsed, drafts):
    """照合済みなら採用された分だけを使い、同じ調剤の医師別の控えは一度だけ数える。"""
    information_only = 0
    if drafts is None:
        items = parsed.get("prescriptions") if isinstance(parsed, dict) else None
        if not isinstance(items, list):
            items = [parsed]
        else:
            items = [*items, *parsed.get("information_only", ())]
    elif isinstance(drafts, dict):
        if drafts.get("blocked") or drafts.get("patient") == "mismatch":
            return 0
        items = drafts.get("drafts", ())
        information_only = int(drafts.get("information_only_421") or 0)
    else:
        items = drafts
    counts = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("blocked") or item.get("patient") == "mismatch":
            continue
        key = item.get("dispensing_no")
        if key is None:
            key = ("row", index)
        if drafts is None:
            count = int((item.get("omitted") or {}).get("421") or 0)
        else:
            count = 0
            for check in item.get("checks") or ():
                if isinstance(check, dict) and check.get("kind") == "not_transcribed" and str(check.get("record")) == "421":
                    # scan は複数資料をまとめるので、資料ごとに振り直す調剤番号だけでは識別できない。
                    key = check.get("dispensing_ref") or key
                    count += int(check.get("count") or 0)
        counts[key] = max(counts.get(key, 0), count)
    return information_only + sum(counts.values())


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
    c421 = _techo_421_count(techo_parsed, techo_drafts)
    return {"status": status, "style": "new" if status == "reduce_inform" else ("legacy" if status == "inform" else None),
            "conflict": status == "conflict", "applied_reduction": False, "paper_62": p62, "receipts": rcs,
            "techo_421": {"present": c421 > 0, "count": c421, "converted_to_measured": False}}


def _audited_digest(edition):
    """調剤指図の指紋に必要な項目が旧版の監査記録にないときは補完しない。"""
    if not edition or edition.get("unreadable_targets") or not isinstance(edition.get("paper_origin") or {}, dict):
        return None
    try:
        return dispensing.content_digest(edition)
    except KeyError:
        return None


def _is_receipt_reception_update(db, ev, before, after):
    """同じ処方で指図の内容が変わっていない更新のうち、受付操作によるものを特定する。"""
    patient, pid = after["patient_id"], after["prescription_id"]
    if before.get("received_at") == after.get("received_at") or before.get("note") != after.get("note"):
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


def _work_matches(db, rx, version, digest):
    """紙原本の保存に対応する前の指紋も、調剤指図と同じ条件で確かめる。"""
    pid = rx["prescription_id"]
    _, changed = dispensing.compare_work(db, {pid: rx}, [(pid, version, digest)])
    return not changed


def _revision_events(db, rx, version):
    if version == rx["version"]:
        return ()
    return db.execute(
        "SELECT event_id,kind,actor_staff_id,before_json,after_json FROM audit_events "
        "WHERE entity_id=? AND kind IN ('pharmacy.prescription.create','pharmacy.prescription.update','pharmacy.prescription.confirm-periods',"
        "'pharmacy.prescription.void','pharmacy.prescription.restore') AND CASE WHEN json_valid(after_json) THEN "
        "json_extract(after_json,'$.patient_id')=? AND json_extract(after_json,'$.prescription_id')=entity_id AND "
        "json_extract(after_json,'$.version')>? AND json_extract(after_json,'$.version')<=? END ORDER BY event_id",
        (rx["prescription_id"], rx["patient_id"], version, rx["version"]))


def _edition_history(db, edition, current, corrected_through):
    """送信版または反映版から履歴をたどり、反映までの正規の訂正だけを許す。行の位置の引継ぎも判定する。"""
    digest, replaced = _audited_digest(edition), False
    if not digest or edition.get("voided_at") or not edition["version"] <= corrected_through <= current["version"]:
        return "source_version_unknown", False
    version = edition["version"]
    for ev in _revision_events(db, current, version):
        before, after = loads_dict(ev["before_json"]), loads_dict(ev["after_json"])
        if (not before or before.get("patient_id") != current["patient_id"] or before.get("prescription_id") != current["prescription_id"]
                or before.get("version") != version or not after or after.get("version") != version + 1
                or not (prior := _audited_digest(before)) or not (saved := _audited_digest(after))):
            return "source_version_unknown", False
        if before.get("voided_at") or after.get("voided_at") or (prior != digest and not _work_matches(db, before, version, digest)):
            return "source_stale", False
        correction = ev["kind"] == "pharmacy.prescription.update"
        if prior != saved and (not correction or after["version"] > corrected_through):
            return "source_stale", False
        if correction and (prior != saved or not _is_receipt_reception_update(db, ev, before, after)):
            replaced = True
        version, digest = after["version"], saved
    if version != current["version"]:
        return "source_version_unknown", False
    return (None if _work_matches(db, current, version, digest) else "source_stale"), replaced


def _sent_rows(sent_rx, current_rows, current_meta, replaced):
    if all(type(ln.get("position")) is int and ln["position"] > 0 for ln in sent_rx["lines"]):
        rows, _, meta = _rx_rows(sent_rx, positions=True)
        return rows, meta, True
    if (not replaced
            and len(sent_rx["lines"]) == len(current_rows)
            and [dispensing_sources.line_digest(ln) for ln in sent_rx["lines"]] == [r["line_digest"] for r in current_rows]):
        return current_rows, current_meta, True
    rows, _, meta = _rx_rows(sent_rx, positions=False)
    return rows, meta, False


def _scope_names(scope, before_rows):
    """薬名全体と列挙を常に照合し、区切り方や対象が曖昧なら None を返す。"""
    scope = "".join(drug_name_key(scope))
    by_name = {}
    for row in before_rows:
        key = drug_name_key(row["drug_name"])
        if key[0]:
            by_name.setdefault(key[0], []).append((key, row))

    def matches(part):
        for suffix in ("", "のみ", "だけ"):
            if not part.endswith(suffix):
                continue
            name = part.removesuffix(suffix)
            key = drug_name_key(name)
            for listed, row in by_name.get(key[0], ()):
                if key == listed:
                    yield row
                elif not drug_name_conflict(name, row["drug_name"]):
                    # 片側にしか屋号がない場合も別の解釈になり得る。屋号を補って採用はしない。
                    yield None

    # 区切りの直後の位置をキーに、そこまでに決まった行を保持する。複数の候補があれば以降も曖昧とする。
    paths = {0: ()}
    ends = [m.start() for m in _SCOPE_SEPARATOR.finditer(scope)]
    for end in [*ends, len(scope)]:
        choices = [(prefix, hits) for start, prefix in paths.items()
                   if (hits := list(matches(scope[start:end])))]
        if choices:
            prefix, hits = choices[0]
            unique = len(choices) == len(hits) == 1 and prefix is not None and hits[0] is not None
            paths[end + 1] = (*prefix, hits[0]) if unique else None
    return paths.get(len(scope) + 1, ())


def _resolve_scope(row, before_rows, *, has_stored_positions):
    scope = (row.get("reflected_scope") or "").strip()
    target = (row.get("target_drug") or "").strip()
    if not scope and (row["status"] == "partial" or not target):
        return None, "unspecific_scope"
    if scope.startswith("{"):
        try:
            obj = json.loads(scope)
        except ValueError:
            return None, "invalid_scope"
        positions = obj.get("positions") if isinstance(obj, dict) else None
        if not isinstance(positions, list) or not positions or not all(type(x) is int and x > 0 for x in positions):
            return None, "invalid_scope"
    else:
        matched = _scope_names(scope or target, before_rows)
        if matched is None:
            return None, "ambiguous_target"
        if not scope:
            # 対象薬だけから補えるのは、修飾や列挙のない一つの薬名に限る。
            if len(matched) != 1 or drug_name_key(target) != drug_name_key(matched[0]["drug_name"]):
                return None, "drug_mismatch"
            return list(matched), None
        tokens = [_POS_TOKEN_RE.fullmatch(part.strip()) for part in _SCOPE_SEPARATOR.split(scope)]
        if not all(tokens):
            if not matched:
                return None, "unspecific_scope"
            return list({r["line_key"]: r for r in matched}.values()), None
        if matched:
            return None, "ambiguous_target"
        positions = [int(token.group(1)) for token in tokens]
    by_pos = {r["position"]: r for r in before_rows if r["position"] is not None}
    if not has_stored_positions or not all(p in by_pos for p in positions):
        return None, "invalid_scope"
    return [by_pos[p] for p in sorted(set(positions))], None


def _pair_after(b, before_rows, after_rows, before_meta, after_meta):
    same_b, same_a = [x for x in before_rows if _same_drug(b, x)], [a for a in after_rows if _same_drug(b, a)]
    if not same_a or len(same_b) != len(same_a):
        return None, "drug_mismatch" if not same_a else "ambiguous_target"
    if len(same_a) == 1:
        return same_a[0], None
    sig = (before_meta[b["line_key"]]["course"], before_meta[b["line_key"]]["dose"])
    if (len([x for x in same_b if (before_meta[x["line_key"]]["course"], before_meta[x["line_key"]]["dose"]) == sig]) == 1
            and len(hits := [a for a in same_a if (after_meta[a["line_key"]]["course"], after_meta[a["line_key"]]["dose"]) == sig]) == 1):
        return hits[0], None
    return None, "ambiguous_target"


def _evaluate(db, patient, rx, row, cache):
    st, pid = row["status"], rx["prescription_id"]
    rel = "both" if row["prescription_id"] == pid == row["reflected_prescription_id"] else ("reflected" if row["reflected_prescription_id"] == pid else "source")
    base = {k: row[k] for k in ("inquiry_id", "version", "prescription_id", "reflected_prescription_id", "sent_prescription_version",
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
    sent_rx = inquiries_mod._sent_prescription(db, row)
    if sent_rx is None:
        return {**base, "resolution": "source_version_unknown", "reason": "sent_edition_unavailable"}
    ref_id = row["reflected_prescription_id"]
    ref_rx = cache[ref_id] if ref_id in cache else cache.setdefault(ref_id, prescriptions.prescription(db, ref_id, for_review=True, positions=True))
    if ref_rx["patient_id"] != patient or ref_rx["void_kind"] == "wrong_patient" or ref_rx["voided_at"] is not None or ref_rx.get("unreadable_targets") or row["reflected_version"] > ref_rx["version"]:
        return {**base, "resolution": "source_stale", "reason": "reflected_unavailable"}
    ref_rows, ref_clean, ref_meta = _rx_rows(ref_rx, positions=True)
    src_id = row["prescription_id"]
    if src_id == ref_id:
        src_rx, src_rows, src_clean, src_meta = ref_rx, ref_rows, ref_clean, ref_meta
    else:
        src_rx = cache[src_id] if src_id in cache else cache.setdefault(src_id, prescriptions.prescription(db, src_id, for_review=True, positions=True))
        src_rows, src_clean, src_meta = _rx_rows(src_rx, positions=True)
    version = row["reflected_version"]
    if not _work_matches(db, ref_clean, version, row["prescription_digest"]):
        return {**base, "resolution": "source_stale", "reason": "reflected_content_changed"}
    through = version if src_id == ref_id else row["sent_prescription_version"]
    source_failure, replaced = _edition_history(db, sent_rx, src_clean, through)
    if source_failure == "source_version_unknown":
        return {**base, "resolution": source_failure, "reason": "sent_edition_unavailable"}
    if src_rx.get("unreadable_targets") or source_failure:
        return {**base, "resolution": "source_stale", "reason": "source_content_changed"}
    before_rows, before_meta, has_stored_positions = _sent_rows(sent_rx, src_rows, src_meta, replaced)
    source_target_keys, reflected_failure = {}, None
    if src_id != ref_id:
        edition = audited_prescriptions(db, ref_clean, version, version=version).get(version)
        reflected_failure, _ = _edition_history(db, edition, ref_clean, version)
        if reflected_failure == "source_stale":
            return {**base, "resolution": reflected_failure, "reason": "reflected_content_changed"}
        source_target_keys = {b["line_key"]: src_rows[b["ordinal"] - 1]["line_key"] for b in before_rows}
    scoped, err = _resolve_scope(row, before_rows, has_stored_positions=has_stored_positions)
    if err or not scoped:
        return {**base, "resolution": "unapplied", "reason": err or "invalid_scope"}
    updates = []
    for b in scoped:
        a, perr = _pair_after(b, before_rows, ref_rows, before_meta, ref_meta)
        bad_days = ((b["days"] is not None and (type(a["days"]) is not int or a["days"] <= 0)) or (a["days"] is not None and (type(a["days"]) is not int or a["days"] <= 0))) if a else False
        cerr = perr or ("unit_mismatch" if (not b["unit"] or not a["unit"] or b["unit"] != a["unit"]) else
                        "potency_mismatch" if (b["potency"] is None or a["potency"] is None or b["potency"] != a["potency"]) else
                        "invalid_quantity" if bad_days else None)
        if cerr:
            return {**base, "resolution": "unapplied", "reason": cerr}
        source_key = source_target_keys[b["line_key"]] if row["prescription_id"] != ref_id else a["line_key"]
        target_key = a["line_key"] if ref_id == pid else (source_key if row["prescription_id"] == pid else None)
        updates.append({"target_key": target_key, "source_key": source_key, "reflected_key": a["line_key"],
                        "before": b, "after": a, "inquiry": row, "before_rows": before_rows, "after_rows": ref_rows,
                        "before_meta": before_meta, "after_meta": ref_meta, "source_target_keys": source_target_keys})
    # 旧記録でも薬や単位に既知の不一致があればそちらを示し、監査記録を欠く行は候補にしない。
    if reflected_failure:
        return {**base, "resolution": reflected_failure, "reason": "reflected_edition_unavailable"}
    return {**base, "resolution": "candidate", "updates": updates}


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


def _rp_evidence(evals, queried_id):
    """確定した元剤と反映先の対応を集める。対象外の行からは日数も服用日程も借りない。"""
    origins, destinations, sources, compare_schedules = {}, {}, {}, set()
    for ev in evals:
        if ev["resolution"] != "applied":
            continue
        src, ref = ev["prescription_id"], ev["reflected_prescription_id"]
        touched = set()
        for u in ev["updates"]:
            before, after = u["before"], u["after"]
            touched.add(before["rp_no"])
            dest = (ref, after["rp_no"])
            sources.setdefault(dest, set()).add((src, before["rp_no"]))
            old = u["before_meta"][before["line_key"]]["raw_line"]
            new = u["after_meta"][after["line_key"]]["raw_line"]
            if _schedule_sig(old) != _schedule_sig(new):
                compare_schedules.add(dest)
        first = ev["updates"][0]
        for member in first["before_rows"]:
            if member["rp_no"] not in touched:
                continue
            paired, _ = _pair_after(member, first["before_rows"], first["after_rows"], first["before_meta"], first["after_meta"])
            if ref == queried_id:
                if paired is None:
                    continue
                key = paired["line_key"]
            else:
                key = first["source_target_keys"][member["line_key"]]
                destinations.setdefault(key, set()).add((ref, paired["rp_no"]) if paired else None)
            origins.setdefault(key, []).append((src, member["rp_no"]))
    # 変更のない既存の剤は行別の指示が違っても維持する。別剤をまとめるときは日程の一致も確かめる。
    compare_schedules.update(dest for dest, groups in sources.items() if len(groups) > 1)
    return origins, destinations, compare_schedules


def _rp_key(dest, raw, period, compare_schedules):
    """同じ反映先の剤でも、有効な用法・日程が異なる行はまとめない。"""
    schedule = ()
    if dest in compare_schedules:
        raw = {**raw, "started_on": period[0], "ended_on": period[1]}
        schedule = _schedule_sig(raw)
    return dest, prescriptions._frozen({field: raw.get(field) for field in prescriptions.rp.RP_SHARED}), schedule


def _build_effective(original, evals, queried_id, orig_meta, competing=()):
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
    origins, destinations, compare_schedules = _rp_evidence(evals, queried_id)
    lines, memberships, confirmed = [], {}, {}
    for orig in original["lines"]:
        key = orig["line_key"]
        c_ids = next((c["inquiry_ids"] for c in conflicts if c["line_key"] == key), ())
        raw = orig_meta[key]["raw_line"]
        dest = (queried_id, orig["rp_no"])
        groups = origins.get(key, ())
        orig_rp = groups[0][1] if groups else orig["rp_no"]
        before, inq_id, reason = orig, None, None
        updates = [u for ev, u in by_target.get(key, ()) if ev["resolution"] == "applied"]
        if len(updates) == 1 and not c_ids:
            update = updates[0]
            before, after, inq = update["before"], update["after"], update["inquiry"]
            orig_rp = before["rp_no"]
            dest = (inq["reflected_prescription_id"], after["rp_no"])
            raw = update["after_meta"][after["line_key"]]["raw_line"]
            inq_id, reason = inq["inquiry_id"], (inq["rationale"] or inq["answer"] or inq["reflected_scope"] or None)
        period = _effective_period(raw)
        group = _rp_key(dest, raw, period, compare_schedules)
        sibling = None
        if dest[0] != queried_id:
            confirmed.setdefault(group, set()).add((queried_id, orig["rp_no"]))
        elif len(refs := destinations.get(key, ())) == 1:
            ref, = refs
            if ref is not None:
                sibling = _rp_key(ref, raw, period, compare_schedules)
        memberships[key] = group, sibling
        lines.append({"line_key": key, "position": orig["position"], "drug_name": orig["drug_name"],
                      "rp_no": orig["rp_no"], "original_rp_no": orig_rp, "split_from_original_rp": None,
                      "days": raw.get("days"), "started_on": period[0], "ended_on": period[1],
                      "original_days": before["days"], "original_amount": before["amount"], "original_unit": before["unit"],
                      "original_potency": before["potency"], "original_line_digest": before["line_digest"],
                      "applied_inquiry_id": inq_id, "reason": reason, "conflict": bool(c_ids), "conflicting_inquiry_ids": list(c_ids)})
    # 対象外の行は元剤の中でのみ同じ剤に残せる。分割の有無によらず有効な所属順に採番する。
    numbers, orig_groups = {}, {}
    for ln in lines:
        key = ln["line_key"]
        group, sibling = memberships[key]
        if sibling and confirmed.get(sibling) == {(queried_id, ln["rp_no"])}:
            group = sibling
        if applied:
            ln["rp_no"] = numbers.setdefault(group, len(numbers) + 1)
        for og in origins.get(key, ()):
            orig_groups.setdefault(og, set()).add(group)
    for ln in lines:
        ln["split_from_original_rp"] = next((og[1] for og in origins.get(ln["line_key"], ()) if len(orig_groups[og]) > 1), None)
    if applied:
        # 有効剤ごとにまとめる。剤内の順序と原処方の行キー・実位置は変えない。
        lines.sort(key=lambda ln: ln["rp_no"])
    for ev in evals:
        ev.pop("updates", None)
    return {"prescription_id": queried_id, "applied_inquiry_ids": sorted(applied), "conflicts": conflicts, "lines": lines}


def read(db, patient_id, prescription_id, *, allowed=None, paper_source=None, techo_parsed=None, techo_drafts=None):
    """原処方版・原本指示・疑義照会・照会後有効版を読み取り専用で分離返却する。"""
    return _read_with_sent_days(db, patient_id, prescription_id, allowed=allowed, paper_source=paper_source,
                                techo_parsed=techo_parsed, techo_drafts=techo_drafts)[0]


def _read_with_sent_days(db, patient_id, prescription_id, *, allowed, paper_source, techo_parsed, techo_drafts):
    patient, pid = record_id(patient_id), record_id(prescription_id)
    with nullcontext() if db.in_transaction else read_snapshot(db):
        homecare_links.require_patient_scope(db, patient, allowed)
        meta = db.execute("SELECT patient_id,void_kind FROM pharmacy_prescriptions WHERE prescription_id=?", (pid,)).fetchone()
        if meta is None or meta["patient_id"] != patient or meta["void_kind"] == "wrong_patient":
            raise ValueError("not_found")
        rx = prescriptions.prescription(db, pid, for_review=True, positions=True)
        current_paper = rx.get("paper_origin")
        original_paper = (paper_lifecycle.original_paper_origin(db, pid)
                          if current_paper and current_paper["version"] != 1 else current_paper)
        orig_rows, clean_rx, orig_meta = _rx_rows(rx, positions=True)
        for r, (pl, basis) in zip(orig_rows, _match_paper(rx["lines"], current_paper, original_paper), strict=True):
            r["paper_origin_line"], r["paper_match_basis"] = pl, basis
        original = {"prescription_id": pid, "version": rx["version"], "issued_on": rx["issued_on"],
                    "prescription_kind": rx.get("prescription_kind") or "", "voided": rx["voided_at"] is not None,
                    "content_digest": dispensing.content_digest(clean_rx), "lines": orig_rows}
        cache = {pid: rx}
        rows = [dict(r) for r in db.execute(_INQ_SQL, (patient, pid, pid))]
        evals = [_evaluate(db, patient, rx, r, cache) for r in rows]
        competing = _competing_evals(db, patient, rx, rows, evals, cache)
        # 別の行で照会全体が競合しても、検証済みの送信時の日数は行ごとに残す。
        sent_days = {u["target_key"]: u["before"]["days"] for ev in evals for u in ev["updates"]}
        data = {"patient_id": patient, "prescription_id": pid, "original_prescription": original,
                "original_instructions": _instructions(db, patient, pid, original_paper, paper_source, techo_parsed, techo_drafts),
                "inquiries": {"unanswered_count": sum(1 for r in rows if r["status"] == "sent" and r["answered_at"] is None and r["target_voided_at"] is None),
                              "undecided_count": sum(1 for r in rows if r["status"] == "sent" and r["answered_at"] is not None and r["target_voided_at"] is None),
                              "items": evals},
                "effective_prescription": _build_effective(original, evals, pid, orig_meta, competing)}
        data["revision"] = hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return data, sent_days
