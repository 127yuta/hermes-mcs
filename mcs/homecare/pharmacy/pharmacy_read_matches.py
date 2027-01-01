"""患者内の有効処方と入力途中の資料を照合する。同じ原本の取得可否は別途、読取キーで検査する。"""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from itertools import groupby
import json
from operator import itemgetter
import re

from homecare_records import InvalidFields, calendar_date
from homecare_store import Conflict, in_values, read_snapshot
from mcs_util import positive, search_fold
import pharmacy_directions as directions
import pharmacy_fill_basis as fill_basis
import pharmacy_rp as rp
import pharmacy_rx_products as products
import pharmacy_sources as sources
import pharmacy_techo as techo
from pharmacy_usage_master import DUMMY_CODE

# 各枠の表示件数。交付日が分かっている場合の全競合と、旧画面の重複表示には適用しない。
_LIMIT = 5
_CONFLICTS = ("same_source", "same_institution", "legacy_projection_only")
_UNCERTAIN_DRUG = {"drug", "drug_name", "drug_conflict", "drug_candidate", "material"}
_DRUG_CODES = {"receipt": "mhlw_medicine", "yj": "yj"}


def _line_identity(line):
    """従来の duplicate はコードを優先し、なければ記載名で比較する。"""
    code = line.get("drug_code") or ""
    return (line.get("code_system") or "", code) if code else ("name", (line.get("drug_name") or "").strip())


def _facts(lines, checks=(), *, include_schedule=True):
    """処方と調剤資料の比較できる列だけをそろえる。日数へ回数や全量を流用しない。"""
    uncertain = {item["line"] for item in checks if item.get("kind") in _UNCERTAIN_DRUG and "line" in item}
    drugs, usages, days = [], [], []
    for position, line in enumerate(lines, 1):
        unknown = set(line.get("unknown_reasons") or ())
        system = _DRUG_CODES.get(line["code_type"]) if "code_type" in line else line.get("code_system")
        if position in uncertain or unknown & _UNCERTAIN_DRUG or not (line.get("drug_name") or "").strip():
            drugs.append(None)
        else:
            drugs.append(products.product_key(system, line.get("drug_code")))
        text = (line.get("usage") or "").strip()
        direction = line.get("direction") or {}
        supplements = tuple((s["kind"], s["text"]) for s in direction.get("supplements", ()))
        usable = text and not unknown.intersection(("usage", "form")) and not line.get("unreadable_direction")
        usage_code = direction.get("code", line.get("usage_code"))
        if (direction or usage_code is not None) and not (isinstance(usage_code, str) and usage_code):
            usable = False
        code = usage_code if usage_code and usage_code != DUMMY_CODE else None
        usage = (text, supplements, code)
        if include_schedule:
            errors = []
            timing = line.get("timings")
            timings = rp.clean_timings([] if timing is None else timing, errors)
            count, interval = line.get("per_day"), line.get("interval_days")
            if errors or any(value is not None and not positive(value) for value in (count, interval)):
                usable = False
            usage += (count, interval, tuple(timings) or None)
        usages.append(usage if usable else None)
        duration = line.get("days")
        if "quantity" in line:
            duration = line["quantity"] if line.get("quantity_unit") == "日分" else None
        days.append(duration if positive(duration) and "quantity" not in unknown else None)
    return drugs, usages, days


def _status(left, right):
    if not left or not right or None in left or None in right:
        return "unknown"
    return "same" if Counter(left) == Counter(right) else "different"


def _usage_status(drugs, usages, old_drugs, old_usages):
    """同じ表記でも回数や間隔を区別する。片側だけに残る情報から一致や相違を決めない。"""
    if None in usages or None in old_usages:
        return "unknown"
    left, right = Counter(zip(drugs, usages)), Counter(zip(old_drugs, old_usages))
    if left == right:
        return "same"
    # 同一の行を除外してから、双方で判別できる項目を組にして比べる。
    a, b = left - right, right - left
    indexes = [i for i in range(len(usages[0])) if all(usage[i] is not None for _, usage in a | b)]

    def comparable(rows):
        return Counter((drug, tuple(usage[i] for i in indexes)) for drug, usage in rows.elements())

    return "unknown" if comparable(a) == comparable(b) else "different"


def _differences(current, previous):
    """順序で対応させず、同薬の朝夕もそれぞれ1行として比較する。銘柄が異なる単剤は日数を直接比較できる。"""
    drugs, usages, days = current
    old_drugs, old_usages, old_days = previous
    drug = _status(drugs, old_drugs)
    if drug == "different" and len(drugs) == len(old_drugs):
        left, right = Counter(drugs), Counter(old_drugs)
        # コード体系ごとの件数が同じでも、薬ごとに体系が入れ替わった可能性がある。
        if len({system for system, _ in (left - right) | (right - left)}) > 1:
            drug = "unknown"
    usage = duration = "unknown"
    if drug == "same":
        usage = _usage_status(drugs, usages, old_drugs, old_usages)
        if None not in days and None not in old_days:
            # 同一薬が複数行あり、用法で区別できる時は、朝と夕の日数の入替えも拾う。
            if usage == "same":
                duration = _status(list(zip(drugs, usages, days)), list(zip(old_drugs, old_usages, old_days)))
            elif len(set(drugs)) == len(drugs):
                duration = _status(list(zip(drugs, days)), list(zip(old_drugs, old_days)))
    elif len(drugs) == len(old_drugs) == 1:
        usage = _usage_status((None,), usages, (None,), old_usages)
        duration = _status(days, old_days)
    return {"drug": drug, "usage": usage, "days": duration}


def _spelling(record):
    return record.get("institution") or "", record.get("department") or ""


def from_read(record, origin, *, checks=()):
    """Only the unedited name and department can use the source's original institution code."""
    source = (origin.get("source_institution") or "", origin.get("source_department") or "")
    verified = origin.get("source_institution_code") if source == _spelling(record) else None
    # During editing follow the original row even if it moved. A choice of the base usage cannot verify 311.
    supplemented = {row.position for row in origin.get("source_lines", ()) if row.has_usage_supplement}
    if supplemented:
        lines = record["lines"]
        positions = origin.get("terms", {}).get("row_ids", range(1, len(lines) + 1))
        record = {**record, "lines": [
            {**line, "unknown_reasons": (*line.get("unknown_reasons", ()), "usage")} if pos in supplemented else line
            for line, pos in zip(lines, positions, strict=True)]}
    # Only the paper itself can set a range. A changed date, unknown identity or missing expiry cannot.
    expiry = (origin.get("paper_origin") or {}).get("expires_on")
    if (origin.get("source_kind") != "rx" or origin.get("patient_match") != "match" or not verified
            or origin.get("source_issued_on") != record.get("issued_on") or not calendar_date(expiry)):
        expiry = None
    if origin.get("source_kind") == "rx" and origin.get("read_key_version") == 2:
        # The scanner already removed exact matches. Preview and save also have the verified primary key.
        record = {**record, "_paper_keys": (origin["legacy_read_key"], origin.get("read_key"))}
    return {**record, "dispensed_on": origin.get("dispensed_on"), "source_institution_code": verified,
            "paper_expiry": expiry,
            "source_kind": origin.get("source_kind"), "checks": checks}


def documents_for(db, patient_id, records, *, actor, allowed):
    """Fetch dispensing references once for the requested dates, after the read owner and scope were verified."""
    import pharmacy_dispensing_sources

    days = sorted({item["dispensed_on"] for item in records if calendar_date(item.get("dispensed_on"))})
    if not days:
        return []
    return pharmacy_dispensing_sources.active_for_days(db, patient_id, days, actor=actor, allowed=allowed)


def display(result):
    """Internal source keys and the complete conflict ledger never leave the comparison service."""
    return {field: result[field] for field in ("matches", "more_matches")}


def _source_reason(current, stored):
    """統合後の処方元を優先。科が欠けた場合に限り、施設名か双方にある確認済みの施設コードで補う。"""
    name, dept = _spelling(current)
    other, other_dept = _spelling(stored)
    first, second = search_fold(name), search_fold(other)
    if (first and second and sources.group_key(current["source_key"], name, dept)
            == sources.group_key(stored["source_key"], other, other_dept)):
        return "same_source"
    if not search_fold(dept) or not search_fold(other_dept):
        code = current.get("source_institution_code")
        confirmed = (isinstance(code, str) and code[:2] in techo.PREFECTURES
                     and re.fullmatch(r"[0-9]{2}[13][0-9]{7}", code) and code == stored.get("source_institution_code"))
        names = {first, search_fold(current.get("merged_institution") or "")}
        others = {second, search_fold(stored.get("merged_institution") or "")}
        if (names & others) - {""} or confirmed:
            return "same_institution"
    return None


def _paper_candidates(db, patient_id, records):
    """旧投影だけが一致する有効な紙を、訂正後の交付日や処方元と独立に一括取得する。"""
    wanted = {i: row["_paper_keys"] for i, row in enumerate(records) if "_paper_keys" in row}
    candidates = [{} for _ in records]
    if not wanted:
        return candidates
    rows = db.execute("""
        SELECT CAST(w.key AS INTEGER), p.prescription_id, p.issued_on
        FROM json_each(?) w JOIN pharmacy_read_sources s
          ON s.legacy_read_key=json_extract(w.value,'$[0]') AND s.read_key_version=2
         AND s.read_key<>coalesce(json_extract(w.value,'$[1]'),'') AND s.released_at IS NULL
        LEFT JOIN pharmacy_read_prescriptions b ON b.read_source_id=s.read_source_id AND s.patient_id=?
        LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=b.prescription_id AND p.patient_id=s.patient_id
          AND p.voided_at IS NULL""", (json.dumps(wanted), patient_id))
    for slot, key, issued in rows:
        if key is not None:
            candidates[slot][key] = issued
        elif wanted[slot][1] is not None:
            # No reviewable prescription in this patient's ledger. Never offer a foreign target.
            raise Conflict("read_registered")
    return candidates


def _candidates(record, headers, projected):
    """同日分は別施設でも薬を比較する。調剤日しかなければ同じ処方元の直近分も取得する。"""
    issued = record.get("issued_on")
    day = issued or record.get("dispensed_on")
    selected, recent = [], 0
    if calendar_date(day):
        for header in reversed(headers):
            if header["prescription_id"] in projected:
                reason = _source_reason(record, header) if header["issued_on"] == issued else None
                selected.append((header, reason or "legacy_projection_only"))
                continue
            if header["issued_on"] > day:
                if (record.get("paper_expiry") and header["issued_on"] <= record["paper_expiry"]
                        and header.get("read_source_kind") == "techo"
                        and header.get("issued_on_basis") == "same_as_dispensed"
                        and header["issued_on"] == header.get("dispensed_on")
                        and record["source_institution_code"] == header.get("source_institution_code")
                        and _source_reason(record, header) == "same_source"):
                    selected.append((header, "later_dispensed"))
                continue
            same_day = header["issued_on"] == day
            if issued and not same_day:
                if projected:
                    continue
                break
            reason = _source_reason(record, header)
            if not issued and reason:
                recent += 1
                if same_day or recent <= _LIMIT:
                    selected.append((header, "recent_source"))
                else:
                    break
                continue
            if same_day:
                selected.append((header, reason if issued else None))
    return selected, recent > _LIMIT


def _courses(db, ids):
    """同じ取引内で有効と確認した処方の照合欄だけを読む。明細のない旧処方でも競合は残す。"""
    if not ids:
        return {}
    marks, args = in_values(ids)
    rows = db.execute(f"""
        SELECT p.prescription_id,p.dispensed_on,l.position,l.drug_name,l.code_system,l.drug_code,
               l.usage,l.direction,l.line_kind,l.days,l.times,l.per_day,l.interval_days,l.timings
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_prescription_lines l USING(prescription_id)
        WHERE p.prescription_id IN ({marks}) ORDER BY p.prescription_id,l.position""", args)
    courses = {}
    for (rx_id, day), group in groupby(rows, itemgetter("prescription_id", "dispensed_on")):
        lines = []
        for row in group:
            if row["position"] is None:
                continue
            line = dict(row)
            directions.read_line(line, allow_unreadable=True)
            lines.append(rp.prn_times(line))
        courses[rx_id] = {"dispensed_on": day, "facts": _facts(lines),
                          "identities": Counter(map(_line_identity, lines))}
    return courses


def _rank(match):
    """同じ枠では薬・用法・日数の一致を優先。履歴の新しい順を同点の順序として残す。"""
    facts = match["differences"]
    return (not match["conflict"], facts["drug"] != "same", facts["usage"] != "same", facts["days"] != "same")


def _compare(record, candidates, more, courses, documents):
    """候補表示、従来の重複1件、別受付の明示が要る全件をそれぞれ求める。"""
    conflicts, relevant, other, dispensing = [], [], [], []
    lines = record.get("lines") or []
    facts = _facts(lines, record.get("checks") or ())
    group = sources.group_key(record["source_key"], *_spelling(record))
    identities = Counter(map(_line_identity, lines))
    duplicate = None
    for header, reason in candidates:
        rx_id = header["prescription_id"]
        course = courses[rx_id]
        if (duplicate is None and record.get("issued_on") == header["issued_on"]
                and group == sources.group_key(header["source_key"], *_spelling(header))
                and identities == course["identities"]):
            duplicate = {"prescription_id": rx_id, "issued_on": header["issued_on"]}
        differences = _differences(facts, course["facts"])
        if not reason:
            if differences["drug"] != "same":
                continue
            reason = "same_drugs"
        identity = {"id": rx_id, "version": header["version"], "reason": reason}
        if record.get("source_kind") == "rx" and header.get("read_source_kind") == "techo":
            identity["read_source_kind"] = "techo"
        conflict = reason in _CONFLICTS
        if conflict:
            conflicts.append({**identity, "source_key": header["source_key"]})
        bucket = other if reason == "same_drugs" else relevant
        bucket.append({**identity, "kind": "prescription", "conflict": conflict, "date_basis": "issued",
                       "issued_on": header["issued_on"], "dispensed_on": course["dispensed_on"],
                       "institution": header["institution"], "department": header["department"],
                       "differences": differences, **({"fill": course["fill"]} if "fill" in course else {})})

    for document in documents:
        if document["dispensed_on"] != record.get("dispensed_on"):
            continue
        dispensing.append({"kind": "dispensing", "id": document["read_source_id"], "version": document["version"],
                           "reason": "same_dispensed_on", "conflict": False, "date_basis": "dispensed",
                           "issued_on": None, "dispensed_on": document["dispensed_on"],
                           "institution": document["source_institution"], "department": document["source_department"] or "",
                           "differences": _differences(facts, document["facts"])})
    matches = []
    for bucket in (relevant, other, dispensing):
        more = more or len(bucket) > _LIMIT
        matches.extend(sorted(bucket, key=_rank)[:_LIMIT])
    return {"duplicate": duplicate, "matches": matches, "more_matches": more,
            "conflicts": conflicts, "source_key": record["source_key"]}


def compare_many(db, patient_id, records, *, documents=()):
    """権限を確認した1患者の入力をまとめて照合し、入力順で返す。書込み取引内ならその取引の状態を読む。

    records は入力中の処方（撮影時は checks も含め、必要ならサーバーが調剤日・原本の施設コードを補う）。
    documents は同じ患者の調剤資料（documents_for で対象日に絞る）。応答には duplicate、matches、more_matches だけを使用する。
    conflicts と source_key は全競合・統合後の処方元を確認時と保存時で照合するための内部項目。
    """
    return _compare_many(db, patient_id, records, documents=documents)[0]


def compare_scan(db, patient_id, reads, drafts, *, projected, registered):
    """撮影中の同じスナップショットで照合済みの比較先を使い、再撮影分と候補の調剤条件を一括で読む。"""
    records = [from_read(draft["record"], {**read.origin(), "paper_origin": read.paper_origin()}, checks=draft["checks"])
               for draft, read in zip(drafts, reads, strict=True)]
    documents = documents_for(db, patient_id, records, actor=reads[0].staff_id, allowed=reads[0].allowed) if reads else ()
    own_ids = {entry["shown"]["prescription_id"] for entry in registered.values()
               if entry["patient_id"] == patient_id and entry["shown"]}
    return _compare_many(db, patient_id, records, documents=documents, registered_ids=own_ids,
                         projected=[projected.get(read.read_key, {}) for read in reads])


def _compare_many(db, patient_id, records, *, documents, projected=None, registered_ids=()):
    import pharmacy_prescriptions as prescriptions

    records = list(records)
    if not positive(patient_id) or any("patient_id" in row and (
            not positive(row["patient_id"]) or row["patient_id"] != patient_id) for row in records):
        raise InvalidFields(["patient_id"])
    if not records:
        return [], fill_basis.registered_terms(db, sorted(registered_ids))
    days = {r["dispensed_on"] for r in records if calendar_date(r.get("dispensed_on"))}
    scoped = [{**d, "facts": _facts(d["lines"])} for d in documents
              if positive(d.get("patient_id")) and d["patient_id"] == patient_id and d.get("dispensed_on") in days
              and d.get("state") in ("pending", "linked", "stale") and d.get("released_at") is None
              and positive(d.get("read_source_id")) and positive(d.get("version"))]
    scoped.sort(key=lambda d: d["read_source_id"], reverse=True)
    with nullcontext() if db.in_transaction else read_snapshot(db):
        identities = sources.match_identities(db, map(_spelling, records))
        if projected is None:
            # 確認・保存では撮影時の判断を使わず、その取引の有効行を確かめる。
            projected = _paper_candidates(db, patient_id, records)
        issued = {r.get("issued_on") for r in records}
        issued.update(day for group in projected for day in group.values())
        # A notebook with no issue date can refer to a previous entry. Dated paper can cover a
        # later fill only within its explicit expiry. Both are suggestions, never automatic links.
        dates = (sorted(issued) if all(calendar_date(day) for day in issued)
                 and not any(r.get("paper_expiry") for r in records) else None)
        headers = [dict(row) for row in prescriptions.history_headers(
            db, patient_id, issued_dates=dates, for_matching=True)]
        inputs = [{**record, **identities[_spelling(record)]} for record in records]
        plans = [_candidates(record, headers, group) for record, group in zip(inputs, projected, strict=True)]
        ids = sorted({header["prescription_id"] for selected, _ in plans for header, _ in selected})
        courses = _courses(db, ids)
        paper_ids = {h["prescription_id"] for selected, _ in plans for h, _ in selected if h.get("has_paper")}
        papers = fill_basis.registered_terms(db, sorted(paper_ids.union(registered_ids)))
        for ident in paper_ids.intersection(papers):
            courses[ident]["fill"] = papers[ident]
    results = [_compare(record, selected, more, courses, scoped)
               for record, (selected, more) in zip(inputs, plans)]
    return results, papers


def compare(db, patient_id, record, *, documents=()):
    """単票の確認と保存にも、複数下書きと同じ照合規則を使う。"""
    return compare_many(db, patient_id, [record], documents=documents)[0]
