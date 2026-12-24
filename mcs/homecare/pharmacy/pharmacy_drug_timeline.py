"""薬ごとの年表（#1425）: 処方の行を薬ごとに並べ、服用期間・変更・処方の記録が無い期間・不在・訪問を返す。
訪問の目的、疑義照会・処方提案、調剤方法を変えた日と理由、薬剤師が結んだ変化のきっかけも同じ時間軸に返す。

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
import pharmacy_change_causes as change_causes
import pharmacy_copy
import pharmacy_directions
import pharmacy_drug_links as drug_links
import pharmacy_expected
import pharmacy_inquiries as inquiries
import pharmacy_prep
import pharmacy_prescriptions as prescriptions

MAX_DAYS = 731
# Visits this many days around the window are returned too, so a change near its edge still lists its near visits;
# the screen draws only those inside the window.
NEAR_VISIT_DAYS = 14
DEFAULT_MONTHS = 6
# pharmacy_prep.changes reads the newest events only; past this many the oldest in a long window may be cut.
PREP_CHANGES = 100
# Days and totals are read from the bar's length and the line itself; only how the drug is taken is marked.
_NEUTRAL = ("days", "times", "total_quantity", "total_unit")


def _shift(day, days):
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=days)).isoformat()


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
            "derivation": None, "reason": found.get("reason"), "start_substituted": False}
    if found["mark"] == "period":
        end = found["end"].isoformat()
        if end < found["start"]:
            # An end entered before the issue day standing in for a start: never draw a reversed bar.
            item.update(mark="unknown", reason="end_before_start", start=found["start"])
        else:
            # The start stands in from the issue day whenever none was entered, whichever way the end was found.
            item.update(start=found["start"], end=end, derivation=found["derivation"],
                        start_substituted=not line["started_on"])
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
        substituted = item["start_substituted"]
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


def _neutral(line):
    copy = {**line, **dict.fromkeys(_NEUTRAL)}
    dosage = line.get("dosage")
    if isinstance(dosage, dict) and (line.get("direction") or {}).get("form") not in ("1", "2"):
        # For every form but oral and as-needed the 201 amount is the total supplied, not a dose.
        copy["dosage"] = {**dosage, "amount": "1"}
    return copy


def _part(course, wanted):
    """The lines of one drug with the preparation groups and mixes they belong to, numbered within the part.

    compare_lines reads a group's members as line numbers of the rows it is given, so they are renumbered here;
    a group or mix keeps only this drug's members, which is what the row compares."""
    picked = [line for line in course["lines"] if wanted(line)]
    number = {line["position"]: index for index, line in enumerate(picked, 1)}
    groups = [{**group, "positions": [number[p] for p in group["positions"] if p in number]}
              for group in course["prep_groups"] if any(p in number for p in group["positions"])]
    mixed = {line.get("mix_no") for line in picked if line.get("mix_no")}
    return picked, groups, [mix for mix in course["mixes"] if mix["mix_no"] in mixed]


def changes(previous, current):
    """The differences in how one drug is taken between two parts (``_part``), by the prescription detail's own
    comparison: lines, preparation groups and mixes alike. ``None`` when a direction cannot be read."""
    (old, old_groups, old_mixes), (new, new_groups, new_mixes) = previous, current
    if any(line.get("unreadable_direction") for line in old + new):
        return None
    return pharmacy_copy.compare_lines([_neutral(line) for line in old], [_neutral(line) for line in new],
                                       previous_mixes=old_mixes, current_mixes=new_mixes,
                                       previous_groups=old_groups, current_groups=new_groups)


def _switches(items):
    """Mark where a joined row moves from one drug to another: an item whose drug the previous prescription of the
    row did not carry takes the drug that prescription had and this one dropped. When none was dropped (a drug
    joined the row alongside the one before), it is no switch: the comparison reads it as a newly seen drug.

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
            gone = next((i for i in previous if i["drug_key"] not in now), None)
            for item in current:
                if gone is not None and item["drug_key"] not in before:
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
    present = set()
    for line in _light_lines(db, patient_id):
        header = by_id[line["prescription_id"]]
        present.add(drug_key(line))
        key = joined.get(drug_key(line), drug_key(line))
        per_drug.setdefault(key, []).append(_item(line, header))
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
    courses = prescriptions.courses_by_id(db, full_ids, positions=True)
    rows = []
    for key, items in shown.items():
        for item in items:
            _attach_changes(item, key, courses, partners, joined)
        # The row is titled by the newest spelling drawn in this window, so a joined drug shown only outside it
        # never names the row; each bar keeps its own drug's name.
        latest = max(items, key=lambda i: (i["issued_on"], i["prescription_id"], i["position"]))
        kind, _sep, rest = latest["drug_key"].partition(":")
        system, code = rest.split(":", 1) if kind == "code" else ("", "")
        newest = latest["issued_on"]
        placed = lanes(sorted(items, key=lambda i: (i["start"], i["prescription_id"], i["position"])))
        rows.append({"key": key, "name": latest["drug_name"], "code_system": system, "drug_code": code,
                     "members": sorted({i["drug_key"] for i in per_drug[key]}),
                     "lanes": 1 + max(i["lane"] for i in placed), "items": placed,
                     "gaps": [gap for gap in gaps(per_drug[key]) if gap["from"] <= end and gap["to"] >= start],
                     "_newest": newest})
    rows.sort(key=lambda row: row["name"])
    rows.sort(key=lambda row: row["_newest"], reverse=True)
    for row in rows:
        del row["_newest"]
    drawn = {i["prescription_id"] for items in shown.values() for i in items}
    causes = _causes(db, patient_id, drawn)
    near_from, near_to = _shift(start, -NEAR_VISIT_DAYS), _shift(end, NEAR_VISIT_DAYS)
    asked, inquiries_more = inquiries.communicated(db, patient_id, near_from, near_to,
                                                   [c["inquiry_id"] for c in causes if c["inquiry_id"]])
    prep, prep_more = _prep_changes(db, patient_id, start, end)
    earlier = [row["issued_on"] for row in headers if row["issued_on"] < start]
    voided = db.execute(
        f"SELECT COUNT(*) FROM pharmacy_prescriptions WHERE patient_id=? AND NOT ({prescriptions.EFFECTIVE}) "
        "AND issued_on BETWEEN ? AND ?", (patient_id, start, end)).fetchone()[0]
    payload = {"from": start, "to": end, "earlier_on": max(earlier) if earlier else None, "voided_count": voided,
               "has_history": bool(headers),
               "prescriptions": [courses[i] for i in sorted(courses, key=lambda i: (by_id[i]["issued_on"], i))],
               "rows": rows, "absences": _absences(db, patient_id, start, end),
               "visits": _visits(db, patient_id, near_from, near_to),
               "inquiries": asked, "inquiries_more": inquiries_more,
               "prep_changes": prep, "prep_more": prep_more, "causes": causes,
               "links": _links(links, present)}
    return {**payload, "today": today, "history_revision": _revision(payload)}


def _attach_changes(item, key, courses, partners, joined):
    current = courses[item["prescription_id"]]
    item["changes"] = None
    item["added"] = False
    item["compared_with"] = None
    # Whether the pharmacist confirmed the course's periods, apart from how each end was found (#452).
    item["confirmed"] = current.get("period_confirmed_at") is not None
    if item["temporary"]:
        item["comparison"] = "temporary"
        return
    partner = partners[item["prescription_id"]]
    item["comparison"] = _comparison_state(partner)
    if item["comparison"] != "ok":
        return
    previous = courses[partner[1]]
    item["compared_with"] = partner[1]
    def in_row(line):
        return joined.get(drug_key(line), drug_key(line)) == key

    old, new = _part(previous, in_row), _part(current, in_row)
    if not any(drug_key(line) == item["drug_key"] for line in old[0]):
        if item.get("switched_from") is None or len(old[0]) != 1 or len(new[0]) != 1:
            # The drug was not on the compared prescription and no dropped drug hands over to it.
            item["added"] = True
            item["changes"] = []
            return
        # A joined switch: name the drug change once and compare the rest as one drug.
        before, after = old[0][0], new[0][0]
        renamed = {**before, **{field: after.get(field) for field in ("drug_name", "code_system", "drug_code")}}
        found = changes(([renamed], old[1], old[2]), new)
        if found is None:
            item["comparison"] = "unreadable"
            return
        item["changes"] = [f"薬 {before['drug_name']} → {after['drug_name']}"] + found
        return
    found = changes(old, new)
    if found is None:
        item["comparison"] = "unreadable"
        return
    item["changes"] = found


def _absences(db, patient_id, start, end):
    return [{key: row[key] for key in ("absence_id", "kind", "started_on", "ended_on")}
            for row in homecare_absences.for_patient(db, patient_id)
            if row["started_on"] <= end and (row["ended_on"] or end) >= start]


def _visits(db, patient_id, start, end):
    """The visits that are not cancelled, by day, with their purposes (the first is the main one) as stored.

    Read here rather than through homecare_visits.for_dates, whose shape a meeting compares as it is."""
    return [{"visit_id": row["visit_id"], "visit_date": row["visit_date"], "kind": row["kind"],
             "status": row["status"], "version": row["version"], "purposes": json.loads(row["purposes"]),
             "purpose_note": row["purpose_note"]}
            for row in db.execute(
                "SELECT visit_id,visit_date,kind,status,version,purposes,purpose_note FROM visits "
                "WHERE patient_id=? AND status!='cancelled' AND visit_date BETWEEN ? AND ? ORDER BY visit_date,visit_id",
                (patient_id, start, end))
            if not homecare_visits.is_errand(row["kind"])]


def _prep_changes(db, patient_id, start, end):
    """Days the way of dispensing changed, with what and why, from pharmacy_prep (prescriptions and the patient's
    defaults alike); ``more`` when the newest events it returns may not reach back to the window's start."""
    events = pharmacy_prep.changes(db, patient_id, PREP_CHANGES)
    more = len(events) == PREP_CHANGES and min(e["date"] for e in events) >= start
    return [event for event in events if start <= event["date"] <= end], more


def _causes(db, patient_id, drawn):
    """The live causes joined to a prescription drawn in the window, the visit as it stands now."""
    out = []
    for cause in change_causes.live(db, patient_id):
        if cause["prescription_id"] not in drawn:
            continue
        purposes = cause.pop("visit_purposes")
        cause["kind"] = "visit" if cause["visit_id"] else "inquiry"
        cause["visit_purposes"] = json.loads(purposes) if purposes else []
        out.append(cause)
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
