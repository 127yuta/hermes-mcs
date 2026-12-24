"""介護保険の申請・区分変更と証の確認履歴。保留の開始と解除は患者ごと、適用は対象日ごとに判定する。"""
from collections import defaultdict
import time

import homecare_files as files
import homecare_links as links
import homecare_records as records
import homecare_scope as scope
import homecare_store as store
import homecare_visits as visits
from mcs_util import positive
import pharmacy_coverages as coverages

PENDING = {"applying": "介護保険申請中", "changing": "区分変更中"}
DATES = ("started_on", "ended_on", "cert_valid_until")
_PROOF = (*DATES, "care_level")
_FILE_FIELDS = ("certificate_id", "share_card_id")


class _History(list):
    """One patient's reviews, newest first, with the registered medical insurance periods the day check needs."""
    def __init__(self):
        super().__init__()
        self.medical = []


def histories(db, patients):
    """Read only the supplied patients in one snapshot. Do not return file metadata on day cards."""
    result = defaultdict(_History)
    if not patients:
        return result
    marks, args = store.in_values(patients)
    rows = db.execute(
        "SELECT r.*,c.kind AS current_kind,c.started_on AS current_start,c.ended_on AS current_end,"
        "c.care_level AS current_level,c.cert_valid_until AS current_limit,"
        "f.withdrawn_at AS certificate_withdrawn,g.withdrawn_at AS share_withdrawn "
        "FROM pharmacy_care_reviews r "
        "LEFT JOIN pharmacy_patient_coverages c ON c.coverage_id=r.coverage_id AND c.patient_id=r.patient_id "
        "LEFT JOIN patient_files f ON f.file_id=r.certificate_id AND f.patient_id=r.patient_id "
        "LEFT JOIN patient_files g ON g.file_id=r.share_card_id AND g.patient_id=r.patient_id "
        f"WHERE r.patient_id IN ({marks}) ORDER BY r.review_id DESC", args)
    for row in rows:
        result[row["patient_id"]].append(dict(row))
    for row in db.execute("SELECT patient_id,started_on,ended_on FROM pharmacy_patient_coverages "
                          f"WHERE kind='medical' AND patient_id IN ({marks})", args):
        result[row["patient_id"]].medical.append((row["started_on"], row["ended_on"]))
    return result


def _decision(rows):
    return next((r for r in rows if r["state"] != "archive"), None)


def _over(row, day):
    return any(row[key] and row[key] < day for key in ("ended_on", "current_end", "cert_valid_until"))


def _open_hold(history, day, proofs):
    # Backfilled applications can be out of date order. A proof must have been
    # recorded after, and checked on or after, every hold applicable to this day.
    # A card that was over before the application says nothing about its result.
    for hold in history:
        if hold["state"] in PENDING and hold["reviewed_on"] <= day and not any(
                proof["review_id"] > hold["review_id"] and proof["reviewed_on"] >= hold["reviewed_on"]
                and not _over(proof, hold["reviewed_on"]) for proof in proofs):
            return hold["state"], hold["reviewed_on"]
    return None


def _proof_change(row):
    if row["certificate_withdrawn"] is not None or row["share_withdrawn"] is not None:
        return "document_withdrawn"
    if (row["current_kind"] != "care" or row["current_start"] != row["started_on"]
            or row["current_level"] != row["care_level"] or row["current_limit"] != row["cert_valid_until"]):
        return "coverage_changed"
    return None


def _day_problem(rows, day):
    """Select by service day, keeping only the latest proof of each distinct coverage.

    Closing an open period can shorten a proof. An edit to its certified facts or a
    withdrawal requires rechecking that period, never falling back to a superseded card.
    A day now registered under medical insurance needs no care card, whatever a card said before
    its period was corrected. An application or change dated on or before it stays open until a
    later check answers it.
    """
    latest = {}
    for row in rows:
        if row["state"] == "verified":
            latest.setdefault(row["coverage_id"], row)
    if any(start <= day and (not end or end >= day) for start, end in rows.medical):
        return _open_hold(rows, day, [row for row in latest.values() if not _proof_change(row)]) or (None, None)
    reason = "outside_period"
    for row in latest.values():
        if row["started_on"] > day or _over(row, day):
            continue
        if not row["current_start"] or day < row["current_start"]:
            reason = "coverage_changed"
            continue
        return _open_hold(rows, day, [row]) or (_proof_change(row), None)
    return reason, None


def _judge(rows, day):
    """State, hold reason and application date for one service day.

    An open hold covers every unsettled item. Only a reviewed period can release the service day.
    A later certificate does not validate dates before it took effect. Old confirmed periods
    can still be used for a late collection, without applying the new card retroactively.
    """
    current = _decision(rows)
    if current is None:
        return "unrecorded", None, None
    if current["state"] in PENDING:
        return current["state"], current["state"], current["reviewed_on"]
    reason, applied_on = _day_problem(rows, day)
    return (reason if reason in PENDING else "verified"), reason, applied_on


def flags(rows, day):
    """The billing answer shown on visits and the patient page, and enforced when a payment is recorded."""
    state, reason, _applied_on = _judge(rows, day)
    return {"state": state, "revision": rows[0]["review_id"] if rows else 0, "reason": reason,
            "no_claim": bool(reason), "collection_hold": bool(reason)}


def of_patient(db, patient_id, day):
    return flags(histories(db, [patient_id])[patient_id], day)


def holds(db, params, *, allowed):
    """Patients on hold today, oldest application first. Both visibility filters apply, as in the outstanding list.

    Ended patients stay in: their last collection is still on hold.
    """
    actor = records.record_id(params["actor"]) if params.get("actor") is not None else None
    patients = links.compose_scope(links.in_scope_patient_ids(db, allowed),
                                   scope.visit_filter(db, params.get("scope", "all"), actor=actor))
    clause, args = links.patients_clause(patients, "p.patient_id")
    people = db.execute("SELECT p.patient_id,p.name,p.status FROM patients p WHERE EXISTS "
                        "(SELECT 1 FROM pharmacy_care_reviews r WHERE r.patient_id=p.patient_id) " + clause, args).fetchall()
    today = visits.site_today()
    reviews = histories(db, [person["patient_id"] for person in people])
    items = []
    for person in people:
        _state, reason, applied_on = _judge(reviews[person["patient_id"]], today)
        if reason:
            items.append({**dict(person), "reason": reason, "applied_on": applied_on})
    items.sort(key=lambda row: (row["applied_on"] or today, row["patient_id"]))
    return {"today": today, "items": items}


def panel(db, patient_id):
    """Documents use the resident file viewer and its existing audited delivery path."""
    rows = histories(db, [patient_id])[patient_id]
    entries = [{key: value for key, value in row.items() if not key.startswith("current_")} for row in rows]
    documents = [{key: r[key] for key in ("file_id", "title", "taken_on", "format", "orientation")}
                 for r in files.of_patient(db, patient_id) if r["kind"] == "document"]
    return {"billing": flags(rows, visits.site_today()), "reviews": entries, "documents": documents,
            "file_rules": files.rules()}


def _proof(db, pid, values, previous, today):
    coverage_id = values.get("coverage_id")
    if not positive(coverage_id) or values.get("confirmed") is not True:
        raise records.InvalidFields(["coverage_id", "confirmed"])
    period = coverages.coverage(db, coverage_id)
    if period["patient_id"] != pid or period["kind"] != "care":
        raise records.InvalidFields(["coverage_id"])
    records.require_same_version(period, values.get("coverage_version"))
    if period["cert_valid_until"] and period["cert_valid_until"] < period["started_on"]:
        raise records.InvalidFields(["cert_valid_until"])
    if values["state"] == "verified":
        if previous and previous["state"] in PENDING and values["reviewed_on"] < previous["reviewed_on"]:
            raise records.InvalidFields(["reviewed_on"])
        if period["started_on"] > today:
            raise records.InvalidFields(["coverage_id"])
    result = {"coverage_id": coverage_id, **{k: period[k] for k in _PROOF}}
    percent = values.get("share_percent")
    if percent is not None and (type(percent) is not int or not 1 <= percent <= 100):
        raise records.InvalidFields(["share_percent"])
    result["share_percent"] = percent
    for key in _FILE_FIELDS:
        file_id = values.get(key)
        if file_id is not None and (not positive(file_id) or not db.execute(
                "SELECT 1 FROM patient_files WHERE file_id=? AND patient_id=? AND kind='document' AND withdrawn_at IS NULL",
                (file_id, pid)).fetchone()):
            raise records.InvalidFields([key])
        result[key] = file_id
    if result["certificate_id"] and result["certificate_id"] == result["share_card_id"]:
        raise records.InvalidFields(list(_FILE_FIELDS))
    return result


def record(db, patient_id, values, *, expected_revision, actor):
    """File ownership, coverage version and the previous decision are checked under the write lock."""
    with store.transaction(db):
        records.require_write_target(db, actor, "patient", patient_id)
        records.get(db, "patient", patient_id)
        if not isinstance(values, dict) or type(expected_revision) is not int:
            raise records.InvalidFields(["values", "expected_revision"])
        state, day = values.get("state"), values.get("reviewed_on")
        today = visits.site_today()
        if not isinstance(state, str) or state not in (*PENDING, "verified", "archive"):
            raise records.InvalidFields(["state"])
        if not records.calendar_date(day) or day > today:
            raise records.InvalidFields(["reviewed_on"])
        allowed = ("state", "reviewed_on")
        if state not in PENDING:
            allowed += ("coverage_id", "coverage_version", "confirmed", "share_percent", *_FILE_FIELDS)
        bad = records.unknown_fields(values, allowed)
        if bad:
            raise records.InvalidFields(bad)
        rows = histories(db, [patient_id])[patient_id]
        if expected_revision != (rows[0]["review_id"] if rows else 0):
            raise store.Conflict("version_conflict")
        row = {"patient_id": patient_id, "state": state, "reviewed_on": day}
        if state not in PENDING:
            row.update(_proof(db, patient_id, values, _decision(rows), today))
        review_id = db.execute(
            f"INSERT INTO pharmacy_care_reviews({','.join(row)},actor_staff_id,at) "
            f"VALUES({','.join('?' * len(row))},?,?)", (*row.values(), actor, time.time())).lastrowid
        store.audit(db, actor, "pharmacy.care-review.record", review_id, None,
                    {"patient_id": patient_id, "state": state, "coverage_id": row.get("coverage_id")})
        return {"review_id": review_id, "billing": of_patient(db, patient_id, today)}
