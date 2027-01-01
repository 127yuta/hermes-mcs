"""選んだ日の生活と処方。発行日を服用開始日、食事を時刻に置き換えない。"""
import homecare_links
import homecare_records as records
from homecare_store import Conflict
import homecare_visits
from mcs_util import payload_hash
import pharmacy_directions
from pharmacy_drug_links import drug_key
import pharmacy_expected as expected
import pharmacy_home_observations as home
import pharmacy_life
import pharmacy_outcomes
import pharmacy_prescriptions as prescriptions

_SCENES = {"morning": "breakfast", "noon": "lunch", "evening": "dinner", "bedtime": "bedtime", "waking": "waking"}


def _slots(line):
    """Keep the timings that determine coverage even when the line needs manual confirmation."""
    direction = line.get("direction") or {}
    if line.get("unreadable_direction"):
        return [], "用法を読み取れません"
    if line["line_kind"] == "prn":
        return ["prn"], ""
    slots = expected.line_timings(line)
    if line["line_kind"] != "regular" or direction and direction["form"] != "1":
        return slots, "定時の内服以外"
    if any(pharmacy_directions.spacing(line)):
        return slots, "隔日・間隔指定"
    if (line.get("dosage") or {}).get("portions"):
        return slots, "不均等量"
    return slots, ""


def _covers(day, start, end):
    return (not start or start <= day) and (not end or day <= end)


def _applies_on(line, item, day):
    start, end = item.get("starts_on"), item.get("ends_on")
    if item["status"] != "confirmed":
        # Bound a pending check without presenting the line's dates as confirmed instructions.
        start, end = start or line["started_on"], end or line["ended_on"]
    return _covers(day, start, end)


def _courses(line, slots, day):
    """Select instructions for the day before combining periods, separately for each affected timing."""
    if not line.get("schedule_instructions"):
        yield slots, line
        return
    schedules = [item for item in line["schedule_instructions"] if item["status"] not in ("none", "not_applicable")]
    if line["line_kind"] == "prn":
        # A prescription-wide morning course does not set a PRN's dates.
        schedules = [item for item in schedules if not item.get("timings")
                     or item.get("value", {}).get("pattern") == "prn_conditional"]
    split = slots and line["line_kind"] != "prn" and any(item.get("timings") for item in schedules)
    groups = [[slot] for slot in slots] if split else [slots]
    for timings in groups:
        matched = schedules
        if split:
            matched = [item for item in schedules if not item.get("timings") or timings[0] in item["timings"]]
        # A gap between instructions for this timing must not fall back to the ordinary course.
        selected = [item for item in matched if _applies_on(line, item, day)]
        if matched and not selected:
            continue
        course = dict(line, schedule_instructions=selected)
        if split:
            # The full daily count was checked in _slots. Only this copy describes one timing.
            course.update(timings=timings, per_day=1)
        yield timings, course


def _prn_period(line, day):
    """All confirmed conditions covering this day share the same PRN event key."""
    schedules = line.get("schedule_instructions")
    if not schedules:
        return line["started_on"], line["ended_on"], ""
    periods = []
    for item in schedules:
        if item["status"] != "confirmed" or not item.get("value", {}).get("pattern"):
            return None, None, "対象期間未確認"
        try:
            start, detail = expected._schedule_dates(line, item)
        except (ValueError, OverflowError):
            return None, None, "対象期間未確認"
        end = detail["end"].isoformat() if detail else None
        if _covers(day, start, end):
            periods.append((start, end))
    if not periods:
        return None
    # Only periods containing this same day can form one continuous range.
    starts, ends = zip(*periods, strict=True)
    return min(starts) if all(starts) else None, max(ends) if all(ends) else None, ""


def _daily_period(line, issued_on, day):
    """Neither the issue date nor an end calculated from it establishes a dosing day."""
    if line["line_kind"] == "prn":
        return _prn_period(line, day)
    period = expected.line_period(line, issued_on)
    if period["mark"] == "period" and not period.get("start_substituted"):
        return period["start"], period["end"].isoformat(), "服用時点未確認" if period.get("non_daily") else ""
    start, end = line["started_on"], line["ended_on"]
    if period.get("reason") in ("schedule_uncertain", "schedule_unconfirmed"):
        start = period.get("start")
        if boundary := period.get("recorded_end"):
            end = boundary.isoformat()
    if start or period.get("reason") == "schedule_unconfirmed" or period.get("mixed_schedule_first_end"):
        return start, end, "対象期間未確認"
    return start, end, "開始日不明"


def _day_slots(line, issued_on, day, *, unreadable_targets=False):
    slots, reason = _slots(line)
    unknown = set()
    for timings, course in _courses(line, slots, day):
        period = _daily_period(course, issued_on, day)
        if period is None:
            continue
        start, end, problem = period
        if not _covers(day, start, end):
            continue
        if unreadable_targets:
            yield "unknown", "指示の対象の薬を特定できません", None, None
            return
        if timings and not reason and not problem:
            for slot in timings:
                yield slot, "頓用" if slot == "prn" else "", start, end
        else:
            unknown.add((reason or problem or "服用時点未確認", start, end))
    # An unresolved line has one event key. Different bounds cannot stand in for each other.
    if len(unknown) == 1:
        yield "unknown", *unknown.pop()
    elif unknown:
        yield "unknown", reason or "対象期間未確認", None, None


def _order_rows(courses, day):
    """読み出した有効処方を選択日の行へ投影する。DB参照や生活記録の結合は行わない。"""
    for rx in courses.values():
        for number, original in enumerate(rx["lines"], 1):
            line = expected.scheduled_line(original, rx.get("instructions"), position=number)
            for slot, reason, start, end in _day_slots(line, rx["issued_on"], day,
                                                      unreadable_targets=rx.get("unreadable_targets")):
                yield dict(prescription_id=rx["prescription_id"], prescription_version=rx["version"],
                           position=line["position"], issued_on=rx["issued_on"], institution=rx["institution"],
                           day=day, timing=slot, scene=_SCENES.get(slot, slot), reason=reason, start=start, end=end,
                           drug_key=drug_key(line), **{k: line[k] for k in (
                               "drug_name", "drug_code", "code_system", "usage", "dose", "dosage", "direction")})


def _orders(db, patient, day):
    ids = [r[0] for r in db.execute(f"""SELECT prescription_id FROM pharmacy_prescriptions
        WHERE patient_id=? AND {prescriptions.EFFECTIVE} AND issued_on<=?""", (patient, day))]
    yield from _order_rows(prescriptions.courses_by_id(db, ids, positions=True), day)


def compare(db, patient, day, ctx):
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    records.get(db, "patient", patient)
    schedule = pharmacy_life.schedule(db, patient, day, ctx=ctx)
    rules = schedule["items"]
    for rule in rules:
        if rule["time_band"] in ("irregular", "unknown") or rule["conflict"] or rule["stale"]:
            rule["unconfirmed"] = True
        if rule["unconfirmed"]:
            rule.update(supporter="", supporter_id=None, at_time="")
    items = list(_orders(db, patient, day))
    for row in items:
        matches = [r for r in rules if r["scene"] == row["scene"]]
        if len({r["place"] for r in matches}) > 1:
            row["reason"] = "同じ場面に複数の場所があります。服薬する場所と担当を確認してください。"
            matches = []
        row.update(rules=matches, unconfirmed=not matches or any(r["unconfirmed"] for r in matches))
    result = dict(patient_id=patient, day=day, items=items, rules=rules, exceptions=schedule["exceptions"])
    _attach(db, result)
    return result


def read(db, params, ctx):
    return compare(db, records.record_id(params.get("patient")), params.get("day", homecare_visits.site_today()), ctx)


_TARGET = ("prescription_id", "prescription_version", "position")
_LINKS = ("rule_id", "rule_version", "outcome_id", "outcome_version")


def _key(row):
    return tuple(row[k] for k in _TARGET) + (row["timing"],)


def _matches(use, item):
    return (not use["stale"] and item["prescription_id"] == use["prescription_id"] and item["position"] == use["position"]
            and use["kind"] == "use" and use["source_kind"] == "direct" and use["result"] == "used"
            and not use["use_id"] and use["precision"] in ("day", "minute") and use["day"] == item["day"])


def _valid(event, item, uses):
    if not item or event["timing"] == "unknown":
        return False
    if event["rule_id"] is not None and not any(
            r["rule_id"] == event["rule_id"] and r["version"] == event["rule_version"]
            and r["role"] == event["kind"] and not r["unconfirmed"] for r in item["rules"]):
        return False
    if event["kind"] == "use":
        use = uses.get(event["outcome_id"])
        return use and use["version"] == event["outcome_version"] and _matches(use, item)
    return True


def _attach(db, result):
    patient, day = result["patient_id"], result["day"]
    rows = {_key(r): r for r in result["items"]}
    for r in rows.values():
        r.update(observations=[], events=[], uses=[], reports=[])
    unmatched = []
    observations = home.history(db, patient, start=day, end=day)
    for observation in observations:
        found = set()
        for target in observation["targets"]:
            key = _key(dict(target, timing=observation["timing"]))
            if key in rows and not observation["stale"] and observation["timing"] != "unknown" and key not in found:
                rows[key]["observations"].append(observation)
                found.add(key)
        if not found or len(found) < len(observation["targets"]):
            unmatched.append(dict(kind="observation", record=observation))
    history = pharmacy_outcomes.live_history(db, patient, day, day, by_use=True, include_stale=True, snapshot=result)
    uses = {u["outcome_id"]: u for u in history if u["kind"] == "use" and not u["stale"]}
    events = [dict(e) for e in db.execute("""SELECT e.*,s.name AS actor_name,n.event_id AS replaced_by
        FROM pharmacy_life_events e JOIN staff s ON e.actor_staff_id=s.staff_id
        LEFT JOIN pharmacy_life_events n ON n.supersedes=e.event_id
        WHERE e.patient_id=? AND e.day=?
        ORDER BY e.event_id DESC""", (patient, day))]
    matched = {}
    result["event_history"] = []
    for event in events:
        if event["cancelled"] or event["replaced_by"]:
            result["event_history"].append(event)
            continue
        item = rows.get(_key(event))
        if not _valid(event, item, uses):
            unmatched.append(dict(kind="event", record=event))
            continue
        item["events"].append(event)
        if event["kind"] == "use":
            matched[event["outcome_id"]] = item
    # PRN is already a distinct type on the selected line. Never map a clock to a regular meal.
    prn = {(r["prescription_id"], r["position"]): r for r in rows.values() if r["timing"] == "prn"}
    for ident, use in uses.items():
        item = prn.get((use["prescription_id"], use["position"]))
        if item and _matches(use, item):
            matched[ident] = item
    for record in history:
        if record["outcome_id"] in matched:
            matched[record["outcome_id"]]["uses"].append(record)
        elif record["use_valid"] and record["use_id"] in matched:
            matched[record["use_id"]]["reports"].append(record)
        else:
            unmatched.append(dict(kind="outcome", record=record))
    for item in rows.values():
        item["needs_check"] = (item["unconfirmed"] or not item["uses"] or not item["observations"]
                               or any(not o["witnessed"] for o in item["observations"]))
    result.update(unmatched=unmatched, revision=payload_hash([
        patient, day, list(rows), [(r["rule_id"], r["version"], r["unconfirmed"]) for r in result["rules"]],
        [c["exception_id"] for c in result["exceptions"]], [e["event_id"] for e in events],
        [o["observation_id"] for o in observations], [(r["outcome_id"], r["stale"]) for r in history]]))


def _store(db, patient, body, ctx, op):
    values = body["values"]
    bad = records.unknown_fields(values, ("patient_id", *_TARGET, "timing", "day", "kind", *_LINKS, "source", "cancelled"))
    source = records.text_field(values, bad, "source", 200, required=True)
    if (values.get("kind") not in ("prepare", "carry", "assist", "use") or type(values.get("cancelled")) is not bool
            or values.get("timing") not in (*_SCENES, "prn") or not records.calendar_date(values.get("day"))
            or values["day"] > homecare_visits.site_today() or bad):
        raise records.InvalidFields(bad or ["values"])
    data = {k: records.record_id(values.get(k)) for k in _TARGET}
    for key in _LINKS:
        data[key] = records.record_id(values[key]) if values.get(key) is not None else None
    data.update(source=source, **{k: values[k] for k in ("kind", "timing", "day", "cancelled")})
    if (any((data[a] is None) != (data[b] is None) for a, b in (("rule_id", "rule_version"), ("outcome_id", "outcome_version")))
            or (data["kind"] == "use") != (data["outcome_id"] is not None)
            or data["kind"] == "use" and data["timing"] == "prn"):
        raise records.InvalidFields(["values"])
    result = compare(db, patient, data["day"], ctx)
    if result["revision"] != body.get("revision"):
        raise Conflict("version_conflict")
    item = next((r for r in result["items"] if _key(r) == _key(data)), None)
    previous = body.get("supersedes")
    if previous is not None:
        previous = records.record_id(previous)
    events = item["events"] if item else []
    old = next((e for e in events if e["event_id"] == previous), None)
    detached = previous is not None and old is None
    if detached:
        old = next((u["record"] for u in result["unmatched"]
                    if u["kind"] == "event" and u["record"]["event_id"] == previous), None)
    if previous is not None and (not old or _key(old) != _key(data) or old["kind"] != data["kind"]):
        raise Conflict("version_conflict")
    version = old["version"] if old else 0
    records.require_same_version({"version": version}, body.get("expected_version"))
    if data["cancelled"] or detached:
        # An obsolete target is retained for provenance only. Never rebind it to a new prescription or use.
        if not old or any(old[k] != data[k] for k in _LINKS):
            raise Conflict("version_conflict")
    else:
        available = {u["record"]["outcome_id"]: u["record"] for u in result["unmatched"] if u["kind"] == "outcome"}
        if old and old["kind"] == "use":
            available.update({u["outcome_id"]: u for u in item["uses"] if u["outcome_id"] == old["outcome_id"]})
        if not _valid(data, item, available):
            raise Conflict("version_conflict")
    return pharmacy_life._append(db, "pharmacy_life_events", "event_id", patient, data, previous, version, ctx.actor, op)


def write(db, body, op, ctx):
    return pharmacy_life.write_once(db, body, op, ctx, _store)
