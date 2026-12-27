"""退院ごとの予定と薬剤別の照合を追記し、変更された根拠を未解決に戻す（#929）。"""
import json
import time

from homecare_records import (InvalidFields, calendar_date, get, optional_positive_id, record_id,
                              require_actor, require_reviewed_staff, require_same_version, text_field, unknown_fields)
from homecare_store import Conflict, audit, transaction
import pharmacy_home_observations as observations
import pharmacy_problem_sources as sources
from pharmacy_staff import require_pharmacist

_SCHEDULE = ("hospital", "planned_on", "cancelled_on", "discharged_on", "readmitted_on", "received_on",
             "document", "document_version", "support", "patient_wish", "family_wish", "next_provider")
_REFERENCES = ("meeting_id", "meeting_version", "post")
_LINE = ("drug", "before", "instruction", "observed", "used", "strength", "form", "route", "directions",
         "period", "provider", "remaining", "unit", "storage", "difference", "contact", "answer", "reflection",
         "reason", "evidence", "observed_source", "use_source")
_LINKS = ("prescription_id", "prescription_version", "position", "inquiry_id", "inquiry_version")
_CURRENT = """NOT EXISTS (SELECT 1 FROM pharmacy_discharge_entries newer WHERE newer.previous_id=e.entry_id)"""
# Recompute on every read. A linked inquiry changing, even to answered, cannot confirm a line.
_JOINS = """
 FROM pharmacy_discharge_entries e
 LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=e.prescription_id AND p.patient_id=e.patient_id
 LEFT JOIN pharmacy_discharge_entries origin ON origin.entry_id=(
    SELECT first.entry_id FROM pharmacy_discharge_entries first
    WHERE first.patient_id=e.patient_id AND first.inquiry_id=e.inquiry_id ORDER BY first.entry_id LIMIT 1)
 LEFT JOIN pharmacy_inquiries i ON i.inquiry_id=e.inquiry_id AND i.patient_id=e.patient_id
    AND origin.transition_id=e.transition_id AND coalesce(origin.original_id,origin.entry_id)=coalesce(e.original_id,e.entry_id)
 LEFT JOIN staff s ON s.staff_id=e.owner_id
 LEFT JOIN pharmacy_discharge_entries h ON h.entry_id=CASE
   WHEN e.transition_id IS NULL THEN e.entry_id WHEN e.transition_version=1 THEN e.transition_id
   ELSE (SELECT entry_id FROM pharmacy_discharge_entries prior
         WHERE prior.original_id=e.transition_id AND prior.version=e.transition_version) END
 LEFT JOIN patient_meetings m ON m.meeting_id=json_extract(h.details,'$.meeting_id')
   AND m.patient_id=e.patient_id AND m.version=json_extract(h.details,'$.meeting_version')
"""
_STALE = """((json_extract(h.details,'$.meeting_id') IS NOT NULL AND m.meeting_id IS NULL)
 OR (json_extract(e.details,'$.observation_id') IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM pharmacy_home_observations o JOIN visits v USING(visit_id,patient_id)
    WHERE o.observation_id=json_extract(e.details,'$.observation_id') AND o.patient_id=e.patient_id
      AND o.version=json_extract(e.details,'$.observation_version') AND v.status!='cancelled' AND o.cancelled=0
      AND o.recorded_visit_date=v.visit_date
      AND NOT EXISTS(SELECT 1 FROM pharmacy_home_observations n WHERE n.supersedes=o.observation_id)
      AND NOT EXISTS(SELECT 1 FROM json_each(o.targets) t
        LEFT JOIN pharmacy_prescriptions rx ON rx.prescription_id=json_extract(t.value,'$.prescription_id')
          AND rx.patient_id=o.patient_id AND rx.voided_at IS NULL
        LEFT JOIN pharmacy_residual_items res ON res.item_key=json_extract(t.value,'$.item_key')
          AND res.patient_id=o.patient_id AND res.removed=0
        WHERE rx.version IS NOT json_extract(t.value,'$.prescription_version')
           OR res.version IS NOT json_extract(t.value,'$.item_version'))))
 OR (e.transition_id IS NOT NULL AND (
    EXISTS (SELECT 1 FROM pharmacy_discharge_entries newer WHERE newer.patient_id=e.patient_id
            AND newer.original_id=e.transition_id AND newer.version>e.transition_version)
    OR (e.prescription_id IS NOT NULL AND (p.version IS NOT e.prescription_version OR p.voided_at IS NOT NULL))
    OR (e.inquiry_id IS NOT NULL AND (i.version IS NOT e.inquiry_version OR i.status='withdrawn')))))"""


def counts_many(db, patients):
    """Count unresolved lines for already scoped patients, without sending medicine names or free text."""
    result = {record_id(p): {"pending": 0, "unassigned": 0} for p in patients}
    if not result:
        return result
    for row in db.execute(f"""
        WITH lines AS (
            SELECT e.patient_id,(e.state NOT IN ('confirmed','excluded') OR {_STALE}) AS pending,
                   s.active AS active,json_type(h.details,'$.post')='object' AS linked
            {_JOINS} WHERE e.patient_id IN (SELECT value FROM json_each(?))
            AND e.transition_id IS NOT NULL AND {_CURRENT})
        SELECT patient_id,count(*) FILTER(WHERE pending) AS pending,
               count(*) FILTER(WHERE pending AND active IS NOT 1) AS unassigned,
               count(*) FILTER(WHERE NOT pending AND linked) AS verify_posts FROM lines GROUP BY patient_id""",
                          (json.dumps(list(result)),)):
        result[row["patient_id"]] = {k: row[k] for k in ("pending", "unassigned", "verify_posts") if k != "verify_posts" or row[k]}
    return result


def counts(db, patient_id):
    return counts_many(db, [patient_id])[record_id(patient_id)]


def _rows(db, patient_id, *, history=None):
    where, args = (_CURRENT, (patient_id,)) if history is None else (
        "coalesce(e.original_id,e.entry_id)=?", (patient_id, history))
    rows = db.execute(f"""
        SELECT e.*,coalesce(e.original_id,e.entry_id) AS root_id,{_STALE} AS stale,
               e.inquiry_id IS NOT NULL AND i.inquiry_id IS NULL AS inquiry_mismatch,
               i.status AS inquiry_status,CASE WHEN i.version=e.inquiry_version THEN i.answer END AS inquiry_answer,
               coalesce(json_extract(e.details,'$.inquiry_target'),
                        CASE WHEN i.version=e.inquiry_version THEN i.to_whom END) AS inquiry_target,
               i.version AS current_inquiry_version,s.active AS owner_active,
               m.meeting_date,m.discharge_planned_on,m.discharge_rx_note,m.medication_handover
        {_JOINS} WHERE e.patient_id=? AND {where} ORDER BY e.entry_id DESC""", args)
    return [dict(dict(row), details=json.loads(row["details"])) for row in rows]


def _verify_posts(db, patient, reader, rows):
    headers = [r for r in rows if not r["transition_id"] and r["details"].get("post")]
    lost = set()
    for offset in range(0, len(headers), sources.PAGE):
        batch = headers[offset:offset + sources.PAGE]
        refs = [h["details"]["post"] for h in batch]
        for header, (post, _change) in zip(batch, sources.resolve(db, patient, reader, refs)):
            if post:
                header["post_recorded"] = post["recorded"]
            else:
                del header["details"]["post"]
                header["post_stale"] = header["stale"] = True
                lost.add(header["root_id"])
    for row in rows:
        if row["transition_id"] in lost:
            row["stale"] = True


def read(db, params, ctx):
    """Read the current transition rows or a single row's revision history for this patient."""
    patient = record_id(params.get("patient"))
    get(db, "patient", patient)
    if "observations" in params:
        root = record_id(params["observations"])
        header = _head(db, patient, root, record_id(params.get("version")))
        if header["transition_id"] is not None:
            raise InvalidFields(["observations"])
        taken = {r[0] for r in db.execute("""WITH RECURSIVE linked(id) AS (
            SELECT json_extract(details,'$.observation_id') FROM pharmacy_discharge_entries
            WHERE patient_id=? AND transition_id<>? AND json_extract(details,'$.observation_id') IS NOT NULL
            UNION SELECT o.observation_id FROM pharmacy_home_observations o JOIN linked ON o.supersedes=linked.id
            WHERE o.patient_id=?) SELECT id FROM linked""", (patient, root, patient))}
        owners = [dict(row) for row in db.execute("""
            SELECT inquiry_id,transition_id,coalesce(original_id,entry_id) AS root_id
            FROM pharmacy_discharge_entries WHERE entry_id IN (
                SELECT min(entry_id) FROM pharmacy_discharge_entries
                WHERE patient_id=? AND inquiry_id IS NOT NULL GROUP BY inquiry_id)""", (patient,))]
        return {"patient_id": patient, "inquiry_owners": owners, "items": [r for r in observations.history(db, patient)
                if not r["stale"] and r["observation_id"] not in taken]}
    if params.get("sources") == "1":
        meetings = [dict(r) for r in db.execute("""
            SELECT meeting_id,version,meeting_date,discharge_planned_on FROM patient_meetings
            WHERE patient_id=? AND kind='core.discharge_conference' ORDER BY meeting_date DESC,meeting_id DESC""", (patient,))]
        return {"patient_id": patient, "meetings": meetings,
                "posts": sources.candidates(db, patient, ctx.care_events, {"kind": "post"})}
    if "post" in params:
        header = _head(db, patient, record_id(params["post"]), record_id(params.get("version")))
        post = json.loads(header["details"]).get("post")
        if not post:
            raise Conflict("version_conflict")
        original = sources.checked(db, patient, ctx.care_events, post, full=True)
        return {"patient_id": patient, "entry_id": header["entry_id"], "text": original["situation"]}
    history = record_id(params["history"]) if "history" in params else None
    rows = _rows(db, patient, history=history)
    _verify_posts(db, patient, ctx.care_events, rows)
    linked = [r for r in rows if r["details"].get("observation_id")]
    if linked:
        by_id = {o["observation_id"]: o for o in observations.history(db, patient, include_old=True)}
        for row in linked:
            observation = by_id.get(row["details"]["observation_id"])
            if observation and observation["version"] == row["details"]["observation_version"]:
                row["observation"] = observation
            if not observation or not observation["current"] or observation["stale"]:
                row["stale"] = True
    if history:
        return {"patient_id": patient, "history": rows}
    pending = [r for r in rows if r["transition_id"] and (r["state"] not in ("confirmed", "excluded") or r["stale"])]
    return {"patient_id": patient, "items": rows, "counts": {
        "pending": len(pending), "unassigned": sum(not r["owner_active"] for r in pending)}}


def _head(db, patient, root, version):
    row = db.execute(f"""SELECT * FROM pharmacy_discharge_entries e WHERE e.patient_id=?
        AND coalesce(e.original_id,e.entry_id)=? AND {_CURRENT}""", (patient, root)).fetchone()
    if row is None:
        raise Conflict("version_conflict")
    require_same_version(row, version)
    return row


def _references(db, patient, reader, values, bad):
    refs = {}
    meeting = optional_positive_id(values, bad, "meeting_id")
    version = optional_positive_id(values, bad, "meeting_version")
    if meeting or version:
        if not db.execute("""SELECT 1 FROM patient_meetings WHERE meeting_id=? AND patient_id=? AND version=?
                AND kind='core.discharge_conference'""", (meeting, patient, version)).fetchone():
            raise Conflict("version_conflict")
        refs.update(meeting_id=meeting, meeting_version=version)
    post = values.get("post")
    if post is not None:
        if not isinstance(post, dict) or post.get("kind") != "post" or type(post.get("row_key")) is not int or post["row_key"] < 1:
            raise InvalidFields(["post"])
        source = sources.checked(db, patient, reader, post)
        refs["post"] = {k: source[k] for k in ("kind", "row_key", "source_id", "source_version")}
    return refs


def _schedule(values, previous, bad):
    if type(values.get("document_version")) is int:
        values = {**values, "document_version": str(values["document_version"])}
    data = {key: text_field(values, bad, key, 500, required=key == "hospital") for key in _SCHEDULE}
    for key in ("planned_on", "cancelled_on", "discharged_on", "readmitted_on", "received_on"):
        if data[key] and not calendar_date(data[key]):
            bad.append(key)
    if data["cancelled_on"] and data["discharged_on"]:
        bad.append("cancelled_on")
    if data["readmitted_on"] and data["readmitted_on"] < data["discharged_on"]:
        bad.append("readmitted_on")
    if data["document"] or data["received_on"] or data["document_version"]:
        if not data["document"] or not data["received_on"] or not data["document_version"]:
            bad.append("document")
        data["document_version"] = record_id(data["document_version"])
    if previous:
        held = json.loads(previous["details"])
        if any(key in held and key not in values for key in _REFERENCES):
            raise Conflict("version_conflict")
        if held["planned_on"] and held["planned_on"] != data["planned_on"]:
            data["previous_plan"] = held["planned_on"]
        elif held.get("previous_plan"):
            data["previous_plan"] = held["previous_plan"]
        prior = held["document_version"] or 0
        version = data["document_version"] or 0
        if version < prior or (prior and version == prior and any(
                data[key] != held[key] for key in ("document", "received_on"))):
            raise Conflict("version_conflict")
    return data


def _observation(db, patient, values, links, data, transition, bad):
    ident = optional_positive_id(values, bad, "observation_id")
    version = optional_positive_id(values, bad, "observation_version")
    if not ident and not version:
        return False
    if not ident or not version or data["observed"] or data["observed_source"]:
        raise InvalidFields(["observation_id"])
    row = observations.current(db, patient, ident, version)
    # A correction and the observation it replaces belong to one admission, even if its link was later edited away.
    used = db.execute("""WITH RECURSIVE chain(id) AS (
        SELECT ? UNION ALL SELECT o.supersedes FROM pharmacy_home_observations o JOIN chain ON o.observation_id=chain.id
        WHERE o.patient_id=? AND o.supersedes IS NOT NULL)
        SELECT 1 FROM pharmacy_discharge_entries d WHERE d.patient_id=? AND d.transition_id<>?
        AND json_extract(d.details,'$.observation_id') IN (SELECT id FROM chain) LIMIT 1""",
                      (ident, patient, patient, transition)).fetchone()
    if used:
        raise Conflict("version_conflict")
    if links["prescription_id"] and not any(
            all(t[k] == links[k] for k in ("prescription_id", "prescription_version", "position")) for t in row["targets"]):
        raise Conflict("version_conflict")
    data.update(observation_id=ident, observation_version=version)
    return row["witnessed"] and (bool(links["prescription_id"]) or len(row["targets"]) == 1)


def _line(db, patient, values, links, previous, actor, registry, bad):
    state = values.get("state")
    if state not in ("unchecked", "different", "inquiring", "confirmed", "excluded"):
        bad.append("state")
    # A clerk may enter a received document, but cannot edit an existing clinical judgement.
    if state != "unchecked" or previous and previous["state"] != "unchecked":
        require_pharmacist(db, actor, registry)
    data = {key: text_field(values, bad, key, 500, required=key == "drug") for key in _LINE}
    if state in ("different", "inquiring") and not data["difference"]:
        bad.append("difference")
    if state == "excluded" and not data["reason"]:
        bad.append("reason")
    if data["remaining"] and not data["unit"]:
        bad.append("unit")
    if links["prescription_id"]:
        rx = db.execute("""SELECT p.version FROM pharmacy_prescriptions p
            JOIN pharmacy_prescription_lines l USING(prescription_id)
            WHERE p.patient_id=? AND p.prescription_id=? AND l.position=? AND p.voided_at IS NULL""",
                        (patient, links["prescription_id"], links["position"])).fetchone()
        if not rx or rx["version"] != links["prescription_version"]:
            raise Conflict("version_conflict")
    elif links["prescription_version"] or links["position"]:
        bad.append("prescription_id")
    inquiry = None
    if links["inquiry_id"]:
        inquiry = db.execute("""SELECT version,answer,answered_at,to_whom FROM pharmacy_inquiries
            WHERE patient_id=? AND inquiry_id=? AND status!='withdrawn'""", (patient, links["inquiry_id"])).fetchone()
        if not inquiry or inquiry["version"] != links["inquiry_version"]:
            raise Conflict("version_conflict")
        # The first link, including a retired version of that line, owns subsequent replies.
        origin = db.execute("""SELECT transition_id,coalesce(original_id,entry_id) AS root_id
            FROM pharmacy_discharge_entries WHERE patient_id=? AND inquiry_id=? ORDER BY entry_id LIMIT 1""",
                            (patient, links["inquiry_id"])).fetchone()
        if origin and (origin["transition_id"] != values["transition_id"] or not previous
                       or origin["root_id"] != (previous["original_id"] or previous["entry_id"])):
            raise Conflict("version_conflict")
        # A later reply invalidates the version but must not erase the recipient of the original inquiry.
        data["inquiry_target"] = inquiry["to_whom"]
        if data["answer"] or data["contact"]:
            bad.append("inquiry_id")
    elif links["inquiry_version"]:
        bad.append("inquiry_id")
    if state == "inquiring" and not (data["contact"] or inquiry):
        bad.append("contact")
    witnessed = _observation(db, patient, values, links, data, values["transition_id"], bad)
    if state == "confirmed":
        if not data["evidence"] or not (data["instruction"] or links["prescription_id"]):
            bad.append("evidence")
        for key, source in (("observed", "observed_source"), ("used", "use_source")):
            if key == "observed" and witnessed:
                continue
            if data[key] in ("", "不明", "未確認", "確認できず") or not data[source]:
                bad.append(source)
        if (inquiry and not inquiry["answered_at"]) or (data["contact"] and not data["answer"]):
            bad.append("answer")
        if (data["difference"] or data["contact"] or data["answer"] or inquiry) and not data["reflection"]:
            bad.append("reflection")
    return data


def write(db, body, op, ctx):
    """Append a reviewed revision, binding it to the patient and source versions in one transaction."""
    with transaction(db):
        if (ctx.staff_id is not None and (type(ctx.staff_id) is not int or ctx.staff_id != ctx.actor)
                or "actor" in body and (type(body["actor"]) is not int or body["actor"] != ctx.actor)):
            raise ValueError("actor_required")
        require_actor(db, ctx.actor)
        values = body.get("values")
        if not isinstance(values, dict) or unknown_fields(body, ("actor", "values", "root", "expected_version")):
            raise InvalidFields(["values"])
        patient = record_id(values.get("patient_id"))
        get(db, "patient", patient)
        root = None if body.get("root") is None else record_id(body["root"])
        version = body.get("expected_version")
        previous = _head(db, patient, root, version) if root else None
        if not previous:
            require_same_version({"version": 0}, version)
        bad = []
        transition = optional_positive_id(values, bad, "transition_id")
        if previous and previous["transition_id"] != transition:
            raise Conflict("version_conflict")
        fields = (*_LINE, *_LINKS, "observation_id", "observation_version", "transition_id", "transition_version", "state") if transition else (*_SCHEDULE, *_REFERENCES)
        bad += unknown_fields(values, ("patient_id", "owner_id", "due_on", *fields))
        owner = optional_positive_id(values, bad, "owner_id")
        if owner:
            require_reviewed_staff(db, owner, None, active=True)
        due = values.get("due_on") or None
        if due is not None and not calendar_date(due):
            bad.append("due_on")
        links = {key: optional_positive_id(values, bad, key) for key in _LINKS}
        if transition:
            header = _head(db, patient, transition, values.get("transition_version"))
            if header["transition_id"] is not None:
                raise InvalidFields(["transition_id"])
            if values.get("state") in ("confirmed", "excluded"):
                _references(db, patient, ctx.care_events, json.loads(header["details"]), bad)
            details = _line(db, patient, values, links, previous, ctx.actor, ctx.registry, bad)
        else:
            details = _schedule(values, previous, bad) | _references(db, patient, ctx.care_events, values, bad)
        if bad:
            raise InvalidFields(bad)
        row = dict(patient_id=patient, original_id=root, previous_id=previous["entry_id"] if previous else None,
                   version=version + 1, transition_id=transition, transition_version=values.get("transition_version"),
                   state=values.get("state", "schedule"), owner_id=owner, due_on=due, **links,
                   details=json.dumps(details, ensure_ascii=False), actor_staff_id=ctx.actor, created_at=time.time())
        keys = ",".join(row)
        entry = db.execute(f"INSERT INTO pharmacy_discharge_entries({keys}) VALUES({','.join('?' for _ in row)})",
                           tuple(row.values())).lastrowid
        record = {"entry_id": entry, "root_id": root or entry, "patient_id": patient, "version": version + 1}
        audit(db, ctx.actor, "pharmacy.discharge.save", entry, None, {**record, "previous_id": row["previous_id"]})
        return {"record": record}
