"""薬ごとの年表（#1425）: 処方の行を薬ごとに並べ、服用期間・変更・処方の記録が無い期間・不在・訪問を返す。

期間は見込み日と同じ規則（pharmacy_expected.line_period）、比較相手は処方の詳細と同じ規則
（同じ処方元・統合をたどる・臨時は比べない）で決める。決まった計算だけで行い、推論は使わない。
同じ行にまとめるのはコード体系とコードが同じ薬と、薬剤師が「同じ薬の続き」として結んだ薬だけ
（pharmacy_drug_links）。コードの無い古い行は名前ごとに別の行にし、銘柄の違う薬を推定でまとめない。"""
import datetime
import hashlib
import json

from homecare_records import calendar_date, get, require_actor
import homecare_absences
import homecare_outputs
from homecare_store import Conflict, transaction
import homecare_visits
import pharmacy_copy
import pharmacy_directions
import pharmacy_drug_links as drug_links
import pharmacy_expected
import pharmacy_prescriptions as prescriptions
import pharmacy_rp as rp

MAX_DAYS = 731
DEFAULT_MONTHS = 6
# Days and totals are read from the bar's length and the line itself; only how the drug is taken is marked.
_NEUTRAL = ("days", "times", "total_quantity", "total_unit")


def _month_start(day, shift):
    month = day.year * 12 + day.month - 1 + shift
    return datetime.date(month // 12, month % 12 + 1, 1)


def window(params, today):
    """``(from, to)`` of the request. Without both bounds the window is six calendar months: ending with this
    month when neither is given, or starting or ending with the month of the one given."""
    start, end = params.get("from") or None, params.get("to") or None
    for value in (start, end):
        if value is not None and not calendar_date(value):
            raise ValueError("bad_request")
    if start is None:
        last = datetime.date.fromisoformat(end or today)
        start = _month_start(last, 1 - DEFAULT_MONTHS).isoformat()
        end = end or (_month_start(last, 1) - datetime.timedelta(days=1)).isoformat()
    elif end is None:
        end = (_month_start(datetime.date.fromisoformat(start), DEFAULT_MONTHS) - datetime.timedelta(days=1)).isoformat()
    if end < start or (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days + 1 > MAX_DAYS:
        raise ValueError("bad_request")
    return start, end


drug_key = drug_links.drug_key


def _light_lines(db, patient_id):
    """Every effective line's period columns in one query; the direction only where it can set a spacing."""
    rows = []
    for row in db.execute(
            "SELECT l.prescription_id,l.position,l.drug_name,l.code_system,l.drug_code,l.started_on,l.days,"
            "l.ended_on,l.line_kind,l.interval_days,CASE WHEN l.ended_on IS NULL THEN l.direction END AS direction "
            "FROM pharmacy_prescription_lines l JOIN pharmacy_prescriptions p USING(prescription_id) "
            f"WHERE p.patient_id=? AND p.{prescriptions.EFFECTIVE} ORDER BY l.prescription_id,l.position",
            (patient_id,)):
        item = dict(row)
        pharmacy_directions.read_line(item, allow_unreadable=True)
        rows.append(item)
    return rows


def _item(line, header):
    """One line placed on the time axis by the rule the expectation uses."""
    found = pharmacy_expected.line_period(line, header["issued_on"])
    item = {"prescription_id": header["prescription_id"], "position": line["position"],
            "drug_key": drug_key(line), "drug_name": line["drug_name"],
            "issued_on": header["issued_on"], "temporary": header["prescription_kind"] == "temporary",
            "line_kind": line["line_kind"] or "", "mark": found["mark"], "start": None, "end": None,
            "derivation": None, "reason": found.get("reason")}
    if found["mark"] == "period":
        end = found["end"].isoformat()
        if end < found["start"]:
            # An end entered before the issue day standing in for a start: never draw a reversed bar.
            item.update(mark="unknown", reason="end_before_start", start=found["start"])
        else:
            item.update(start=found["start"], end=end, derivation=found["derivation"])
    else:
        item["start"] = found.get("start") or line["started_on"] or header["issued_on"]
    return item


def _shown_end(item):
    return item["end"] or item["start"]


def gaps(items):
    """Spans no bar of the row covers, between two bars only — never before the first, after the last, or
    after a line whose end cannot be computed (its supply may still run). Parallel courses count as one."""
    out = []
    covered = None
    estimated = False
    blocked = False
    for item in sorted((i for i in items if i["mark"] in ("period", "unknown")), key=lambda i: (i["start"], i["mark"])):
        if item["mark"] == "unknown":
            blocked = True
            continue
        start = datetime.date.fromisoformat(item["start"])
        end = datetime.date.fromisoformat(item["end"])
        substituted = item["derivation"] == "issue_day_substituted"
        if covered is not None and not blocked and start > covered + datetime.timedelta(days=1):
            first, last = covered + datetime.timedelta(days=1), start - datetime.timedelta(days=1)
            out.append({"from": first.isoformat(), "to": last.isoformat(), "days": (last - first).days + 1,
                        "estimated": estimated or substituted})
        blocked = False
        if covered is None or end > covered:
            covered, estimated = end, substituted
        elif end == covered:
            estimated = estimated or substituted
    return out


def lanes(items):
    """The stacking level of each overlapping item in one row, decided here so every reader draws the same."""
    ends = []
    for item in sorted(items, key=lambda i: (i["start"], _shown_end(i), i["prescription_id"], i["position"])):
        for lane, last in enumerate(ends):
            if last < item["start"]:
                ends[lane] = _shown_end(item)
                item["lane"] = lane
                break
        else:
            item["lane"] = len(ends)
            ends.append(_shown_end(item))
    return items


def _prep_label(line, groups):
    """How the line is prepared, by the marks the screen shows next to it; group numbers are local."""
    kinds = [rp.PREP_KINDS.get(group["kind"], group["kind"]) for group in groups if line["position"] in group["positions"]]
    if line.get("one_pack") and "一包化" not in kinds:
        kinds.append("一包化")
    if line.get("mixing") or line.get("mix_no"):
        kinds.append("混合")
    return "・".join(sorted(kinds)) or "なし"


def _neutral(line):
    copy = {**line, **dict.fromkeys(_NEUTRAL)}
    dosage = line.get("dosage")
    if isinstance(dosage, dict) and (line.get("direction") or {}).get("form") not in ("1", "2"):
        # For every form but oral and as-needed the 201 amount is the total supplied, not a dose.
        copy["dosage"] = {**dosage, "amount": "1"}
    return copy


def changes(previous_lines, previous_groups, current_lines, current_groups):
    """The differences in how one drug is taken between two courses, in the prescription detail's own words."""
    before = [_neutral(line) for line in previous_lines]
    after = [_neutral(line) for line in current_lines]
    found = pharmacy_copy.compare_lines(before, after)
    if found and (len(before) > 1 or len(after) > 1):
        # Several lines of one drug on one prescription are not paired by guess.
        return ["用量・用法の組み合わせが前回と違う"]
    if len(before) == 1 and len(after) == 1:
        old, new = _prep_label(previous_lines[0], previous_groups), _prep_label(current_lines[0], current_groups)
        if old != new:
            found.append(f"調剤方法 {old} → {new}")
    return found


def _switches(items):
    """Mark where a joined row moves from one drug to another: an item whose drug the previous prescription of the
    row did not carry takes the drug that prescription had and this one dropped.

    Nothing about the order is stored; it is read from the bars, so three drugs, a return to the first, or two
    joined strengths prescribed together (no switch) all read as they are."""
    courses = {}
    for item in sorted(items, key=lambda i: (i["start"], i["issued_on"], i["prescription_id"], i["position"])):
        item["switched_from"] = None
        courses.setdefault(item["prescription_id"], []).append(item)
    previous = None
    for current in courses.values():
        if previous is not None:
            before = {i["drug_key"] for i in previous}
            now = {i["drug_key"] for i in current}
            gone = next((i for i in previous if i["drug_key"] not in now), previous[0])
            for item in current:
                if item["drug_key"] not in before:
                    item["switched_from"] = {"key": gone["drug_key"], "name": gone["drug_name"]}
        previous = current


def _links(links, present):
    """The live joins as the screen lists them; a side no effective prescription carries any more is marked."""
    out = []
    for link in links:
        sides = {}
        for side in ("a", "b"):
            key = drug_links.side_key(link, side)
            sides[side] = {"key": key, "name": link[f"{side}_name"], "found": key in present}
        out.append({"link_id": link["link_id"], "version": link["version"], "created_by": link["created_by"],
                    "created_at": link["created_at"], **sides})
    return out


def _comparison_state(partner):
    """The reason a course is not compared, as pharmacy_copy._selection_result names it."""
    key, prior, other = partner
    if prior is not None:
        return "ok"
    if other is None:
        return "first"
    return "unlinked" if key is None else "no_same_source"


def _revision(payload):
    """A digest of everything drawn: prescriptions, visits and absences alike, so a print can refuse a stale view."""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def timeline(db, patient_id, *, start=None, end=None, today=None):
    """The patient's drug rows for one window, read in a constant number of queries however long the history."""
    get(db, "patient", patient_id)
    today = today or homecare_visits.site_today()
    start, end = window({"from": start, "to": end}, today)
    headers = prescriptions.history_headers(db, patient_id)
    by_id = {row["prescription_id"]: row for row in headers}
    links = drug_links.live(db, patient_id)
    joined = drug_links.groups(links)
    per_drug = {}
    names = {}
    present = set()
    for line in _light_lines(db, patient_id):
        header = by_id[line["prescription_id"]]
        present.add(drug_key(line))
        key = joined.get(drug_key(line), drug_key(line))
        per_drug.setdefault(key, []).append(_item(line, header))
        named = (header["issued_on"], header["prescription_id"], line["drug_name"], line["code_system"],
                 line["drug_code"])
        # The row is titled by its newest spelling; a spelling change under one code is marked in changes.
        if key not in names or named[:2] > names[key][:2]:
            names[key] = named
    shown = {}
    for key, items in per_drug.items():
        _switches(items)
        inside = [i for i in items if i["start"] <= end and _shown_end(i) >= start]
        before = [i for i in items if _shown_end(i) < start]
        latest = max(before, key=lambda i: (i["start"], i["issued_on"]), default=None)
        if latest is not None and latest["mark"] == "unknown":
            # Its supply may still run into the window: show it rather than drop it silently.
            inside.append(latest)
        if inside:
            shown[key] = inside
    wanted = {i["prescription_id"] for items in shown.values() for i in items if not i["temporary"]}
    partners = prescriptions.comparison_partners(headers, wanted)
    full_ids = {i["prescription_id"] for items in shown.values() for i in items}
    full_ids |= {prior for _key, prior, _other in partners.values() if prior is not None}
    courses = prescriptions.courses_by_id(db, full_ids)
    rows = []
    for key, items in shown.items():
        for item in items:
            _attach_changes(item, key, courses, partners, joined)
        _issued, _pid, name, system, code = names[key]
        newest = max(i["issued_on"] for i in items)
        rows.append({"key": key, "name": name, "code_system": system or "", "drug_code": code or "",
                     "members": sorted({i["drug_key"] for i in per_drug[key]}),
                     "items": lanes(sorted(items, key=lambda i: (i["start"], i["prescription_id"], i["position"]))),
                     "gaps": [gap for gap in gaps(per_drug[key]) if gap["from"] <= end and gap["to"] >= start],
                     "_newest": newest})
    rows.sort(key=lambda row: row["name"])
    rows.sort(key=lambda row: row["_newest"], reverse=True)
    for row in rows:
        del row["_newest"]
    earlier = [row["issued_on"] for row in headers if row["issued_on"] < start]
    voided = db.execute(
        f"SELECT COUNT(*) FROM pharmacy_prescriptions WHERE patient_id=? AND NOT ({prescriptions.EFFECTIVE}) "
        "AND issued_on BETWEEN ? AND ?", (patient_id, start, end)).fetchone()[0]
    payload = {"from": start, "to": end, "earlier_on": max(earlier) if earlier else None, "voided_count": voided,
               "has_history": bool(headers),
               "prescriptions": [courses[i] for i in sorted(courses, key=lambda i: (by_id[i]["issued_on"], i))],
               "rows": rows, "absences": _absences(db, patient_id, start, end),
               "visits": _visits(db, patient_id, start, end), "links": _links(links, present)}
    return {**payload, "today": today, "history_revision": _revision(payload)}


def _attach_changes(item, key, courses, partners, joined):
    item["changes"] = None
    item["added"] = False
    if item["temporary"]:
        item["comparison"] = "temporary"
        return
    current = courses[item["prescription_id"]]
    partner = partners[item["prescription_id"]]
    item["comparison"] = _comparison_state(partner)
    if item["comparison"] != "ok":
        return
    previous = courses[partner[1]]
    item["compared_with"] = partner[1]
    old = [line for line in previous["lines"] if joined.get(drug_key(line), drug_key(line)) == key]
    new = [line for line in current["lines"] if joined.get(drug_key(line), drug_key(line)) == key]
    if not old:
        item["added"] = True
        item["changes"] = []
        return
    switched = []
    if len(old) == 1 and len(new) == 1 and drug_key(old[0]) != drug_key(new[0]):
        # A joined switch: name the drug change once and compare the rest as one drug.
        switched = [f"薬 {old[0]['drug_name']} → {new[0]['drug_name']}"]
        old = [{**old[0], **{field: new[0].get(field) for field in ("drug_name", "code_system", "drug_code")}}]
    item["changes"] = switched + changes(old, previous["prep_groups"], new, current["prep_groups"])


def _absences(db, patient_id, start, end):
    return [{key: row[key] for key in ("absence_id", "kind", "started_on", "ended_on")}
            for row in homecare_absences.for_patient(db, patient_id)
            if row["started_on"] <= end and (row["ended_on"] or end) >= start]


def _visits(db, patient_id, start, end):
    first = datetime.date.fromisoformat(start)
    days = [(first + datetime.timedelta(days=n)).isoformat()
            for n in range((datetime.date.fromisoformat(end) - first).days + 1)]
    out = []
    for day, entries in homecare_visits.for_dates(db, patient_id, days).items():
        out.extend({"visit_id": entry["visit_id"], "visit_date": day, "kind": entry["kind"], "status": entry["status"]}
                   for entry in entries if not homecare_visits.is_errand(entry["kind"]))
    return out


def print_sheet(db, patient_id, *, start, end, expected_revision, actor):
    """The timeline to print, read again inside the transaction that records the output.

    A sheet that would differ from the one on screen (a prescription, visit or absence changed since) is refused
    with ``version_conflict``; the output record is written before anything is returned."""
    with transaction(db):
        require_actor(db, actor)
        patient = get(db, "patient", patient_id)
        result = timeline(db, patient_id, start=start, end=end)
        if not isinstance(expected_revision, str) or expected_revision != result["history_revision"]:
            raise Conflict("version_conflict")
        homecare_outputs.record_output(db, actor, "pharmacy.drug-timeline",
                                       {"patient_id": patient_id, "from": result["from"], "to": result["to"]},
                                       "print", "drug_timeline", len(result["rows"]))
    return {"timeline": result, "patient_name": patient["name"], "printed_on": result["today"]}
