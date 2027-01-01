"""訪問先で確認した現物の範囲と出所。受領・残薬・服用・評価を更新しない。"""
from collections import Counter
from datetime import date, datetime
import hashlib
import json
import time
import uuid

import homecare_auth
import homecare_links
import homecare_records as records
from homecare_store import Conflict, audit, transaction
import homecare_write_requests
from mcs_util import positive
from pharmacy_episodes import EPISODE_KINDS
import pharmacy_prescriptions
from pharmacy_receipts import local_minute
from pharmacy_staff import require_pharmacist
from pharmacy_state_comparisons import unobserved
from pharmacy_usage import TIMING_WORDS
from site_time import JST

_CHOICES = {"source": ("direct", "self", "family", "facility", "unknown"),
            "place_kind": ("calendar", "bag", "box", "other"),
            "timing": (*TIMING_WORDS, "prn", "unknown"),
            "result": ("set", "empty", "unclear")}
_LINE = ("prescription_id", "prescription_version", "position")
_IDS = (*_LINE, "item_key", "item_version")
_MEMBER = (*_LINE, "instruction_version")
_LIVE = "NOT EXISTS(SELECT 1 FROM pharmacy_home_observations n WHERE n.supersedes=o.observation_id)"


def _identity(target):
    return tuple(target.get(k) for k in _IDS)


def _target_digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def archived_target(course, line):
    """観察当時と同じ保存列で照合する。現在の処方や薬名からは補わない。"""
    bad = []
    raw = {k: v for k, v in line.items() if k != "position"}
    clean = pharmacy_prescriptions._clean_line(raw, bad, "line")
    if bad or clean != raw:
        return None
    stored = dict(zip(pharmacy_prescriptions.LINE_FIELDS, pharmacy_prescriptions._stored_values(clean), strict=True))
    for field in ("one_pack", "mixing"):
        if stored[field] is True:
            stored[field] = 1
    stored.update(patient_id=course["patient_id"], prescription_id=course["prescription_id"],
                  prescription_version=course["version"], institution=course["institution"],
                  issued_on=course["issued_on"])
    return stored


def _catalog(db, patients, refs=None):
    """Bind the actual displayed line, not only the drug name or position. Limit history reads to referenced IDs."""
    scope = json.dumps(list(patients))
    catalog = {}
    for key, query in (
            ("prescription_id", """SELECT p.patient_id,p.version AS prescription_version,p.institution,p.issued_on,
                   p.instruction_version,l.*
               FROM pharmacy_prescriptions p JOIN pharmacy_prescription_lines l USING(prescription_id)
               WHERE p.patient_id IN (SELECT value FROM json_each(?)) AND p.voided_at IS NULL
                 AND (p.instruction_version IS NULL OR EXISTS (
                     SELECT 1 FROM pharmacy_instruction_versions v WHERE v.owner_kind='prescription'
                       AND v.owner_id=p.prescription_id AND v.patient_id=p.patient_id AND v.version=p.instruction_version))"""),
            ("item_key", """SELECT patient_id,item_key,version AS item_version,drug_name,code_system,drug_code,
               storage,quantity,unit FROM pharmacy_residual_items
               WHERE patient_id IN (SELECT value FROM json_each(?)) AND removed=0""")):
        args = [scope]
        if refs is not None:
            ids = {t[key] for t in refs if t.get(key)}
            if not ids:
                continue
            query += f" AND {'p.' if key == 'prescription_id' else ''}{key} IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(sorted(ids)))
        for result in db.execute(query, args):
            row = dict(result)
            # Keep the exact digest of pre-packet observations and open forms.
            edition = row.pop("instruction_version", None)
            digest = _target_digest(row)
            target = {k: row.get(k) for k in (*_IDS, "drug_name", "dose", "usage", "institution", "issued_on", "storage")}
            target.update(drug_code=row["drug_code"], code_system=row["code_system"])
            if key == "prescription_id":
                target["instruction_version"] = edition
                if row["dosage"]:
                    line = pharmacy_prescriptions._line(row, for_review=True)
                    if line["direction"]:
                        target.update(dosage=line["dosage"], direction={"form": line["direction"]["form"]})
            catalog[(row["patient_id"], _identity(target))] = {**target, "digest": digest}
    return catalog


def _rows(db, where, args, *, include_old=False, include_packet=False, include_instruction=False):
    condition = "" if include_old else f" AND o.cancelled=0 AND {_LIVE}"
    rows = [dict(r) for r in db.execute(f"""
        SELECT o.*,s.name AS actor_name,v.visit_date,v.version AS current_visit_version,v.status='cancelled' AS visit_cancelled,
               ({_LIVE} AND o.cancelled=0) AS current
        FROM pharmacy_home_observations o JOIN visits v USING(patient_id,visit_id)
        JOIN staff s ON s.staff_id=o.actor_staff_id
        WHERE {where}{condition} ORDER BY o.observation_id DESC""", args)]
    for row in rows:
        row["targets"] = json.loads(row["targets"])
        # Other views reuse whole observation rows, sometimes for just one drug or day.
        packet = row.pop("packet", None)
        if include_packet:
            row["packet"] = json.loads(packet) if packet is not None else None
    catalog = _catalog(db, {r["patient_id"] for r in rows}, [t for r in rows for t in r["targets"]])
    for row in rows:
        row["current"] = bool(row["current"])
        for target in row["targets"]:
            actual = catalog.get((row["patient_id"], _identity(target)))
            target["stale"] = (not actual or actual["digest"] != target["digest"] or
                               ("instruction_version" in target and actual.get("instruction_version") != target["instruction_version"]))
            if not include_packet and not include_instruction:
                target.pop("instruction_version", None)
        row["stale"] = bool(row["visit_cancelled"] or row["recorded_visit_date"] != row["visit_date"]
                            or any(t["stale"] for t in row["targets"]))
        row["witnessed"] = bool(row["current"] and not row["stale"] and row["targets"] and row["starts_on"]
                                and row["timing"] in TIMING_WORDS and row["source"] == "direct"
                                and row["result"] != "unclear")
    return rows


def history(db, patient, *, start=None, end=None, visit=None, prescription=None, include_old=False,
            include_instruction=False, include_packet=False):
    """範囲内の患者に限る。期間は両端を含む。時点・日不詳を任意の日へ割り当てない。"""
    clauses, args = ["o.patient_id=?"], [records.record_id(patient)]
    if start or end:
        clauses.append("o.starts_on!=''")
        for bound, column in ((start, "o.ends_on>="), (end, "o.starts_on<=")):
            if bound is not None:
                if not records.calendar_date(bound):
                    raise ValueError("bad_request")
                clauses.append(column + "?")
                args.append(bound)
    if visit is not None:
        clauses.append("o.visit_id=?")
        args.append(records.record_id(visit))
    if prescription is not None:
        clauses.append("EXISTS(SELECT 1 FROM json_each(o.targets) WHERE json_extract(value,'$.prescription_id')=?)")
        args.append(records.record_id(prescription))
    return _rows(db, " AND ".join(clauses), args, include_old=include_old,
                 include_instruction=include_instruction, include_packet=include_packet)


def current(db, patient, observation_id, version):
    rows = _rows(db, "o.patient_id=? AND o.observation_id=?", (records.record_id(patient), records.record_id(observation_id)))
    if not rows or rows[0]["stale"]:
        raise Conflict("version_conflict")
    records.require_same_version(rows[0], version)
    return rows[0]


def needs_review(row, day):
    """訪問の変更後も記録時の日付で判定する。不明な日付を新しい予定日で補わない。"""
    if row["witnessed"] or row["visit_cancelled"] or not row["current"]:
        return False
    return not day or all(not value or value <= day for value in (row["recorded_visit_date"], row["starts_on"]))


def pending_counts(db, patients, *, day=None, current=None):
    """呼出元が閲覧範囲を確認した患者だけを一括照会。申告や旧版は現認に繰り上げない。"""
    ids = [records.record_id(p) for p in patients]
    if not ids:
        return {}
    where = "o.patient_id IN (SELECT value FROM json_each(?)) AND v.status!='cancelled'"
    args = [json.dumps(ids)]
    if day is not None:
        if not records.calendar_date(day):
            raise records.InvalidFields(["day"])
        where += " AND o.starts_on<=?"
        args.append(day)
    rows = [r for r in _rows(db, where, args) if needs_review(r, day)]
    if current is not None:
        # A stale reference still needs review, but its instructions cannot follow a different date or drug.
        current.update((r["patient_id"], str(r["observation_id"]), str(r["version"])) for r in rows if not r["stale"])
    return dict(Counter(r["patient_id"] for r in rows))


def groups(rows):
    """表示のみ。同一訪問で同じ人が同じ対象・出所・結果を確認した連続日のみを束ねる。"""
    buckets = {}
    for row in rows:
        key = tuple(row[k] for k in ("patient_id", "visit_id", "actor_staff_id", "place_kind", "place", "timing",
                                     "result", "source"))
        if (row.get("packet") or not row["current"] or row["stale"] or not row["starts_on"]
                or not row["targets"] or row["timing"] not in TIMING_WORDS):
            key += (row["observation_id"],)
        key += (tuple(sorted(t["digest"] for t in row["targets"])),)
        buckets.setdefault(key, []).append(row)
    result = []
    for bucket in buckets.values():
        group = None
        for row in sorted(bucket, key=lambda r: r["starts_on"]):
            if group and (date.fromisoformat(row["starts_on"]) - date.fromisoformat(group["ends_on"])).days == 1:
                group["ends_on"] = row["ends_on"]
                group["ids"].append(row["observation_id"])
            else:
                group = {"ids": [row["observation_id"]], "starts_on": row["starts_on"], "ends_on": row["ends_on"]}
                result.append(group)
    return sorted(result, key=lambda g: max(g["ids"]), reverse=True)


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    records.get(db, "patient", patient)
    rows = _rows(db, "o.patient_id=?", (patient,), include_old=True, include_packet=True)
    visits = [dict(v) for v in db.execute("""SELECT visit_id,version,staff_id,visit_date,start_time,kind FROM visits
              WHERE patient_id=? AND status!='cancelled' ORDER BY visit_date DESC,start_time DESC,visit_id DESC""",
                                         (patient,)) if v["kind"] in EPISODE_KINDS]
    return {"patient_id": patient, "visits": visits, "items": rows, "groups": groups(rows),
            "targets": list(_catalog(db, [patient]).values())}


def _targets(db, patient, selected):
    if not isinstance(selected, list) or len(selected) > 60:
        raise records.InvalidFields(["targets"])
    seen = set()
    for target in selected:
        if not isinstance(target, dict) or records.unknown_fields(target, (*_IDS, "digest")):
            raise records.InvalidFields(["targets"])
        for key in _IDS:
            if target.get(key) is not None and type(target[key]) is not int:
                raise records.InvalidFields(["targets"])
        if _identity(target) in seen:
            raise records.InvalidFields(["targets"])
        seen.add(_identity(target))
    catalog = _catalog(db, [patient], selected)
    saved = []
    for target in selected:
        exact = catalog.get((patient, _identity(target)))
        if not exact or exact["digest"] != target.get("digest"):
            raise Conflict("version_conflict")
        saved.append(exact)
    return saved


def _packet(value, observation, targets):
    """One explicitly observed composition. Neither the selection nor the prescription defines a packet."""
    if value is None:
        return None
    if (not isinstance(value, dict) or records.unknown_fields(value, ("members", "packets_per_dose", "starts_on", "ends_on"))
            or observation["source"] != "direct" or observation["result"] != "set"
            or observation["precision"] == "unknown" or observation["timing"] not in TIMING_WORDS
            or unobserved(observation["place"].casefold())
            or observation["place"] in ("不詳", "場所不明", "確認できず", "?", "？")):
        raise records.InvalidFields(["packet"])
    # A packet can be prepared for future doses, but must already have been seen.
    if observation["observed_at"] > datetime.now(JST).isoformat(timespec="minutes")[:16]:
        raise records.InvalidFields(["observed_at"])
    start, end = value.get("starts_on"), value.get("ends_on")
    count = value.get("packets_per_dose")
    members = value.get("members")
    if (not records.calendar_date(start) or not records.calendar_date(end)
            or not observation["starts_on"] <= start <= end <= observation["ends_on"]
            or count is not None and (type(count) is not int or not 1 <= count <= 20)
            or not isinstance(members, list) or not 1 <= len(members) <= len(targets)):
        raise records.InvalidFields(["packet"])
    # The already checked patient, version, stored position and digest bind each member to one selected line.
    available = {tuple(t[k] for k in _MEMBER) for t in targets if t["prescription_id"] is not None}
    for member in members:
        if (not isinstance(member, dict) or member.keys() != set(_MEMBER)
                or not all(positive(member[k]) for k in _LINE)
                or member["instruction_version"] is not None and not positive(member["instruction_version"])):
            raise records.InvalidFields(["packet"])
        key = tuple(member[k] for k in _MEMBER)
        if key not in available:
            raise Conflict("version_conflict")
        available.remove(key)
    return dict(packet_id=uuid.uuid4().hex, members=members, packets_per_dose=count, starts_on=start, ends_on=end)


def _fields(db, patient, values):
    bad = records.unknown_fields(values, ("patient_id", "visit_id", "visit_version", "targets", "place", "note",
                                          "observed_at", "precision", "starts_on", "ends_on", "packet", *_CHOICES))
    data = {k: values.get(k) for k in _CHOICES}
    bad += [k for k in _CHOICES if data[k] not in _CHOICES[k]]
    if data["source"] == "unknown" and data["result"] != "unclear":
        bad.append("result")
    data["place"] = records.text_field(values, bad, "place", 80, required=True)
    data["note"] = records.text_field(values, bad, "note", 300)
    observed, precision = values.get("observed_at", ""), values.get("precision")
    if not ((precision == "minute" and local_minute(observed)) or (precision == "day" and records.calendar_date(observed))
            or (precision == "unknown" and observed == "")):
        bad.append("observed_at")
    start, end = values.get("starts_on", ""), values.get("ends_on", "")
    if not (start == end == "" or records.calendar_date(start) and records.calendar_date(end) and start <= end):
        bad.append("starts_on")
    if bad:
        raise records.InvalidFields(bad)
    data.update(starts_on=start, ends_on=end, observed_at=observed, precision=precision)
    targets = _targets(db, patient, values.get("targets"))
    return dict(data, targets=targets, packet=_packet(values.get("packet"), data, targets))


def _append(db, body, ctx, patient, visit, visit_date):
    previous = body.get("supersedes")
    cancelled = body.get("cancelled", False)
    if type(cancelled) is not bool or cancelled and previous is None:
        raise records.InvalidFields(["cancelled"])
    bad = []
    reason = records.text_field(body, bad, "reason", 200, required=previous is not None)
    if bad or previous is None and reason:
        raise records.InvalidFields(["reason"])
    old = None
    if previous is not None:
        rows = _rows(db, "o.patient_id=? AND o.visit_id=? AND o.observation_id=?",
                     (patient, visit, records.record_id(previous)), include_packet=True)
        if not rows:
            raise Conflict("version_conflict")
        old = rows[0]
    records.require_same_version(old or {"version": 0}, body.get("expected_version"))
    values = body["values"]
    if cancelled:
        if records.unknown_fields(values, ("patient_id", "visit_id", "visit_version")):
            raise records.InvalidFields(["values"])
        fields = {k: old[k] for k in (*_CHOICES, "starts_on", "ends_on", "observed_at", "precision", "place", "note")}
        fields["targets"] = [{k: v for k, v in t.items() if k != "stale"} for t in old["targets"]]
        fields["packet"] = old["packet"]
    else:
        if old and old["packet"] is not None and "packet" not in values:
            raise ValueError("stale_client")
        fields = _fields(db, patient, values)
    fields["targets"] = json.dumps(fields["targets"], ensure_ascii=False)
    if fields["packet"] is not None:
        fields["packet"] = json.dumps(fields["packet"], ensure_ascii=False)
    row = dict(patient_id=patient, visit_id=visit, visit_version=values["visit_version"], actor_staff_id=ctx.actor,
               recorded_visit_date=visit_date, supersedes=previous, version=body["expected_version"] + 1,
               cancelled=int(cancelled), reason=reason, created_at=time.time(), **fields)
    ident = db.execute(f"INSERT INTO pharmacy_home_observations({','.join(row)}) VALUES({','.join('?' for _ in row)})",
                       tuple(row.values())).lastrowid
    record = {"observation_id": ident, "version": row["version"]}
    audit(db, ctx.actor, "pharmacy.home-observation.save", ident, None,
          {**record, "patient_id": patient, "visit_id": visit, "supersedes": previous, "cancelled": cancelled})
    return {"record": record}


def write(db, body, op, ctx):
    """権限・対象訪問を再送時にも照合。職員は事実を記録でき、他の人の訂正は薬剤師に限る。"""
    with transaction(db):
        homecare_auth.require_level("nonclinical_write")
        if (type(body.get("actor")) is not int or body["actor"] != ctx.actor
                or ctx.staff_id is not None and ctx.staff_id != ctx.actor):
            raise ValueError("actor_required")
        records.require_actor(db, ctx.actor)
        if not records.qualifications(db, ctx.actor):
            raise ValueError("not_qualified")
        values = body.get("values")
        if not isinstance(values, dict) or records.unknown_fields(
                body, ("actor", "values", "supersedes", "expected_version", "reason", "cancelled", "request_key")):
            raise records.InvalidFields(["values"])
        patient, visit = records.record_id(values.get("patient_id")), records.record_id(values.get("visit_id"))
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        row = db.execute("""SELECT version,staff_id,kind,status,visit_date FROM visits WHERE patient_id=? AND visit_id=?""",
                         (patient, visit)).fetchone()
        if not row or row["status"] == "cancelled" or row["kind"] not in EPISODE_KINDS:
            raise Conflict("version_conflict")
        records.require_same_version(row, values.get("visit_version"))
        if row["staff_id"] != ctx.actor:
            raise Conflict("version_conflict")
        if body.get("supersedes") is not None:
            previous = db.execute("""SELECT actor_staff_id FROM pharmacy_home_observations
                WHERE patient_id=? AND visit_id=? AND observation_id=?""",
                                  (patient, visit, records.record_id(body["supersedes"]))).fetchone()
            if not previous:
                raise Conflict("version_conflict")
            if previous[0] != ctx.actor:
                require_pharmacist(db, ctx.actor, ctx.registry)
        answer = homecare_write_requests.once(
            db, "pharmacy/" + op, body, lambda clean: _append(db, clean, ctx, patient, visit, row["visit_date"]),
            staff_id=ctx.staff_id, allowed=ctx.allowed, registry=ctx.registry)
        # The UI checks the patient; the stored replay receipt itself needs only the observation ID and version.
        return {"record": dict(answer["record"], patient_id=patient)}
