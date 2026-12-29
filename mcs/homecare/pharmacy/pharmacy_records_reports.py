"""構造化薬歴と医師・ケアマネジャーへの報告（#439・#794）。

薬歴は訪問中の下書き入力を許し、確定は薬剤師だけ。確定後の訂正は上書きせず理由つきの訂正版として残す。
定型文だけの記録を避けるため、患者個別の確認結果（patient_specific）を確定の必須にする。残薬なしも明示できる。
報告は確定した薬歴から内容の写しを作り、提供の事実（方法・日・メモ）だけを記録する。送信は人が行う。
保存は少なくとも最終記入日から3年: 削除の機能は作らない。"""
from bisect import bisect_right
import json
import math
import time

import homecare_audio_retention as audio_retention
import homecare_links
import homecare_records as records
import homecare_settings
import homecare_states
import homecare_visits
from homecare_document_render import document, review_digest
from pharmacy_hearing_evidence import report_fields, require_record_current, review_record, shareable
import pharmacy_residuals
import pharmacy_settings
from homecare_store import Conflict, audit, in_values
from mcs_util import positive
import pharmacy_conversation as conversation
import pharmacy_instruction_diff as instruction_diff
import pharmacy_instruction_store as instruction_store
import pharmacy_memo_draft as memo
import pharmacy_prescriptions as prescriptions
from pharmacy_record_fields import CONTACT_FIELDS, LABELS, RECORD_CHOICES, RECORD_FIELDS, TEXT_LIMITS
from pharmacy_staff import require_pharmacist
from snapshot_access import table_exists

# The fields an old-form report (pharmacy_reports) copies, shows and compares. Written out rather than taken from the
# record's fields: a column added to the record must not change the text, digest or source_changed of saved reports.
REPORT_FIELDS = ("adherence", "storage", "leftover", "concurrent", "condition_change", "interactions", "support",
                 "guidance", "consultation", "points", "patient_specific")
RECIPIENT_LIMIT = 100
PROVIDED_NOTE_LIMIT = 200
RECIPIENTS = {"physician": "医師", "caremanager": "ケアマネジャー"}
METHODS = {"hand": "手渡し", "fax": "FAX", "mail": "郵送", "electronic": "電磁的方法", "other": "その他"}
# Older screens omitted the visit timestamp. An explicit null must still fail the identity check.
VISIT_TIME_UNSET = object()
# 薬歴と報告に共通: 確定は一度だけで、下書きへは戻さない。確定した薬歴の訂正と、確定した報告の提供の記録は状態を変えない。
TRANSITIONS = {"draft": frozenset({"confirmed"}), "confirmed": frozenset()}


def _clean_record(db, values, previous=None):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    # Editors predating the new fields send a complete old-form record. Only explicit blanks clear these fields.
    if previous is not None:
        values = {key: previous[key] for key in (*CONTACT_FIELDS, *RECORD_CHOICES)} | values
    bad = []
    row = {}
    for field, options in RECORD_CHOICES.items():
        value = values.get(field, "")
        if not isinstance(value, str) or value not in options:
            bad.append(field)
        row[field] = value
    for field, limit in TEXT_LIMITS.items():
        value = values.get(field, "")
        if field not in CONTACT_FIELDS:
            value = value or ""
        if not isinstance(value, str) or len(value) > limit:
            bad.append(field)
        row[field] = value if isinstance(value, str) else ""
    if bad:
        raise records.InvalidFields(bad)
    if previous is not None and values.get("leftover_none"):
        pharmacy_residuals.require_empty(db, previous["patient_id"], previous["visit_id"])
    return row


def _snapshot(row):
    """The record as a revision keeps it."""
    return {field: row[field] for field in (*RECORD_FIELDS, "leftover_none")}


def _report_snapshot(db, row):
    """The record as an old-form report copies and compares it."""
    values = report_fields(db, row["record_id"], row)
    return {field: values[field] for field in (*REPORT_FIELDS, "leftover_none")}


def _record(db, record_id):
    row = db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=?", (record_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def visit_creation_matches(visit, expected):
    """A reused visit ID can have the same version. Compare the original numeric timestamp without rounding."""
    if expected is VISIT_TIME_UNSET:
        return True
    if type(expected) not in (int, float) or type(expected) is float and not math.isfinite(expected):
        return False
    return visit["created_at"] == expected


def _visit_version(db, visit_id, expected, *, expected_created_at=VISIT_TIME_UNSET):
    if expected is None and expected_created_at is VISIT_TIME_UNSET:  # callers without an interactive visit selection
        return
    visit = db.execute("SELECT version,created_at FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if (visit is None or not visit_creation_matches(visit, expected_created_at)
            or expected is not None and (not positive(expected) or visit["version"] != expected)):
        raise Conflict("version_conflict")


def _record_for_write(db, record_id, expected_version, expected_visit_version):
    """The record checked against the visit and record versions the operator saw; the caller checks its status next."""
    row = _record(db, record_id)
    _visit_version(db, row["visit_id"], expected_visit_version)
    records.require_same_version(row, expected_version)
    return row


def _write_record(db, record_id, cleaned, values):
    """Replace the record's fields and its leftover-none mark, bumping the version."""
    assignments = ",".join(f"{field}=?" for field in RECORD_FIELDS)
    db.execute(f"UPDATE pharmacy_visit_records SET {assignments},leftover_none=?,version=version+1,updated_at=? "
               "WHERE record_id=?",
               (*[cleaned[field] for field in RECORD_FIELDS], 1 if values.get("leftover_none") else 0,
                time.time(), record_id))


def _draft_reference(db, actor, visit_id, request):
    """旧画面の番号1つと、用途ごとに1件の採否を受ける。候補の本文は保存しない。"""
    if request is None:
        return {}
    legacy = positive(request)
    entries = [{"request": request, "fields": {}}] if legacy else request
    if type(entries) is not list or not 1 <= len(entries) <= 2:
        raise records.InvalidFields(["inference_request"])
    decisions = {}
    used = []
    for entry in entries:
        if (type(entry) is not dict or entry.keys() - {"inserted"} != {"request", "fields"} or not positive(entry["request"])
                or type(entry["fields"]) is not dict or not (legacy or entry["fields"])
                or any(k not in memo.FIELDS or v not in ("accepted", "edited", "rejected")
                       for k, v in entry["fields"].items())):
            raise records.InvalidFields(["inference_request"])
        key = entry["request"]
        row = db.execute(
            "SELECT json_extract(a.after_json,'$.purpose') AS purpose,a.entity_id FROM audit_events a "
            "JOIN audit_events r ON r.kind='inference.result' AND r.entity_id=a.entity_id "
            "AND r.actor_staff_id=a.actor_staff_id AND json_extract(r.after_json,'$.request')=a.event_id "
            "WHERE a.event_id=? AND a.actor_staff_id=? AND a.kind='inference.request' "
            "AND json_extract(r.after_json,'$.state')='done'", (key, actor)).fetchone()
        if not row or row["purpose"] in decisions:
            raise records.InvalidFields(["inference_request"])
        purpose = row["purpose"]
        if "inserted" in entry and (purpose != conversation.CODE or entry["inserted"] is not True):
            raise records.InvalidFields(["inference_request"])
        if purpose == memo.CODE:
            if not db.execute("SELECT 1 FROM visit_memos WHERE memo_id=? AND visit_id=?",
                              (row["entity_id"], visit_id)).fetchone():
                raise records.InvalidFields(["inference_request"])
        elif purpose != conversation.CODE or row["entity_id"] != visit_id or legacy:
            raise records.InvalidFields(["inference_request"])
        # 会話の文が他の欄へ移った場合も、確定時に集める依頼番号から外さない。
        if legacy or entry.get("inserted") or any(v != "rejected" for v in entry["fields"].values()):
            used.append(key)
        # 同じ依頼を保存し直しても、最初の採否だけを集計に残す。
        seen = db.execute(
            "SELECT 1 FROM audit_events a,json_each(a.after_json,'$.inference_decisions') d "
            "WHERE a.kind IN ('visit_record.create','visit_record.update') "
            "AND json_extract(d.value,'$.request')=? LIMIT 1", (key,)).fetchone()
        decisions[purpose] = None if seen or legacy else {"request": key, "fields": entry["fields"]}
    result = {"inference_request": used[0]} if used else {}
    if len(used) > 1:
        result["inference_requests"] = used
    recorded = {k: v for k, v in decisions.items() if v}
    if recorded:
        result["inference_decisions"] = recorded
    return result


def _record_transcript_provenance_tx(db, *, patient_id, visit_id, record_id, target_version, actor,
                                     event_kind, reference=None, transcript_refs=()):
    import homecare_transcript_curation as curation
    import pharmacy_transcript_sources as transcript_sources

    ref = reference or {}
    req_ids = list(ref.get("inference_requests") or ())
    if positive(ref.get("inference_request")) and ref["inference_request"] not in req_ids:
        req_ids.insert(0, ref["inference_request"])
    inserted_entries = list(transcript_refs or ())
    # 画面から届いた転記元は、この患者のこの訪問の録音だけを受け付ける。別の録音なら記録ごと保存しない。
    for audio_id in {entry["audio_id"] for entry in inserted_entries if entry.get("audio_id") is not None}:
        if db.execute("SELECT 1 FROM visit_audio WHERE audio_id=? AND patient_id=? AND visit_id=?",
                      (audio_id, patient_id, visit_id)).fetchone() is None:
            raise ValueError("not_found")
    # 採用してから保存するまでに訂正された場合も、見ていない版を確認済みとして扱わない。
    for entry in inserted_entries:
        version = entry.get("correction_version")
        if version is None:
            if entry.get("origin_kind") != "transcript_direct" or entry.get("segment_n") is None:
                continue
            version = 0  # 版を送らない旧画面は認識原文だけを受け付ける。
        view = curation.confirmed_segment_view(
            db, patient_id=patient_id, visit_id=visit_id, audio_id=entry.get("audio_id"),
            transcript_version=entry.get("transcript_version"), segment_n=entry.get("segment_n"),
            internal_check=True,
        )
        excerpt = entry.get("excerpt")
        if (type(version) is not int or version != view["correction_version"]
                or not isinstance(excerpt, str) or not excerpt or excerpt not in view["confirmed_text"]):
            raise Conflict("version_conflict")
    # 会話推論由来・手動引用・既存由来台帳のいずれかがあるときだけ同一取引で由来を継承する。
    has_conv_req = any(
        (r := db.execute(
            "SELECT json_extract(after_json,'$.purpose') AS purpose FROM audit_events "
            "WHERE event_id=? AND kind='inference.request'", (k,),
        ).fetchone()) is None or r["purpose"] != "pharmacy.visit_memo"
        for k in req_ids
    )
    has_prior = (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pharmacy_transcript_provenance'").fetchone() is not None
        and db.execute(
            "SELECT 1 FROM pharmacy_transcript_provenance WHERE target_kind='record' AND target_id=? LIMIT 1",
            (record_id,),
        ).fetchone() is not None
    )
    if not (has_conv_req or inserted_entries or has_prior):
        return
    transcript_sources.carry_draft_insertion_provenance_tx(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        record_id=record_id,
        target_version=target_version,
        actor=actor,
        inference_request_ids=req_ids,
        inserted=bool(has_conv_req or inserted_entries),
        inserted_entries=inserted_entries,
        event_kind=event_kind,
    )


def create_tx(db, values, *, actor, expected_visit_version=None, inference_request=None, transcript_refs=()):
    """Start the structured record of one visit as a draft; drafts are open during the visit."""
    if not db.in_transaction:
        raise RuntimeError("visit record write outside transaction")
    records.require_actor(db, actor)
    row = _clean_record(db, values)
    visit_id, patient_id = values.get("visit_id"), values.get("patient_id")
    # The record belongs to a pharmacy visit of that very patient.
    if not positive(visit_id) or not positive(patient_id) or db.execute(
            f"SELECT 1 FROM {homecare_visits.CARE_VISITS} WHERE visit_id=? AND patient_id=? AND kind GLOB 'pharmacy.*'",
            (visit_id, patient_id)).fetchone() is None:
        raise records.InvalidFields(["visit_id"])
    _visit_version(db, visit_id, expected_visit_version)
    reference = _draft_reference(db, actor, visit_id, inference_request)
    if db.execute("SELECT 1 FROM pharmacy_visit_records WHERE visit_id=?", (visit_id,)).fetchone():
        raise Conflict("version_conflict")
    leftover_none = 1 if values.get("leftover_none") else 0
    if leftover_none:
        pharmacy_residuals.require_empty(db, patient_id, visit_id)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO pharmacy_visit_records(visit_id,patient_id,leftover_none,created_at,updated_at,"
        + ",".join(RECORD_FIELDS) + ") VALUES(?,?,?,?,?" + ",?" * len(RECORD_FIELDS) + ")",
        (visit_id, patient_id, leftover_none, now, now, *[row[field] for field in RECORD_FIELDS]))
    audit(db, actor, "visit_record.create", cursor.lastrowid, None, {"visit_id": visit_id, **reference})
    _record_transcript_provenance_tx(
        db, patient_id=patient_id, visit_id=visit_id, record_id=cursor.lastrowid,
        target_version=1, actor=actor, event_kind="create",
        reference=reference, transcript_refs=transcript_refs,
    )
    return {"record_id": cursor.lastrowid, "visit_id": visit_id, "patient_id": patient_id, "status": "draft",
            "version": 1, **row, "leftover_none": leftover_none}


def update_tx(db, record_id, values, *, expected_version, actor, expected_visit_version=None, inference_request=None,
              removed_hearing_uses=(), transcript_refs=()):
    if not db.in_transaction:
        raise RuntimeError("record write outside transaction")
    records.require_actor(db, actor)
    row = _record_for_write(db, record_id, expected_version, expected_visit_version)
    if row["status"] != "draft":
        raise Conflict("already_confirmed")
    cleaned = _clean_record(db, values, row)
    review = review_record(db, row, cleaned, removed_hearing_uses)
    reference = _draft_reference(db, actor, row["visit_id"], inference_request)
    _write_record(db, record_id, cleaned, values)
    audit(db, actor, "visit_record.update", record_id, None, {"version": expected_version + 1, **reference, **review})
    _record_transcript_provenance_tx(
        db, patient_id=row["patient_id"], visit_id=row["visit_id"], record_id=record_id,
        target_version=expected_version + 1, actor=actor, event_kind="update",
        reference=reference, transcript_refs=transcript_refs,
    )
    return dict(_record(db, record_id))


def confirm_tx(db, registry, record_id, *, expected_version, actor, expected_visit_version=None):
    """Confirm a draft: pharmacists only, and a patient-specific finding is required so the record
    is never boilerplate-only."""
    if not db.in_transaction:
        raise RuntimeError("record write outside transaction")
    require_pharmacist(db, actor, registry)
    row = _record_for_write(db, record_id, expected_version, expected_visit_version)
    if not homecare_states.allows(TRANSITIONS, row["status"], "confirmed"):
        raise Conflict("already_confirmed")
    require_record_current(db, row)
    if row["leftover_none"]:
        pharmacy_residuals.require_empty(db, row["patient_id"], row["visit_id"])
    if not (row["patient_specific"] or "").strip():
        raise records.InvalidFields(["patient_specific"])
    now = time.time()
    db.execute("UPDATE pharmacy_visit_records SET status='confirmed',confirmed_by=?,confirmed_at=?,version=version+1,"
               "updated_at=? WHERE record_id=?", (actor, now, now, record_id))
    references = []
    for event in db.execute("SELECT after_json FROM audit_events WHERE entity_id=? "
                            "AND kind IN ('visit_record.create','visit_record.update') ORDER BY event_id", (record_id,)):
        data = json.loads(event[0])
        for key in data.get("inference_requests", [data.get("inference_request")]):
            if positive(key) and key not in references:
                references.append(key)
    audit(db, actor, "visit_record.confirm", record_id, {"status": "draft"},
          {"status": "confirmed", **({"inference_requests": references} if references else {})})
    _record_transcript_provenance_tx(
        db, patient_id=row["patient_id"], visit_id=row["visit_id"], record_id=record_id,
        target_version=expected_version + 1, actor=actor, event_kind="confirm",
        reference={"inference_requests": references} if references else {},
    )
    # 訪問の録音は、記録を確定したときから保存期間を数える（#1421）。
    audio_retention.mark_confirmed_tx(db, row["visit_id"], now)
    return dict(_record(db, record_id))


def correct_tx(db, record_id, values, *, reason, expected_version, actor, expected_visit_version=None,
               removed_hearing_uses=(), transcript_refs=()):
    """Correct a confirmed record: the correction never overwrites — the previous version is kept
    as a reasoned revision row first, then the fields change."""
    if not db.in_transaction:
        raise RuntimeError("record write outside transaction")
    records.require_actor(db, actor)
    row = _record_for_write(db, record_id, expected_version, expected_visit_version)
    if row["status"] != "confirmed":
        raise Conflict("not_confirmed")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
        raise records.InvalidFields(["reason"])
    cleaned = _clean_record(db, values, row)
    review = review_record(db, row, cleaned, removed_hearing_uses)
    if not cleaned["patient_specific"].strip():
        raise records.InvalidFields(["patient_specific"])  # a confirmed record keeps what made it confirmable
    snapshot = _snapshot(row)
    db.execute("INSERT INTO pharmacy_visit_record_revisions(record_id,version,reason,snapshot_json,actor,created_at) "
               "VALUES(?,?,?,?,?,?)",
               (record_id, row["version"], reason, json.dumps(snapshot, ensure_ascii=False, sort_keys=True),
                actor, time.time()))
    _write_record(db, record_id, cleaned, values)
    audit(db, actor, "visit_record.correct", record_id, None, {"reason": reason, **review})
    _record_transcript_provenance_tx(
        db, patient_id=row["patient_id"], visit_id=row["visit_id"], record_id=record_id,
        target_version=expected_version + 1, actor=actor, event_kind="correct",
        transcript_refs=transcript_refs,
    )
    return dict(_record(db, record_id))


# Keep the same clock as homecare_visits.done() without changing the separate guidance criterion.
_VISIT_ORDER = "ORDER BY v.visit_date DESC, COALESCE(v.actual_start_time,v.start_time) DESC,v.visit_id DESC"


def _patient_rows(db, patient_id, *, visit_id=None, record_id=None):
    """Use the visit chronology, independent of the order in which staff entered the records."""
    query = (
        "SELECT r.*,v.visit_date,v.start_time,v.actual_start_time,v.kind AS visit_kind,v.status AS visit_status,"
        "v.version AS visit_version,v.created_at AS visit_created_at,v.staff_id,s.name AS staff_name "
        "FROM pharmacy_visit_records r JOIN visits v ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id "
        "LEFT JOIN staff s ON v.staff_id=s.staff_id WHERE r.patient_id=? ")
    if record_id is not None:
        return db.execute(query + "AND r.record_id=?", (patient_id, record_id))
    if visit_id is not None:
        return db.execute(query + "AND r.visit_id=?", (patient_id, visit_id))
    return db.execute(query + _VISIT_ORDER, (patient_id,))


def of_patient(db, patient_id, *, visit_id=None, record_id=None):
    return [dict(row) for row in _patient_rows(db, patient_id, visit_id=visit_id, record_id=record_id)]


def draft_saved_by(db, row, actor):
    """照会した下書きの版を保存した職員だけを照合する。訪問の担当者とは限らない。"""
    if row["status"] != "draft":
        return False
    # The initial event identifies the visit. Every update records the resulting version.
    if row["version"] == 1:
        kind, field = "visit_record.create", "visit_id"
    else:
        kind, field = "visit_record.update", "version"
    authors = db.execute(
        "SELECT actor_staff_id FROM audit_events WHERE kind=? AND entity_id=? "
        "AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,?) END=? LIMIT 2",
        (kind, row["record_id"], "$." + field, row[field]))
    return [event[0] for event in authors] == [actor]


def _primary_record(db, patient_id, before):
    # Walk the patient's visit-date index backwards. Probe the unique visit record by visit_id
    # before fetching any narrative. Sorting is limited to ties on the latest qualifying day.
    boundary = "AND v.status='done' " + homecare_visits.BEFORE_VISIT if before else ""
    latest = db.execute(
        "SELECT v.visit_id,v.visit_date,v.actual_start_time FROM visits v INDEXED BY visits_patient "
        "CROSS JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id "
        "WHERE v.patient_id=? AND r.status='confirmed' " + boundary + _VISIT_ORDER + " LIMIT 1",
        (patient_id, *(before or ()))).fetchone()
    if latest is None:
        return None
    row = next(_patient_rows(db, patient_id, visit_id=latest["visit_id"]))
    # A schedule is only a fallback. Do not present the stable ID tie-breaker as observed order.
    uncertain = db.execute(
        "SELECT 1 FROM visits v INDEXED BY visits_patient "
        "CROSS JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id "
        "WHERE v.patient_id=? AND v.visit_date=? AND v.visit_id<>? AND r.status='confirmed' "
        + boundary + "AND (? IS NULL OR v.actual_start_time IS NULL OR v.actual_start_time=?) LIMIT 1",
        (patient_id, latest["visit_date"], latest["visit_id"], *(before or ()), latest["actual_start_time"],
         latest["actual_start_time"])).fetchone()
    return dict(row, order_uncertain=uncertain is not None)


def latest_confirmed_of_patient(db, patient_id, *, primary=False, before=None):
    """The latest confirmed record by visit, regardless of when it was confirmed."""
    if primary:
        return _primary_record(db, patient_id, before)
    selected = None
    # Read to the end so SQLite still reports unreadable text in older rows.
    for row in _patient_rows(db, patient_id):
        if selected is None and row["status"] == "confirmed":
            selected = dict(row)
    return selected


def revisions(db, record_id):
    return [dict(row) for row in db.execute(
        "SELECT revision_id,version,reason,actor,created_at FROM pharmacy_visit_record_revisions WHERE record_id=? "
        "ORDER BY version", (record_id,))]


# --- 報告（医師・ケアマネジャー。表は1つで相手の区分を持つ: #794 の決定） ---

def _report(db, report_id, expected_version=None, patient_id=None):
    row = db.execute("SELECT * FROM pharmacy_reports WHERE report_id=?", (report_id,)).fetchone()
    if row is None or patient_id is not None and row["patient_id"] != patient_id:
        raise ValueError("not_found")
    records.require_same_version(row, expected_version, optional=True)
    return dict(row)


def _source(db, record_id, patient_id=None, expected_record_version=None, expected_visit_version=None,
            *, expected_visit_created_at=VISIT_TIME_UNSET):
    row = _record(db, record_id)
    if patient_id is not None and (type(patient_id) is not int or row["patient_id"] != patient_id):
        raise ValueError("not_found")
    records.require_same_version(row, expected_record_version, optional=True)
    _visit_version(db, row["visit_id"], expected_visit_version, expected_created_at=expected_visit_created_at)
    return row


def confirmed_record(db, record_id, *, patient_id=None, expected_record_version=None, expected_visit_version=None,
                     expected_visit_created_at=VISIT_TIME_UNSET, document_form=True):
    """The confirmed record a report is made from, checked against the record and visit versions the operator saw.

    Shared by the old report form and the document form (pharmacy_visit_report_set)."""
    # Both creation paths reach this check inside the transaction that opens the draft, including a retry.
    enabled = homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, pharmacy_settings.DOCUMENT_FORM) is True
    if enabled != document_form:
        raise Conflict("report_form_disabled" if document_form else "report_form_replaced")
    row = _source(db, record_id, patient_id, expected_record_version, expected_visit_version,
                  expected_visit_created_at=expected_visit_created_at)
    if row["status"] != "confirmed":
        raise Conflict("not_confirmed")
    return row


def draft_report_tx(db, registry, record_id, recipient_kind, *, recipient="", actor, patient_id=None,
                    expected_record_version=None, expected_visit_version=None, expected_visit_created_at=VISIT_TIME_UNSET,
                    expected_report_count=None):
    """Freeze the confirmed record when the draft is created. Confirming a report never rewrites that snapshot."""
    if not db.in_transaction:
        raise RuntimeError("report write outside transaction")
    bad = []
    if not isinstance(recipient_kind, str) or recipient_kind not in RECIPIENTS:
        bad.append("recipient_kind")
    recipient = records.text_field({"recipient": recipient}, bad, "recipient", RECIPIENT_LIMIT)
    if bad:
        raise records.InvalidFields(bad)
    records.require_actor(db, actor)
    row = confirmed_record(db, record_id, document_form=False, patient_id=patient_id, expected_record_version=expected_record_version,
                           expected_visit_version=expected_visit_version, expected_visit_created_at=expected_visit_created_at)
    # More than one recipient of a kind is allowed. Only add to the set the operator reviewed.
    if expected_report_count is not None:
        count = db.execute("SELECT COUNT(*) FROM pharmacy_reports WHERE record_id=? AND recipient_kind=?",
                           (record_id, recipient_kind)).fetchone()[0]
        if type(expected_report_count) is not int or count != expected_report_count:
            raise Conflict("version_conflict")
    snapshot = _report_snapshot(db, row)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO pharmacy_reports(record_id,patient_id,recipient_kind,recipient,snapshot_json,created_by,created_at,"
        "updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (record_id, row["patient_id"], recipient_kind, recipient,
         json.dumps(snapshot, ensure_ascii=False, sort_keys=True), actor, now, now))
    audit(db, actor, "report.draft", cursor.lastrowid, None, {"recipient_kind": recipient_kind})
    return {"report_id": cursor.lastrowid, "record_id": record_id, "recipient_kind": recipient_kind,
            "status": "draft", "version": 1}


def _shareable_snapshot(db, row):
    values = json.loads(row["snapshot_json"])
    if not shareable(db, row["record_id"], row["patient_id"], row["recipient_kind"], values):
        raise Conflict("evidence_missing")
    return values


def _for_write(db, report_id, expected_version):
    if not db.in_transaction:
        raise RuntimeError("report write outside transaction")
    if type(expected_version) is not int:
        raise Conflict("version_conflict")
    return _report(db, report_id, expected_version)


def confirm_report_tx(db, registry, report_id, *, expected_version, actor, expected_record_version=None,
                      expected_digest=None, expected_visit_version=None, expected_visit_created_at=VISIT_TIME_UNSET):
    require_pharmacist(db, actor, registry)
    row = _for_write(db, report_id, expected_version)
    if not homecare_states.allows(TRANSITIONS, row["status"], "confirmed"):
        raise Conflict("already_confirmed")
    _source(db, row["record_id"], row["patient_id"], expected_record_version, expected_visit_version,
            expected_visit_created_at=expected_visit_created_at)
    _shareable_snapshot(db, row)
    # Name and footer come from the live ledger and can change without a new report version.
    if expected_digest is not None and render_report_html(db, report_id)["digest"] != expected_digest:
        raise Conflict("version_conflict")
    now = time.time()
    db.execute("UPDATE pharmacy_reports SET status='confirmed',confirmed_by=?,confirmed_at=?,version=version+1,"
               "updated_at=? WHERE report_id=?", (actor, now, now, report_id))
    audit(db, actor, "report.confirm", report_id, {"status": "draft"}, {"status": "confirmed"})
    return _report(db, report_id)


def record_provided_tx(db, report_id, values, *, expected_version, actor, expected_visit_version=None,
                       expected_visit_created_at=VISIT_TIME_UNSET):
    """Store a single provision on a confirmed report. This does not send or mark anything read."""
    row = _for_write(db, report_id, expected_version)
    records.require_actor(db, actor)
    if row["status"] != "confirmed":
        raise Conflict("not_confirmed")
    if row["provided_on"]:
        raise Conflict("already_provided")
    _shareable_snapshot(db, row)
    if expected_visit_version is not None or expected_visit_created_at is not VISIT_TIME_UNSET:
        _source(db, row["record_id"], row["patient_id"], expected_visit_version=expected_visit_version,
                expected_visit_created_at=expected_visit_created_at)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = []
    method = values.get("provided_method")
    if not isinstance(method, str) or method not in METHODS:
        bad.append("provided_method")
    provided_on = values.get("provided_on")
    if not records.calendar_date(provided_on) or provided_on > homecare_visits.site_today():
        bad.append("provided_on")
    note = records.text_field(values, bad, "provided_note", PROVIDED_NOTE_LIMIT)
    if bad:
        raise records.InvalidFields(bad)
    db.execute("UPDATE pharmacy_reports SET provided_method=?,provided_on=?,provided_note=?,version=version+1,"
               "updated_at=? WHERE report_id=?", (method, provided_on, note, time.time(), report_id))
    audit(db, actor, "report.provided", report_id, None, {"method": method, "on": provided_on})
    return _report(db, report_id)


def reports_of_patient(db, patient_id, *, summary=False):
    """The on-screen list needs no patient notes. Load the stored text when a report is opened."""
    if summary:
        return [dict(row) for row in db.execute(
            "SELECT p.report_id,p.record_id,p.patient_id,p.recipient_kind,p.recipient,p.status,p.created_at,"
            "p.confirmed_by,p.confirmed_at,p.provided_on,p.provided_method,p.provided_note,p.version,"
            "v.visit_id,v.created_at AS visit_created_at,v.visit_date,v.start_time,v.staff_id,v.status AS visit_status "
            "FROM pharmacy_reports p "
            "LEFT JOIN pharmacy_visit_records r ON r.record_id=p.record_id AND r.patient_id=p.patient_id "
            "LEFT JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=p.patient_id "
            "WHERE p.patient_id=? ORDER BY p.created_at DESC,p.report_id DESC", (patient_id,))]
    return [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_reports WHERE patient_id=? ORDER BY created_at DESC,report_id DESC", (patient_id,))]


def _instruction_summary(current, previous, sealed):
    summary = instruction_diff.summarize_staff_review(previous, current, sealed)
    if summary is None:
        return None
    return {
        "prescription_id": current["prescription_id"],
        "prescription_version": current["version"],
        "issued_on": current["issued_on"],
        "previous_prescription_id": previous["prescription_id"] if previous else None,
        "previous_prescription_version": previous["version"] if previous else None,
        "has_changes": summary["has_changes"],
        "has_unconfirmed": summary["has_unconfirmed"],
        "unconfirmed_items": summary["unconfirmed_items"],
        "visit_sheet": summary["visit_sheet"],
        "report": summary["report"],
    }


def _review_editions(db, ids):
    """Check stored keys with the selected seals, even when a first prescription has no partner.

    Probe group members and direct targets by key. For a seal targeting an RP, collect
    its stored numbers once in row order, including nulls. Only the prescription reader
    resolves questionable references, components and diluents.
    """
    marks, args = in_values(ids)
    loaded = {row["prescription_id"]: dict(row) for row in db.execute(f"""
        SELECT p.prescription_id,p.patient_id,p.version,p.issued_on,p.instruction_version,
               CASE WHEN p.instruction_version IS NOT NULL THEN EXISTS (
                   SELECT 1 FROM (
                       SELECT position FROM pharmacy_prescription_prep_members WHERE prescription_id=p.prescription_id
                       UNION ALL
                       SELECT number FROM pharmacy_instruction_targets
                       WHERE owner_kind='prescription' AND owner_id=p.prescription_id
                         AND version=p.instruction_version AND scope='line'
                   ) required LEFT JOIN pharmacy_prescription_lines l
                     ON l.prescription_id=p.prescription_id AND l.position=required.position
                   WHERE l.position IS NULL
               ) END AS missing_position,
               CASE WHEN p.instruction_version IS NOT NULL THEN (
                   SELECT json_group_array(rp_no) FROM (
                       SELECT l.rp_no FROM (
                           SELECT owner_id FROM pharmacy_instruction_targets
                           WHERE owner_kind='prescription' AND owner_id=p.prescription_id
                             AND version=p.instruction_version AND scope='rp' LIMIT 1
                       ) target JOIN pharmacy_prescription_lines l ON l.prescription_id=target.owner_id
                       ORDER BY l.position
                   )
               ) END AS stored_rps
        FROM pharmacy_prescriptions p WHERE p.prescription_id IN ({marks})""", args)}
    instruction_store.attach(db, "prescription", loaded.values())
    return loaded


def instruction_summaries_for_visits(db, dates, *, section=None):
    """Latest effective prescription by visit day. Batch only the scoped patients and selected instruction editions."""
    if not dates or not table_exists(db, "pharmacy_instruction_versions"):
        return {}
    histories = prescriptions.headers_by_patient(db, {patient for patient, _ in dates})
    selected = {}
    for patient, day in dates:
        history = histories[patient]
        end = bisect_right(history, day, key=lambda row: row["issued_on"]) if day else len(history)
        if end:
            selected[patient, day] = history[end - 1]["prescription_id"]
    if not selected:
        return {}
    ids = set(selected.values())
    previous = {key: partner for history in histories.values()
                for key, (_, partner, _) in prescriptions.comparison_partners(history, ids).items() if partner}
    loaded = _review_editions(db, ids.union(previous.values()))
    # Resolve comparison partners and visible line links in one bounded read, including single-sided checks.
    sealed = loaded.copy()
    comparing = previous.keys() | set(previous.values())
    needed = {key for new, old in previous.items()
              if loaded[new].get("instructions") and loaded[old].get("instructions") for key in (new, old)}
    for key, row in loaded.items():
        if key in needed or not row.get("instructions"):
            continue
        rp_lines = [{"rp_no": n} for n in json.loads(row["stored_rps"])]
        if row["missing_position"] or instruction_diff.review_needs_lines(row, comparing=key in comparing, rp_lines=rp_lines):
            needed.add(key)
    if needed:
        courses = prescriptions._with_lines(db, (loaded[key] for key in needed), for_review=True)
        loaded.update((course["prescription_id"], course) for course in courses)
    summaries = {}
    for key in ids:
        summary = _instruction_summary(loaded[key], loaded.get(previous.get(key)), sealed[key])
        if not summary or (section and not summary[section]["items"]):
            continue
        # List reads expose only the requested section, never the full comparison or device settings.
        if section:
            summary = {name: summary[name] for name in ("prescription_id", "prescription_version", "issued_on",
                                                         "previous_prescription_id", "previous_prescription_version", section)}
        summaries[key] = summary
    return {date: summaries[key] for date, key in selected.items() if key in summaries}


def instruction_summary_for_visit(db, patient_id, visit_date=None, *, section=None):
    """Live staff review only. Never included in the saved report, printable fields or their digest."""
    key = patient_id, visit_date
    return instruction_summaries_for_visits(db, {key}, section=section).get(key)


def _report_document(db, patient_id, snapshot, *, recipient, title, draft):
    """Use the same labels, missing values and live office note before and after saving."""
    patient = db.execute("SELECT name FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    fields = [("患者", patient["name"]), ("宛先", recipient)]
    for field in REPORT_FIELDS:
        value = snapshot.get(field) or ""
        if field == "leftover" and snapshot.get("leftover_none"):
            value = "　".join(filter(None, ("残薬なし", value)))
        fields.append((LABELS[field], value))
    footer_note = homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.report.footer_note") or ""
    if isinstance(footer_note, str) and footer_note.strip():
        fields.append(("事業所からの連絡・注記", footer_note.strip()))
    return document(title, fields, draft=draft, missing="—")


def preview_report(db, record_id, *, patient_id, expected_record_version, expected_visit_version, allowed):
    """Read only the selected old-form draft's printable rows. No recipient has been chosen yet."""
    if not positive(record_id) or not positive(patient_id):
        raise ValueError("not_found")
    homecare_links.require_patient_scope(db, patient_id, allowed)
    if not positive(expected_record_version) or not positive(expected_visit_version):
        raise Conflict("version_conflict")
    row = confirmed_record(db, record_id, patient_id=patient_id, document_form=False,
                           expected_record_version=expected_record_version)
    visit = db.execute(
        f"SELECT version,created_at,status FROM {homecare_visits.CARE_VISITS} "
        "WHERE visit_id=? AND patient_id=? AND kind GLOB 'pharmacy.*'", (row["visit_id"], patient_id)).fetchone()
    if visit is None:
        raise ValueError("not_found")
    records.require_same_version(visit, expected_visit_version)
    if visit["status"] != "done":
        raise Conflict("visit_not_done")
    snapshot = _report_snapshot(db, row)
    # A later choice of recipient must never enable a quotation in this automatic copy.
    if not shareable(db, record_id, patient_id, None, snapshot, generating=True, source_version=row["version"]):
        raise Conflict("evidence_missing")
    rendered = _report_document(db, patient_id, snapshot, recipient="", title="訪問結果の報告", draft=True)
    return {"patient_id": patient_id, "record_id": record_id, "record_version": row["version"],
            "visit_id": row["visit_id"], "visit_version": visit["version"], "visit_created_at": visit["created_at"],
            "fields": rendered["fields"], "watermark": rendered["watermark"]}


def render_report_html(db, report_id, *, patient_id=None, expected_version=None):
    """Use the saved draft text, including notes on residual medication. Name comes from the patient's ledger."""
    row = _report(db, report_id, expected_version, patient_id)
    snapshot = _shareable_snapshot(db, row)
    source = _source(db, row["record_id"], row["patient_id"])
    title = f"訪問結果の報告（{RECIPIENTS[row['recipient_kind']]}宛）"
    rendered = _report_document(db, row["patient_id"], snapshot, recipient=row["recipient"], title=title,
                                draft=row["status"] != "confirmed")
    identity = {key: row[key] for key in ("report_id", "patient_id", "record_id", "version", "status")}
    changed = any(snapshot.get(key) != value for key, value in _report_snapshot(db, source).items())
    result = {**rendered, **identity, "source_changed": changed, "source_version": source["version"],
              "digest": review_digest(identity, rendered)}
    # The live visit is review context only for a selected patient and report version.
    # Keep it off the printed document and out of the existing document digest.
    if patient_id is not None and expected_version is not None:
        visit = db.execute(
            "SELECT visit_id,created_at,visit_date,start_time,status,actual_start_time,actual_end_time,actual_end_next_day,version "
            "FROM visits WHERE visit_id=? AND patient_id=?", (source["visit_id"], patient_id)).fetchone()
        if visit is None:
            raise ValueError("not_found")
        result["visit"] = dict(visit)
        inst_summary = instruction_summary_for_visit(db, patient_id, visit["visit_date"])
        if inst_summary is not None:
            result["instruction_summary"] = inst_summary
    return result
