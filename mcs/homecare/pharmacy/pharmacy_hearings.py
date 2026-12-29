"""聞き取った言葉の範囲、話者、時期と用途。原文は既存の訪問・メモ・連絡からその都度照合する。"""
import json
import time
from collections import defaultdict
from contextlib import nullcontext

import homecare_links
import pharmacy_hearing_origins as origins
import pharmacy_hearing_spans as spans
from homecare_auth import require_level
from homecare_records import (InvalidFields, calendar_date, qualifications, record_id, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit, read_snapshot, transaction
from homecare_visits import CARE_VISITS
from pharmacy_memo_draft import sentences
from pharmacy_record_fields import LABELS, TEXT_LIMITS
from pharmacy_staff import require_pharmacist

PURPOSES = ("record", "profile", "plan", "doctor", "care_manager", "carryover", "schedule", "dispensing", "organize")
PEOPLE = ("patient", "family", "staff", "other", "unknown")
KINDS = ("statement", "observation", "plan", "assessment")
ORIGIN = ("source_kind", "source_id", "source_version", "field", "source_digest")
CLASSIFICATION = ("speaker", "speaker_name", "subject", "subject_name", "kind", "certainty",
                  "observed_on", "starts_on", "ends_on", "purposes")
_SPAN = ("start", "end")
_TABLE = "pharmacy_hearing_facts"


# Neither a permission change nor a new correction number makes a different statement.
FACT_IDENTITY = ("patient_id", "visit_id", "visit_date", *ORIGIN, *_SPAN, *(k for k in CLASSIFICATION if k != "purposes"))


def same_fact_sql(left, right=None, *, overlapping=False):
    """The patient has one identity. For other speakers and subjects the name can distinguish people."""
    clauses = []
    if overlapping:
        clauses.extend((f"{left}.start<{right}.end", f"{left}.end>{right}.start"))
    for key in FACT_IDENTITY:
        if overlapping and key in (*_SPAN, "kind", "certainty", "starts_on", "ends_on"):
            continue
        value = f"{right}.{key}" if right else "?"
        match = f"{left}.{key}={value}"
        if key in ("speaker_name", "subject_name"):
            role = key.removesuffix("_name")
            match = f"({left}.{role}='patient' OR {match})"
        clauses.append(match)
    return " AND ".join(clauses)


def overlapping_facts(db, patient, ids):
    """Same source, person and observation date. A correction replaces the old classification, not a withdrawal."""
    match = same_fact_sql("f", "o", overlapping=True)
    for row in db.execute(f"""
        SELECT f.fact_id AS original,o.fact_id,o.patient_id,o.version,o.start,o.end,o.starts_on,o.ends_on,
               o.visit_date,o.purposes,o.withdrawn FROM json_each(?) picked
        JOIN pharmacy_hearing_facts f ON f.fact_id=picked.value AND f.patient_id=?
        JOIN pharmacy_hearing_facts o ON o.fact_id<>f.fact_id AND {match}
        WHERE NOT EXISTS (SELECT 1 FROM pharmacy_hearing_facts n WHERE n.supersedes=o.fact_id)
        ORDER BY f.fact_id,o.start,o.end""", (json.dumps(list(ids)), patient)):
        yield dict(row) | {"purposes": json.loads(row["purposes"])}


def _source(kind, ident, version, field, body, visit, recorded, confirmed=False):
    return dict(source_kind=kind, source_id=ident, source_version=version, field=field, body=body, visit_id=visit,
                source_digest=origins.digest([kind, ident, version, field, body]), recorded_at=recorded, confirmed=confirmed,
                label=LABELS[field] if kind == "record" else {
                    "memo": "訪問メモ", "contact": "連絡", "observation": "現物の記録", "transcript": "訪問会話の文字起こし",
                }[kind])


def _sources(db, patient, visits, kinds, *, ctx=None, internal_check=False):
    """候補の表示・選択・照合で、訪問記録を経由した会話にも同じ閲覧条件を適用する。"""
    import pharmacy_transcript_sources as transcript_sources

    actor_context = getattr(ctx, "actor_context", None)
    curation = transcript_sources._resolve_curation_module() if kinds & {"record", "transcript"} else None
    can_read_conversation = (internal_check and actor_context is None) or (
        curation is not None and curation._session_valid(db, actor_context, time.time())
        and homecare_links.patient_in_scope(db, patient, getattr(ctx, "allowed", None))
    )
    ids = json.dumps(sorted(visits))
    args = (patient, ids)
    if "memo" in kinds:
        for row in db.execute(
                "SELECT m.* FROM visit_memos m WHERE m.patient_id=? AND m.visit_id IN (SELECT value FROM json_each(?)) "
                "AND m.memo_id=(SELECT MAX(n.memo_id) FROM visit_memos n WHERE n.visit_id=m.visit_id)", args):
            yield _source("memo", row["memo_id"], row["memo_id"], "body", row["body"], row["visit_id"],
                          row["written_at"]) | {"written_by": row["written_by"]}
    if "record" in kinds:
        records = {row["record_id"]: row for row in db.execute(
            "SELECT * FROM pharmacy_visit_records WHERE patient_id=? AND visit_id IN (SELECT value FROM json_each(?))",
            args)}
        held = spans.reserved(records, spans.record_uses(db, records))
        memos = defaultdict(list)
        for fact in origins.classified(db, records, memos_only=True):
            memos[fact["record_id"]].append(fact)
        for key, row in records.items():
            for _, field, ranges, _ in origins.protected(memos[key], row):
                held[key, field].extend(ranges)
            hide_conversation = not can_read_conversation and transcript_sources.record_has_transcript_provenance(db, key)
            for field in TEXT_LIMITS:
                if row[field]:
                    if hide_conversation and transcript_sources.record_has_transcript_provenance(db, key, field=field):
                        continue
                    source = _source("record", key, row["version"], field, row[field], row["visit_id"],
                                     row["updated_at"], row["status"] == "confirmed")
                    if (key, field) in held:
                        source["reserved"] = spans.covered(row[field], held[key, field])
                    yield source
    if "contact" in kinds:
        for row in db.execute(
                "SELECT c.*,coalesce(v.visit_id,c.visit_id) AS owner FROM contact_logs c "
                "LEFT JOIN contact_log_visits v USING(contact_id) WHERE c.patient_id=? "
                "AND coalesce(v.visit_id,c.visit_id) IN (SELECT value FROM json_each(?)) "
                "AND (c.visit_id IS NULL OR v.visit_id IS NULL OR v.visit_id=c.visit_id) AND c.memo<>'' "
                "AND c.reverses_id IS NULL AND c.settles_id IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM contact_logs x WHERE x.reverses_id=c.contact_id)", args):
            yield _source("contact", row["contact_id"], row["contact_id"], "memo", row["memo"], row["owner"], row["created_at"])
    if "observation" in kinds:
        import pharmacy_home_observations
        for row in pharmacy_home_observations.history(db, patient, visit=next(iter(visits)) if len(visits) == 1 else None):
            if row["visit_id"] in visits and row["current"] and not row["stale"] and not row["cancelled"] and row["note"]:
                yield _source("observation", row["observation_id"], row["version"], "note", row["note"], row["visit_id"],
                              row["created_at"])
    if "transcript" in kinds and can_read_conversation:
        # 訂正のある発言は最新の確認版だけを出典にする。古い版の聞き取りは、履歴で失効として示す。
        corrected = curation is not None and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_transcript_corrections'").fetchone()
        for row in db.execute(
                "SELECT a.audio_id,a.visit_id,a.created_at,t.version AS transcript_version,s.n AS segment_n,s.text "
                "FROM visit_audio a JOIN visit_transcripts t USING(audio_id) "
                "JOIN visit_transcript_segments s USING(audio_id) "
                "WHERE a.patient_id=? AND a.visit_id IN (SELECT value FROM json_each(?)) "
                "AND t.state='ready' ORDER BY a.audio_id,s.n", args):
            version, body = 0, row["text"]
            corrections = db.execute(
                "SELECT * FROM visit_transcript_corrections "
                "WHERE audio_id=? AND transcript_version=? AND segment_n=? ORDER BY version",
                (row["audio_id"], row["transcript_version"], row["segment_n"])).fetchall() if corrected else []
            if corrections:
                version = corrections[-1]["version"]
                try:
                    body, _ = curation._build_confirmed_text(body, curation._replay_corrections(corrections)[0])
                except Conflict:
                    continue
            yield _source("transcript", row["audio_id"], row["transcript_version"],
                          transcript_sources.format_transcript_field(row["segment_n"], version), body,
                          row["visit_id"], row["created_at"])


def _visit(db, patient, visit):
    row = db.execute(f"SELECT visit_id,visit_date,version FROM {CARE_VISITS} WHERE patient_id=? AND visit_id=? "
                     "AND kind GLOB 'pharmacy.*' AND status!='cancelled'", (patient, visit)).fetchone()
    if row is None:
        raise InvalidFields(["visit"])
    return dict(row)


def _facts(db, patient, *, visit=None, ident=None, ids=None, history=False):
    filters, args = ["f.patient_id=?"], [patient]
    for key, value in (("visit_id", visit), ("fact_id", ident)):
        if value is not None:
            filters.append(f"f.{key}=?")
            args.append(value)
    if ids is not None:
        filters.append("f.fact_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted({record_id(i) for i in ids})))
    if not history:
        filters.append("next.fact_id IS NULL AND f.withdrawn=0")
    return [dict(row) for row in db.execute(
        f"SELECT f.*,s.name AS author,v.visit_date AS current_date_of_visit,v.version AS current_visit_version,next.fact_id AS replaced_by "
        f"FROM {_TABLE} f JOIN {CARE_VISITS} v ON v.patient_id=f.patient_id AND v.visit_id=f.visit_id "
        f"JOIN staff s ON s.staff_id=f.actor LEFT JOIN {_TABLE} next ON next.supersedes=f.fact_id "
        "WHERE v.kind GLOB 'pharmacy.*' AND v.status!='cancelled' AND " + " AND ".join(filters) + " ORDER BY f.fact_id DESC", args)]


def _key(row):
    return tuple(row[key] for key in ("visit_id", *ORIGIN))


def _reserved(original, start, end):
    return any(a < end and start < b for a, b in original.get("reserved", ()))


def _checked(rows, sources, purpose=None, history=False):
    originals = {_key(src): src for src in sources}
    result = []
    for item in rows:
        item.pop("identity_key")
        item["purposes"] = json.loads(item["purposes"])
        if purpose and purpose not in item["purposes"]:
            continue
        original = originals.get(_key(item))
        stale = (item["withdrawn"] or item["replaced_by"] or not original or item["end"] > len(original["body"])
                 or item["visit_date"] != item["current_date_of_visit"] or _reserved(original, item["start"], item["end"]))
        if stale:
            if history:
                result.append({k: item[k] for k in ("fact_id", "version", "visit_id", "patient_id", "source_kind", "source_id",
                                                   "source_version", "field", "start", "end", "replaced_by", "withdrawn",
                                                   "supersedes", "created_at")} | {"stale": True})
            continue
        item.update(quote=original["body"][item["start"]:item["end"]], recorded_at=original["recorded_at"],
                    confirmed=original["confirmed"], stale=False)
        result.append(item)
    return result


def _reusable(db, checked, *, purpose=None, ctx=None, internal_check=False):
    if not any(item["source_kind"] == "transcript" for item in checked):
        return checked
    import pharmacy_transcript_sources as transcript_sources

    return [item for item in checked if transcript_sources.hearing_fact_reusable(
        db, item, purpose=purpose, actor_context=getattr(ctx, "actor_context", None),
        allowed=getattr(ctx, "allowed", None), internal_check=internal_check,
    )]


def available(db, patient, purpose, *, visit=None, ids=None, ctx=None, internal_check=False):
    """画面で再利用できる出典。会話はサインイン必須。内部での照合だけは呼出元が明示する。"""
    if purpose not in PURPOSES:
        raise InvalidFields(["purpose"])
    rows = _facts(db, patient, visit=visit, ids=ids)
    rows = [row for row in rows if purpose in json.loads(row["purposes"])]
    sources = _sources(db, patient, {r["visit_id"] for r in rows}, {r["source_kind"] for r in rows},
                       ctx=ctx, internal_check=internal_check)
    checked = _checked(rows, sources, purpose)
    return _reusable(db, checked, purpose=purpose, ctx=ctx, internal_check=internal_check)


def adopted_facts(db, patient, ids):
    """Historical receipts may keep an immutable memo prefix. New choices always require the latest memo."""
    rows = _facts(db, patient, ids=ids)
    if not rows:
        return []
    visits = {r["visit_id"] for r in rows}
    kinds = {r["source_kind"] for r in rows}
    sources = list(_sources(db, patient, visits, kinds - {"memo"}, internal_check=True))
    memos = sorted({r["source_id"] for r in rows if r["source_kind"] == "memo"})
    if memos:
        # Every intervening revision must preserve the complete original as separate lines. A later restoration
        # after a replacement does not prove continuity, even when it contains exactly the same sentence.
        for row in db.execute(
                "SELECT m.* FROM visit_memos m WHERE m.patient_id=? AND m.memo_id IN (SELECT value FROM json_each(?)) "
                "AND NOT EXISTS (SELECT 1 FROM visit_memos n WHERE n.visit_id=m.visit_id AND n.memo_id>m.memo_id "
                "AND (n.patient_id<>m.patient_id OR (n.body<>m.body AND substr(n.body,1,length(m.body)+1)<>m.body||char(10))))",
                (patient, json.dumps(memos))):
            sources.append(_source("memo", row["memo_id"], row["memo_id"], "body", row["body"], row["visit_id"],
                                   row["written_at"]))
    return _reusable(db, _checked(rows, sources), internal_check=True)


def current(db, patient, fact_id, version, purpose):
    """Fail closed on a superseded fact, changed source, revoked use or mismatched version."""
    if purpose not in PURPOSES:
        raise InvalidFields(["purpose"])
    row = live_fact(db, patient, fact_id)
    require_same_version(row, version)
    if purpose in row["purposes"]:
        return row
    raise Conflict("version_conflict")


def live_fact(db, patient, fact_id):
    """Check one source after the caller has authorised the staff member and patient."""
    rows = _facts(db, patient, ident=record_id(fact_id))
    if rows:
        row = rows[0]
        valid = _checked(rows, _sources(db, patient, {row["visit_id"]}, {row["source_kind"]}, internal_check=True))
        if valid:
            return valid[0]
    raise Conflict("version_conflict")


def read(db, params, ctx):
    patient = record_id(params.get("patient"))
    visit = record_id(params["visit"]) if "visit" in params else None
    ident = record_id(params["id"]) if "id" in params else None
    purpose = params.get("purpose")
    if purpose is not None and purpose not in PURPOSES:
        raise InvalidFields(["purpose"])
    editing = params.get("sources") == "1"
    if editing and (not visit or purpose or ident):
        raise InvalidFields(["visit"])
    with nullcontext() if db.in_transaction else read_snapshot(db):
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        staff = (ctx.actor_context or {}).get("staff_id")
        if staff is None and "actor" not in params or staff is not None and (
                type(staff) is not int or "actor" in params and record_id(params["actor"]) != staff):
            raise ValueError("actor_required")
        actor = record_id(staff if staff is not None else params["actor"])
        require_actor(db, actor)
        if not qualifications(db, actor):
            raise ValueError("not_qualified")
        if ident:
            homecare_links.require_row_patient_scope(db, _TABLE, "fact_id", ident, ctx.allowed)
        active = _visit(db, patient, visit) if visit else None
        rows = _facts(db, patient, visit=visit, ident=ident, history=editing)
        kinds = {"memo", "record", "contact", "observation", "transcript"} if editing else {r["source_kind"] for r in rows}
        sources = list(_sources(db, patient, {visit} if visit else {r["visit_id"] for r in rows}, kinds, ctx=ctx))
        result = {"items": _checked(rows, sources, purpose, editing), "patient_id": patient}
        if editing:
            for src in sources:
                src["ranges"] = [[span["start"], span["end"]] for span in sentences(src["body"])]
            result.update(visit=active, sources=sources)
        return result


def _classify(values, original):
    bad = unknown_fields(values, (*ORIGIN, *_SPAN, *CLASSIFICATION, "supersedes", "supplements", "expected_version", "reason"))
    data = {key: original[key] for key in ORIGIN}
    start, end = (values.get(k) for k in _SPAN)
    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(original["body"])
            or not original["body"][start:end].strip()):
        raise InvalidFields(["start", "end"])
    if _reserved(original, start, end):
        raise Conflict("version_conflict")
    data.update(start=start, end=end)
    for key, options in (("speaker", PEOPLE), ("subject", PEOPLE), ("kind", KINDS),
                         ("certainty", ("direct", "reported", "unknown"))):
        if values.get(key) not in options:
            bad.append(key)
        else:
            data[key] = values[key]
    for key in ("speaker_name", "subject_name"):
        data[key] = text_field(values, bad, key, 60)
    for key in ("observed_on", "starts_on", "ends_on"):
        day = values.get(key, "")
        if day != "" and not calendar_date(day):
            bad.append(key)
        else:
            data[key] = day
    if data.get("starts_on") and data.get("ends_on") and data["ends_on"] < data["starts_on"]:
        bad.append("ends_on")
    uses = values.get("purposes")
    if not isinstance(uses, list) or any(item not in PURPOSES for item in uses):
        bad.append("purposes")
    if bad:
        raise InvalidFields(bad)
    import pharmacy_transcript_sources as transcript_sources

    transcript_sources.validate_hearing_speaker_not_anonymous(
        data["speaker"], data["speaker_name"], subject=data["subject"], subject_name=data["subject_name"],
    )
    data["purposes"] = json.dumps(sorted(set(uses)))
    return data


def insert_fact_tx(db, data):
    """Insert a validated hearing from a note or a transcript in the caller's audit transaction."""
    return db.execute(
        """INSERT INTO pharmacy_hearing_facts (
            patient_id, visit_id, visit_date, visit_version, source_kind, source_id, source_version,
            field, start, end, source_digest, speaker, speaker_name, subject, subject_name, kind,
            certainty, observed_on, starts_on, ends_on, purposes, actor, created_at, supersedes,
            supplements, version, withdrawn, reason, identity_key
        ) VALUES (
            :patient_id, :visit_id, :visit_date, :visit_version, :source_kind, :source_id, :source_version,
            :field, :start, :end, :source_digest, :speaker, :speaker_name, :subject, :subject_name, :kind,
            :certainty, :observed_on, :starts_on, :ends_on, :purposes, :actor, :created_at, :supersedes,
            :supplements, :version, :withdrawn, :reason, :identity_key
        )""", data,
    ).lastrowid


def _append(db, ctx, patient, visit, values, original=None):
    withdrawal = original is None
    previous = values.get("id" if withdrawal else "supersedes")
    supplements = values.get("supplements")
    if previous is not None and supplements is not None:
        raise InvalidFields(["supplements"])
    before = None
    ref = previous if previous is not None else supplements
    if ref is not None:
        rows = _facts(db, patient, visit=visit["visit_id"], ident=record_id(ref), history=True)
        if not rows or rows[0]["withdrawn"]:
            raise InvalidFields(["id"])
        before = rows[0]
        require_same_version(before, values.get("expected_version"))
    if withdrawal and not before:
        raise InvalidFields(["id"])
    bad = []
    reason = text_field(values, bad, "reason", 200, required=previous is not None)
    if bad:
        raise InvalidFields(bad)
    data = ({k: before[k] for k in (*ORIGIN, *_SPAN, *CLASSIFICATION)} if withdrawal else _classify(values, original))
    if previous and before["actor"] != ctx.actor:
        require_pharmacist(db, ctx.actor, ctx.registry)
    for sample in (data, before):
        if sample and (sample["kind"] == "assessment" or {"doctor", "care_manager", "plan", "organize"} &
                       set(json.loads(sample["purposes"]))):
            require_pharmacist(db, ctx.actor, ctx.registry)
            break
    data.update(patient_id=patient, visit_id=visit["visit_id"], visit_date=visit["visit_date"], visit_version=visit["version"],
                supersedes=record_id(previous) if previous is not None else None,
                supplements=record_id(supplements) if supplements is not None else None,
                withdrawn=int(withdrawal), version=before["version"] + 1 if previous is not None else 1, reason=reason)
    # Purpose changes must be explicit corrections, not duplicate selections with wider permission.
    key = origins.digest({k: v for k, v in data.items() if k not in ("purposes", "reason", "visit_version")})
    existing = db.execute(f"SELECT * FROM {_TABLE} WHERE identity_key=?", (key,)).fetchone()
    if existing:
        if (existing["reason"] != reason or existing["purposes"] != data["purposes"] or
                db.execute(f"SELECT 1 FROM {_TABLE} WHERE supersedes=?", (existing["fact_id"],)).fetchone()):
            raise Conflict("version_conflict")
        return existing["fact_id"]
    if before and before["replaced_by"]:
        raise Conflict("version_conflict")
    if not withdrawal:
        # Only an explicit correction may revisit an earlier classification in its own lineage.
        # Retired rows still reserve their identity against a new fact or an unrelated supplement.
        where = same_fact_sql("f")
        duplicate = db.execute(
            f"WITH RECURSIVE prior(id) AS (SELECT ? UNION ALL SELECT p.supersedes FROM {_TABLE} p "
            "JOIN prior ON p.fact_id=prior.id WHERE p.supersedes IS NOT NULL) "
            f"SELECT f.fact_id,f.purposes,f.withdrawn,f.speaker_name,f.subject_name,n.fact_id AS replaced FROM {_TABLE} f "
            f"LEFT JOIN {_TABLE} n ON n.supersedes=f.fact_id WHERE {where} AND f.fact_id NOT IN prior "
            "ORDER BY f.fact_id DESC LIMIT 1", (data["supersedes"] or 0, *[data[k] for k in FACT_IDENTITY])).fetchone()
        if duplicate:
            if (ref is not None or duplicate["replaced"] or duplicate["withdrawn"]
                    or any(duplicate[k] != data[k] for k in ("purposes", "speaker_name", "subject_name"))):
                raise Conflict("version_conflict")
            return duplicate["fact_id"]
    data.update(identity_key=key, actor=ctx.actor, created_at=time.time())
    ident = insert_fact_tx(db, data)
    event = "withdraw" if withdrawal else "save"
    details = {k: data[k] for k in ("patient_id", "visit_id", "version", "supersedes", "supplements", "withdrawn")}
    if not withdrawal:
        details.update(origins.draft_spans(data, original))
    audit(db, ctx.actor, "pharmacy.hearing." + event, ident, None, details)
    return ident


def write(db, body, op, ctx):
    """A multi-selection is atomic. Only ranges picked on the exact server-rendered version may be saved."""
    require_level("clinical_draft")
    if (ctx.staff_id is not None and (type(ctx.staff_id) is not int or ctx.staff_id != ctx.actor)
            or "actor" in body and (type(body["actor"]) is not int or body["actor"] != ctx.actor)):
        raise ValueError("actor_required")
    patient, visit = record_id(body.get("patient")), record_id(body.get("visit"))
    withdraw = op == "hearing.withdraw"
    fields = ("id", "expected_version", "reason") if withdraw else ("facts",)
    if unknown_fields(body, ("actor", "patient", "visit", "expected_visit_version", *fields)):
        raise InvalidFields(["values"])
    with transaction(db):
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        require_actor(db, ctx.actor)
        if not qualifications(db, ctx.actor):
            raise ValueError("not_qualified")
        entry = _visit(db, patient, visit)
        require_same_version(entry, body.get("expected_visit_version"))
        if withdraw:
            ids = [_append(db, ctx, patient, entry, body)]
        else:
            facts = body.get("facts")
            if (not isinstance(facts, list) or not 1 <= len(facts) <= 50 or
                    any(not isinstance(v, dict) or type(v.get("source_version")) is not int or
                        type(v.get("source_id")) is not int or any(not isinstance(v.get(k), str)
                         for k in ("source_kind", "field", "source_digest")) for v in facts)):
                raise InvalidFields(["facts"])
            kinds = {v["source_kind"] for v in facts}
            originals = {_key(src): src for src in _sources(db, patient, {visit}, kinds, ctx=ctx)}
            ids = []
            for values in facts:
                src = originals.get(_key(dict(values, visit_id=visit)))
                if src is None:
                    raise Conflict("version_conflict")
                ids.append(_append(db, ctx, patient, entry, values, src))
        return {"record": {"patient_id": patient, "visit_id": visit, "visit_version": entry["version"],
                           "fact_ids": list(dict.fromkeys(ids))}}
