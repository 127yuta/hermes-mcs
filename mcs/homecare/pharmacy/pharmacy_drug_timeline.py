"""薬ごとの年表（#1425）: 処方の行を薬ごとに並べ、服用期間・変更・処方の記録が無い期間・不在・訪問を返す。
訪問の目的、疑義照会・処方提案、調剤方法を変えた日と理由、薬剤師が結んだ変化のきっかけも同じ時間軸に返す。

期間は pharmacy_expected.line_period で求める。用法が読めない行は、見込み日には使える終了日が
入力されていても、年表では期間を不明とする。比較相手は処方の詳細と同じ規則
（同じ処方元・統合をたどる・臨時は比べない）で決める。決まった計算だけで行い、推論は使わない。
同じ行にまとめるのはコード体系とコードが同じ薬と、薬剤師が「同じ薬の続き」として結んだ薬だけ
（pharmacy_drug_links）。コードの無い古い行は名前ごとに別の行にし、銘柄の違う薬を推定でまとめない。"""
from collections import Counter
import datetime
import hashlib
import json

from homecare_records import calendar_date, get, require_actor
import homecare_absences
import homecare_outputs
from homecare_store import Conflict, transaction
import homecare_visits
import pharmacy_change_causes as change_causes
import pharmacy_dose_schedule as dose_schedule
import pharmacy_copy
import pharmacy_drug_links as drug_links
import pharmacy_expected
import pharmacy_inquiries as inquiries
import pharmacy_instruction_diff as instruction_diff
import pharmacy_prep
import pharmacy_prescriptions as prescriptions
import pharmacy_schedule_projection as schedule_projection

MAX_DAYS = 731
# Visits this many days around the window are returned too, so a change near its edge still lists its near visits;
# the screen draws only those inside the window.
NEAR_VISIT_DAYS = 14
DEFAULT_MONTHS = 6
PREP_CHANGES = 100
# Days and totals are read from the bar's length and the line itself; only how the drug is taken is marked.
# The comparison skips these fields; the lines it describes keep every value they record.
IGNORED = pharmacy_copy.COURSE_LENGTH_FIELDS


def _shift(day, days):
    """``day`` moved by ``days``, held to the calendar's ends so a window at 9999-12-31 still reads."""
    first = datetime.date.fromisoformat(day)
    try:
        return (first + datetime.timedelta(days=days)).isoformat()
    except OverflowError:
        return (datetime.date.max if days > 0 else datetime.date.min).isoformat()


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
    """Read the period columns in one query. A recorded end cannot repair an unreadable direction."""
    rows = []
    for row in db.execute(
            "SELECT l.prescription_id,l.position,l.rp_no,l.drug_name,l.code_system,l.drug_code,l.started_on,l.days,"
            "l.ended_on,l.line_kind,l.interval_days,l.direction,l.timings,l.usage,l.usage_read,l.per_day "
            "FROM pharmacy_prescription_lines l JOIN pharmacy_prescriptions p USING(prescription_id) "
            f"WHERE p.patient_id=? AND p.{prescriptions.EFFECTIVE} ORDER BY l.prescription_id,l.position",
            (patient_id,)):
        rows.append(pharmacy_expected.read_period_line(row))
    return rows


def _display_dose(value, *, narrowed):
    """An explicit single dose still describes one dose. Never apportion a count, daily amount or total."""
    if not narrowed:
        return value
    result = dict(value)
    if "per_day" in result:
        del result["per_day"]
        result["per_day_unknown"] = True
    if "quantity" in result and result["quantity"].get("meaning") != "single":
        del result["quantity"]
        result["quantity_unknown"] = True
    return result


def _line_schedule(inst, slots, *, shared):
    """Project a shared instruction onto the line without changing its source or renumbering steps."""
    timings = inst.get("timings") or []
    selected = [t for t in timings if t in slots] if slots else timings
    if timings and not selected:
        return None
    if selected != timings:
        inst = {**inst, "timings": selected}
    if inst.get("status") != "confirmed" or not isinstance(inst.get("value"), dict):
        return inst
    # With no timing on an instruction shared by several lines, there is no recorded
    # allocation of its daily amount, total or frequency to any one of those lines.
    narrowed = selected != timings or (shared and not timings)
    value = _display_dose(inst["value"], narrowed=narrowed)
    allowed = selected or slots
    if value.get("steps") and (allowed or narrowed):
        steps = []
        for step in value["steps"]:
            own = step.get("timings")
            if not own or not allowed:
                steps.append(_display_dose(step, narrowed=narrowed))
                continue
            kept = [t for t in own if t in allowed]
            if not kept:
                # Only the position belongs in this line's display, never another timing's dates or dose.
                steps.append({"not_applicable": True})
                continue
            steps.append({**_display_dose(step, narrowed=kept != own), "timings": kept})
        value = {**value, "steps": steps}
    return {**inst, "value": value}


def _display_bounds(line, original, value):
    """Intersect the instruction's own period with this line's applicable stages."""
    # Calendar days run from the original start, possibly supplied by a hidden step.
    # Neither the first visible step nor a longer sibling instruction can move that end.
    start, detail = pharmacy_expected._schedule_dates(line, original)
    if not start or not detail:
        return None
    end = detail["end"].isoformat()
    bounds = {"start": start, "end": end}
    if value["pattern"] != "titration":
        return bounds
    steps = [step for step in value.get("steps", ()) if not step.get("not_applicable")]
    if not steps:
        return None
    if all(step.get("starts_on") for step in steps):
        start = max(start, min(step["starts_on"] for step in steps))
    if all(step.get("ends_on") for step in steps):
        end = min(end, max(step["ends_on"] for step in steps))
    # Keep the parent limit even for inconsistent dates. A disjoint step has no days
    # inside it and must not fall back to the wider period of the entire line.
    return {"start": start, "end": end} if start <= end else bounds


def _schedule_display(schedules, *, bounded_line):
    """Keep the instruction's own dates, quantities and timing order. Never assign dates to undated steps."""
    entries = []
    for original, inst in schedules:
        entry = {key: inst[key] for key in ("status", "starts_on", "ends_on", "timings") if key in inst}
        val = inst.get("value")
        if inst.get("status") == "confirmed" and isinstance(val, dict):
            for key in ("pattern", "start_basis", "weekdays", "dates", "on_days", "off_days", "cycles", "phase",
                        "direction", "calendar_days", "dose_days", "quantity", "per_day", "steps",
                        "quantity_unknown", "per_day_unknown",
                        "condition", "max_times", "max_per_day", "min_interval_hours", "min_interval_minutes"):
                if key in val:
                    entry[key] = val[key]
            # A timing may have a shorter application window than its siblings. Keep derived
            # bounds apart from the dates entered on the instruction or on its individual steps.
            if (bounded_line and val["pattern"] not in ("daily", "specific_dates")
                    and (val["pattern"] == "titration" or not (inst.get("starts_on") and inst.get("ends_on")))):
                if bounds := _display_bounds(bounded_line, original, val):
                    entry["bounds"] = bounds
        entries.append(entry)
    return entries


def _daily_periods(line, schedules, slots):
    """Daily timings alongside a non-daily instruction keep their own bounds, never the whole line's union."""
    import pharmacy_directions

    periods = []
    uncovered = set(slots)
    for original, inst in schedules:
        if inst.get("status") != "confirmed":
            continue
        uncovered.difference_update(inst.get("timings") or slots)
        if inst["value"]["pattern"] == "daily":
            start, detail = pharmacy_expected._schedule_dates(line, original)
            if start and detail:
                dose = {key: inst["value"][key] for key in ("quantity", "per_day", "quantity_unknown", "per_day_unknown")
                        if key in inst["value"]}
                periods.append({"start": start, "end": detail["end"].isoformat(), "timings": inst.get("timings", []), **dose})
    # A line with an interval and an entered end has bounds but does not establish daily dosing.
    if uncovered and line.get("started_on") and not any(pharmacy_directions.spacing(line)):
        if ordinary := pharmacy_expected._line_end(line, line["started_on"]):
            periods.append({"start": line["started_on"], "end": ordinary["end"].isoformat(),
                            "timings": [slot for slot in slots if slot in uncovered]})
    return periods


def _display_start(item):
    """First applicable instruction on this line, solely for placing the issue-day mark."""
    starts = [period["start"] for period in item.get("daily_periods", ())]
    for entry in item.get("schedules", ()):
        if entry["status"] != "confirmed" or entry["pattern"] == "daily":
            continue
        if entry.get("steps") and all(step.get("not_applicable") for step in entry["steps"]):
            continue
        if entry.get("dates"):
            starts.append(min(entry["dates"]))
        else:
            starts.append(entry.get("bounds", {}).get("start") or entry.get("starts_on") or item["start"])
    return min(starts, default=item["start"])


def _item(line, header, target_counts):
    """One line placed on the time axis by the rule the expectation uses."""
    found, boundary = pharmacy_expected.course_bounds(line, header["issued_on"])
    item = {"prescription_id": header["prescription_id"], "position": line["position"],
            "drug_key": drug_key(line), "drug_name": line["drug_name"],
            "issued_on": header["issued_on"], "temporary": header["prescription_kind"] == "temporary",
            "line_kind": line["line_kind"] or "", "mark": found["mark"], "start": None, "end": None,
            "derivation": None, "reason": found.get("reason"), "start_substituted": False, "switched_from": None}
    if schedules := line.get("schedule_instructions"):
        timed = any(s.get("timings") or (isinstance(s.get("value"), dict) and s["value"].get("steps"))
                    for s in schedules)
        slots = pharmacy_expected.line_timings(line) if timed else []
        applicable = [(inst, projected) for inst in schedules
                      if (projected := _line_schedule(inst, slots, shared=target_counts[id(inst)] > 1)) is not None]
        if applicable:
            item["schedules"] = _schedule_display(applicable, bounded_line=line if found.get("non_daily") else None)
        if found.get("non_daily") and (daily := _daily_periods(line, applicable, slots)):
            item["daily_periods"] = daily
    if found["mark"] == "period":
        end = found["end"].isoformat()
        if end < found["start"]:
            # An end entered before the issue day standing in for a start: never draw a reversed bar.
            item.update(mark="unknown", reason="end_before_start", start=found["start"])
        else:
            item.update(start=found["start"], end=end, derivation=found["derivation"],
                        start_substituted=found.get("start_substituted", False))
            if found.get("non_daily") and item["start"] < (first := _display_start(item)) <= end:
                item["display_start"] = first
    else:
        uncertain = found.get("reason") in ("schedule_uncertain", "schedule_unconfirmed")
        start = found.get("start") or (None if uncertain else line["started_on"])
        item["start"] = start or header["issued_on"]
        if not start and uncertain:
            # The issue date anchors this mark on the axis. It is not a dosing date.
            item["start_unknown"] = True
            if found.get("recorded_end"):
                item["recorded_end"] = found["recorded_end"].isoformat()
            elif boundary:
                item["_calculated_end"] = boundary.isoformat()
    return item


def _unknown_end(item):
    """A limit for inclusion in a date range, never a date to draw a bar to."""
    return item.get("recorded_end") or item.get("_calculated_end")


def _shown_end(item):
    return item["end"] or item["start"]


def gaps(items):
    """Spans no bar of the row covers, between two bars only — never before the first, after the last, or
    after a line whose end cannot be computed (its supply may still run). Parallel courses count as one."""
    out = []
    covered = None
    estimated = False
    blocked = False
    uncertain_until = datetime.date.min
    for item in sorted((i for i in items if i["mark"] in ("period", "unknown")), key=lambda i: (i["start"], i["mark"])):
        if item["mark"] == "unknown":
            blocked = True
            # A shorter course from another prescriber cannot erase a later recorded end.
            # Nor can the end alone establish a course from which to start drawing a gap.
            if boundary := _unknown_end(item):
                uncertain_until = max(uncertain_until, datetime.date.fromisoformat(boundary))
            continue
        start = datetime.date.fromisoformat(item["start"])
        end = datetime.date.fromisoformat(item["end"])
        substituted = item["start_substituted"]
        if covered is not None and not blocked and covered >= uncertain_until and (start - covered).days > 1:
            first, last = covered + datetime.timedelta(days=1), start - datetime.timedelta(days=1)
            out.append({"from": first.isoformat(), "to": last.isoformat(), "days": (last - first).days + 1,
                        "estimated": estimated or substituted})
        blocked = False
        if covered is None or end > covered:
            covered, estimated = end, substituted
        elif end == covered:
            estimated = estimated or substituted
    return out


def _drawn(item, start, end):
    """The days a mark covers on screen: clamped to the window, and a future course sits on its issue day."""
    if item["start"] > end or (item.get("display_start", "") > end and start <= item["issued_on"] <= end):
        return item["issued_on"], item["issued_on"]
    first = max(item["start"], start)
    return first, max(_shown_end(item), first)


def lanes(items, start, end, visible_gaps):
    """Assign lanes by drawn date. The dashed gaps, in date order, occupy lane zero."""
    ends = [""]
    remaining = iter(visible_gaps)
    gap = next(remaining, None)
    for item in sorted(items, key=lambda i: (*_drawn(i, start, end), i["prescription_id"], i["position"])):
        first, last_day = _drawn(item, start, end)
        while gap and gap["to"] < first:
            gap = next(remaining, None)
        for lane, last in enumerate(ends):
            if lane == 0 and gap and gap["from"] <= last_day:
                continue
            if last < first:
                ends[lane] = last_day
                item["lane"] = lane
                break
        else:
            item["lane"] = len(ends)
            ends.append(last_day)
    return items


def _restore_previous_names(text, mark, before, previous):
    """A dropped previous group or mix names its drugs as they stood in ``previous``, not after a rename."""
    positions = mark["previous_positions"]
    sep = "＋" if mark["kind"] == "mix" else "・"
    renamed = sep.join(f"{pos}行目 {before[pos - 1]['drug_name']}" for pos in positions)
    original = sep.join(f"{pos}行目 {previous[pos - 1]['drug_name']}" for pos in positions)
    return text.replace(f"　{renamed}", f"　{original}", 1) if renamed != original else text


def _course_changes(previous, current, renames):
    """Keep changes without a current line on the prescription. Return ``(by_position, added)`` for the
    current lines, where ``added`` holds positions left unmatched as new lines (never ``changed`` or
    ``uncertain``). Compare whole prescriptions once so groups keep their original numbers and members.
    A joined switch compares as the same drug, with the switch named first. None means unreadable."""
    if previous.get("unreadable_targets") or current.get("unreadable_targets"):
        return None
    if any(line.get("unreadable_direction") for line in previous["lines"] + current["lines"]):
        return None
    before = []
    # Resolve legacy 221 slots against each edition's own product before applying a display-only switch.
    for line in pharmacy_copy.registered_lines(previous):
        after = renames.get(drug_key(line))
        before.append(line if after is None else
                      {**line, **{field: after.get(field) for field in ("drug_name", "code_system", "drug_code")}})
    compare_instructions = bool(previous.get("instructions") or current.get("instructions"))
    found = pharmacy_copy.compare_details(before, pharmacy_copy.registered_lines(current), previous_mixes=previous["mixes"],
                                          current_mixes=current["mixes"], previous_groups=previous["prep_groups"],
                                          current_groups=current["prep_groups"], ignored=IGNORED,
                                          include_line_pairs=compare_instructions)
    texts, marks = iter(found["differences"]), found["marks"]
    # Comparison marks use row numbers. The timeline links to the stored keys, which can have gaps.
    keys = {i: line["position"] for i, line in enumerate(current["lines"], 1)}
    by_position = {key: [] for key in keys.values()}
    for key, after in renames.items():
        old = next(line for line in previous["lines"] if drug_key(line) == key)
        after_key = drug_key(after)
        for line in current["lines"]:
            if drug_key(line) == after_key:
                by_position[line["position"]].append(f"薬 {old['drug_name']} → {line['drug_name']}")
    # compare_details writes a text per mark: current lines, missing lines, groups, then mixes.
    prior_keys = {drug_key(line) for line in before}
    added = set()
    for mark in marks["lines"]:
        text = next(texts)
        position = mark["position"]
        if mark["state"] == "added":
            added.add(keys[position])
        # A newly seen drug already has its own label. Keep additions of another usage and uncertain matches.
        if mark["state"] != "added" or drug_key(current["lines"][position - 1]) in prior_keys:
            by_position[keys[position]].append(text)
    for mark in marks["missing"]:
        text = next(texts)
        index = mark["position"] - 1
        if mark["state"] == "missing":
            name = previous["lines"][index]["drug_name"]
            detail = text.removeprefix(f"今回の処方に記載なし {before[index]['drug_name']}")
            text = f"{name}：今回の処方に記載なし{detail}"
        current["course_changes"].append(text)
    for mark in marks["groups"] + marks["mixes"]:
        text = next(texts)
        if not mark["positions"]:
            current["course_changes"].append(_restore_previous_names(text, mark, before, previous["lines"]))
        for position in mark["positions"]:
            by_position[keys[position]].append(text)
    if compare_instructions:
        # A manual join allows the bars to share a row, not the prescriptions to inherit each other's orders.
        pairs = {old: new for old, new in found["line_pairs"].items()
                 if drug_key(previous["lines"][old - 1]) not in renames}
        notices = list(instruction_diff.prior_timeline_changes(previous, current, pairs))
        if notices:
            current["instruction_changes"] = notices
        for notice in notices:
            if not notice["current_positions"]:
                current["course_changes"].append(notice["summary"])
            for position in notice["current_positions"]:
                by_position[keys[position]].append(notice["summary"])
    return by_position, added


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


def _day_points(courses, inst_by_rx, start, end):
    """窓内の服用予定を行ごとの日別時点へ射影して返す（#1817）。展開できない行は載せず、
    日付の一覧は従来どおり期間の包含だけで示す。射影は表示を変えず、点数の合計を処方全体と混ぜない。"""
    points = {}
    for course in courses.values():
        lines = course.get("lines") or []
        if not lines:
            continue
        try:
            plans = dose_schedule.expand_prescription_schedules(
                lines, instructions=inst_by_rx.get(course["prescription_id"]), groups=course.get("prep_groups"),
                medication_changes=course.get("medication_changes"))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        for line, plan in zip(lines, plans):
            position = line.get("position")
            if position is None or line.get("line_kind") != "regular":
                continue
            try:
                cut = schedule_projection.cut_window(schedule_projection.time_points(plan), start, end)
            except (ValueError, TypeError, KeyError):
                continue
            by_date = {}
            for point in cut["points"]:
                by_date.setdefault(point["date"], []).append([point["timing"], point["kind"]])
            # 時点のない射影は従来の包含表示と同じなので載せない。日別の根拠がある行だけを区別する。
            if by_date:
                points[(course["prescription_id"], position)] = by_date
    return points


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
    inst_by_rx = pharmacy_expected.instructions_by_prescription(db, patient_id)
    lines = [pharmacy_expected.scheduled_line(line, inst_by_rx.get(line["prescription_id"]))
             for line in _light_lines(db, patient_id)]
    # scheduled_line binds the original instruction objects. Count actual targets before
    # clipping to the window, including multiple drugs in a single RP.
    target_counts = Counter(id(inst) for line in lines for inst in line.get("schedule_instructions", ()))
    for line in lines:
        header = by_id[line["prescription_id"]]
        present.add(drug_key(line))
        key = joined.get(drug_key(line), drug_key(line))
        per_drug.setdefault(key, []).append(_item(line, header, target_counts))
    shown = {}
    for key, items in per_drug.items():
        # A course issued in the window belongs to it even when it starts after it (issued in December,
        # taken from January): its prescription is a column of the compare view and its row is listed.
        # A known limit keeps its own mark in range even when a newer course of the same drug
        # ended earlier. It cannot extend the mark into a bar or establish a start.
        inside = [i for i in items if start <= i["issued_on"] <= end
                  or (i["start"] <= end and (_unknown_end(i) or _shown_end(i)) >= start)]
        before = [i for i in items if _shown_end(i) < start]
        latest = max(before, key=lambda i: (i["start"], i["issued_on"]), default=None)
        if (latest is not None and latest["mark"] == "unknown" and latest not in inside
                and (not _unknown_end(latest) or _unknown_end(latest) >= start)):
            # The latest course may still be active. Its issue date can already have included it.
            inside.append(latest)
        # Two courses outside the window can bracket it. Only gaps() decides whether the interval is known.
        if inside or (before and any(i["mark"] == "period" and i["start"] > end for i in items)):
            shown[key] = inside
    drawn = {i["prescription_id"] for items in shown.values() for i in items}
    partners, pairs = pharmacy_prep.change_pairs(headers, start, end, also_compare=drawn)
    full_ids = drawn | {prior for key, (_, prior, _) in partners.items() if key in drawn and prior is not None}
    # The preparations use issue dates, even for an unreadable course with no lines to draw.
    # A bar carried into the window can in turn need an earlier comparison just for the timeline.
    prep_ids = {key for pair in pairs for key in pair}
    loaded = prescriptions.courses_by_id(db, full_ids | prep_ids, positions=True)
    prep = pharmacy_prep.changes_for_pairs(db, patient_id, pairs, {key: loaded[key] for key in prep_ids},
                                          PREP_CHANGES, start=start, end=end)
    courses = {key: course for key, course in loaded.items() if key in full_ids}
    for course in courses.values():
        course["course_changes"] = []
        for line in course["lines"]:
            if not pharmacy_copy.comparable(line):
                # Shown as the prescription detail shows it (用法を読み取れません), and never compared.
                line["unreadable_direction"] = True
    rows = []
    compared = {}
    for key, items in shown.items():
        for item in items:
            _attach_changes(item, courses, partners, joined, compared)
        visible_gaps = [gap for gap in gaps(per_drug[key]) if gap["from"] <= end and gap["to"] >= start]
        for item in items:
            item.pop("_calculated_end", None)
        # Use the newest spelling drawn. For a gap alone use the course that ran up to the gap,
        # without including either outside prescription in the comparison or drawing an extra bar.
        labels = items
        if not items:
            if not visible_gaps:
                continue
            previous_end = _shift(visible_gaps[0]["from"], -1)
            labels = [i for i in per_drug[key] if i["end"] == previous_end]
        latest = max(labels, key=lambda i: (i["issued_on"], i["prescription_id"], i["position"]))
        kind, _sep, rest = latest["drug_key"].partition(":")
        system, code = rest.split(":", 1) if kind == "code" else ("", "")
        newest = latest["issued_on"]
        placed = lanes(sorted(items, key=lambda i: (i["start"], i["prescription_id"], i["position"])),
                       start, end, visible_gaps)
        rows.append({"key": key, "name": latest["drug_name"], "code_system": system, "drug_code": code,
                     "members": sorted({i["drug_key"] for i in per_drug[key]}),
                     "lanes": 1 + max((i["lane"] for i in placed), default=0), "items": placed,
                     "gaps": visible_gaps,
                     "_newest": newest})
    rows.sort(key=lambda row: row["name"])
    rows.sort(key=lambda row: row["_newest"], reverse=True)
    for row in rows:
        del row["_newest"]
    day_points = _day_points(courses, inst_by_rx, start, end)
    for row in rows:
        for item in row["items"]:
            found = day_points.get((item["prescription_id"], item["position"]))
            if found:
                # 表示中の期間の外へ射影しない。別の処方で止めた薬は表示の終わりで切れ、
                # 中止後の日を服用の予定にしない。
                if item.get("start") and item.get("end"):
                    found = {day: points for day, points in found.items() if item["start"] <= day <= item["end"]}
                if found:
                    item["day_points"] = found
    causes = _causes(db, patient_id, drawn)
    # Visits and inquiries near every listed change, by the day its prescription was issued: a course issued
    # in May and changed there is read with May's visits even in a window from July.
    joined_to = {cause["prescription_id"] for cause in causes}
    changed = [i["issued_on"] for row in rows for i in row["items"]
               if i["changes"] or i["added"] or i["switched_from"] or i["prescription_id"] in joined_to]
    changed.extend(course["issued_on"] for course in courses.values() if course["course_changes"])
    near_from, near_to = _shift(min([start, *changed]), -NEAR_VISIT_DAYS), _shift(end, NEAR_VISIT_DAYS)
    asked, inquiries_through = inquiries.communicated(db, patient_id, near_from, near_to,
                                                   [c["inquiry_id"] for c in causes if c["inquiry_id"]])
    earlier = [row["issued_on"] for row in headers if row["issued_on"] < start]
    voided = db.execute(
        f"SELECT COUNT(*) FROM pharmacy_prescriptions WHERE patient_id=? AND NOT ({prescriptions.EFFECTIVE}) "
        "AND issued_on BETWEEN ? AND ?", (patient_id, start, end)).fetchone()[0]
    payload = {"from": start, "to": end, "earlier_on": max(earlier) if earlier else None, "voided_count": voided,
               "has_history": bool(headers),
               "prescriptions": [courses[i] for i in sorted(courses, key=lambda i: (by_id[i]["issued_on"], i))],
               "rows": rows, "absences": _absences(db, patient_id, start, end),
               "visits": _visits(db, patient_id, near_from, near_to),
               "inquiries": asked, "inquiries_through": inquiries_through,
               "prep_changes": prep["items"], "prep_state": "more" if prep["more"] else "ok",
               "prep_unreadable": prep["unreadable"], "causes": causes,
               "links": _links(links, present)}
    return {**payload, "today": today, "history_revision": _revision(payload)}


def near_inquiries(db, patient_id, day):
    """The inquiries communicated within NEAR_VISIT_DAYS of ``day``, for a change whose candidates the timeline's
    own read could not reach (more than inquiries.TIMELINE_LIMIT in its window)."""
    get(db, "patient", patient_id)
    if not calendar_date(day):
        raise ValueError("bad_request")
    entries, through = inquiries.communicated(db, patient_id, _shift(day, -NEAR_VISIT_DAYS), _shift(day, NEAR_VISIT_DAYS))
    return {"day": day, "inquiries": entries, "inquiries_through": through}


def _attach_changes(item, courses, partners, joined, compared):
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
    pair = (previous["prescription_id"], current["prescription_id"])
    if pair not in compared:
        # Each pair of prescriptions is compared once, however many rows and lines read from it.
        renames = _renames(previous, current, joined)
        compared[pair] = renames, _course_changes(previous, current, renames)
    renames, found = compared[pair]
    # A switch is read from the same pair the comparison reads, so the detail and its texts name one drug.
    for gone, line in renames.items():
        if drug_key(line) == item["drug_key"]:
            old = next(old for old in previous["lines"] if drug_key(old) == gone)
            item["switched_from"] = {"key": gone, "name": old["drug_name"]}
    if found is None:
        item["comparison"] = "unreadable"
        return
    by_position, added = found
    item["added"] = (item["switched_from"] is None and item["position"] in added
                     and not any(drug_key(line) == item["drug_key"] for line in previous["lines"]))
    item["changes"] = by_position[item["position"]]


def _renames(previous, current, joined):
    """Per joined row, the one drug ``previous`` had and ``current`` dropped, and the line of the one drug
    ``current`` brought instead: ``{dropped key: line}``. A row where either side is not exactly one drug (two
    dropped, or a drug added beside the one that stayed) switches nothing; those read as stopped and started."""
    def by_row(course):
        rows = {}
        for line in course["lines"]:
            rows.setdefault(joined.get(drug_key(line), drug_key(line)), {}).setdefault(drug_key(line), line)
        return rows

    old, new = by_row(previous), by_row(current)
    out = {}
    for row, lines in new.items():
        gone = set(old.get(row, {})) - set(lines)
        came = set(lines) - set(old.get(row, {}))
        if len(gone) == 1 and len(came) == 1:
            out[gone.pop()] = lines[came.pop()]
    return out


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
