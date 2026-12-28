"""薬剤師が期間・条件・原資料を指定した「普段」。過去の値を現在の基準とはみなさない。"""
from collections import defaultdict

import homecare_absences
import homecare_records as records
from homecare_store import Conflict
import homecare_visits
import pharmacy_life
from mcs_util import payload_hash
from pharmacy_state_comparisons import comparable, conditions, measured, moment, number

_PERIOD_ITEMS = {"nutrition", "excretion", "medication", "mobility", "assistance", "sleep", "pain"}


def periods(db, patient):
    """A hospital stay is an interval, not a discharge event inferred from its scheduled end."""
    result = [dict(kind="hospital", day=row["started_on"], through=row["ended_on"] or "9999-12-31",
                 id=row["absence_id"], version=row["version"]) for row in homecare_absences.for_patient(db, patient)
            if row["kind"] == "hospital"]
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                       "AND name IN ('pharmacy_discharge_entries','pharmacy_life_exceptions')")}
    if "pharmacy_discharge_entries" in tables:
        for row in db.execute("""
                SELECT coalesce(e.original_id,e.entry_id) AS transition_id,e.version,
                       json_extract(e.details,'$.discharged_on') AS discharged,
                       json_extract(e.details,'$.readmitted_on') AS readmitted
                FROM pharmacy_discharge_entries e WHERE e.patient_id=? AND e.transition_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM pharmacy_discharge_entries n WHERE n.previous_id=e.entry_id)
                  AND coalesce(json_extract(e.details,'$.cancelled_on'),'')=''""", (patient,)):
            for field, kind in (("discharged", "discharge"), ("readmitted", "readmission")):
                if row[field]:
                    result.append(dict(kind=kind, day=row[field], transition_id=row["transition_id"],
                                       version=row["version"], current=True, status="confirmed", stale=False))
    if "pharmacy_life_exceptions" in tables and db.execute(
            "SELECT 1 FROM pharmacy_life_exceptions WHERE patient_id=? LIMIT 1", (patient,)).fetchone():
        result.extend(row for row in pharmacy_life.exceptions(db, patient)
                      if row["current"] and row["status"] != "cancelled")
    return result


def affected(row, event):
    if row["item"] not in _PERIOD_ITEMS:
        return False
    if event["kind"] in ("hospital", "discharge", "readmission"):
        return True
    scope = row.get("confirmation") or {}
    if event["kind"] == "move":
        return bool(scope.get("place")) and row["item"] in ("nutrition", "medication", "mobility", "assistance", "sleep")
    return (event["kind"] == "change" and event["role"] not in ("none", "unknown") and
            scope.get("role") == event["role"] and scope.get("scene") == event["scene"]
            and scope.get("place") == event.get("place", scope.get("place")))


def boundary(row, periods, start, end):
    for event in periods:
        if not affected(row, event):
            continue
        if event["kind"] == "hospital" and start <= event["through"] and event["day"] <= end:
            return "入院期間と重なります"
        if event.get("status") == "planned" or event.get("stale"):
            continue
        if start < event["day"] <= end:
            return {"discharge": "退院後のため基準を再確認してください",
                    "readmission": "再入院後のため基準を再確認してください"}.get(event["kind"], "療養の条件が変わりました")
    return ""


def needs_check(row):
    """Apply the same unresolved-evidence rule to the basis and the observation compared against it."""
    return any(row.get(flag) for flag in ("disputed", "recheck", "counterpart_cancelled", "counterpart_missing"))


def _eligible(row):
    scope = row["confirmation"] or {}
    return (comparable(row) and not needs_check(row) and row["state"] != "conflicting"
            and scope.get("condition") not in ("", "不明") and (number(scope["value"]) is None or measured(row)))


def _identity(row):
    # One basis per patient, item and target. Different scene/portion/scale is never silently compared.
    return row["item"], row["subject"], row["confirmation"]["target"]


def _content(rows, decision):
    checks = [row["confirmation"] for row in rows]
    if decision == "reported" and (len(rows) != 1 or checks[0]["method"] != "self"):
        raise records.InvalidFields(["decision"])
    if decision == "selected":
        occurrences = {(r["source"]["kind"], r["source"]["row_key"], r["source"]["source_id"]) for r in rows}
        moments = set(map(moment, rows))
        if (len(rows) < 2 or len(occurrences) != len(rows) or len(moments) != len(rows)
                or any(len(stamp) > 10 and stamp[:10] in moments for stamp in moments)):
            raise records.InvalidFields(["observations"])
    scopes = {(c["method"], c["informant"], c["starts_on"], c["ends_on"]) for c in checks}
    if len({conditions(r) for r in rows}) > 1 or len(scopes) > 1:
        raise records.InvalidFields(["condition"])
    if all(measured(row) for row in rows):
        values = sorted((c["value"] for c in checks), key=number)
        return {"low": values[0], "high": values[-1], "unit": checks[0]["unit"]}
    if len({c["value"] for c in checks}) != 1:
        raise records.InvalidFields(["value"])
    return {"text": checks[0]["value"]}


def _selected(candidates, references):
    if (not isinstance(references, list) or not references or
            any(not isinstance(ref, dict) or set(ref) != {"key", "version"} or
                not isinstance(ref["key"], str) or type(ref["version"]) is not int for ref in references)):
        raise records.InvalidFields(["observations"])
    index = {r["key"]: r for r in candidates}
    rows = []
    for ref in references:
        row = index.get(ref["key"])
        if not row or row["version"] != ref["version"] or not _eligible(row):
            raise Conflict("version_conflict")
        rows.append(row)
    return sorted(rows, key=lambda row: (moment(row), row["key"]))


def within_period(rows, start, end):
    """A continuous observation must fit in full, even if the reviewer left the period blank."""
    end = end or homecare_visits.site_today()
    for row in rows:
        day = moment(row)[:10]
        check = row["confirmation"]
        if not all(start <= stamp <= end for stamp in (
                day, row.get("observed_from") or day, check["starts_on"] or day, check["ends_on"] or day)):
            return False
    return True


def choose(group, values, decision, periods):
    if decision == "withdrawn":
        if values or not group["active"]:
            raise Conflict("version_conflict")
        return group["item"], group["active"]["sources"], group["active"]["scope"]
    if decision not in ("reported", "selected") or set(values) != {"starts_on", "ends_on", "observations"}:
        raise records.InvalidFields(["decision"])
    start, end = values["starts_on"], values["ends_on"]
    if not records.calendar_date(start) or end != "" and (not records.calendar_date(end) or end < start):
        raise records.InvalidFields(["starts_on"])
    rows = _selected(group["candidates"], values["observations"])
    until = end or homecare_visits.site_today()
    if not within_period(rows, start, until) or boundary(rows[0], periods, start, until):
        raise records.InvalidFields(["starts_on"])
    scope = dict(starts_on=start, ends_on=end, count=len(rows), basis=_content(rows, decision),
                 observations=[dict(key=r["key"], version=r["version"]) for r in rows])
    return group["item"], [r["source"] for r in rows], scope


def _visible_streams(visible, events):
    """Older keys included all rooms. Reuse a stream only through visible, originally selected evidence."""
    latest = {}
    for event in events:
        if event["kind"] != "baseline":
            continue
        saved = [visible.get(ref["key"]) for ref in event["scope"]["observations"]]
        if not saved or not all(saved) or [row["source"] for row in saved] != event["sources"]:
            continue
        identity = _identity(saved[0])
        if all(_identity(row) == identity for row in saved):
            latest.setdefault(identity, event)  # newest first, including withdrawals
    return latest


def groups(patient, items, events, periods, links):
    """Only visible rows enter the candidates. Never return the saved value of a changed source."""
    visible = {row["key"]: row for row in items if row["confirmation"]
               and row["source"]["link"] == links.get(row["source"]["row_key"], 0)}
    buckets = defaultdict(list)
    for row in visible.values():
        buckets[_identity(row)].append(row)
    latest = _visible_streams(visible, events)
    used = {event["subject_key"] for event in events if event["kind"] == "baseline"}
    result = []
    today = homecare_visits.site_today()
    for identity, rows in buckets.items():
        event = latest.get(identity)
        if event:
            key = event["subject_key"]
        else:
            # A later selection in a wider scope may have moved the old stream to different evidence.
            # Do not expose its version or append to it. Each row key already pins that room's link.
            key = payload_hash(["state-baseline", patient, *identity, sorted(row["key"] for row in rows)])
            while key in used:
                key = payload_hash(["state-baseline", key])
        candidates = sorted((row for row in rows if _eligible(row)), key=lambda row: (moment(row), row["key"]))
        active = None
        reason = "普段の基準は未設定" if candidates else "比較条件が不足しています"
        if event and event["decision"] != "withdrawn":
            try:
                sources = _selected(candidates, event["scope"]["observations"])
            except Conflict:
                reason = "基準の根拠を再確認してください"
            else:
                scope = event["scope"]
                reason = boundary(sources[0], periods, scope["starts_on"], today)
                if not within_period(sources, scope["starts_on"], scope["ends_on"] or today):
                    reason = "観察が療養期間をまたいでいます。基準を再確認してください"
                if scope["ends_on"] and scope["ends_on"] < today:
                    reason = "基準にした期間が終了しました"
                if not reason:
                    active = event
        result.append(dict(key=key, version=event["version"] + 1 if event else 1, item=identity[0],
                           label=rows[0]["label"], target=identity[2], reason=reason, active=active,
                           unset=bool(candidates) and (not event or event["decision"] == "withdrawn"),
                           candidates=candidates, members=[r["key"] for r in rows]))
    return result
