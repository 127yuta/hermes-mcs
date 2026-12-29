"""患者ごとの調剤方法を処方と独立した版で保つ。"""
from __future__ import annotations

from datetime import datetime
import json
import time

from homecare_records import InvalidFields, calendar_date, get, require_actor, text_field, unknown_fields
from homecare_store import Conflict, audit, in_values, transaction
import pharmacy_copy as copying
import pharmacy_instruction_store as instruction_store
import pharmacy_prescriptions as prescriptions
import pharmacy_usage
import pharmacy_rp as rp
import pharmacy_rx_products as products
from site_time import JST


def _rows(values, key, fields, limit):
    rows = values.get(key, [])
    if (not isinstance(rows, list) or len(rows) > limit
            or any(not isinstance(row, dict) or unknown_fields(row, fields) for row in rows)):
        raise InvalidFields([key])
    return rows


def _clean(values):
    if not isinstance(values, dict) or unknown_fields(values, ("packs", "crush_all", "drugs", "holder", "print", "note")):
        raise InvalidFields(["values"])
    bad, packs, drugs = [], [], []
    for pack in _rows(values, "packs", ("label", "timings"), rp.MAX_GROUPS):
        timings = rp.clean_timings(pack.get("timings", []), bad)
        packs.append({"label": text_field(pack, bad, "label", 20), "timings": timings})
    fields = ("code_system", "drug_code", "drug_name", "kind", "reason", "note")
    seen = set()
    for drug in _rows(values, "drugs", fields, 180):
        system, code = drug.get("code_system"), drug.get("drug_code")
        kind = drug.get("kind")
        if (not products.valid_product_code(system, code) or kind not in ("exclude", "separate", "crush")
                or (system, code, kind) in seen):
            raise InvalidFields(["drugs"])
        seen.add((system, code, kind))
        reason = text_field(drug, bad, "reason", 100, required=True)
        if kind == "exclude" and reason not in rp.PACK_EXCLUSIONS:
            bad.append("reason")
        drugs.append({"code_system": system, "drug_code": code, "kind": kind, "reason": reason,
                      "drug_name": text_field(drug, bad, "drug_name", 180, required=True),
                      "note": text_field(drug, bad, "note", 100, required=kind == "exclude" and reason == "other")})
    holder, printing, crush = values.get("holder", ""), values.get("print", []), values.get("crush_all", False)
    if (holder not in ("", "カレンダー", "BOX") or type(crush) is not bool or not isinstance(printing, list)
            or any(item not in ("氏名", "日付", "時点", "薬名") for item in printing) or len(set(printing)) != len(printing)):
        bad.append("values")
    note = text_field(values, bad, "note", 100)
    if bad:
        raise InvalidFields(bad)
    return {"packs": packs, "drugs": drugs, "holder": holder, "crush_all": crush, "print": printing, "note": note}


def defaults(db, patient_id, limit=20, *, start=None, end=None):
    get(db, "patient", patient_id)
    rows = db.execute("SELECT revision,effective_on,reason,values_json FROM pharmacy_patient_prep_defaults "
                      "WHERE patient_id=? AND effective_on BETWEEN ? AND ? ORDER BY revision DESC LIMIT ?",
                      (patient_id, start or "0001-01-01", end or "9999-12-31", limit))
    return [{"revision": row["revision"], "effective_on": row["effective_on"], "reason": row["reason"],
             "values": json.loads(row["values_json"])} for row in rows]


def save(db, patient_id, body, *, actor):
    with transaction(db):
        require_actor(db, actor)
        if unknown_fields(body, ("actor", "patient", "expected_revision", "effective_on", "reason", "values")):
            raise InvalidFields(["values"])
        previous = next(iter(defaults(db, patient_id, 1)), None)
        revision = previous["revision"] if previous else 0
        if type(body.get("expected_revision")) is not int or body["expected_revision"] != revision:
            raise Conflict("version_conflict")
        day = body.get("effective_on")
        if (not calendar_date(day) or day > datetime.now(JST).date().isoformat()
                or previous and day < previous["effective_on"]):
            raise InvalidFields(["effective_on"])
        bad = []
        reason = text_field(body, bad, "reason", 200, required=bool(previous))
        if bad:
            raise InvalidFields(bad)
        values = _clean(body.get("values"))
        key = db.execute("INSERT INTO pharmacy_patient_prep_defaults "
                         "(patient_id,revision,effective_on,reason,values_json,actor_staff_id,at) VALUES (?,?,?,?,?,?,?)",
                         (patient_id, revision + 1, day, reason, json.dumps(values, ensure_ascii=False),
                          actor, time.time())).lastrowid
        record = {"patient_id": patient_id, "revision": revision + 1, "effective_on": day,
                  "reason": reason, "values": values}
        audit(db, actor, "pharmacy.prep-default.save", key, None, record)
        return record


def reason_tx(db, record, body, actor, before=None):
    """A new instruction cannot silently inherit the previous correction's reason."""
    if not db.in_transaction:
        raise RuntimeError("prep reason outside transaction")
    bad = []
    reason = text_field(body, bad, "prep_reason", 200)
    if bad:
        raise InvalidFields(bad)
    if not reason and (not before or copying._prep_parts(before) == copying._prep_parts(record)):
        return
    key = record["prescription_id"]
    db.execute("INSERT INTO pharmacy_prep_reasons(prescription_id,version,reason) VALUES (?,?,?)",
               (key, record["version"], reason))
    audit(db, actor, "pharmacy.prep-reason", key, None, {"version": record["version"], "reason": reason})


def _default_text(v):
    parts = ["一包化 " + " ".join(filter(None, (pack["label"], "・".join(
        pharmacy_usage.TIMING_WORDS[t] for t in pack["timings"]) or "全時点"))) for pack in v["packs"]]
    if v["crush_all"]:
        parts.append("内服を全部粉砕")
    for drug in v["drugs"]:
        kind = drug["kind"]
        reason = rp.PACK_EXCLUSIONS[drug["reason"]] if kind == "exclude" else drug["reason"]
        parts.append(" ".join(filter(None, (drug["drug_name"], rp.PREP_KINDS.get(kind, "包外"), reason, drug["note"]))))
    parts.extend([v["holder"], "印字 " + "・".join(v["print"]) if v["print"] else "", v["note"]])
    return "　".join(filter(None, parts)) or "指定なし"


def _has_prep(course):
    return bool(course.get("prep_groups") or course.get("mixes")
                or any(line.get("pack_exclusion") or line.get("pack_exclusion_note") for line in course["lines"]))


def _instructions(previous, rx, comparison):
    marks = comparison["marks"]
    # Group and mix descriptions follow the line differences, one per mark, without the timeline's display cap.
    numbered = marks["groups"] + marks["mixes"]
    texts = [("対応未確定　" if mark["state"] == "uncertain" else "") + text
             for mark, text in zip(numbered, comparison["differences"][-len(numbered):])] if numbered else []
    for mark in marks["lines"]:
        line = rx["lines"][mark["position"] - 1]
        for field in mark["fields"]:
            if field["key"] == "pack_exclusion":
                texts.append(f"{line['drug_name']} 包外 {field['before']} → {field['after']}")
        if mark["state"] != "changed" and line.get("pack_exclusion"):
            texts.append("今回の包外 " + line["drug_name"] + " " + copying._exclusion(line))
    for mark in marks["missing"]:
        line = previous["lines"][mark["position"] - 1]
        if line.get("pack_exclusion"):
            texts.append("前回の包外 " + line["drug_name"] + " " + copying._exclusion(line))
    return texts


def change_pairs(headers, start, end, *, also_compare=()):
    """Resolve partners once, including any courses drawn beyond the issue-date window."""
    issued = {row["prescription_id"] for row in headers
              if (start is None or start <= row["issued_on"]) and (end is None or row["issued_on"] <= end)}
    partners = prescriptions.comparison_partners(headers, issued.union(also_compare))
    pairs = [(key, prior) for key, (_, prior, _) in partners.items() if key in issued and prior is not None]
    return partners, pairs


def _pair_instructions(db, patient_id, keys):
    """Read only the instruction editions of the selected pairs, including a prior outside the window."""
    if not keys:
        return {}
    marks, args = in_values(keys)
    rows = [dict(row) for row in db.execute(
        "SELECT prescription_id,patient_id,version,instruction_version FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND prescription_id IN ({marks}) AND instruction_version IS NOT NULL",
        (patient_id, *args))]
    instruction_store.attach(db, "prescription", rows)
    return {row["prescription_id"]: row["instructions"] for row in rows if "instructions" in row}


def changes(db, patient_id, limit=20, *, start=None, end=None):
    """期間内の変更を新しい順に返す。比較相手は期間外でも、読めない処方でも飛び越さない。"""
    if (type(limit) is not int or not 1 <= limit <= 100
            or any(day is not None and not calendar_date(day) for day in (start, end))
            or start and end and start > end):
        raise ValueError("bad_request")
    headers = prescriptions.history_headers(db, patient_id)
    _, pairs = change_pairs(headers, start, end)
    keys = {key for pair in pairs for key in pair}
    stored, groups, mixes = prescriptions.stored_course_parts(db, tuple(keys), positions=True)
    lines = {key: [] for key in keys}
    marked = {key for key in keys if groups[key] or mixes[key]}
    for row in stored:
        key = row["prescription_id"]
        lines[key].append(row)
        # A surviving mix number needs the same membership check even if its definition was lost.
        if row["mix_no"] is not None or row["pack_exclusion"] or row["pack_exclusion_note"]:
            marked.add(key)
    relevant = [(key, prior) for key, prior in pairs if key in marked or prior in marked]
    # A missing target counts even if neither neighbour has a preparation change to display.
    orders = _pair_instructions(db, patient_id, keys)
    detailed = {key for pair in relevant for key in pair}.union(orders)
    courses = {}
    for header in headers:
        key = header["prescription_id"]
        if key in detailed:
            course = {"patient_id": patient_id, "issued_on": header["issued_on"],
                      "prep_groups": groups[key], "mixes": mixes[key],
                      "lines": [prescriptions._line(row, for_review=True) for row in lines.pop(key)]}
            if key in orders:
                course["instructions"] = orders[key]
            prescriptions.bind_course_members(course, course["lines"], groups[key], for_review=True)
            courses[key] = course
    # A plain course still contributes to the warning, even when both neighbours are plain.
    unreadable = _plain_unreadable(lines.values())
    result = changes_for_pairs(db, patient_id, relevant, courses, limit, start=start, end=end)
    result["unreadable"] += unreadable
    return result


def _plain_unreadable(courses):
    """Check every course, decoding identical stored lines only once within this read."""
    checked = {}
    unreadable = 0
    for lines in courses:
        readable = bool(lines)
        for row in lines:
            signature = row[2:]  # Exclude prescription_id and the stored position.
            if signature not in checked:
                checked[signature] = copying.comparable(prescriptions._line(row, for_review=True))
            if not checked[signature]:
                readable = False
        if not readable:
            unreadable += 1
    return unreadable


def changes_for_pairs(db, patient_id, pairs, courses, limit, *, start, end):
    """Read preparation history using only the supplied pairs from this patient's window."""
    missing = "理由の記録なし"
    items = [{"kind": "default", "date": row["effective_on"], "revision": row["revision"],
              "text": _default_text(row["values"]), "reason": row["reason"] or missing}
             for row in defaults(db, patient_id, limit + 1, start=start, end=end)]
    unreadable = {key for key, rx in courses.items() if copying.comparison_problem(rx)}
    generics = None
    resolved = False
    count = 0
    for key, prior in reversed(pairs):
        if key in unreadable or prior in unreadable:
            continue
        rx, previous = courses[key], courses[prior]
        if not (_has_prep(previous) or _has_prep(rx)):
            continue
        if not resolved:
            generics = copying.generic_resolver()
            resolved = True
        texts = _instructions(previous, rx, copying.course_details(previous, rx, generics=generics))
        if not texts:
            continue
        items.append({"kind": "prescription", "date": rx["issued_on"], "prescription_id": key,
                      "text": "　".join(texts), "reason": missing})
        count += 1
        if count > limit:
            break
    shown = sorted(items, key=lambda item: item["date"], reverse=True)[:limit]
    changed = {item["prescription_id"]: item for item in shown if item["kind"] == "prescription"}
    if changed:
        marks, args = in_values(tuple(changed))
        for key, reason in db.execute(
                "SELECT r.prescription_id, r.reason FROM pharmacy_prep_reasons r JOIN pharmacy_prescriptions p "
                f"ON p.prescription_id=r.prescription_id WHERE p.patient_id=? AND p.prescription_id IN ({marks}) "
                "AND r.version=(SELECT max(version) FROM pharmacy_prep_reasons WHERE prescription_id=p.prescription_id)",
                (patient_id, *args)):
            changed[key]["reason"] = reason or missing
    return {"items": shown, "unreadable": len(unreadable), "more": len(items) > limit}
