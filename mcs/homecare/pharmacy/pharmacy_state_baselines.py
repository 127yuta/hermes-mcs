"""薬剤師が期間・条件・原資料を指定した「普段」。過去の値を現在の基準とはみなさない。"""
from collections import defaultdict

import homecare_absences
import homecare_records as records
from homecare_store import Conflict
import homecare_visits
import pharmacy_life
from snapshot_access import table_exists
from mcs_util import payload_hash
from pharmacy_state_comparisons import comparable, conditions, measured, moment, number

_PERIOD_ITEMS = {"nutrition", "excretion", "medication", "mobility", "assistance", "sleep", "pain"}


def periods(db, patient):
    """A hospital stay is an interval, not a discharge event inferred from its scheduled end."""
    result = [dict(kind="hospital", day=row["started_on"], through=row["ended_on"] or "9999-12-31",
                 id=row["absence_id"], version=row["version"]) for row in homecare_absences.for_patient(db, patient)
            if row["kind"] == "hospital"]
    if table_exists(db, "pharmacy_life_exceptions") and db.execute(
            "SELECT 1 FROM pharmacy_life_exceptions WHERE patient_id=? LIMIT 1", (patient,)).fetchone():
        result.extend(row for row in pharmacy_life.exceptions(db, patient)
                      if row["current"] and row["status"] != "cancelled")
    return result


def affected(row, event):
    if row["item"] not in _PERIOD_ITEMS:
        return False
    if event["kind"] in ("hospital", "discharge"):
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
            return "療養の条件が変わりました"
    return ""


def _eligible(row):
    scope = row["confirmation"] or {}
    return (comparable(row) and not row.get("disputed") and not row.get("recheck") and row["state"] != "conflicting" and scope.get("condition") not in ("", "不明")
            and (number(scope["value"]) is None or measured(row)))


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
    if len({conditions(r) for r in rows}) > 1 or len({(c["method"], c["informant"]) for c in checks}) > 1:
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
    if (start > moment(rows[0])[:10] or moment(rows[-1])[:10] > (end or homecare_visits.site_today())
            or boundary(rows[0], periods, start, end or homecare_visits.site_today())):
        raise records.InvalidFields(["starts_on"])
    scope = dict(starts_on=start, ends_on=end, count=len(rows), basis=_content(rows, decision),
                 observations=[dict(key=r["key"], version=r["version"]) for r in rows])
    return group["item"], [r["source"] for r in rows], scope


def groups(patient, items, events, periods, links):
    """Only visible rows enter the candidates. Never return the saved value of a changed source."""
    buckets = defaultdict(list)
    for row in items:
        if row["confirmation"]:
            buckets[_identity(row)].append(row)
    latest = {e["subject_key"]: e for e in events if e["kind"] == "baseline"}
    result = []
    today = homecare_visits.site_today()
    for identity, rows in buckets.items():
        key = payload_hash(["state-baseline", patient, sorted(links.items()), *identity])
        candidates = sorted((row for row in rows if _eligible(row)), key=lambda row: (moment(row), row["key"]))
        event = latest.get(key)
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
                if scope["ends_on"] and scope["ends_on"] < today:
                    reason = "基準にした期間が終了しました"
                if not reason:
                    active = event
        result.append(dict(key=key, version=event["version"] + 1 if event else 1, item=identity[0],
                           label=rows[0]["label"], target=identity[2], reason=reason, active=active,
                           unset=bool(candidates) and (not event or event["decision"] == "withdrawn"),
                           candidates=candidates, members=[r["key"] for r in rows]))
    return result
