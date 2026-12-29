"""薬剤師が選んだ当時の処方行と根拠。日付や薬名の近さを変更理由に使わない。"""
from __future__ import annotations

import json
import time

from homecare_records import (InvalidFields, calendar_date, record_id, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit, transaction
from mcs_util import payload_hash
from pharmacy_change_impact import archived_course, archived_prescriptions, prescription_for
import pharmacy_outcomes
import pharmacy_prescriptions as prescriptions
from pharmacy_staff import require_pharmacist

_CHANGES = ("start", "stop", "increase", "decrease", "direction", "switch", "other")
_REASONS = ("explicit", "assessment", "related", "unknown")
_FIELDS = ("patient", "actor", "prescription_id", "prescription_version", "position", "previous_id",
           "previous_version", "previous_position", "change_kind", "reason_kind", "cause_id", "target_version",
           "source_field", "source_quote", "speaker", "stated_on", "assessment", "confirmation", "expected_head")
_SOURCES = """
    SELECT c.cause_id,c.visit_id,c.inquiry_id,c.prescription_version,c.target_version,c.cancelled_at,
           v.visit_date,v.status AS visit_status,v.note,v.purpose_note,
           i.sent_at,i.answered_at,i.status AS inquiry_status,i.content,i.answer,i.rationale,
           coalesce(v.version,i.version) AS version
    FROM pharmacy_change_causes c
    LEFT JOIN visits v ON v.visit_id=c.visit_id AND v.patient_id=c.patient_id
    LEFT JOIN pharmacy_inquiries i ON i.inquiry_id=c.inquiry_id AND i.patient_id=c.patient_id
    WHERE c.patient_id=? AND c.prescription_id IN (SELECT value FROM json_each(?)) ORDER BY c.cause_id"""


def _sources(db, patient, keys):
    result = {}
    for row in db.execute(_SOURCES, (patient, json.dumps(sorted(keys)))):
        if row["cancelled_at"] is not None:
            continue
        visit = row["visit_id"] is not None
        active = row["version"] is not None and (row["visit_status"] != "cancelled" if visit else
                                                 row["inquiry_status"] != "withdrawn" and bool(row["sent_at"]))
        fields = ("note", "purpose_note") if visit else ("content", "answer", "rationale")
        item = {k: row[k] for k in ("cause_id", "visit_id", "inquiry_id", "prescription_version", "target_version",
                                    "version", "visit_date", "sent_at", "answered_at")}
        item["fields"] = {key: row[key] for key in fields if row[key]} if active else {}
        item["state"] = ("unavailable" if not active else "legacy" if row["target_version"] is None else
                         "changed" if row["version"] != row["target_version"] else "current")
        result[row["cause_id"]] = item
    return result


def _line(rx, position):
    for line in rx["lines"]:
        if line["position"] == position:
            return {"prescription_id": rx["prescription_id"], "version": rx["version"], "issued_on": rx["issued_on"],
                    "institution": rx["institution"], "position": position, "line": line}
    raise InvalidFields(["position"])


def _prior_editions(db, rx, version=None):
    editions = {}
    for number, record in archived_prescriptions(db, rx, version).items():
        if course := archived_course(record):
            editions[number] = course
    return editions


def _pair(db, patient, body):
    key, change = record_id(body.get("prescription_id")), body.get("change_kind")
    if change not in _CHANGES:
        raise InvalidFields(["change_kind"])
    previous = body.get("previous_id")
    if change in ("start", "stop"):
        if any(body.get(k) is not None for k in ("previous_id", "previous_version", "previous_position")):
            raise InvalidFields(["previous_id"])
    else:
        previous = record_id(previous)
    ids = {key, previous} if previous else {key}
    seen = {r[0] for r in db.execute(
        "SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND voided_at IS NULL "
        "AND prescription_id IN (?,?)", (patient, key, previous))}
    if seen != ids:
        raise Conflict("version_conflict")
    courses = prescriptions.courses_by_id(db, ids, positions=True)
    rx = courses[key]
    require_same_version(rx, body.get("prescription_version"))
    selected = _line(rx, record_id(body.get("position")))
    if change == "stop":
        return {"before": selected, "after": None}
    before = None
    if previous:
        prior = courses[previous]
        if previous == key:
            version = record_id(body.get("previous_version"))
            prior = _prior_editions(db, rx, version).get(version)
            if not prior:
                raise Conflict("version_conflict")
        require_same_version(prior, body.get("previous_version"))
        if previous != key and prior["issued_on"] > rx["issued_on"]:
            raise InvalidFields(["previous_id"])
        before = _line(prior, record_id(body.get("previous_position")))
    return {"before": before, "after": selected}


def _evidence(db, patient, key, body):
    kind, confirmation = body.get("reason_kind"), body.get("confirmation")
    if kind not in _REASONS or confirmation not in ("confirmed", "pending"):
        raise InvalidFields(["reason_kind", "confirmation"])
    bad = []
    explicit = kind == "explicit"
    quote = text_field(body, bad, "source_quote", 1000, required=explicit)
    speaker = text_field(body, bad, "speaker", 100, required=explicit)
    field = text_field(body, bad, "source_field", 40, required=explicit)
    assessment = text_field(body, bad, "assessment", 1000, required=kind == "assessment")
    stated = body.get("stated_on")
    if explicit and not calendar_date(stated):
        bad.append("stated_on")
    if not explicit and (speaker or stated or field or quote) or kind != "assessment" and assessment:
        bad.append("reason_kind")
    cause, version = body.get("cause_id"), body.get("target_version")
    if kind in ("explicit", "related") and cause is None or kind == "unknown" and cause is not None:
        bad.append("cause_id")
    if cause is not None:
        cause = record_id(cause)
        source = _sources(db, patient, [key]).get(cause)
        if not source or source["state"] == "unavailable":
            raise Conflict("version_conflict")
        require_same_version(source, version)
        if explicit and quote not in source["fields"].get(field, ""):
            bad.append("source_quote")
    elif version is not None:
        bad.append("target_version")
    if bad:
        raise InvalidFields(bad)
    return {"cause_id": cause, "target_version": version, "source_field": field, "source_quote": quote,
            "speaker": speaker, "stated_on": stated or None, "assessment": assessment,
            "reason_kind": kind, "confirmation": confirmation}


def _head(db, patient, key):
    return db.execute("SELECT coalesce(sum(version),0) FROM pharmacy_change_reasons "
                      "WHERE patient_id=? AND prescription_id=?", (patient, key)).fetchone()[0]


def _get(db, patient, ident):
    row = db.execute(
        "SELECT r.* FROM pharmacy_change_reasons r JOIN pharmacy_prescriptions p USING(patient_id,prescription_id) "
        "LEFT JOIN pharmacy_prescriptions b ON b.prescription_id=r.previous_id AND b.patient_id=r.patient_id "
        "WHERE r.patient_id=? AND r.reason_id=? AND p.void_kind IS NOT 'wrong_patient' "
        "AND (r.previous_id IS NULL OR (b.prescription_id IS NOT NULL AND b.void_kind IS NOT 'wrong_patient'))",
        (patient, ident)).fetchone()
    if not row:
        raise ValueError("not_found")
    return dict(row)


def _create(db, patient, body, actor):
    if unknown_fields(body, _FIELDS):
        raise InvalidFields(["values"])
    pair = _pair(db, patient, body)
    selected = pair["after"] or pair["before"]
    prior = pair["before"] if pair["after"] else None
    key = selected["prescription_id"]
    head = body.get("expected_head")
    if type(head) is not int or head != _head(db, patient, key):
        raise Conflict("version_conflict")
    values = {"patient_id": patient, "prescription_id": key, "prescription_version": selected["version"],
              "position": selected["position"], "previous_id": prior and prior["prescription_id"],
              "previous_version": prior and prior["version"], "previous_position": prior and prior["position"],
              "change_kind": body["change_kind"], **_evidence(db, patient, key, body)}
    fingerprint = payload_hash(values)
    if db.execute("SELECT 1 FROM pharmacy_change_reasons WHERE patient_id=? AND fingerprint=? AND cancelled_at IS NULL",
                  (patient, fingerprint)).fetchone():
        raise Conflict("version_conflict")
    now = time.time()
    values.update(snapshot_json=json.dumps(pair, ensure_ascii=False, separators=(",", ":")), fingerprint=fingerprint,
                  created_by=actor, created_at=now, updated_at=now)
    return db.execute(f"INSERT INTO pharmacy_change_reasons({','.join(values)}) "
                      f"VALUES({','.join('?' for _ in values)})", tuple(values.values())).lastrowid


def _remove(db, patient, body, actor):
    bad = unknown_fields(body, ("actor", "patient", "id", "expected_version", "withdrawal"))
    note = text_field(body, bad, "withdrawal", 200, required=True)
    if bad:
        raise InvalidFields(bad)
    row = _get(db, patient, record_id(body.get("id")))
    require_same_version(row, body.get("expected_version"))
    if row["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    now = time.time()
    db.execute("UPDATE pharmacy_change_reasons SET version=version+1,cancelled_at=?,cancelled_by=?,"
               "withdrawal=?,updated_at=? WHERE reason_id=?", (now, actor, note, now, row["reason_id"]))
    return row


def write(db, body, op, ctx):
    with transaction(db):
        require_pharmacist(db, ctx.actor, ctx.registry)
        if ctx.actor != ctx.staff_id:
            raise ValueError("auth_required")
        patient = record_id(body.get("patient"))
        if op == "change-reason.create":
            before, key = None, _create(db, patient, body, ctx.actor)
        elif op == "change-reason.remove":
            before = _remove(db, patient, body, ctx.actor)
            key = before["reason_id"]
        else:
            raise ValueError("bad_arguments")
        after = _get(db, patient, key)
        audit(db, ctx.actor, "pharmacy.change-reason.create" if before is None else "pharmacy.change-reason.remove",
              key, before, after)
        result = {k: after[k] for k in ("reason_id", "version", "patient_id", "prescription_id",
                                        "prescription_version", "position", "cancelled_at")}
        return {"record": dict(result, actor=ctx.actor)}


def _available(item, source):
    return (source and source["state"] != "unavailable" and source["version"] == item["target_version"]
            and (not item["source_quote"] or item["source_quote"] in source["fields"].get(item["source_field"], "")))


def medication_evidence(db, patient, ids):
    """照会・訪問の現在の版まで確認する。引用、見立て、発言者は処方入力に転記しない。"""
    if not ids:
        return {}
    rows = db.execute("""
        SELECT r.* FROM pharmacy_change_reasons r
        JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        LEFT JOIN pharmacy_prescriptions b ON b.patient_id=r.patient_id AND b.prescription_id=r.previous_id
        WHERE r.patient_id=? AND r.reason_id IN (SELECT value FROM json_each(?))
          AND p.voided_at IS NULL AND r.cancelled_at IS NULL
          AND (r.previous_id IS NULL OR (b.prescription_id IS NOT NULL AND b.voided_at IS NULL))""",
                      (patient, json.dumps(sorted(ids)))).fetchall()
    sources = _sources(db, patient, {row["prescription_id"] for row in rows if row["cause_id"]})
    fields = ("version", "prescription_id", "prescription_version", "position", "previous_id",
              "previous_version", "previous_position", "change_kind", "confirmation", "reason_kind")
    return {row["reason_id"]: {key: row[key] for key in fields} for row in rows
            if not row["cause_id"] or _available(row, sources.get(row["cause_id"]))}


def for_intervention(db, patient, inquiry_id, targets):
    """権限確認済みの介入で明示的に選ばれた処方行のうち、その照会に直接結んだ確認済みの理由だけ。"""
    if not targets:
        return []
    keys = {key for key, version, position in targets}
    sources = _sources(db, patient, keys)
    result = []
    for item in db.execute(
            "SELECT r.prescription_id,r.prescription_version AS version,r.position,r.reason_kind,r.cause_id,"
            "r.target_version,r.source_field,r.stated_on,r.source_quote,r.speaker,r.assessment "
            "FROM pharmacy_change_reasons r JOIN pharmacy_prescriptions p USING(patient_id,prescription_id) "
            "JOIN pharmacy_prescription_lines l ON l.prescription_id=p.prescription_id AND l.position=r.position "
            "LEFT JOIN pharmacy_prescriptions b ON b.prescription_id=r.previous_id AND b.patient_id=r.patient_id "
            "WHERE r.patient_id=? AND r.prescription_id IN (SELECT value FROM json_each(?)) "
            "AND p.version=r.prescription_version AND p.voided_at IS NULL AND r.cancelled_at IS NULL "
            "AND r.confirmation='confirmed' AND r.reason_kind IN ('explicit','assessment') "
            "AND (r.previous_id IS NULL OR (r.previous_id=r.prescription_id AND r.previous_version<r.prescription_version) "
            "OR (b.version=r.previous_version AND b.voided_at IS NULL)) ORDER BY r.reason_id",
            (patient, json.dumps(sorted(keys)))):
        source = sources.get(item["cause_id"])
        if ((item["prescription_id"], item["version"], item["position"]) in targets
                and _available(item, source) and source["inquiry_id"] == inquiry_id):
            result.append({k: item[k] for k in ("prescription_id", "version", "position", "reason_kind",
                                                "stated_on", "source_quote", "speaker", "assessment")})
    return result


def _history(db, rx, sources, version, position, inquiry):
    # A previous version never lends its line numbers to a later prescription.
    result, earlier = [], False
    for item in db.execute(
            "SELECT r.*,s.name AS recorder,p.version AS current_previous_version,p.voided_at AS previous_void, "
            "p.void_kind AS previous_void_kind "
            "FROM pharmacy_change_reasons r JOIN staff s ON s.staff_id=r.created_by "
            "LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=r.previous_id AND p.patient_id=r.patient_id "
            "WHERE r.patient_id=? AND r.prescription_id=? ORDER BY r.reason_id DESC",
            (rx["patient_id"], rx["prescription_id"])):
        if item["previous_id"] and (item["current_previous_version"] is None or item["previous_void_kind"] == "wrong_patient"):
            continue
        if position and item["prescription_version"] != version:
            earlier |= item["prescription_version"] < version
            continue
        if position and item["position"] != position:
            continue
        source = sources.get(item["cause_id"])
        if inquiry and (not source or source["inquiry_id"] != inquiry or item["prescription_version"] != version):
            continue
        row = {k: item[k] for k in ("reason_id", "version", "created_at", "recorder", "change_kind", "reason_kind",
                                     "prescription_version", "position", "cause_id", "target_version", "confirmation")}
        row["pair"] = json.loads(item["snapshot_json"])
        missing = item["cause_id"] and not _available(item, source)
        if item["cancelled_at"] is not None:
            row.update(state="withdrawn", cancelled_at=item["cancelled_at"])
        elif missing:
            row["state"] = "unavailable"
        else:
            previous_changed = (item["previous_id"] != item["prescription_id"]
                                and item["previous_version"] != item["current_previous_version"])
            historical = (item["prescription_version"] != rx["version"] or rx["voided_at"] is not None
                          or previous_changed or item["previous_void"] is not None)
            row["state"] = "historical" if historical else "current"
            row.update({k: item[k] for k in ("source_field", "source_quote", "speaker", "stated_on", "assessment")})
        result.append(row)
    return result, earlier


def _choices(db, rx):
    # This is requested only when opening the form. Selection stays explicit even for the same name and date.
    editions = _prior_editions(db, rx)
    fields = ("position", "drug_name", "dose", "usage", "days", "dosage", "direction", "line_kind", "times",
              "route", "administration", "timings", "per_day", "interval_days", "daily_quantity", "quantity_unit",
              "total_quantity", "total_unit")

    def choice(edition, version, line):
        data = {key: line.get(key) for key in fields}
        if line.get("unreadable_direction"):
            data["unreadable_direction"] = True
        return dict(data, prescription_id=edition["prescription_id"], version=version, issued_on=edition["issued_on"],
                    institution=edition["institution"])

    choices = [choice(edition, version, line) for version, edition in sorted(editions.items(), reverse=True)
               for line in edition["lines"]]
    for row in db.execute(
            "SELECT p.prescription_id,p.version,p.issued_on,p.institution,l.one_pack,l.mixing,l." + ",l.".join(fields) +
            " FROM pharmacy_prescriptions p JOIN pharmacy_prescription_lines l USING(prescription_id) "
            "WHERE p.patient_id=? AND p.prescription_id<>? AND p.issued_on<=? AND p.voided_at IS NULL "
            "ORDER BY p.issued_on DESC,p.prescription_id DESC,l.position",
            (rx["patient_id"], rx["prescription_id"], rx["issued_on"])):
        choices.append(choice(row, row["version"], prescriptions._line(row, for_review=True)))
    return choices


def _past_observations(db, rx, version, position, inquiry):
    """Only obsolete prescription editions are allowed here. Never revive a withdrawn or replaced observation."""
    editions = _prior_editions(db, rx, version if position else None)
    if not editions:
        return []
    key = rx["prescription_id"]
    events = []
    for proposal in pharmacy_outcomes.for_prescription(db, rx["patient_id"], key):
        if proposal["cancelled"] or (inquiry and inquiry != proposal["inquiry_id"]):
            continue
        slot = "target_version" if proposal["prescription_id"] == key else "reflection_version"
        other = "reflection_version" if slot == "target_version" else "target_version"
        eligible = [event for event in proposal["history"] if event["kind"] in ("use", "assessment")
                    and not event["replaced_by"] and event["inquiry_version"] == proposal["inquiry_version"]
                    and (proposal["prescription_id"] == proposal["reflected_prescription_id"] or event[other] == proposal[other])
                    and event["prescription_id"] == key and event[slot] in editions
                    and (not position or position == event["position"])]
        uses = {(e["outcome_id"], e[slot], e["position"]) for e in eligible
                if e["kind"] == "use" and e["result"] == "used" and e["source_kind"] == "direct"}
        for event in eligible:
            number, index = event[slot], event["position"]
            edition = editions[number]
            if (not index or index > len(edition["lines"]) or edition["lines"][index - 1]["drug_name"] != event["drug_name"]
                    or (event["observed_at"] and event["observed_at"][:10] < edition["issued_on"])
                    or (event["use_id"] and (event["use_id"], number, index) not in uses)):
                continue
            events.append(dict(_observation(event), prescription_version=number, drug_name=event["drug_name"]))
    return sorted(events, key=lambda e: (e["prescription_version"], e["position"], e["observed_at"], e["outcome_id"]))


def _observation(event):
    return {k: event[k] for k in ("outcome_id", "inquiry_id", "position", "kind", "result", "informant",
                                  "source_kind", "observed_at", "precision", "item", "value", "unit", "evidence")}


def _observations(db, rx, position, inquiry):
    """Only an explicitly selected line of a current proposal, never a same-day or same-name observation."""
    events = pharmacy_outcomes.live_history(db, rx["patient_id"], rx["issued_on"], "9999-12-31")
    return [_observation(event) for event in events if event["prescription_id"] == rx["prescription_id"] and event["position"] == position
            and (not inquiry or event["inquiry_id"] == inquiry) and (not event["use_id"] or event["use_valid"])]


def read(db, params, ctx):
    rx = prescription_for(db, params, ctx, positions=True)
    patient, key = rx["patient_id"], rx["prescription_id"]
    version = record_id(params.get("version"))
    position = record_id(params["position"]) if "position" in params else None
    inquiry = record_id(params["inquiry"]) if "inquiry" in params else None
    if version > rx["version"] or rx["void_kind"] == "wrong_patient":
        raise Conflict("version_conflict")
    sources = _sources(db, patient, [key])
    history, earlier = _history(db, rx, sources, version, position, inquiry)
    if inquiry:
        sources = {k: v for k, v in sources.items() if v["inquiry_id"] == inquiry}
    current = version == rx["version"] and rx["voided_at"] is None
    result = {"patient_id": patient, "prescription_id": key, "version": version, "current_version": rx["version"],
              "issued_on": rx["issued_on"], "voided": rx["voided_at"] is not None, "items": history,
              "sources": list(sources.values()), "head": _head(db, patient, key)}
    if (earlier or (current and position and version > 1)) and not inquiry:
        result["earlier"] = True
    if not current or not position:
        result["current_lines"] = [_line(rx, line["position"]) for line in rx["lines"]]
    if current and position:
        result["selected"] = _line(rx, position)
        result["observations"] = _observations(db, rx, position, inquiry)
    elif version < rx["version"] or not position:
        result["observations" if position else "past_observations"] = _past_observations(db, rx, version, position, inquiry)
    if params.get("choices") == "1":
        if not current or not position or inquiry:
            raise Conflict("version_conflict")
        result["choices"] = _choices(db, rx)
    return result
