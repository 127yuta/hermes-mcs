"""宛先別の確定報告書を薬歴に写した本人の記録。訪問記録の要点・印刷・提供とは独立。"""
import json
import time
from contextlib import nullcontext

import homecare_document_context as context
import homecare_documents as documents
import homecare_links as links
import homecare_records as records
import homecare_visits as visits
import pharmacy_visit_report as report
import pharmacy_visit_report_set as report_set
from homecare_store import Conflict, audit, read_snapshot, transaction
from mcs_util import payload_hash, positive


def _state(db, ctx, row, actor):
    patient, ident, number = row["patient_id"], row["document_id"], row["confirmed_version"]
    if row["kind"] != report.KIND or not number or row["recipient_relation"] not in report_set.RELATIONS:
        raise ValueError("not_found")
    version = documents.version(db, ctx.registry, ident, number, allowed=ctx.allowed)
    marks = [dict(item) for item in db.execute(
        "SELECT copy_id,confirmed_version,reverses,actor_staff_id,created_at FROM pharmacy_report_copies "
        "WHERE document_id=? AND patient_id=? ORDER BY copy_id DESC", (ident, patient))]
    revoked = {item["reverses"] for item in marks if item["reverses"]}
    # 訂正前の印を打ち消すときも、その版で確定した氏名と宛先を表示する。
    for item in marks:
        if (item["confirmed_version"] != number and not item["reverses"] and item["copy_id"] not in revoked
                and item["actor_staff_id"] == actor):
            previous = documents.confirmed_row(db, row, item["confirmed_version"])
            header = json.loads(previous["header_json"])
            item.update(patient_name=header["patient"]["name"], recipient=header["recipient"])
    current = next((item["copy_id"] for item in marks if not item["reverses"] and item["copy_id"] not in revoked
                    and item["confirmed_version"] == number), None)
    generation = links.history_heads(db, patient_id=patient).get(patient, 0)
    # 最新の操作も結ぶ。印を付けて打ち消した後も、以前に開いた未記録の画面は再使用しない。
    revision = payload_hash([actor, patient, ident, row["version"], number, version["digest"], generation,
                             marks[0]["copy_id"] if marks else 0])
    token = None
    if actor and not current and row["status"] == "confirmed" and not version["problems"]:
        today = visits.site_today()
        target = documents.request_of(row).recipient
        if target in report_set.current_recipients(db, patient, today):
            recipient, relation = context.recipient_state(db, patient, target, today)
            identity = db.execute("SELECT name,birth_date,version FROM patients WHERE patient_id=?", (patient,)).fetchone()
            same = all(version["header"]["patient"][key] == (identity[key] or "") for key in ("name", "birth_date"))
            if same and recipient == version["header"]["recipient"]:
                token = payload_hash([revision, relation, identity["version"]])
    return {"document_id": ident, "patient_id": patient, "version": row["version"], "confirmed_version": number,
            "digest": version["digest"], "actor": actor, "current": current, "marks": marks,
            "recipient": version["header"]["recipient"], "patient_name": version["header"]["patient"]["name"],
            "revision": revision, "token": token}


def read(db, params, ctx):
    """記録と打ち消しを返す。本文は含めず、同じ版を表示した画面に限って本人が記録する。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        ident = records.record_id(params.get("id"))
        links.require_row_patient_scope(db, "documents", "document_id", ident, ctx.allowed)
        row = documents.row(db, ident)
        actor = (ctx.actor_context or {}).get("staff_id")
        if actor is not None:
            records.require_actor(db, actor)
        return {"record": _state(db, ctx, row, actor)}


def _save(db, body, ctx, *, undo):
    if not positive(ctx.staff_id) or ctx.staff_id != ctx.actor or not positive(body.get("actor")) or body["actor"] != ctx.actor:
        raise ValueError("actor_required")
    fields = ("id", "actor", "expected_version", "confirmed_version", "expected_digest", "expected_revision")
    if records.unknown_fields(body, fields + (("copy_id",) if undo else ("token",))):
        raise records.InvalidFields(["values"])
    ident, actor = records.record_id(body.get("id")), ctx.actor
    with transaction(db):
        row, _ = documents.operable(db, ctx.registry, ident, actor=actor, allowed=ctx.allowed)
        records.require_same_version(row, body.get("expected_version"))
        state = _state(db, ctx, row, actor)
        if body.get("expected_revision") != state["revision"] or body.get("expected_digest") != state["digest"]:
            raise Conflict("version_conflict")
        number = records.record_id(body.get("confirmed_version"))
        if undo:
            previous = records.record_id(body.get("copy_id"))
            held = next((item for item in state["marks"] if item["copy_id"] == previous
                         and item["confirmed_version"] == number and item["actor_staff_id"] == actor), None)
            if not held:
                raise ValueError("not_found")
            records.require_reversible(db, "pharmacy_report_copies", "copy_id", held)
        else:
            previous = None
            if number != state["confirmed_version"] or not state["token"] or body.get("token") != state["token"]:
                raise Conflict("version_conflict")
        key = db.execute("INSERT INTO pharmacy_report_copies(patient_id,document_id,confirmed_version,reverses,"
                         "actor_staff_id,created_at) VALUES(?,?,?,?,?,?)",
                         (row["patient_id"], ident, number, previous, actor, time.time())).lastrowid
        receipt = {"copy_id": key, "document_id": ident, "confirmed_version": number, "reverses": previous}
        audit(db, actor, "pharmacy.report-copy.reverse" if undo else "pharmacy.report-copy.mark", ident, None, receipt)
        return {"record": receipt}


def mark(db, body, op, ctx):
    """本人がこの確定版の転記を終えたときだけ呼ぶ。"""
    return _save(db, body, ctx, undo=False)


def reverse(db, body, op, ctx):
    """本人の記録の誤りを打ち消す。訂正前の版にも使える。"""
    return _save(db, body, ctx, undo=True)
