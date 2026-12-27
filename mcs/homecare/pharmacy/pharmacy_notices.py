"""薬局のお知らせ: 次の処方の未着・訪問前の薬切れ・処方のあとの訪問の未作成を、台帳から読むたびに計算する（#627）。

規則は設定で有効にしたものだけを計算する。日付は見込みで、記録が見つからないことを、届いていない・
対応がなかったとは書かない。施設の入居者は対象外とし、人数だけを返す。"""
from __future__ import annotations

import datetime

from homecare_facilities import resident_rows
import homecare_settings
from homecare_visits import CARE_VISITS
from mcs_util import search_fold
import pharmacy_expected as expected
from pharmacy_prescriptions import EFFECTIVE
import pharmacy_settings
import pharmacy_sources

OVERDUE, RUNOUT, NO_VISIT = "pharmacy.rx_overdue", "pharmacy.runout_before_visit", "pharmacy.rx_without_visit"
SWITCHES = {OVERDUE: "pharmacy.notices.rx_overdue", RUNOUT: "pharmacy.notices.runout_before_visit",
            NO_VISIT: "pharmacy.notices.rx_without_visit"}
GRACE = "pharmacy.notices.rx_grace_days"
# Past the grace by more than this, the records stopped: it is no longer news that one prescription is late.
STOPPED_AFTER_DAYS = 14
_DERIVED = {"entered_end": "入力された服用終了日から計算", "started_days": "服用開始日と日数から計算",
            "issue_day_substituted": "服用開始日の記録がなく、交付日から計算"}
# The pharmacy's own visits and deliveries, and the shared kinds; another occupation's visit brings no medicine.
_VISITS = f"{CARE_VISITS} WHERE (kind GLOB 'pharmacy.*' OR kind GLOB 'core.*')"


def _setting(db, key):
    value = homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, key)
    if value is None:  # an unreadable stored value: the caller reports the notices as unavailable, never as zero
        raise RuntimeError("unreadable pharmacy notice setting")
    return value


def _enabled(db):
    return {rule for rule, key in SWITCHES.items() if _setting(db, key)}


def switched_off(db):
    """The rules that are off now. Unlike a condition that ended, their notices disappear without any change."""
    return SWITCHES.keys() - _enabled(db)


def _day(value):
    day = datetime.date.fromisoformat(value)
    return f"{day.month}月{day.day}日"


def _origin(corrected, adjusted, derivation):
    """How a forecast date was counted, said next to the date."""
    if corrected:
        return "薬剤師が直した日"
    return "これまでの間隔で補正した日" if adjusted else _DERIVED[derivation]


def _patients(db, today):
    """Active patients outside facilities, and the active residents left out of these rules."""
    active = {row["patient_id"] for row in db.execute("SELECT patient_id FROM patients WHERE status='active'")}
    residents = active & {row["patient_id"] for row in resident_rows(db, today=today)}
    return active - residents, residents


def _pending_receipts(db):
    """Received papers without a prescription entry, per patient, and the source ids each recorded name can mean."""
    receipts, names = {}, {}
    for row in db.execute("SELECT r.patient_id,r.institution,COALESCE(r.issued_on,substr(r.received_at,1,10)) AS day "
                          "FROM pharmacy_rx_receipts r LEFT JOIN pharmacy_prescriptions p "
                          "ON p.prescription_id=r.prescription_id AND p.patient_id=r.patient_id AND p.voided_at IS NULL "
                          "WHERE p.prescription_id IS NULL AND r.cancelled_at IS NULL"):
        receipts.setdefault(row["patient_id"], []).append((search_fold(row["institution"]), row["day"]))
    if receipts:
        for row in pharmacy_sources.for_office(db):
            names.setdefault(search_fold(row["name"]), set()).add(row["merged_into"] or row["source_id"])
    return receipts, names


def _received(reading, receipts, names):
    """Whether a paper newer than this source's last prescription waits for entry.

    A paper whose source cannot be told may be this one, so it counts for every source of the patient."""
    source = reading["source"]
    own = search_fold(source["institution"])
    return any(day > source["issued_on"] and (
        name == own or name not in names or source["effective_source_id"] in names[name])
        for name, day in receipts)


def _state(reading, today, grace, receipts, names):
    """Positive receipt evidence takes precedence. Missing provenance cannot establish a late arrival."""
    if _received(reading, receipts, names):
        return "received"
    past = (today - datetime.date.fromisoformat(expected.leading_date(reading))).days
    if past > grace + STOPPED_AFTER_DAYS:
        return "stopped"
    source = reading["source"]
    if source["effective_source_id"] is None and not search_fold(source["institution"]):
        return "no_source"
    # The prescription carries how it was entered, not whether the office feed still runs.
    # There is no live import-health provider. Neither silence nor accounting proves non-receipt.
    if source.get("imported"):
        return "import_unknown"
    return "waiting" if past <= grace else "overdue"


def _forecasts(db, today, only=None):
    """Every eligible patient's current and previous readings per source, with each current one's state.

    ``only`` limits the calculation to those patients; who is eligible does not change."""
    patients, residents = _patients(db, today)
    if only is not None:
        patients &= set(only)
    day, grace = datetime.date.fromisoformat(today), _setting(db, GRACE)
    receipts, names = _pending_receipts(db)
    cycles = expected.cycles_many(db, patients)
    states = {patient: [(reading, _state(reading, day, grace, receipts.get(patient, ()), names))
                        for reading in current] for patient, (current, _previous) in cycles.items()}
    return patients, residents, day, grace, receipts, names, cycles, states


def _overdue_row(patient, reading):
    source = reading["source"]
    due = expected.leading_date(reading)
    origin = _origin(reading.get("human_adjustment"), reading.get("adjusted"), (reading["basis"] or {}).get("derivation"))
    return {"rule": OVERDUE, "patient_id": patient, "key": f"patient:{patient}/prescription:{source['prescription_id']}",
            "due": due, "detail": f"{source['institution'] or '処方元未登録'}の次の処方の記録が見つかりません。"
                                  f"見込み日は{_day(due)}（{origin}）です。"}


def _runout_row(patient, reading, visit_date):
    source, first = reading["runout_source"], reading["first_runout"]
    origin = _origin(first.get("human_adjustment"), False, first.get("derivation"))
    # An acknowledgement covers this prescription version and the dates compared, not later rescheduling.
    key = f"patient:{patient}/prescription:{source['prescription_id']}/{source['version']}/{first['date']}/{visit_date}"
    return {"rule": RUNOUT, "patient_id": patient, "key": key,
            "due": first["date"], "detail": f"{source['institution'] or '処方元未登録'}の薬が切れる見込みは"
                                            f"{_day(first['date'])}（{origin}）、次の訪問の予定は{_day(visit_date)}です。"}


def _runout_rows(db, today, states):
    """The patients whose medicine is forecast to run out before the next planned visit."""
    # Without a planned visit there is nothing to compare: the rules about a missing visit speak then.
    visit = dict(db.execute(f"SELECT patient_id,min(visit_date) FROM {_VISITS} AND status='planned' "
                            "AND visit_date>=? GROUP BY patient_id", (today,)).fetchall())
    return [_runout_row(patient, reading, visit[patient]) for patient, found in states.items()
            for reading, state in found if state != "stopped" and patient in visit
            and reading["first_runout"] and reading["first_runout"]["date"] < visit[patient]]


def runout_rows(db, today, patient_ids):
    """The runout notices of the given patients alone, as ``rows`` gives them for the whole office."""
    if RUNOUT not in _enabled(db):
        return []
    *_rest, states = _forecasts(db, today, patient_ids)
    return _runout_rows(db, today, states)


def _without_visit(db, today):
    """One row per patient whose latest prescriptions have neither a linked visit nor any visit since their issue."""
    patients, _residents = _patients(db, today)
    last = dict(db.execute(f"SELECT patient_id,max(visit_date) FROM {_VISITS} AND status IN ('planned','done') "
                           "GROUP BY patient_id").fetchall())
    linked = {row[0] for row in db.execute(
        "SELECT CAST(substr(cause_ref,14) AS INTEGER) FROM visits WHERE cause_ref GLOB 'prescription:*' "
        "AND status IN ('planned','done') UNION SELECT o.prescription_id FROM pharmacy_dispensing_orders o "
        "JOIN pharmacy_visit_episodes e USING(episode_id) JOIN visits v ON v.visit_id=e.visit_id "
        "WHERE o.status<>'cancelled' AND e.phase<>'cancelled' AND v.status IN ('planned','done')")}
    rows = {}
    for rx in db.execute(
            "SELECT p.prescription_id,p.patient_id,p.issued_on FROM pharmacy_prescriptions p JOIN ("
            f"SELECT patient_id,max(issued_on) AS day FROM pharmacy_prescriptions WHERE {expected.FORECAST} "
            f"GROUP BY patient_id) newest ON newest.patient_id=p.patient_id AND newest.day=p.issued_on "
            f"WHERE {expected.FORECAST} ORDER BY p.prescription_id"):
        patient, issued = rx["patient_id"], rx["issued_on"]
        if patient not in patients or rx["prescription_id"] in linked or last.get(patient, "") >= issued:
            continue
        rows.setdefault(patient, {
            "rule": NO_VISIT, "patient_id": patient, "key": f"patient:{patient}/prescription:{rx['prescription_id']}",
            "supersedes": "core.no_next_visit",
            "detail": f"{_day(issued)}交付の処方のあとに、訪問の予定・実施の記録が見つかりません。"})
    return list(rows.values())


def rows(db, today):
    """The enabled rules' notices, in a number of queries that does not depend on the number of patients."""
    enabled = _enabled(db)
    out = []
    if enabled & {OVERDUE, RUNOUT}:
        *_rest, states = _forecasts(db, today)
        if OVERDUE in enabled:
            out += [_overdue_row(patient, reading) for patient, found in states.items()
                    for reading, state in found if state == "overdue"]
        if RUNOUT in enabled:
            out += _runout_rows(db, today, states)
    if NO_VISIT in enabled:
        out += _without_visit(db, today)
    return out


def _arrivals(cycles, states, day, grace):
    """The sources whose date is near — inside the grace, today or tomorrow — each with whether it was renewed."""
    def near(reading):
        return -1 <= (day - datetime.date.fromisoformat(expected.leading_date(reading))).days <= grace

    out = []
    for patient, (_current, previous) in cycles.items():
        comparable = {expected.source_key(reading) for reading, state in states[patient]
                      if state in ("waiting", "overdue")}
        waiting = {expected.source_key(reading) for reading, state in states[patient]
                   if state == "waiting" and near(reading)}
        renewed = {expected.source_key(reading) for reading in previous
                   if near(reading) and expected.source_key(reading) in comparable} - waiting
        out += [{"patient_id": patient, "recorded": False}] * len(waiting)
        out += [{"patient_id": patient, "recorded": True}] * len(renewed)
    return out


def tallies(db, today):
    """What the forecast rules leave out of the notices, so that no patient drops out unseen.

    Shown beside the notices, never counted as one."""
    if not _enabled(db) & {OVERDUE, RUNOUT}:
        return []
    patients, residents, day, grace, receipts, names, cycles, states = _forecasts(db, today)
    recorded = {row[0] for row in db.execute(f"SELECT DISTINCT patient_id FROM pharmacy_prescriptions WHERE {EFFECTIVE}")}

    # An unnamed paper may suppress several late-arrival prompts. Count that patient once,
    # never as one successful receipt at each possible institution.
    unverified = {patient for patient in patients & receipts.keys()
                  if any(not name or len(names.get(name, ())) != 1 for name, _day in receipts[patient])}

    def people(found):
        return [{"patient_id": patient} for patient in sorted(found)]

    def having(state):
        return people(patient for patient, found in states.items() if any(s == state for _reading, s in found))

    return [
        {"label": "明日までに見込み日が来る処方の記録", "patients": _arrivals(cycles, states, day, grace)},
        {"label": "受取あり・処方元未照合", "patients": people(unverified)},
        {"label": "処方箋を受け取り、処方が未入力", "patients": people((patients & receipts.keys()) - unverified)},
        {"label": "処方元を確認できない", "patients": having("no_source")},
        {"label": "処方の取込状況を確認できない", "patients": having("import_unknown")},
        {"label": "処方の記録が止まっている", "patients": having("stopped")},
        {"label": "処方の記録がない", "patients": people(patients - recorded - receipts.keys())},
        {"label": "見込み日を計算できない", "patients": people(
            patient for patient in patients & recorded if not states[patient])},
        {"label": "施設の入居者（お知らせの対象外）", "patients": people(residents)}]
